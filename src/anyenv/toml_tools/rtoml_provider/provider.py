"""RTOML provider implementation."""

from io import TextIOWrapper
from pathlib import Path
import re
from typing import TYPE_CHECKING, Any

from anyenv.toml_tools.base import (
    TomlDumpError,
    TomlLoadError,
    TomlProviderBase,
    error_source_path,
    upath_class,
)


if TYPE_CHECKING:
    from upath import UPath


def _extract_rtoml_error_info(exc: Exception) -> tuple[str, int | None, int | None]:
    """Extract line and column info from rtoml error message.

    rtoml errors may include position info in various formats.
    """
    msg = str(exc)
    line: int | None = None
    column: int | None = None

    # Try pattern "at line X column Y" or "(at line X, column Y)"
    match = re.search(r"at line (\d+)[,]? column (\d+)", msg)
    if match:
        line = int(match.group(1))
        column = int(match.group(2))
    else:
        # Try pattern "line X"
        match = re.search(r"line (\d+)", msg)
        if match:
            line = int(match.group(1))

    return msg, line, column


def _reject_none(data: Any) -> None:
    """Raise for a None in data, which rtoml would write as the string "null".

    (Its ``none_value=None`` leaves the key out instead. It serializes no other containers.)
    """
    match data:
        case None:
            msg = "TOML has no null value"
            raise TypeError(msg)
        case dict():
            for key, value in data.items():
                _reject_none(key)
                _reject_none(value)
        case list() | tuple():
            for item in data:
                _reject_none(item)


class RtomlProvider(TomlProviderBase):
    """RTOML implementation of the TOML provider interface."""

    @staticmethod
    def load_toml(data: str | bytes | TextIOWrapper | Path | UPath) -> Any:
        """Load TOML using rtoml."""
        upath_cls = upath_class()
        import rtoml

        try:
            source_content: str | None = None
            source_path: Path | UPath | None = None
            match data:
                case Path():
                    source_path = data
                    source_content = data.read_text(encoding="utf-8")
                    return rtoml.load(data)
                case upath_cls():
                    source_path = data
                    source_content = data.read_text("utf-8")
                    return rtoml.loads(source_content)
                case TextIOWrapper():
                    content = data.read()
                    source_content = content
                    return rtoml.loads(content)
                case bytes():
                    content = data.decode()
                    source_content = content
                    return rtoml.loads(content)
                case str():
                    source_content = data
                    return rtoml.loads(data)
        except (rtoml.TomlParsingError, UnicodeDecodeError, UnicodeEncodeError) as exc:
            msg, line, column = _extract_rtoml_error_info(exc)
            raise TomlLoadError(  # noqa: TRY003
                f"Invalid TOML: {msg}",
                line=line,
                column=column,
                source_path=error_source_path(source_path),
                source_content=source_content,
            ) from exc

    @staticmethod
    def dump_toml(data: Any, *, pretty: bool = False) -> str:
        """Dump data to TOML string using rtoml."""
        import rtoml

        try:
            _reject_none(data)
            return rtoml.dumps(data, pretty=pretty)
        except Exception as exc:
            error_msg = f"Cannot serialize to TOML: {exc}"
            raise TomlDumpError(error_msg) from exc
