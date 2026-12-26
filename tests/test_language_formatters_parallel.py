"""Formatters that run at the same time, or are ended while they write a file."""

import asyncio
import os
from pathlib import Path
import sys
import time
from typing import TYPE_CHECKING, Any

import pytest

from anyenv.language_formatters import FormatterRegistry
from anyenv.language_formatters._python import PythonRuffFormatter
from anyenv.language_formatters._ruby import StandardRBFormatter


exxec = pytest.importorskip("exxec")

if TYPE_CHECKING:
    from exxec.models import ExecutionResult

    from anyenv.language_formatters._base import LanguageFormatter


posix_only = pytest.mark.skipif(
    sys.platform == "win32", reason="commands are quoted for a POSIX shell, not for cmd.exe"
)

# Like the real tools, it empties the file before it writes. In between, it waits for a file "go".
TOOL = """
import pathlib, sys, time
file = pathlib.Path(sys.argv[-1])
text = file.read_text()
with file.open("w") as f:
    while not file.with_name("go").exists():
        time.sleep(0.01)
    f.write(text.replace("  ", " "))
"""


class _WaitingFormatter(PythonRuffFormatter):
    async def _execute_command(self, cmd: list[str], **kwargs: Any) -> Any:
        return await super()._execute_command([sys.executable, "-c", TOOL, cmd[-1]], **kwargs)


async def _emptied(file: Path) -> None:
    async with asyncio.timeout(10):
        while file.read_text():
            await asyncio.sleep(0.01)


def _source(folder: Path) -> Path:
    folder.mkdir()
    file = folder / "code.py"
    file.write_text("x =  1\n")
    return file


@posix_only
@pytest.mark.parametrize("own_env", [False, True])
async def test_formatters_do_not_end_each_other(tmp_path: Path, own_env: bool):
    """The first one that is done leaves the others alone."""
    slow, fast = _source(tmp_path / "slow"), _source(tmp_path / "fast")
    (tmp_path / "fast" / "go").touch()
    formatter = _WaitingFormatter(exxec.LocalExecutionEnvironment() if own_env else "local")

    slow_run = asyncio.create_task(formatter.format(slow))
    await _emptied(slow)
    assert (await formatter.format(fast)).success
    (tmp_path / "slow" / "go").touch()
    result = await slow_run
    assert result.success, result.errors
    assert slow.read_text() == fast.read_text() == "x = 1\n"


@posix_only
async def test_processes_of_the_caller_keep_running(tmp_path: Path):
    """An environment that the caller already uses is not ended."""
    file = _source(tmp_path / "code")
    file.with_name("go").touch()
    async with exxec.LocalExecutionEnvironment() as env:
        process = await env.process_manager.start_process("sleep", ["60"])
        assert (await _WaitingFormatter(env).format(file)).success
        assert process in await env.process_manager.list_processes()


@posix_only
@pytest.mark.parametrize("step", ["format", "fix"])
async def test_cancelled_formatter_leaves_the_file_as_it_was(tmp_path: Path, step: str):
    """The tool is ended after it has emptied the file."""
    file = _source(tmp_path / "code")
    formatter = _WaitingFormatter()
    run = formatter.format(file) if step == "format" else formatter.lint(file, fix=True)
    task = asyncio.create_task(run)
    await _emptied(file)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert file.read_text() == "x =  1\n"


@posix_only
async def test_changes_made_while_a_tool_hangs_are_kept(tmp_path: Path):
    """They are older than the end of the tool, so they aren't what it has written."""
    file = _source(tmp_path / "code")
    task = asyncio.create_task(_WaitingFormatter().format(file))
    await _emptied(file)
    file.write_text("edited")
    os.utime(file, (time.time() - 60,) * 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert file.read_text() == "edited"


@posix_only
async def test_formatter_that_takes_too_long_leaves_the_file_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The path is relative to the directory of the environment."""
    file = _source(tmp_path / "code")
    monkeypatch.chdir(tmp_path)
    env = exxec.LocalExecutionEnvironment(cwd=str(file.parent), default_command_timeout=1)
    result = await _WaitingFormatter(env).format(Path(file.name))
    assert not result.success
    assert result.error_type == "TimeoutError"
    assert file.read_text() == "x =  1\n"


class _Container(exxec.ExecutionEnvironment):
    """A container with one file, and a tool which writes `written` to it."""

    def __init__(self, exit_code: int = 0, written: bytes = b"new") -> None:
        super().__init__()
        self.exit_code = exit_code
        self.written = written
        self.files = {"/code": b"old"}
        self.log: list[str] = []
        self.may_end = asyncio.Semaphore(100)  # as many commands may end

    @property
    def sandbox_id(self) -> str | None:
        return "id" if self.log and self.log[-1] != "stop" else None

    async def __aenter__(self):
        self.log.append("start")
        await asyncio.sleep(0)
        return self

    async def __aexit__(self, *_: object) -> None:
        await asyncio.sleep(0)
        self.log.append("stop")

    async def get_file_content(self, path: str) -> bytes:
        if (name := Path(path).as_posix()) not in self.files:
            raise FileNotFoundError(name)
        return self.files[name]

    async def set_file_content(self, path: str, content: str | bytes) -> None:
        assert isinstance(content, bytes)
        self.files[Path(path).as_posix()] = content

    async def execute_command(
        self, command: str, *, timeout: float | None = None
    ) -> ExecutionResult:
        from exxec.models import ExecutionResult

        self.log.append("command")
        self.files["/code"] = self.written
        await self.may_end.acquire()
        ok = self.exit_code == 0
        return ExecutionResult(result=None, duration=0, success=ok, exit_code=self.exit_code)

    async def execute(self, code: str) -> ExecutionResult:
        raise NotImplementedError

    def stream_code(self, code: str) -> Any:
        raise NotImplementedError

    def stream_command(self, command: str, *, timeout: float | None = None) -> Any:
        raise NotImplementedError


async def test_container_is_started_once_and_ended_by_the_last_user():
    """Also if one of the users is cancelled."""
    env = _Container()
    env.may_end = asyncio.Semaphore(0)
    formatters = [PythonRuffFormatter(env), StandardRBFormatter(env)]
    runs = [asyncio.create_task(f.lint(Path("/code"))) for f in formatters * 2]
    async with asyncio.timeout(10):
        while env.log.count("command") < len(runs):
            await asyncio.sleep(0)
    runs.pop().cancel()
    for run in runs:  # the first one has started the container
        assert "stop" not in env.log
        env.may_end.release()
        assert (await run).success
    assert env.log == ["start", *["command"] * 4, "stop"]
    env.may_end = asyncio.Semaphore(100)
    # Started again for the next one, also if that one comes while it ends.
    await asyncio.gather(*(formatters[0].lint(Path("/code")) for _ in range(3)))
    assert env.log.count("start") == env.log.count("stop")
    assert env.log[-1] == "stop"


async def test_container_that_does_not_start_is_tried_again():
    """Each call gets its own error."""

    class Broken(_Container):
        async def __aenter__(self):
            if not self.log:
                self.log.append("stop")
                raise OSError
            return await super().__aenter__()

    env = Broken()
    formatter = PythonRuffFormatter(env)
    first, second = await asyncio.gather(
        *(formatter.lint(Path("/code")) for _ in range(2)), return_exceptions=True
    )
    assert isinstance(first, OSError)
    assert not isinstance(second, BaseException)
    assert second.success


FIXERS = {"uv", "ruff", "biome", "ktlint", "rubocop", "standardrb", "rustfmt"}
"""The tools for which `lint(fix=True)` changes the file."""


def _all_formatters(env: _Container) -> list[LanguageFormatter]:
    registry = FormatterRegistry(env)
    registry.register_default_formatters()
    return [*registry.formatters, PythonRuffFormatter(env), StandardRBFormatter(env)]


@pytest.mark.parametrize(
    ("exit_code", "written", "expected"),
    [
        (0, b"new", b"new"),
        (0, b"", b""),
        (1, b"partly fixed", b"partly fixed"),
        (1, b"", b"old"),  # such as a full disk
        (137, b"cut of", b"old"),
    ],
)
async def test_file_after_a_tool_that_failed(exit_code: int, written: bytes, expected: bytes):
    """All formatters say which file they change."""
    for formatter in _all_formatters(_Container()):
        env = _Container(exit_code, written)
        formatter = type(formatter)(env)
        await formatter.format(Path("/code"))
        assert env.files["/code"] == expected, formatter.name
        if formatter.command in FIXERS:
            env.files["/code"] = b"old"
            await formatter.lint(Path("/code"), fix=True)
            assert env.files["/code"] == expected, formatter.name
