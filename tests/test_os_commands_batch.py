"""Tests for CommandBatch, with the shell of the current platform."""

import subprocess
import sys
from typing import TYPE_CHECKING, Any

import pytest

from anyenv.os_commands import CommandBatch, get_os_command_provider
from anyenv.os_commands._quoting import powershell_script


if TYPE_CHECKING:
    from pathlib import Path


def _run(batch: CommandBatch) -> list[Any]:
    result = subprocess.run(
        batch.create_batch_command(),
        shell=True,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return batch.parse_batch_output(result.stdout)


def test_results_do_not_depend_on_other_commands(tmp_path: Path) -> None:
    """Each command runs and gets its own result, whatever the ones before it did."""
    provider = get_os_command_provider()
    file, target, directory = tmp_path / "file", tmp_path / "target", tmp_path / "dir"
    file.write_text("x")
    directory.mkdir()
    missing = str(tmp_path / "missing")
    batch = CommandBatch()
    batch.add(provider.get_command("copy_path"), missing, str(tmp_path / "copy"))
    batch.add(provider.get_command("remove_path"), missing)
    batch.add(provider.get_command("which"), "no-such-tool")
    batch.add(provider.get_command("copy_path"), str(file), str(target))
    batch.add(provider.get_command("remove_path"), str(directory))  # not recursive: refused
    batch.add(provider.get_command("exists"), str(file))
    batch.add(provider.get_command("remove_path"), str(file))
    batch.add(provider.get_command("create_directory"), str(directory), parents=False)
    assert _run(batch) == [False, False, None, True, False, True, True, False]
    assert target.exists()
    assert directory.exists()
    assert not file.exists()


def test_failed_command_without_exit_code_parser_is_none(tmp_path: Path) -> None:
    """A missing path gives None for its commands and keeps the other results."""
    provider = get_os_command_provider()
    file = tmp_path / "file"
    file.write_text("abc")
    missing = str(tmp_path / "missing")
    batch = CommandBatch()
    batch.add(provider.get_command("file_info"), missing)
    batch.add(provider.get_command("list_directory"), missing)
    batch.add(provider.get_command("base64_encode"), missing)
    batch.add(provider.get_command("file_info"), path=str(file))
    batch.add(provider.get_command("list_directory"), str(tmp_path))
    batch.add(provider.get_command("base64_encode"), str(file))
    *failed, info, entries, data = _run(batch)
    assert failed == [None, None, None]
    assert (info.name, info.path, info.size) == ("file", str(file), 3)
    assert [e.name for e in entries] == ["file"]
    assert data == b"abc"


def test_windows_batch_stays_short() -> None:
    """The code around each command is small: cmd.exe takes at most 8191 characters."""
    provider = get_os_command_provider("Windows")
    batch = CommandBatch(platform="windows")
    for i in range(10):
        batch.add(provider.get_command("exists"), rf"C:\Users\someone\AppData\Local\Temp\{i}")
    assert len(batch.create_batch_command()) < 4500  # noqa: PLR2004


def test_partial_listing_is_kept() -> None:
    """`find` and `ls` fail for one unreadable entry, but list the others."""
    provider = get_os_command_provider("Linux")
    batch = CommandBatch(platform="unix")
    batch.add(provider.get_command("find"), "d", with_stats=False)
    batch.add(provider.get_command("find"), "d", with_stats=False)
    start, end = batch._exit_markers  # noqa: SLF001
    failed = f"{start}1{end}\n"
    output = f"d/a\nd/b\n{failed}{batch._delimiter}\n{failed}"  # noqa: SLF001
    found, nothing = batch.parse_batch_output(output)
    assert [e.path for e in found] == ["d/a", "d/b"]
    assert nothing is None


def test_missing_exit_code_is_a_failure() -> None:
    """An empty exit code, or none because the output was cut, is no success."""
    provider = get_os_command_provider("Windows")
    batch = CommandBatch(platform="windows")
    batch.add(provider.get_command("copy_path"), "a", "b")
    batch.add(provider.get_command("remove_path"), "a")
    output = f"{''.join(batch._exit_markers)}\n{batch._delimiter}\n"  # noqa: SLF001
    assert batch.parse_batch_output(output) == [False, False]


def test_windows_batch_checks_every_command() -> None:
    """Cmdlets don't set $LASTEXITCODE, native programs don't reset it, `exit` ends the batch."""
    provider = get_os_command_provider("Windows")
    batch = CommandBatch(platform="windows")
    for path in ("a", "b"):
        batch.add(provider.get_command("remove_path"), path)
    script = powershell_script(batch.create_batch_command())
    assert script is not None
    assert script.count("$global:LASTEXITCODE = 0; try {") == 1  # in the function `b`
    assert script.count("; b {") == 2  # noqa: PLR2004
    assert script.count("; $global:ok = $?}") == 2  # noqa: PLR2004
    assert "exit 1" not in script


@pytest.mark.skipif(sys.platform == "win32", reason="no such file names on Windows")
def test_file_names_like_the_markers_in_a_shell(tmp_path: Path) -> None:
    """What a command prints doesn't change where the results are split."""
    provider = get_os_command_provider()
    names = [":::CMDDELIM:::", ":::EXIT:0:::"]
    for name in names:
        (tmp_path / name).touch()
    batch = CommandBatch()
    batch.add(provider.get_command("find"), str(tmp_path), file_type="file", with_stats=False)
    batch.add(provider.get_command("exists"), str(tmp_path / "missing"))
    entries, exists = _run(batch)
    assert sorted(e.name for e in entries) == names
    assert exists is False


def test_file_names_like_the_markers(tmp_path: Path) -> None:
    """Also not a file name that looks like the line between two outputs."""
    provider = get_os_command_provider("Linux")
    batch = CommandBatch(platform="unix")
    for path in ("a", "b"):
        batch.add(provider.get_command("find"), path, with_stats=False)
    start, end = batch._exit_markers  # noqa: SLF001
    done = f"{start}0{end}\n"
    names = ["a/:::CMDDELIM:::", "a/:::EXIT:0:::"]
    output = "\n".join([*names, f"{done}{batch._delimiter}\nb/c\n{done}"])  # noqa: SLF001
    first, second = batch.parse_batch_output(output)
    assert [e.path for e in first] == names
    assert [e.path for e in second] == ["b/c"]
