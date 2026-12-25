"""orjson-API provider, backed by meteorjson.

meteorjson is Trail of Bits' fork of orjson 3.13 with the fixes for orjson's unpatched
vulnerabilities (same API). The original orjson is never imported.
"""

from io import TextIOWrapper
from typing import Any

from anyenv.json_tools.base import JsonDumpError, JsonLoadError, JsonProviderBase


class OrJsonProvider(JsonProviderBase):
    """orjson-API implementation of the JSON provider interface (meteorjson)."""

    @staticmethod
    def load_json(data: str | bytes | TextIOWrapper) -> Any:
        """Load JSON using meteorjson."""
        import meteorjson

        try:
            source_content: str | None = None
            match data:
                case TextIOWrapper():
                    data = data.read()
                    source_content = data
                case str():
                    source_content = data
                    data = data.encode()
                case bytes():
                    source_content = data.decode(errors="replace")
            return meteorjson.loads(data)
        except meteorjson.JSONDecodeError as exc:
            raise JsonLoadError(  # noqa: TRY003
                f"Invalid JSON: {exc.msg}",
                line=exc.lineno,
                column=exc.colno,
                source_content=source_content,
            ) from exc
        except UnicodeEncodeError as exc:  # a lone surrogate in a str
            raise JsonLoadError(f"Invalid JSON: {exc}") from exc  # noqa: TRY003

    @staticmethod
    def dump_json(
        data: Any,
        indent: bool = False,
        naive_utc: bool = False,
        serialize_numpy: bool = False,
        sort_keys: bool = False,
    ) -> str:
        """Dump data to JSON string using meteorjson."""
        import meteorjson

        try:
            options = 0
            if indent:
                options = meteorjson.OPT_INDENT_2
            if naive_utc:
                options |= meteorjson.OPT_NAIVE_UTC
            if serialize_numpy:
                options |= meteorjson.OPT_SERIALIZE_NUMPY
            if sort_keys:
                options |= meteorjson.OPT_SORT_KEYS
            try:
                return meteorjson.dumps(data, option=options).decode()
            except TypeError:
                # Only now: OPT_NON_STR_KEYS makes every dump slower.
                try:
                    options |= meteorjson.OPT_NON_STR_KEYS
                    return meteorjson.dumps(data, option=options).decode()
                except TypeError as exc:
                    if "64-bit" not in str(exc):
                        raise
            from anyenv.json_tools.stdlib_provider.provider import StdLibProvider

            return StdLibProvider.dump_json(
                data,
                indent=indent,
                naive_utc=naive_utc,
                serialize_numpy=serialize_numpy,
                sort_keys=sort_keys,
            )
        except (TypeError, ValueError) as exc:
            error_msg = f"Cannot serialize to JSON: {exc}"
            raise JsonDumpError(error_msg) from exc
