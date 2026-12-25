"""Standard library JSON provider implementation."""

import datetime as dt
from io import TextIOWrapper
import json
from typing import Any
import uuid

from anyenv.json_tools.base import JsonDumpError, JsonLoadError, JsonProviderBase
from anyenv.json_tools.utils import (
    handle_datetimes,
    prepare_numpy_arrays,
    replace_non_finite_floats,
)


class _JsonEncoder(json.JSONEncoder):
    """JSON encoder supporting date/time/datetime and UUID like orjson/pydantic/msgspec."""

    def default(self, o: Any) -> Any:
        if isinstance(o, dt.datetime | dt.date | dt.time):
            return o.isoformat()
        if isinstance(o, uuid.UUID):
            return str(o)
        return super().default(o)


def _reject_constant(value: str) -> Any:
    msg = f"Invalid JSON constant: {value}"
    raise ValueError(msg)


class StdLibProvider(JsonProviderBase):
    """Standard library implementation of the JSON provider interface."""

    @staticmethod
    def load_json(data: str | bytes | TextIOWrapper) -> Any:
        """Load JSON using stdlib json."""
        try:
            source_content: str | None = None
            match data:
                case TextIOWrapper():
                    data = data.read()
                    source_content = data
                case bytes():
                    source_content = data.decode(errors="replace")
                    data = data.decode()
                case str():
                    source_content = data
            return json.loads(data, parse_constant=_reject_constant)
        except json.JSONDecodeError as exc:
            raise JsonLoadError(  # noqa: TRY003
                f"Invalid JSON: {exc.msg}",
                line=exc.lineno,
                column=exc.colno,
                source_content=source_content,
            ) from exc
        except (ValueError, RecursionError) as exc:  # bad UTF-8, NaN/Infinity, too deep
            raise JsonLoadError(  # noqa: TRY003
                f"Invalid JSON: {exc}", source_content=source_content
            ) from exc

    @staticmethod
    def dump_json(
        data: Any,
        indent: bool = False,
        naive_utc: bool = False,
        serialize_numpy: bool = False,
        sort_keys: bool = False,
    ) -> str:
        """Dump data to JSON string using stdlib json."""
        try:
            if naive_utc:
                data = handle_datetimes(data, naive_utc=True)

            if serialize_numpy:
                data = prepare_numpy_arrays(data)

            kwargs: dict[str, Any] = {
                "indent": 2 if indent else None,
                "separators": None if indent else (",", ":"),
                "cls": _JsonEncoder,
                "sort_keys": sort_keys,
                "ensure_ascii": False,
                "allow_nan": False,
            }
            try:
                return json.dumps(data, **kwargs)
            except ValueError as exc:
                if "Out of range float" not in str(exc):
                    raise
                return json.dumps(replace_non_finite_floats(data), **kwargs)
        except (TypeError, ValueError, RecursionError) as exc:
            error_msg = f"Cannot serialize to JSON: {exc}"
            raise JsonDumpError(error_msg) from exc
