"""Tests for DiagnosticRunner."""

import json
import shlex
from typing import Any

import pytest

from anyenv.lsp_servers._runner import DiagnosticRunner, SimpleCommandResult
from anyenv.lsp_servers._servers.js_ts_lsps import BIOME
from anyenv.lsp_servers._servers.python_lsps import MYPY, PYRIGHT


async def test_run_all_passes_every_matching_file_to_a_server():
    """A server handling several extensions gets the files of all of them."""
    commands: list[list[str]] = []

    async def executor(command: str) -> SimpleCommandResult:
        commands.append(shlex.split(command))
        return SimpleCommandResult(stdout="{}", stderr="", exit_code=0, duration=0.0)

    runner = DiagnosticRunner(executor)
    runner.register(PYRIGHT)  # handles .py and .pyi
    await runner.run_all(["a.py", "b.pyi", "c.py"])
    assert len(commands) == 1
    assert commands[0][-3:] == ["a.py", "b.pyi", "c.py"]


async def _run_with_concurrency(concurrency: int | None) -> tuple[int, list[str]]:
    import asyncio

    from anyenv.lsp_servers._servers.python_lsps import MYPY, TY

    in_flight = peak = 0

    async def executor(command: str) -> SimpleCommandResult:
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        await asyncio.sleep(0.05)
        in_flight -= 1
        return SimpleCommandResult(stdout="", stderr="", exit_code=0, duration=0.0)

    runner = DiagnosticRunner(executor)
    for server in (PYRIGHT, MYPY, TY):
        runner.register(server)
    if concurrency is None:
        results = await runner.run_all(["a.py"])
    else:
        results = await runner.run_all(["a.py"], concurrency=concurrency)
    return peak, list(results)


async def test_run_all_runs_servers_one_at_a_time_by_default():
    """Without a concurrency, servers run sequentially."""
    peak, order = await _run_with_concurrency(None)
    assert peak == 1
    assert order == ["pyright", "mypy", "ty"]


async def test_run_all_runs_servers_in_parallel_up_to_concurrency():
    """concurrency=n runs up to n servers at once; results keep registration order."""
    peak, order = await _run_with_concurrency(2)
    assert peak == 2  # noqa: PLR2004
    assert order == ["pyright", "mypy", "ty"]


NOT_FOUND = "/bin/sh: 1: pyright: not found\n"
FINDING = """{"generalDiagnostics": [{"file": "a.py", "message": "m", "severity": "error"}]}"""


@pytest.mark.parametrize(
    ("result", "error"),
    [
        (SimpleCommandResult("", NOT_FOUND, 127, 0.1), NOT_FOUND.strip()),
        (SimpleCommandResult("No such file", "", 4, 0.1), "No such file"),
        (SimpleCommandResult(None, None, 1, 0.1), "pyright exited with code 1"),
        (SimpleCommandResult("{}", "a warning", 0, 0.1), None),
        (SimpleCommandResult("{}", "", None, 0.1), None),  # exit code unknown
    ],
    ids=["not installed", "error on stdout", "no output", "clean", "no exit code"],
)
async def test_run_reports_a_tool_that_failed(result: SimpleCommandResult, error: str | None):
    """Without diagnostics, a non-zero exit code is a failure of the tool."""

    async def executor(command: str) -> SimpleCommandResult:
        return result

    res = await DiagnosticRunner(executor).run(PYRIGHT, ["a.py"])
    assert (res.diagnostics, res.success, res.error) == ([], error is None, error)
    assert res.duration == result.duration


async def test_run_with_findings_is_a_success():
    """Tools exit with 1 if they find something."""

    async def executor(command: str) -> SimpleCommandResult:
        return SimpleCommandResult(FINDING, "a warning", 1, 0.1)

    res = await DiagnosticRunner(executor).run(PYRIGHT, ["a.py"])
    assert [d.message for d in res.diagnostics] == ["m"]
    assert res.success
    assert res.error is None


BIOME_NEW = {
    "category": "lint/suspicious/noDebugger",
    "severity": "error",
    "message": "This is an unexpected use of the debugger statement.",
    "location": {
        "path": "b.ts",
        "start": {"line": 3, "column": 3},
        "end": {"line": 3, "column": 12},
    },
}
SOURCE = "// ä\nif (a) {\n  debugger;\n}\n"
START = SOURCE.encode().index(b"debugger")
BIOME_OLD = {
    "category": "lint/suspicious/noDebugger",
    "severity": "error",
    "description": "This is an unexpected use of the debugger statement.",
    "message": [{"elements": [], "content": "This is an unexpected use of the "}],
    "location": {
        "path": {"file": "b.ts"},
        "span": [START, START + 9],
        "sourceCode": SOURCE,
    },
}


@pytest.mark.parametrize("diagnostic", [BIOME_NEW, BIOME_OLD], ids=["2.4", "2.3"])
def test_biome_diagnostics(diagnostic: dict[str, Any]):
    """File, message and position, in the format since Biome 2.4 and the one before."""
    output = json.dumps({"summary": {}, "diagnostics": [diagnostic]})
    (result,) = BIOME.parse_diagnostics(output, "")
    assert (result.file, result.message, result.code) == (
        "b.ts",
        "This is an unexpected use of the debugger statement.",
        "lint/suspicious/noDebugger",
    )
    assert (result.line, result.column) == (3, 3)
    assert (result.end_line, result.end_column) == (3, 12)


@pytest.mark.parametrize(
    "location",
    [None, {}, {"path": None, "span": None, "sourceCode": None}, {"path": {"file": None}}],
)
def test_biome_diagnostics_without_position(location: dict[str, Any] | None):
    """Some problems are in no file."""
    output = json.dumps({"diagnostics": [{"description": "problem", "location": location}]})
    (result,) = BIOME.parse_diagnostics(output, "")
    assert (result.file, result.message, result.line, result.column) == ("", "problem", 1, 1)


def test_mypy_columns_start_at_one():
    """Mypy counts them from 0 in its JSON, and has -1 for unknown ones."""
    lines = [
        {"file": "m.py", "line": 2, "column": 0, "end_line": 2, "end_column": 3},
        {"file": "m.py", "line": 1, "column": -1, "end_line": None, "end_column": None},
    ]
    output = "\n".join(json.dumps({"message": "x", "severity": "error", **i}) for i in lines)
    results = MYPY.parse_diagnostics(output, "")
    assert [(d.line, d.column, d.end_line, d.end_column) for d in results] == [
        (2, 1, 2, 4),
        (1, 1, None, None),
    ]
