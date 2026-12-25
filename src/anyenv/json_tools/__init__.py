"""Package for JSON-related tools with validation support.

Provides a unified interface for JSON serialization/deserialization
with automatic selection of the best available backend and type validation.
"""

import importlib.util
from typing import Any, Literal, overload, TYPE_CHECKING

from anyenv.json_tools.base import JsonDumpError, JsonLoadError
from anyenv.parse_errors import ParseErrorInfo

if TYPE_CHECKING:
    import types
    from anyenv.json_tools.base import JsonProviderBase
    from typing import IO

# Determine the best available provider. The "orjson" backend means the orjson API from
# meteorjson, the patched fork: a plain orjson in the environment is never used.
_provider: type[JsonProviderBase]

if importlib.util.find_spec("meteorjson") is not None:
    from anyenv.json_tools.orjson_provider.provider import OrJsonProvider

    _provider = OrJsonProvider
elif importlib.util.find_spec("pydantic_core") is not None:
    from anyenv.json_tools.pydantic_provider.provider import PydanticProvider

    _provider = PydanticProvider
elif importlib.util.find_spec("msgspec") is not None:
    from anyenv.json_tools.msgspec_provider.provider import MsgSpecProvider

    _provider = MsgSpecProvider
else:
    from anyenv.json_tools.stdlib_provider.provider import StdLibProvider

    _provider = StdLibProvider

# Backend type for JSON providers
BackendType = Literal["auto", "orjson", "pydantic", "msgspec", "stdlib"]


def get_json_provider(backend: BackendType = "auto") -> type[JsonProviderBase]:
    """Get the specified JSON provider or the best available one.

    Args:
        backend: The JSON backend to use. If "auto", uses the best available.

    Returns:
        A JSON provider implementation

    Raises:
        ImportError: If the requested backend is not available
    """
    if backend == "auto":
        return _provider

    if backend == "orjson":
        if importlib.util.find_spec("meteorjson") is not None:
            from anyenv.json_tools.orjson_provider.provider import OrJsonProvider

            return OrJsonProvider
        msg = "orjson backend requested but meteorjson is not installed (anyenv[orjson])"
        raise ImportError(msg)

    if backend == "pydantic":
        if importlib.util.find_spec("pydantic_core") is not None:
            from anyenv.json_tools.pydantic_provider.provider import PydanticProvider

            return PydanticProvider
        msg = "pydantic backend requested but pydantic_core not installed"
        raise ImportError(msg)

    if backend == "msgspec":
        if importlib.util.find_spec("msgspec") is not None:
            from anyenv.json_tools.msgspec_provider.provider import MsgSpecProvider

            return MsgSpecProvider
        msg = "msgspec backend requested but not installed"
        raise ImportError(msg)

    if backend == "stdlib":
        from anyenv.json_tools.stdlib_provider.provider import StdLibProvider

        return StdLibProvider

    msg = f"Unknown backend: {backend}"
    raise ValueError(msg)


@overload
def load_json[T](
    data: str | bytes | IO[str] | IO[bytes],
    return_type: type[T],
    backend: BackendType = "auto",
) -> T: ...
@overload
def load_json(
    data: str | bytes | IO[str] | IO[bytes],
    return_type: types.UnionType,
    backend: BackendType = "auto",
) -> Any: ...
@overload
def load_json(
    data: str | bytes | IO[str] | IO[bytes],
    return_type: None = None,
    backend: BackendType = "auto",
) -> Any: ...
def load_json(
    data: str | bytes | IO[str] | IO[bytes],
    return_type: type[Any] | types.UnionType | None = None,
    backend: BackendType = "auto",
) -> Any:
    """Load JSON data with optional type validation.

    Whole numbers above 64 bits are read as (rounded) floats by the orjson backend.

    Args:
        data: The JSON data to parse (string, bytes, or a file object opened in text or
            binary mode)
        return_type: Optional type to validate the data against
        backend: JSON backend to use for parsing

    Returns:
        The parsed and validated data

    Raises:
        JsonLoadError: If parsing fails
        TypeError: If validation against return_type fails
    """
    from anyenv.helpers import read_input  # not needed to import this package

    provider = get_json_provider(backend)
    try:
        content = read_input(data)
    except TypeError as exc:
        raise JsonLoadError(str(exc)) from exc
    parsed_data = provider.load_json(content)

    if return_type is not None:
        from anyenv.validate import validate_json_data

        return validate_json_data(parsed_data, return_type)
    return parsed_data


def dump_json(
    data: Any,
    indent: bool = False,
    naive_utc: bool = False,
    serialize_numpy: bool = False,
    sort_keys: bool = False,
    backend: BackendType = "auto",
) -> str:
    """Serialize data to a JSON string.

    Args:
        data: The data to serialize
        indent: Whether to format the output with indentation
        naive_utc: Whether to interpret naive datetime objects as UTC
        serialize_numpy: Whether to serialize numpy arrays
        sort_keys: Sort dictionary keys
        backend: JSON backend to use for serialization

    Returns:
        The serialized JSON string

    Raises:
        JsonDumpError: If serialization fails
    """
    provider = get_json_provider(backend)
    return provider.dump_json(
        data,
        indent=indent,
        naive_utc=naive_utc,
        serialize_numpy=serialize_numpy,
        sort_keys=sort_keys,
    )


# Export the exception classes for user code
__all__ = [
    "BackendType",
    "JsonDumpError",
    "JsonLoadError",
    "ParseErrorInfo",
    "dump_json",
    "load_json",
]
