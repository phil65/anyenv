"""Systems language formatters (Go, Rust, Zig, C/C++)."""

import contextlib
from pathlib import Path
import tomllib
from typing import TYPE_CHECKING, Any

from anyenv.language_formatters._base import (
    FormatResult,
    LanguageFormatter,
    LintResult,
)


if TYPE_CHECKING:
    from collections.abc import Sequence

    from exxec import ExecutionEnvironment


_DEFAULT_RUST_EDITION = "2024"


class GoFormatter(LanguageFormatter):
    """Go formatter using gofmt."""

    @property
    def name(self) -> str:
        return "Go"

    @property
    def command(self) -> str:
        return "gofmt"

    @property
    def extensions(self) -> list[str]:
        return [".go"]

    @property
    def pygments_lexers(self) -> list[str]:
        return ["go", "golang"]

    async def format(self, path: Path) -> FormatResult:
        cmd = ["gofmt", "-w", str(path)]
        success, stdout, stderr, duration, error_type = await self._execute_command(
            cmd, writes=path
        )
        return FormatResult(
            success=success,
            output=stdout,
            errors=stderr,
            formatted=success,
            duration=duration,
            error_type=error_type,
        )

    async def lint(self, path: Path, fix: bool = False) -> LintResult:
        # gofmt is format-only, use go vet for basic linting
        cmd = ["go", "vet", str(path)]
        success, stdout, stderr, duration, error_type = await self._execute_command(cmd)
        return LintResult(
            success=success,
            output=stdout,
            errors=stderr,
            duration=duration,
            error_type=error_type,
        )


class RustFormatter(LanguageFormatter):
    """Rust formatter using rustfmt and clippy."""

    @property
    def name(self) -> str:
        return "Rust"

    @property
    def command(self) -> str:
        return "rustfmt"

    @property
    def extensions(self) -> list[str]:
        return [".rs"]

    @property
    def pygments_lexers(self) -> list[str]:
        return ["rust", "rs"]

    @staticmethod
    def _candidate_parents(env: ExecutionEnvironment, path: Path) -> Sequence[Path]:
        from exxec.local_provider import LocalExecutionEnvironment

        if isinstance(env, LocalExecutionEnvironment) and not env.root_path:
            base = Path(env.cwd) / path if env.cwd and not path.is_absolute() else path
            return base.resolve().parents
        return path.parents

    @staticmethod
    async def _read_cargo_toml(
        env: ExecutionEnvironment, manifest: Path
    ) -> tuple[bool, dict[str, Any] | None]:
        """Try reading and parsing `manifest` inside `env`.

        Returns ``(exists, parsed_dict_or_none)``.
        """
        try:
            raw = await env.get_file_content(str(manifest))
        except OSError:
            return False, None
        if not isinstance(raw, bytes):
            return False, None
        with contextlib.suppress(UnicodeDecodeError, tomllib.TOMLDecodeError):
            return True, tomllib.loads(raw.decode("utf-8"))
        return True, None

    async def _find_cargo_toml(self, env: ExecutionEnvironment, path: Path) -> Path | None:
        """Find the nearest Cargo.toml above `path`."""
        for parent in self._candidate_parents(env, path):
            candidate = parent / "Cargo.toml"
            exists, _ = await self._read_cargo_toml(env, candidate)
            if exists:
                return candidate
        return None

    async def _detect_edition(self, env: ExecutionEnvironment, path: Path) -> str:
        """Read the Rust edition from the crate's (or workspace's) Cargo.toml."""
        inherit_workspace = False
        for parent in self._candidate_parents(env, path):
            exists, data = await self._read_cargo_toml(env, parent / "Cargo.toml")
            if not exists or not data:
                continue
            if inherit_workspace:
                ws_edition = data.get("workspace", {}).get("package", {}).get("edition")
                if isinstance(ws_edition, str):
                    return ws_edition
                continue
            pkg_edition = data.get("package", {}).get("edition")
            if isinstance(pkg_edition, str):
                return pkg_edition
            if isinstance(pkg_edition, dict) and pkg_edition.get("workspace"):
                inherit_workspace = True
                ws_edition = data.get("workspace", {}).get("package", {}).get("edition")
                if isinstance(ws_edition, str):
                    return ws_edition
                continue
            return _DEFAULT_RUST_EDITION
        return _DEFAULT_RUST_EDITION

    async def format(self, path: Path) -> FormatResult:
        async with self._session() as env:
            edition = await self._detect_edition(env, path)
            cmd = ["rustfmt", "--edition", edition, str(path)]
            success, stdout, stderr, duration, error_type = await self._execute_command(
                cmd, writes=path
            )
        return FormatResult(
            success=success,
            output=stdout,
            errors=stderr,
            formatted=success,
            duration=duration,
            error_type=error_type,
        )

    async def _lint_standalone(
        self, path: Path, *, fix: bool = False, edition: str = _DEFAULT_RUST_EDITION
    ) -> LintResult:
        cmd = ["rustfmt", "--edition", edition]
        if not fix:
            cmd.append("--check")
        cmd.append(str(path))
        success, stdout, stderr, duration, error_type = await self._execute_command(
            cmd, writes=path if fix else None
        )
        return LintResult(
            success=success,
            output=stdout,
            errors=stderr,
            duration=duration,
            error_type=error_type,
        )

    async def lint(self, path: Path, fix: bool = False) -> LintResult:
        async with self._session() as env:
            cargo_toml = await self._find_cargo_toml(env, path)
            if cargo_toml is None:
                return await self._lint_standalone(path, fix=fix)
            cmd = ["cargo", "clippy"]
            if fix:
                cmd.extend(["--fix", "--allow-dirty", "--allow-staged", "--allow-no-vcs"])
            cmd.extend(["--manifest-path", str(cargo_toml)])
            success, stdout, stderr, duration, error_type = await self._execute_command(
                cmd, writes=path if fix else None
            )
        return LintResult(
            success=success,
            output=stdout,
            errors=stderr,
            duration=duration,
            error_type=error_type,
        )

    async def lint_string(
        self, content: str, language: str | None = None, fix: bool = False
    ) -> LintResult:
        """Lint a Rust snippet with `rustfmt --check` (no crate context exists)."""
        async with self._temp_file(content, language) as (env, temp_path):
            result = await self._lint_standalone(temp_path, fix=fix)
            if result.success and fix:
                raw = await env.get_file_content(str(temp_path))
                result.output = raw.decode("utf-8") if isinstance(raw, bytes) else raw
            return result


class ZigFormatter(LanguageFormatter):
    """Zig formatter using zig fmt."""

    @property
    def name(self) -> str:
        return "Zig"

    @property
    def command(self) -> str:
        return "zig"

    @property
    def extensions(self) -> list[str]:
        return [".zig", ".zon"]

    @property
    def pygments_lexers(self) -> list[str]:
        return ["zig"]

    async def format(self, path: Path) -> FormatResult:
        cmd = ["zig", "fmt", str(path)]
        success, stdout, stderr, duration, error_type = await self._execute_command(
            cmd, writes=path
        )
        return FormatResult(
            success=success,
            output=stdout,
            errors=stderr,
            formatted=success,
            duration=duration,
            error_type=error_type,
        )

    async def lint(self, path: Path, fix: bool = False) -> LintResult:
        # zig fmt --check for lint-like behavior
        cmd = ["zig", "fmt", "--check", str(path)]
        success, stdout, stderr, duration, error_type = await self._execute_command(cmd)
        return LintResult(
            success=success,
            output=stdout,
            errors=stderr,
            duration=duration,
            error_type=error_type,
        )


class ClangFormatFormatter(LanguageFormatter):
    """C/C++ formatter using clang-format."""

    @property
    def name(self) -> str:
        return "C/C++"

    @property
    def command(self) -> str:
        return "clang-format"

    @property
    def extensions(self) -> list[str]:
        return [".c", ".cpp", ".cc", ".cxx", ".h", ".hpp", ".hxx", ".ino"]

    @property
    def pygments_lexers(self) -> list[str]:
        return ["c", "cpp", "c++", "cxx"]

    @property
    def language_extensions(self) -> dict[str, str]:
        return {
            "c": ".c",
            "cpp": ".cpp",
            "c++": ".cpp",
            "cxx": ".cxx",
        }

    async def format(self, path: Path) -> FormatResult:
        cmd = ["clang-format", "-i", str(path)]
        success, stdout, stderr, duration, error_type = await self._execute_command(
            cmd, writes=path
        )
        return FormatResult(
            success=success,
            output=stdout,
            errors=stderr,
            formatted=success,
            duration=duration,
            error_type=error_type,
        )

    async def lint(self, path: Path, fix: bool = False) -> LintResult:
        # clang-format --dry-run --Werror for lint-like behavior
        cmd = ["clang-format", "--dry-run", "--Werror", str(path)]
        success, stdout, stderr, duration, error_type = await self._execute_command(cmd)
        return LintResult(
            success=success,
            output=stdout,
            errors=stderr,
            duration=duration,
            error_type=error_type,
        )
