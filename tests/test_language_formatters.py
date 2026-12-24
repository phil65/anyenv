"""Tests for the language formatters."""

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from anyenv.language_formatters._python import PythonRuffFormatter


exxec = pytest.importorskip("exxec")


def _formatter(**result: object) -> PythonRuffFormatter:
    """A formatter whose commands all give the same result."""
    from exxec.models import ExecutionResult

    env = MagicMock(spec=exxec.ExecutionEnvironment)
    env.__aenter__.return_value = env
    env.execute_command.return_value = ExecutionResult(duration=0.1, **result)  # type: ignore[arg-type]
    return PythonRuffFormatter(env)


async def test_output_of_a_failed_command_is_kept():
    """Linters print their findings to stdout and exit with 1."""
    formatter = _formatter(
        result=None, success=False, stdout="F401 unused import", error_type="CommandError"
    )
    lint = await formatter.lint(Path("a.py"))
    assert not lint.success
    assert lint.output == "F401 unused import"
    both = await formatter.format_and_lint(Path("a.py"))
    assert both.format_result.output == both.lint_result.output == "F401 unused import"


@pytest.mark.parametrize(
    ("result", "stdout", "expected"),
    [("result", "out", "out"), ("result", None, "result"), (None, None, "")],
)
async def test_output_of_a_command(result: str | None, stdout: str | None, expected: str):
    """The output is stdout, else the result, else empty."""
    formatter = _formatter(result=result, success=True, stdout=stdout)
    assert (await formatter.lint(Path("a.py"))).output == expected
