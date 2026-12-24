"""Task runners that parse their config file (``anyenv.task_runners``)."""

import sys
from typing import TYPE_CHECKING

from fsspec.implementations.asyn_wrapper import AsyncFileSystemWrapper
from fsspec.implementations.local import LocalFileSystem
import pytest

from anyenv.task_runners import JustRunner, MakefileRunner, TaskfileRunner


if TYPE_CHECKING:
    from pathlib import Path

TASKFILE = """\
version: "3"
tasks:
  build:
    desc: Build it
    deps: [lint, {task: gen}]
  lint:
    summary: Lint it
  _internal:
    cmds: [echo hidden]
"""


async def _tasks(tmp_path: Path, content: str) -> list[tuple[str, str | None, list[str]]]:
    (tmp_path / "Taskfile.yml").write_text(content)
    fs = AsyncFileSystemWrapper(LocalFileSystem())
    tasks = await TaskfileRunner().get_tasks(fs, str(tmp_path))
    return [(t.name, t.description, t.dependencies) for t in tasks]


async def test_taskfile_parses_tasks(tmp_path: Path) -> None:
    """With PyYAML installed the Taskfile's public tasks come back sorted."""
    pytest.importorskip("yaml")
    assert await _tasks(tmp_path, TASKFILE) == [
        ("build", "Build it", ["lint", "gen"]),
        ("lint", "Lint it", []),
    ]


async def test_taskfile_invalid_yaml_gives_no_tasks(tmp_path: Path) -> None:
    """Unparsable YAML is no Taskfile: no tasks, no error."""
    pytest.importorskip("yaml")
    assert await _tasks(tmp_path, "tasks: [unclosed") == []


async def test_taskfile_without_pyyaml_names_the_extra(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without PyYAML the ImportError says which extra to install."""
    monkeypatch.setitem(sys.modules, "yaml", None)  # makes ``import yaml`` fail
    with pytest.raises(ImportError, match=r"anyenv\[yaml\]"):
        await _tasks(tmp_path, TASKFILE)


JUSTFILE = """\
set shell := ["bash", "-c"]
set windows-shell := ["cmd.exe", "/c:x"]
# Version to build
version := "1.0"
url:="http://localhost"
export RUST_LOG := "info"
alias b := build
# Build it
build target="a:=b" *args: _prepare (test "x")
    cargo build
@test name:
_prepare:
"""

MAKEFILE = """\
CC := gcc
FLAGS ::= -O2
DIR :::= $(CC)
URL := x ## where to upload
export PATH := bin
.PHONY: all
build: main.o
all: build ## Build all
clean:: main.o ## Clean up
clean-more ::
\techo done
"""


@pytest.mark.parametrize(
    ("runner", "content", "expected"),
    [
        (JustRunner(), JUSTFILE, [("build", "Build it"), ("test", None)]),
        (
            MakefileRunner(),
            MAKEFILE,
            [("all", "Build all"), ("build", None), ("clean", "Clean up"), ("clean-more", None)],
        ),
    ],
    ids=["just", "make"],
)
async def test_assignments_are_no_tasks(
    runner: JustRunner | MakefileRunner,
    content: str,
    expected: list[tuple[str, str | None]],
    tmp_path: Path,
) -> None:
    """Only recipes and targets are tasks: no variables, settings or aliases."""
    (tmp_path / runner.filenames[0]).write_text(content)
    fs = AsyncFileSystemWrapper(LocalFileSystem())
    tasks = await runner.get_tasks(fs, str(tmp_path))
    assert [(t.name, t.description) for t in tasks] == expected
