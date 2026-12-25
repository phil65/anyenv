"""List directory command implementations for different operating systems."""

import re
from typing import Literal

from ._quoting import powershell, ps_literal, sh_path
from .base import ListDirectoryCommand
from .models import DirectoryEntry


# Constants for parsing directory listings
MIN_LS_PARTS = 7  # Minimum parts for valid ls -la line
MIN_LS_PARTS_3_TIMESTAMP = 9  # Parts needed for 3-part timestamp format
MIN_LS_PARTS_2_TIMESTAMP = 8  # Parts needed for 2-part timestamp format
WINDOWS_ENTRY_PARTS = 4  # Parts of a line of the Windows listing


def _after_fields(line: str, count: int) -> str:
    """The name in an ls line: all after `count` fields and one space, its own spaces included."""
    match = re.match(rf"(?:\S+\s+){{{count - 1}}}\S+\s(.*?)\r?$", line)
    return match.group(1) if match else ""


def without_device_number(line: str) -> str:
    """An ls line of a device with the size 0 in place of "major, minor", which are two fields."""
    return re.sub(r"^([bc]\S*(?:\s+\S+){3}\s+)\d+,\s*\d+(?=\s)", r"\g<1>0", line)


class UnixListDirectoryCommand(ListDirectoryCommand):
    """Unix/Linux list directory command implementation."""

    def create_command(self, path: str = "") -> str:
        """Generate Unix ls command.

        Args:
            path: Directory path to list

        Returns:
            The ls command string
        """
        cmd = "ls -la"
        return f"{cmd} {sh_path(path)}" if path else cmd

    def parse_command(
        self,
        output: str,
        path: str = "",
    ) -> list[DirectoryEntry]:
        """Parse Unix ls output.

        Args:
            output: Raw ls command output
            path: Base directory path

        Returns:
            List of DirectoryEntry objects
        """
        lines = output.split("\n")
        if not lines:
            return []

        # Filter out total line and empty lines
        file_lines = [line for line in lines if line and not line.startswith("total ")]

        files: list[DirectoryEntry] = []
        for line in file_lines:
            if not line.strip():
                continue

            parsed = self._parse_detailed_line(line, path)
            if parsed and parsed.name not in (".", ".."):
                files.append(parsed)

        return files

    def _parse_detailed_line(self, line: str, base_path: str) -> DirectoryEntry | None:
        """Parse detailed ls -la output line."""
        line = without_device_number(line)
        parts = line.split()
        if len(parts) < MIN_LS_PARTS:  # Minimum parts for valid ls -la line
            return None

        permissions = parts[0]
        size = int(parts[4]) if parts[4].isdigit() else 0

        # Handle different timestamp formats (2-part vs 3-part)
        if (
            len(parts) >= MIN_LS_PARTS_3_TIMESTAMP
            and not parts[7].startswith("-")
            and not parts[7].startswith("d")
        ):
            # 3-part timestamp: month day time/year
            timestamp = f"{parts[5]} {parts[6]} {parts[7]}"
            name = _after_fields(line, 8)
        elif len(parts) >= MIN_LS_PARTS_2_TIMESTAMP:
            # 2-part timestamp: date time
            timestamp = f"{parts[5]} {parts[6]}"
            name = _after_fields(line, 7)
        else:
            # Fallback: single part timestamp
            timestamp = parts[5]
            name = line.split(None, 6)[6]

        # Determine file type
        file_type: Literal["file", "directory", "link"]
        if permissions.startswith("d"):
            file_type = "directory"
        elif permissions.startswith("l"):
            file_type = "link"
            name = name.partition(" -> ")[0]  # followed by the target
        else:
            file_type = "file"

        # Build full path
        full_path = f"{base_path.rstrip('/')}/{name}" if base_path else name

        return DirectoryEntry(
            name=name,
            path=full_path,
            type=file_type,
            size=size,
            timestamp=timestamp,
            permissions=permissions if permissions and not permissions.isspace() else None,
        )


class MacOSListDirectoryCommand(ListDirectoryCommand):
    """macOS list directory command implementation."""

    def create_command(self, path: str = "") -> str:
        """Generate BSD ls command (no --time-style support).

        Args:
            path: Directory path to list

        Returns:
            The ls command string
        """
        cmd = "ls -la"
        return f"{cmd} {sh_path(path)}" if path else cmd

    def parse_command(
        self,
        output: str,
        path: str = "",
    ) -> list[DirectoryEntry]:
        """Parse BSD ls output (same as Unix).

        Args:
            output: Raw ls command output
            path: Base directory path

        Returns:
            List of DirectoryEntry objects
        """
        # BSD ls output format is same as Unix, just different timestamp format
        unix_cmd = UnixListDirectoryCommand()
        return unix_cmd.parse_command(output, path=path)


class WindowsListDirectoryCommand(ListDirectoryCommand):
    """Windows list directory command implementation."""

    def create_command(self, path: str = "") -> str:
        """Generate Windows PowerShell dir command.

        Args:
            path: Directory path to list

        Returns:
            The PowerShell command string
        """
        target = f" -LiteralPath {ps_literal(path)}" if path else ""
        # One line per entry. The name comes last: nothing in it can be taken for a separator.
        fields = "$($_.Mode)|$($_.Length)|$($_.LastWriteTime)|$($_.Name)"
        return powershell(f'Get-ChildItem{target} | ForEach-Object {{ "{fields}" }}')

    def parse_command(
        self,
        output: str,
        path: str = "",
    ) -> list[DirectoryEntry]:
        """Parse Windows PowerShell Get-ChildItem output.

        Args:
            output: Raw PowerShell command output (mode|size|timestamp|name per line)
            path: Base directory path

        Returns:
            List of DirectoryEntry objects
        """
        files: list[DirectoryEntry] = []
        for line in output.split("\n"):
            parts = line.rstrip("\r").split("|", WINDOWS_ENTRY_PARTS - 1)
            if len(parts) < WINDOWS_ENTRY_PARTS:
                continue
            mode, length, timestamp, name = parts
            is_directory = mode.startswith("d")
            files.append(
                DirectoryEntry(
                    name=name,
                    path=f"{path}\\{name}".replace("/", "\\") if path else name,
                    type="directory" if is_directory else "file",
                    size=int(length) if length.isdigit() and not is_directory else 0,
                    timestamp=timestamp,
                    permissions=mode,
                )
            )
        return files


if __name__ == "__main__":
    import subprocess

    cmd = UnixListDirectoryCommand()
    cmd_str = cmd.create_command(".")
    result = subprocess.run(cmd_str, shell=True, capture_output=True, text=True)
    entries = cmd.parse_command(result.stdout, ".")
    for entry in entries[:3]:  # Show first 3 entries
        print(f"{entry.name} ({entry.type})")
