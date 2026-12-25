"""Base classes for language formatters."""

from abc import ABC, abstractmethod
import asyncio
import contextlib
from dataclasses import dataclass, field
import inspect
from pathlib import Path
import shlex
import shutil
import tempfile
import time
from typing import TYPE_CHECKING
import uuid


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator
    from contextlib import AbstractAsyncContextManager

    from exxec import ExecutionEnvironment
    from exxec_config import ExecutionEnvironmentStr


@dataclass
class _SharedEnv:
    """An environment in use: the first user starts it, the last one ends it."""

    env: ExecutionEnvironment
    users: int = 0
    entered: ExecutionEnvironment | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


_shared_envs: dict[tuple[int, asyncio.AbstractEventLoop], _SharedEnv] = {}


@contextlib.asynccontextmanager
async def _shared_session(env: ExecutionEnvironment) -> AsyncGenerator[ExecutionEnvironment]:
    """Enter an environment together with everyone else in this event loop who uses it."""
    from exxec.local_provider import LocalExecutionEnvironment

    if (
        isinstance(env, LocalExecutionEnvironment)
        and not env.dependencies
        and not env.lifespan_handler
    ):
        # There is nothing to start, and leaving it would end all processes started in it,
        # also those of the caller.
        yield env
        return
    key = id(env), asyncio.get_running_loop()
    # An environment already started by the caller (e.g. a running Docker/remote
    # sandbox) reports a string `sandbox_id`; do not re-enter it or overwrite it.
    if key not in _shared_envs and isinstance(env.sandbox_id, str):
        yield env
        return
    shared = _shared_envs.setdefault(key, _SharedEnv(env))
    shared.users += 1
    try:
        async with shared.lock:
            if shared.entered is None:
                shared.entered = await env.__aenter__()
        yield shared.entered
    finally:
        shared.users -= 1
        try:
            if not shared.users:
                async with shared.lock:
                    # Someone else may have come while this waited.
                    if not shared.users and shared.entered is not None:
                        shared.entered = None
                        await env.__aexit__(None, None, None)
        finally:
            if not shared.users:
                _shared_envs.pop(key, None)


_MAX_EXIT_CODE = 127
"""Shells and containers report a process ended by a signal as 128 + its number."""
_RECENT = 10.0


class _SourceFile:
    """Remembers the content of a file while a tool writes to it.

    The tools empty a file and write it anew. If one is ended in between (timeout,
    cancellation, a signal), the file gets the content back that it had before.
    """

    def __init__(self, env: ExecutionEnvironment, path: Path) -> None:
        from exxec.local_provider import LocalExecutionEnvironment

        self.env = env
        self.path = path
        self.local_path: Path | None = None
        if isinstance(env, LocalExecutionEnvironment):  # commands don't know its `root_path`
            self.local_path = Path(env.cwd or ".") / path
        self.content: bytes | None = None

    async def _read(self) -> bytes | None:
        """The content, None if it can't be read: then the tool reports what is wrong."""
        try:
            if self.local_path is not None:
                return self.local_path.read_bytes()
            content = await self.env.get_file_content(str(self.path))
        except Exception:  # noqa: BLE001
            return None
        return content if isinstance(content, bytes) else None

    async def remember(self) -> None:
        self.content = await self._read()

    async def restore_if_damaged(self, *, tool_was_ended: bool) -> None:
        """After a failure: write the old content back if the new one may not be complete."""
        if not self.content:
            return
        content = await self._read()
        if content is None or content == self.content:
            return
        # Tools that fail by themselves may have fixed something nevertheless.
        if content and not (tool_was_ended and self._changed_recently()):
            return
        if self.local_path is not None:
            self.local_path.write_bytes(self.content)
        else:
            await self.env.set_file_content(str(self.path), self.content)

    def _changed_recently(self) -> bool:
        """Whether the change can be that of the tool, not one made while it was hanging."""
        if self.local_path is None:
            return True
        return time.time() - self.local_path.stat().st_mtime < _RECENT


@dataclass
class LintResult:
    """Result of a linting operation."""

    success: bool
    output: str
    errors: str
    fixed_issues: int = 0
    remaining_issues: int = 0
    duration: float = 0.0
    error_type: str | None = None


@dataclass
class FormatResult:
    """Result of a formatting operation."""

    success: bool
    output: str
    errors: str
    formatted: bool = False
    duration: float = 0.0
    error_type: str | None = None


@dataclass
class FormatAndLintResult:
    """Combined result of format and lint operations."""

    format_result: FormatResult
    lint_result: LintResult

    @property
    def success(self) -> bool:
        """Overall success if both operations succeeded."""
        return self.format_result.success and self.lint_result.success

    @property
    def total_duration(self) -> float:
        """Total duration of both operations."""
        return self.format_result.duration + self.lint_result.duration


class LanguageFormatter(ABC):
    """Abstract base class for language-specific formatters."""

    def __init__(
        self,
        execution_env: ExecutionEnvironment | ExecutionEnvironmentStr = "local",
    ) -> None:
        """Initialize formatter with execution environment.

        Args:
            execution_env: Execution environment - either a string provider name
                or a direct ExecutionEnvironment instance
        """
        from exxec import ExecutionEnvironment, get_environment

        self._execution_env: ExecutionEnvironment = (
            execution_env
            if isinstance(execution_env, ExecutionEnvironment)
            else get_environment(execution_env)
        )

    def _session(self) -> AbstractAsyncContextManager[ExecutionEnvironment]:
        """Reuse an already-entered execution environment or enter it once."""
        return _shared_session(self._execution_env)

    async def _execute_command(
        self, cmd: list[str], *, writes: Path | None = None
    ) -> tuple[bool, str, str, float, str | None]:
        """Execute command and return rich result information.

        `writes` is the file that the command changes, if any: it is not left cut off when
        the command is ended early.
        """
        async with self._session() as env:
            source = _SourceFile(env, writes) if writes is not None else None
            if source is not None:
                await source.remember()
            try:
                result = await env.execute_command(shlex.join(cmd))
            except BaseException:
                if source is not None:
                    await source.restore_if_damaged(tool_was_ended=True)
                raise
            if source is not None and not result.success:
                code = result.exit_code
                ended = code is None or not 0 <= code <= _MAX_EXIT_CODE
                await source.restore_if_damaged(tool_was_ended=ended)
            return (
                result.success,
                result.stdout or (str(result.result) if result.result else ""),
                result.stderr or result.error or "",
                result.duration,
                result.error_type,
            )

    @property
    @abstractmethod
    def name(self) -> str:
        """Language name (e.g., 'Python', 'TOML')."""

    @property
    @abstractmethod
    def command(self) -> str:
        """Primary CLI command required (e.g., 'ruff', 'biome', 'gofmt')."""

    @property
    @abstractmethod
    def extensions(self) -> list[str]:
        """File extensions this formatter handles (e.g., ['.py', '.pyi'])."""

    @property
    @abstractmethod
    def pygments_lexers(self) -> list[str]:
        """Pygments lexer names for this language (e.g., ['python', 'python3'])."""

    @property
    def language_extensions(self) -> dict[str, str]:
        """Language name (lowercase) to extension map for multi-language formatters."""
        return {}

    @abstractmethod
    async def format(self, path: Path) -> FormatResult:
        """Format a file."""

    @abstractmethod
    async def lint(self, path: Path, fix: bool = False) -> LintResult:
        """Lint a file, optionally fixing issues."""

    def is_available(self) -> bool:
        """Check if the formatter command is available on the system."""
        return shutil.which(self.command) is not None

    async def format_and_lint(self, path: Path, fix: bool = False) -> FormatAndLintResult:
        """Format and then lint a file."""
        async with self._session():
            format_result = await self.format(path)
            lint_result = await self.lint(path, fix=fix)
            return FormatAndLintResult(format_result, lint_result)

    def can_handle(self, path: Path) -> bool:
        """Check if this formatter can handle the given file."""
        return path.suffix.lower() in self.extensions

    def can_handle_language(self, language: str) -> bool:
        """Check if this formatter can handle the given language name."""
        return language.lower() in [lexer.lower() for lexer in self.pygments_lexers]

    def _resolve_extension(self, language: str | None) -> str:
        """Resolve the temporary file extension for a language name."""
        if mapping := self.language_extensions:
            if not language:
                supported = ", ".join(sorted(mapping))
                msg = (
                    f"{self.name} formatter handles multiple languages; "
                    f"specify `language` ({supported})"
                )
                raise ValueError(msg)
            key = language.lower()
            if key in mapping:
                return mapping[key]
            supported = ", ".join(sorted(mapping))
            msg = (
                f"Unsupported language {language!r} for {self.name} formatter "
                f"(supported: {supported})"
            )
            raise ValueError(msg)
        return self.extensions[0] if self.extensions else ".txt"

    @staticmethod
    def _make_temp_path(env: ExecutionEnvironment, extension: str) -> Path:
        """Choose a temporary file path accessible inside `env`."""
        from exxec.local_provider import LocalExecutionEnvironment

        filename = f"anyenv_fmt_{uuid.uuid4().hex}{extension}"
        if isinstance(env, LocalExecutionEnvironment) and not env.root_path:
            return Path(tempfile.gettempdir()) / filename
        return Path(filename)

    @staticmethod
    async def _remove_temp_file(env: ExecutionEnvironment, path: Path) -> None:
        """Best-effort removal of a temporary file created inside `env`."""
        with contextlib.suppress(Exception):
            fs = env.get_fs()
            rm_file = getattr(fs, "_rm_file", None) or getattr(fs, "rm_file", None)
            if rm_file is not None:
                res = rm_file(str(path))
                if inspect.isawaitable(res):
                    await res

    @contextlib.asynccontextmanager
    async def _temp_file(
        self, content: str, language: str | None = None
    ) -> AsyncGenerator[tuple[ExecutionEnvironment, Path]]:
        """Write `content` as UTF-8 bytes inside `env` and remove it on exit."""
        extension = self._resolve_extension(language)
        async with self._session() as env:
            temp_path = self._make_temp_path(env, extension)
            await env.set_file_content(str(temp_path), content.encode("utf-8"))
            try:
                yield env, temp_path
            finally:
                await self._remove_temp_file(env, temp_path)

    async def format_string(self, content: str, language: str | None = None) -> FormatResult:
        """Format a string by creating a temporary file.

        Args:
            content: String content to format
            language: Language name (pygments lexer name), required for multi-language formatters

        Returns:
            FormatResult with formatted content in output field
        """
        async with self._temp_file(content, language) as (env, temp_path):
            result = await self.format(temp_path)
            if result.success:
                raw = await env.get_file_content(str(temp_path))
                result.output = raw.decode("utf-8") if isinstance(raw, bytes) else raw
            return result

    async def lint_string(
        self, content: str, language: str | None = None, fix: bool = False
    ) -> LintResult:
        """Lint a string by creating a temporary file.

        Args:
            content: String content to lint
            language: Language name (pygments lexer name), required for multi-language formatters
            fix: Whether to apply fixes

        Returns:
            LintResult with any fixes applied to output field
        """
        async with self._temp_file(content, language) as (env, temp_path):
            result = await self.lint(temp_path, fix=fix)
            if result.success and fix:
                raw = await env.get_file_content(str(temp_path))
                result.output = raw.decode("utf-8") if isinstance(raw, bytes) else raw
            return result

    async def format_and_lint_string(
        self, content: str, language: str | None = None, fix: bool = False
    ) -> FormatAndLintResult:
        """Format and lint a string."""
        async with self._session():
            format_result = await self.format_string(content, language)
            content_to_lint = format_result.output if format_result.success else content
            lint_result = await self.lint_string(content_to_lint, language, fix)
            return FormatAndLintResult(format_result, lint_result)
