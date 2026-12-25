"""Pydantic provider implementation."""

from io import TextIOWrapper
from typing import Any

from anyenv.json_tools.base import JsonDumpError, JsonLoadError, JsonProviderBase
from anyenv.json_tools.stdlib_provider.provider import StdLibProvider
from anyenv.json_tools.utils import handle_datetimes, json_keys, prepare_numpy_arrays


def _extract_pydantic_error_info(exc: Exception) -> tuple[str, int | None, int | None]:
    """Extract line and column info from pydantic_core error message.

    pydantic_core errors have format like "expected value at line 1 column 15"
    """
    import re

    msg = str(exc)
    line: int | None = None
    column: int | None = None

    # Pattern: "at line X column Y"
    match = re.search(r"at line (\d+) column (\d+)", msg)
    if match:
        line = int(match.group(1))
        column = int(match.group(2))

    return msg, line, column


class PydanticProvider(JsonProviderBase):
    """Pydantic implementation of the JSON provider interface."""

    @staticmethod
    def load_json(data: str | bytes | TextIOWrapper) -> Any:
        """Load JSON using pydantic_core."""
        from pydantic_core import from_json

        try:
            source_content: str | None = None
            match data:
                case TextIOWrapper():
                    data = data.read()
                    source_content = data
                case str():
                    source_content = data
                case bytes():
                    source_content = data.decode(errors="replace")
            return from_json(data, allow_inf_nan=False)
        except Exception as exc:
            msg, line, column = _extract_pydantic_error_info(exc)
            raise JsonLoadError(  # noqa: TRY003
                f"Invalid JSON: {msg}",
                line=line,
                column=column,
                source_content=source_content,
            ) from exc

    @staticmethod
    def dump_json(
        data: Any,
        indent: bool = False,
        naive_utc: bool = False,
        serialize_numpy: bool = False,
        sort_keys: bool = False,
    ) -> str:
        """Dump data to JSON string using pydantic_core."""
        from pydantic_core import to_json, to_jsonable_python

        try:
            if naive_utc:
                data = handle_datetimes(data, naive_utc=True)

            if serialize_numpy:
                data = prepare_numpy_arrays(data)

            def dump() -> str:
                # not supported by pydantic: https://github.com/pydantic/pydantic-core/pull/1637
                if sort_keys:
                    return StdLibProvider().dump_json(
                        to_jsonable_python(data), indent=indent, sort_keys=True
                    )
                return to_json(data, indent=2 if indent else None, inf_nan_mode="null").decode()

            text = dump()
            if '"None":' not in text:
                return text
            data = json_keys(data)  # pydantic writes the key None like this
            return dump()
        except Exception as exc:
            error_msg = f"Cannot serialize to JSON: {exc}"
            raise JsonDumpError(error_msg) from exc
