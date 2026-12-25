"""Tests for OS command implementations with subprocess execution."""

from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import TYPE_CHECKING, Literal

import pytest

from anyenv.os_commands._quoting import powershell_script
from anyenv.os_commands.providers import get_os_command_provider


if TYPE_CHECKING:
    from anyenv.os_commands import OSCommandProvider


@pytest.fixture
def provider():
    """Get OS command provider for current platform."""
    return get_os_command_provider()


@pytest.fixture
def temp_dir():
    """Create a temporary directory for testing."""
    with tempfile.TemporaryDirectory() as tmpdir:
        yield Path(tmpdir)


@pytest.fixture
def test_file(temp_dir):
    """Create a test file."""
    test_file = temp_dir / "test.txt"
    test_file.write_text("test content")
    return test_file


@pytest.fixture
def test_subdir(temp_dir):
    """Create a test subdirectory."""
    subdir = temp_dir / "subdir"
    subdir.mkdir()
    return subdir


def script_of(cmd: str) -> str:
    """The command line, or the script of an encoded PowerShell command."""
    return powershell_script(cmd) or cmd


def run_command(cmd: str) -> tuple[str, int]:
    """Run a command and return output and exit code."""
    # A cold PowerShell start on a CI runner ("Preparing modules for first use")
    # can take well over 10 s; a timeout fails loudly instead of as exit code 1.
    try:
        result = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        pytest.fail(f"command timed out after 60 s: {cmd[:80]}")
    return result.stdout, result.returncode


def test_list_directory_command(
    provider: OSCommandProvider,
    temp_dir: Path,
    test_file: Path,
    test_subdir: Path,
):
    """Test list directory command: create → execute → parse."""
    # Create command
    cmd = provider.get_command("list_directory").create_command(str(temp_dir))
    assert isinstance(cmd, str)
    assert str(temp_dir) in script_of(cmd)

    # Execute command
    output, exit_code = run_command(cmd)
    assert exit_code == 0
    assert output.strip()

    # Parse output
    result = provider.get_command("list_directory").parse_command(output, str(temp_dir))
    assert isinstance(result, list)
    assert len(result) >= 2  # noqa: PLR2004

    names = [item.name for item in result]
    assert "test.txt" in names
    assert "subdir" in names


def test_list_directory_keeps_names(provider: OSCommandProvider, temp_dir: Path):
    """Names with spaces or like a column title, and links, come back unchanged."""
    expected = {"my dir": "directory", "my report.txt": "file", "Models.py": "file"}
    if sys.platform != "win32":
        expected |= {"a  b": "file", " x -> y": "file", "link to": "link", "broken": "link"}
        (temp_dir / "link to").symlink_to("my dir")
        (temp_dir / "broken").symlink_to("not -> there")
    for name, kind in expected.items():
        if kind == "directory":
            (temp_dir / name).mkdir()
        elif kind == "file":
            (temp_dir / name).write_text("content")

    command = provider.get_command("list_directory")
    output, exit_code = run_command(command.create_command(str(temp_dir)))
    assert exit_code == 0
    entries = command.parse_command(output, str(temp_dir))
    assert {e.name: e.type for e in entries} == expected
    assert all(Path(e.path) == temp_dir / e.name for e in entries)
    assert all(e.size == len("content") for e in entries if e.type == "file")


@pytest.mark.parametrize("system", ["Linux", "Darwin"])
@pytest.mark.parametrize(
    ("line", "path", "timestamp"),
    [
        ("crw-rw-rw- 1 root root 1, 3 Dec 23 09:18 null", "/dev/null", "Dec 23 09:18"),
        ("brw-rw----+ 1 root disk 253,   0 2026-12-23 09:18 vda", "/dev/vda", "2026-12-23 09:18"),
        ("crw-rw-rw-  1 root  wheel  0x3000002 Dec 23 09:18 null", "/dev/null", "Dec 23 09:18"),
        ("-rw-r--r-- 1 b c 12 Dec 23 09:18 1, 3 x", "/dev/1, 3 x", "Dec 23 09:18"),
    ],
)
def test_device_files(system: Literal["Linux", "Darwin"], line: str, path: str, timestamp: str):
    """For devices, ls prints two numbers instead of the size."""
    provider = get_os_command_provider(system)
    size = 12 if line.startswith("-") else 0
    (entry,) = provider.get_command("list_directory").parse_command(f"total 0\n{line}\n", "/dev")
    assert (entry.path, entry.timestamp, entry.size) == (path, timestamp, size)
    info = provider.get_command("file_info").parse_command(line, path)
    assert (info.path, info.timestamp, info.size) == (path, timestamp, size)


def test_windows_list_directory_output():
    """One line per entry: no table, whose columns depend on the names and the width."""
    cmd = get_os_command_provider("Windows").get_command("list_directory")
    assert "Format-Table" not in script_of(cmd.create_command("C:\\x"))
    output = (
        "d-----||12/24/2026 21:19:17|my dir\r\n"
        "-a----|3|12/24/2026 21:19:17|my report.txt\r\n"
        "-a----|0|12/24/2026 21:19:17|Models.py\r\n"
    )
    entries = cmd.parse_command(output, "C:\\x")
    assert [(e.path, e.type, e.size) for e in entries] == [
        ("C:\\x\\my dir", "directory", 0),
        ("C:\\x\\my report.txt", "file", 3),
        ("C:\\x\\Models.py", "file", 0),
    ]
    assert entries[1].timestamp == "12/24/2026 21:19:17"
    assert entries[1].permissions == "-a----"
    assert cmd.parse_command("", "C:\\x") == []


def test_exists_command(provider: OSCommandProvider, test_file: Path, temp_dir: Path):
    """Test exists command: create → execute → parse."""
    # Test existing file
    cmd = provider.get_command("exists").create_command(str(test_file))
    assert isinstance(cmd, str)
    assert str(test_file) in script_of(cmd)

    output, exit_code = run_command(cmd)
    result = provider.get_command("exists").parse_command(output, exit_code)
    assert result is True

    # Test non-existing file
    non_existing = temp_dir / "nonexistent.txt"
    cmd = provider.get_command("exists").create_command(str(non_existing))
    assert str(non_existing) in script_of(cmd)

    output, exit_code = run_command(cmd)
    result = provider.get_command("exists").parse_command(output, exit_code)
    assert result is False


def test_is_file_command(provider: OSCommandProvider, test_file: Path, test_subdir: Path):
    """Test is file command: create → execute → parse."""
    # Test actual file
    cmd = provider.get_command("is_file").create_command(str(test_file))
    assert isinstance(cmd, str)
    assert str(test_file) in script_of(cmd)

    output, exit_code = run_command(cmd)
    result = provider.get_command("is_file").parse_command(output, exit_code)
    assert result is True

    # Test directory (should be False)
    cmd = provider.get_command("is_file").create_command(str(test_subdir))
    assert str(test_subdir) in script_of(cmd)

    output, exit_code = run_command(cmd)
    result = provider.get_command("is_file").parse_command(output, exit_code)
    assert result is False


def test_is_directory_command(
    provider: OSCommandProvider,
    test_file: Path,
    test_subdir: Path,
):
    """Test is directory command: create → execute → parse."""
    # Test actual directory
    cmd = provider.get_command("is_directory").create_command(str(test_subdir))
    assert isinstance(cmd, str)
    assert str(test_subdir) in script_of(cmd)

    output, exit_code = run_command(cmd)
    result = provider.get_command("is_directory").parse_command(output, exit_code)
    assert result is True

    # Test file (should be False)
    cmd = provider.get_command("is_directory").create_command(str(test_file))
    assert str(test_file) in script_of(cmd)

    output, exit_code = run_command(cmd)
    result = provider.get_command("is_directory").parse_command(output, exit_code)
    assert result is False


def test_create_directory_command(provider: OSCommandProvider, temp_dir: Path):
    """Test create directory command: create → execute → parse."""
    new_dir = temp_dir / "new_directory"
    assert not new_dir.exists()

    # Create command
    cmd = provider.get_command("create_directory").create_command(str(new_dir), parents=True)
    assert isinstance(cmd, str)
    assert str(new_dir) in script_of(cmd)

    # Execute command
    output, exit_code = run_command(cmd)

    # Parse result
    result = provider.get_command("create_directory").parse_command(output, exit_code)
    assert result is True
    assert new_dir.exists()
    assert new_dir.is_dir()

    # Test nested directory creation
    nested_dir = temp_dir / "level1" / "level2" / "level3"
    cmd = provider.get_command("create_directory").create_command(str(nested_dir), parents=True)
    output, exit_code = run_command(cmd)
    result = provider.get_command("create_directory").parse_command(output, exit_code)

    assert result is True
    assert nested_dir.exists()
    assert nested_dir.is_dir()


def test_file_info_command(provider: OSCommandProvider, test_file: Path):
    """Test file info command: create → execute → parse."""
    # Create command
    cmd = provider.get_command("file_info").create_command(str(test_file))
    assert isinstance(cmd, str)
    assert str(test_file) in script_of(cmd)

    # Execute command
    output, exit_code = run_command(cmd)
    assert exit_code == 0

    # Parse result
    result = provider.get_command("file_info").parse_command(output, str(test_file))
    assert result.name == test_file.name
    assert result.path == str(test_file)
    assert result.type == "file"
    assert result.size == test_file.stat().st_size
    if sys.platform == "win32":  # `ls` gives no exact time
        assert result.mtime == int(test_file.stat().st_mtime)


def test_windows_file_info_prints_unix_time():
    """The timestamp has the unit of `FileInfo.mtime` (and is no Int32)."""
    cmd = get_os_command_provider("Windows").get_command("file_info")
    script = script_of(cmd.create_command("a"))
    assert "ToUnixTimeSeconds()" in script
    assert "[int]" not in script
    info = cmd.parse_command("a||5||FileInfo||1798148161\r\n", "a")
    assert (info.size, info.mtime) == (5, 1798148161)


def test_remove_path_command(provider: OSCommandProvider, temp_dir: Path):
    """Test remove path command: create → execute → parse."""
    # Test file removal
    test_file = temp_dir / "to_remove.txt"
    test_file.write_text("content")
    assert test_file.exists()

    cmd = provider.get_command("remove_path").create_command(str(test_file), recursive=False)
    assert isinstance(cmd, str)
    assert str(test_file) in script_of(cmd)

    output, exit_code = run_command(cmd)
    result = provider.get_command("remove_path").parse_command(output, exit_code)
    assert result is True
    assert not test_file.exists()

    # Test directory removal
    test_dir = temp_dir / "to_remove_dir"
    test_dir.mkdir()
    (test_dir / "file.txt").write_text("content")
    assert test_dir.exists()

    cmd = provider.get_command("remove_path").create_command(str(test_dir), recursive=True)
    assert str(test_dir) in script_of(cmd)

    output, exit_code = run_command(cmd)
    result = provider.get_command("remove_path").parse_command(output, exit_code)
    assert result is True
    assert not test_dir.exists()


def test_dot_directories_filtering(provider: OSCommandProvider, temp_dir: Path):
    """Test if dot directories are filtered from listings."""
    (temp_dir / "file.txt").write_text("content")

    cmd = provider.get_command("list_directory").create_command(str(temp_dir))
    output, _exit_code = run_command(cmd)
    entries = provider.get_command("list_directory").parse_command(output, str(temp_dir))
    names = [e.name for e in entries]

    print(f"Found entries: {names}")
    print(f"Dot entries: {[n for n in names if n in ('.', '..')]}")
    assert "." not in names
    assert ".." not in names


def test_macos_find_output():
    """BSD stat knows `%t` for a tab, and no backslash sequences."""
    find = get_os_command_provider("Darwin").get_command("find")
    stat_format = find.create_command("src").split("'")[1]
    assert "\\" not in stat_format
    lines = []
    for path, size, kind, mode in [
        ("src/a.py", "120", "Regular File", "-rw-r--r--"),
        ("src/sub", "64", "Directory", "drwxr-xr-x"),
        ("src/link", "4", "Symbolic Link", "lrwxr-xr-x"),
    ]:
        values = {"%N": path, "%z": size, "%m": "1767225600", "%HT": kind, "%Sp": mode, "%t": "\t"}
        line = re.sub("%(N|z|m|HT|Sp|t)", lambda match: values[match[0]], stat_format)  # noqa: B023
        assert "%" not in line
        lines.append(line)
    entries = find.parse_command("\n".join(lines))
    assert [(e.name, e.path, e.type, e.size, e.timestamp, e.permissions) for e in entries] == [
        ("a.py", "src/a.py", "file", 120, "1767225600", "-rw-r--r--"),
        ("sub", "src/sub", "directory", 64, "1767225600", "drwxr-xr-x"),
        ("link", "src/link", "link", 4, "1767225600", "lrwxr-xr-x"),
    ]
