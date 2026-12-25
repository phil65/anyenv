"""Type validation functionality with graceful Pydantic fallbacks."""

import collections.abc
import contextlib
import importlib.util
import types
from typing import TYPE_CHECKING, Any, cast, get_args, get_origin, is_typeddict

from anyenv.helpers import get_object_name


if TYPE_CHECKING:
    from collections.abc import Callable

    from typing_extensions import TypeForm


_has_pydantic = importlib.util.find_spec("pydantic") is not None

# `typing.get_origin` maps typing aliases (List, Set, Dict, ...) to these.
_SEQUENCE_ORIGINS: frozenset[object] = frozenset({
    list,
    set,
    tuple,
    collections.abc.Sequence,
    collections.abc.Set,
})
_MAPPING_ORIGINS: frozenset[object] = frozenset({dict, collections.abc.Mapping})


def _validate(
    data: Any,
    validate_python: Callable[[Any], Any],
    validate_json: Callable[[bytes], Any] | None,
) -> Any:
    """Validate parsed JSON with pydantic.

    In strict mode, pydantic accepts dates, enums, tuples etc. in the form JSON has for them
    only while it reads JSON. So if the data isn't valid, try again with it written as JSON.
    """
    from pydantic import ValidationError
    from pydantic_core import to_json

    try:
        return validate_python(data)
    except ValidationError:
        if validate_json is None:
            raise
        try:
            text = to_json(data)
        except Exception:  # noqa: BLE001
            text = None  # not from JSON
        if text is None:
            raise
    return validate_json(text)


def validate_json_data[T](  # noqa: PLR0911
    data: Any,
    return_type: type[T] | types.UnionType | None = None,
    *,
    strings: bool = True,
) -> T:
    """Validate and convert data to the requested return type.

    Supports a wide range of types including:
    - Basic types (dict, list, str, int, float, bool, None)
    - Pydantic models
    - Generic types (List[str], Dict[str, int], etc.)
    - TypedDict
    - Any type supported by Pydantic's TypeAdapter

    Falls back to simpler validation when Pydantic isn't available.

    Args:
        data: The data to validate
        return_type: The expected return type, or None for no validation
        strings: Whether strings in the data may stand for dates, enums etc., as in JSON.
            Matters for pydantic models in strict mode.

    Returns:
        The validated data

    Raises:
        TypeError: If validation fails
    """
    # No type validation requested
    if return_type is None:
        return cast(T, data)

    # Handle UnionType (e.g. X | Y) - delegate to Pydantic TypeAdapter
    if isinstance(return_type, types.UnionType):
        if _has_pydantic:
            from pydantic import TypeAdapter

            try:
                adapter: TypeAdapter[Any] = TypeAdapter(cast("TypeForm[Any]", return_type))
                validate_json = adapter.validate_json if strings else None
                return cast(T, _validate(data, adapter.validate_python, validate_json))
            except Exception as e:
                error_msg = f"Data doesn't match type {return_type}: {e}"
                raise TypeError(error_msg) from e
        # Without Pydantic, try isinstance against union args
        union_args = return_type.__args__
        if isinstance(data, union_args):
            return cast(T, data)
        error_msg = f"Expected {return_type}, got {type(data).__name__}"
        raise TypeError(error_msg)

    # Handle simple built-in types directly for efficiency
    simple_types = (str, int, float, bool, list, dict, tuple, set)

    if return_type in simple_types and not hasattr(return_type, "__origin__"):
        if isinstance(data, return_type):
            return data
        # JSON has one type for all numbers and one for all sequences.
        converted: Any = None
        with contextlib.suppress(OverflowError, TypeError):  # too large, unhashable items
            if return_type is float and type(data) is int:
                converted = float(data)
            elif return_type is tuple and isinstance(data, list):
                converted = tuple(data)
            elif return_type is set and isinstance(data, list):
                converted = set(data)
        if converted is not None:
            return cast(T, converted)
        error_msg = f"Expected {return_type.__name__}, got {type(data).__name__}"
        raise TypeError(error_msg)

    # For Pydantic validation path
    if _has_pydantic:
        # First check for Pydantic model with model_validate method (direct instance)
        if hasattr(return_type, "model_validate"):
            from pydantic import ValidationError

            try:
                model: Any = return_type
                validate_json = getattr(model, "model_validate_json", None) if strings else None
                return cast(T, _validate(data, model.model_validate, validate_json))
            except ValidationError as e:
                error_msg = f"Validation error for {return_type.__name__}: {e}"
                raise TypeError(error_msg) from e

        # Otherwise use TypeAdapter for advanced typing constructs
        from pydantic import TypeAdapter

        try:
            type_adapter: TypeAdapter[T] = TypeAdapter(return_type)
            validate_json = type_adapter.validate_json if strings else None
            return cast(T, _validate(data, type_adapter.validate_python, validate_json))
        except Exception as e:
            expected = get_object_name(return_type, str(return_type))
            error_msg = f"Data doesn't match type {expected}: {e}"
            raise TypeError(error_msg) from e

    # Fallback path when Pydantic isn't available or for other types

    # For generic types without Pydantic, attempt basic validation
    # This is limited but better than nothing
    origin = get_origin(return_type)
    args = get_args(return_type)
    if origin is not None:
        # Handle List[T], Sequence[T], Set[T], Tuple[T, ...], etc.
        if origin in _SEQUENCE_ORIGINS:
            if not isinstance(data, list | tuple | set):
                error_msg = f"Expected sequence type, got {type(data).__name__}"
                raise TypeError(error_msg)

            # If homogeneous collection with one type arg, validate elements
            if len(args) == 1 and args[0] is not Ellipsis:
                validated_items: list[Any] = [validate_json_data(item, args[0]) for item in data]
                # Convert to the right container type
                if origin is tuple:
                    return cast(T, tuple(validated_items))
                if origin in (set, collections.abc.Set):
                    return cast(T, set(validated_items))
                return cast(T, validated_items)

            return cast(T, data)

        # Handle Dict[K, V], Mapping[K, V]
        if origin in _MAPPING_ORIGINS:
            if not isinstance(data, dict):
                error_msg = f"Expected dict type, got {type(data).__name__}"
                raise TypeError(error_msg)

            # For Dict[str, ValueType], validate values
            if len(args) == 2 and args[0] is str:  # noqa: PLR2004
                validated_dict: dict[Any, Any] = {}
                for key, value in data.items():
                    if not isinstance(key, str):
                        error_msg = f"Expected string dict keys, got {type(key).__name__}"
                        raise TypeError(error_msg)
                    validated_dict[key] = validate_json_data(value, args[1])
                return cast(T, validated_dict)

            return cast(T, data)

    # TypedDicts don't support isinstance, only the container type can be checked
    if is_typeddict(return_type):
        if isinstance(data, dict):
            return cast(T, data)
        error_msg = f"Expected dict for {get_object_name(return_type)}, got {type(data).__name__}"
        raise TypeError(error_msg)

    # Typing constructs like Literal or Annotated can't be checked without Pydantic
    if not isinstance(return_type, type):
        return cast(T, data)

    # Last resort - simple isinstance check
    if isinstance(data, return_type):
        return data
    expected = get_object_name(return_type, str(return_type))
    error_msg = f"Expected {expected}, got {type(data).__name__}"
    raise TypeError(error_msg)
