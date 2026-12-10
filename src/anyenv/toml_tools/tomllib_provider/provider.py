"""tomllib provider: the stdlib reads, tomli-w writes."""

from collections.abc import Mapping
from io import BytesIO, TextIOWrapper
from pathlib import Path
import re
from typing import TYPE_CHECKING, Any

from anyenv.toml_tools.base import TomlDumpError, TomlLoadError, TomlProviderBase, upath_class


if TYPE_CHECKING:
    from upath import UPath


def _extract_tomllib_error_info(
    exc: Exception, source: str | None
) -> tuple[str, int | None, int | None]:
    """Extract line and column info from tomllib error message.

    tomllib errors typically have format like "... (at line X, column Y)"
    or "Invalid value (at line 3, column 5)" or "... (at end of document)"
    """
    msg = str(exc)
    line: int | None = None
    column: int | None = None

    # Try pattern "(at line X, column Y)"
    match = re.search(r"\(at line (\d+), column (\d+)\)", msg)
    if match:
        line = int(match.group(1))
        column = int(match.group(2))
    else:
        # Try pattern "at line X, column Y" without parentheses
        match = re.search(r"at line (\d+), column (\d+)", msg)
        if match:
            line = int(match.group(1))
            column = int(match.group(2))
        elif "at end of document" in msg and source:
            # For end-of-document errors, use last line
            lines = source.splitlines()
            line = len(lines)
            column = len(lines[-1]) + 1 if lines else 1

    return msg, line, column


class TomlLibProvider(TomlProviderBase):
    """TOML provider for a plain install: stdlib ``tomllib`` reads, ``tomli-w`` writes."""

    @staticmethod
    def load_toml(data: str | bytes | TextIOWrapper | Path | UPath) -> Any:
        """Load TOML using tomllib."""
        upath_cls = upath_class()
        import tomllib

        try:
            source_content: str | None = None
            match data:
                case Path() | upath_cls():
                    content = data.read_bytes()
                    source_content = content.decode(errors="replace")
                    return tomllib.load(BytesIO(content))
                case TextIOWrapper():
                    text_content = data.read()
                    source_content = text_content
                    return tomllib.loads(text_content)
                case bytes():
                    source_content = data.decode(errors="replace")
                    return tomllib.loads(data.decode())
                case str():
                    source_content = data
                    return tomllib.loads(data)
        except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:  # TOML is UTF-8
            msg, line, column = _extract_tomllib_error_info(exc, source_content)
            source_path: str | Path | None = (
                str(data)
                if isinstance(data, upath_cls)
                else (data if isinstance(data, Path) else None)
            )
            raise TomlLoadError(  # noqa: TRY003
                f"Invalid TOML: {msg}",
                line=line,
                column=column,
                source_path=source_path,
                source_content=source_content,
            ) from exc

    @staticmethod
    def dump_toml(data: Any, *, pretty: bool = False) -> str:
        """Dump data to a TOML string using tomli-w (tomllib only reads).

        tomli-w has a single output style, so ``pretty`` changes nothing.
        """
        import tomli_w

        if not isinstance(data, Mapping):  # tomli-w fails on these with an AttributeError
            msg = f"Cannot serialize to TOML: a document is a table, not {type(data).__name__}"
            raise TomlDumpError(msg)
        try:
            return tomli_w.dumps(data)
        except (TypeError, ValueError) as exc:
            error_msg = f"Cannot serialize to TOML: {exc}"
            raise TomlDumpError(error_msg) from exc
