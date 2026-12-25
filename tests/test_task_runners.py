"""Task runners that parse their config file (``anyenv.task_runners``)."""

import os
import sys
from typing import TYPE_CHECKING

from fsspec.implementations.asyn_wrapper import AsyncFileSystemWrapper
from fsspec.implementations.local import LocalFileSystem
import pytest

from anyenv.task_runners import (
    CargoRunner,
    JustRunner,
    MakefileRunner,
    PackageJsonRunner,
    TaskfileRunner,
)


if TYPE_CHECKING:
    from pathlib import Path

    from anyenv.task_runners import TaskRunner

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


async def _names(runner: TaskRunner, tmp_path: Path, file: str, content: str) -> list[str]:
    path = tmp_path / file
    path.parent.mkdir(exist_ok=True)
    path.write_text(content)
    fs = AsyncFileSystemWrapper(LocalFileSystem())
    return [task.name for task in await runner.get_tasks(fs, str(tmp_path))]


async def test_makefile_rules_with_several_targets(tmp_path: Path) -> None:
    """All targets of a rule; files only if they are declared as phony."""
    content = """\
.SUFFIXES: .c
.PHONY: unit.test \\
    docs/html
all: ## Everything
build test: all ## Both
unit.test docs/html: all
main.o out/app: main.c
lint check :: all
prod: MODE = x
"""
    expected = ["all", "build", "check", "docs/html", "lint", "prod", "test", "unit.test"]
    # On Windows, writing the text gives CRLF by itself
    for text in (content, content if os.name == "nt" else content.replace("\n", "\r\n")):
        names = await _names(MakefileRunner(), tmp_path, "Makefile", text)
        assert sorted(names) == expected


async def test_justfile_private_recipes_and_modules(tmp_path: Path) -> None:
    """Neither recipes marked as private nor modules are recipes to run."""
    content = """\
mod docs 'a:b.just'
mod? extra # more: tasks
import "c:d.just"
[private]
alias b := build
build:
  echo
# Helper
[private]
[doc('a helper')]
helper:
  echo
[no-cd, private]
other:
[group('ci')]
[doc('Run the tests')]
test:
mod arg='x': build
"""
    names = await _names(JustRunner(), tmp_path, "justfile", content)
    assert names == ["build", "mod", "test"]


@pytest.mark.parametrize(
    "content",
    [
        '[alias] # short names\nt = "test"\nca = [\n  "check",\n  "--all",\n]\n',
        'alias.t = "test"\nalias."ca" = ["check", "--all"]\n',
    ],
)
async def test_cargo_aliases(tmp_path: Path, content: str) -> None:
    """In all forms TOML has for a table."""
    (tmp_path / ".cargo").mkdir()
    (tmp_path / ".cargo" / "config.toml").write_text(content)
    fs = AsyncFileSystemWrapper(LocalFileSystem())
    runner = CargoRunner()
    assert await runner.detect(fs, str(tmp_path))
    tasks = await runner.get_tasks(fs, str(tmp_path))
    assert {t.name: t.description for t in tasks} == {"t": "cargo test", "ca": "cargo check --all"}


@pytest.mark.parametrize("content", ["[alias", "alias = 1", "[alias]\nt = 1", "[build]\njobs = 1"])
async def test_cargo_config_without_aliases(tmp_path: Path, content: str) -> None:
    """No tasks, and no error."""
    assert await _names(CargoRunner(), tmp_path, ".cargo/config.toml", content) == []


def test_arguments_of_a_task() -> None:
    """They don't become further tasks or options of the runner."""
    run = TaskfileRunner().get_run_command
    assert run("build") == ["task", "build"]
    assert run("build", "clean", "--release") == ["task", "build", "--", "clean", "--release"]
    assert run("build", "A=1", "x", "--b=2") == ["task", "build", "A=1", "--", "x", "--b=2"]
    assert run("build", "A=1") == ["task", "build", "A=1"]
    assert run("build", "A=1", "--", "B=2") == ["task", "build", "A=1", "--", "B=2"]


def test_only_npm_needs_a_separator() -> None:
    """The others would pass it on to the script."""
    run = PackageJsonRunner().get_run_command
    assert run("test", "--run", package_manager="npm") == ["npm", "run", "test", "--", "--run"]
    for manager in ("pnpm", "yarn", "bun"):
        assert run("test", "--run", package_manager=manager)[-2:] == ["test", "--run"]
