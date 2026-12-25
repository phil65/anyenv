"""Command batching for executing multiple commands in a single shell call."""

from dataclasses import dataclass, field
import inspect
import platform
import secrets
from typing import TYPE_CHECKING, Any, Literal

from ._quoting import powershell, powershell_script
from .base import FindCommand, ListDirectoryCommand


if TYPE_CHECKING:
    from .base import CommandProtocol


# Runs one command of a Windows batch and prints its exit code. Only native programs set
# $LASTEXITCODE (and nothing resets it): for cmdlets, `$?` tells whether the last one worked.
# Defined once per batch, because cmd.exe takes at most 8191 characters.
_PS_RUN = (
    "function b($c) { $global:LASTEXITCODE = 0; "
    "try { . $c } catch { $global:ok = $false }; "
    "if ($LASTEXITCODE -eq 0 -and -not $ok) { $global:LASTEXITCODE = 1 }; "
    "Write-Host ('%s' + $LASTEXITCODE + '%s') }; "
)


@dataclass
class PendingCommand:
    """A command pending execution in a batch."""

    command_str: str
    command: CommandProtocol
    args: tuple[Any, ...]
    kwargs: dict[str, Any]


@dataclass
class CommandBatch:
    """Batch multiple commands into a single shell call.

    This class allows you to combine multiple OS commands into a single
    shell invocation, reducing round-trips when commands are executed
    over a protocol (SSH, containers, etc.).

    On Windows, cmd.exe refuses command lines of more than 8191 characters: split larger
    batches (about 10 commands with long paths fit into one).

    Example:
        >>> provider = get_os_command_provider()
        >>> which_cmd = provider.get_command("which")
        >>> exists_cmd = provider.get_command("exists")
        >>>
        >>> batch = CommandBatch()
        >>> batch.add(which_cmd, "python")
        >>> batch.add(which_cmd, "node")
        >>> batch.add(exists_cmd, "/tmp/test.txt")
        >>>
        >>> # Execute single combined command
        >>> combined = batch.create_batch_command()
        >>> result = subprocess.run(combined, shell=True, capture_output=True, text=True)
        >>>
        >>> # Parse back to individual results
        >>> python_path, node_path, exists = batch.parse_batch_output(result.stdout)
    """

    platform: Literal["unix", "windows"] = field(default_factory=lambda: _detect_platform())
    _commands: list[PendingCommand] = field(default_factory=list)
    _marker: str = field(default_factory=lambda: secrets.token_hex(8), repr=False)
    """Part of the lines between the outputs, so that no output looks like one of them."""

    @property
    def _delimiter(self) -> str:
        return f":::CMDDELIM:{self._marker}:::"

    @property
    def _exit_markers(self) -> tuple[str, str]:
        """The text before and after an exit code."""
        return f":::EXIT:{self._marker}:", ":::"

    def add(self, command: CommandProtocol, *args: Any, **kwargs: Any) -> CommandBatch:
        """Add a command with its arguments to the batch.

        Args:
            command: The command instance (e.g., WhichCommand, ExistsCommand)
            *args: Positional arguments to pass to create_command
            **kwargs: Keyword arguments to pass to create_command

        Returns:
            Self for method chaining
        """
        cmd_str = command.create_command(*args, **kwargs)
        self._commands.append(PendingCommand(cmd_str, command, args, kwargs))
        return self

    def create_batch_command(self) -> str:
        """Generate the combined shell command string.

        Returns:
            A single shell command that executes all batched commands
            and captures their individual outputs and exit codes.
        """
        if not self._commands:
            return ""

        if self.platform == "windows":
            return self._create_windows_batch()
        return self._create_unix_batch()

    def _create_unix_batch(self) -> str:
        """Generate Unix/macOS batch command."""
        # Wrap each command to capture its exit code
        # Using subshell to isolate each command
        start, end = self._exit_markers
        parts = [f'({c.command_str}; echo "{start}$?{end}")' for c in self._commands]
        return f'; echo "{self._delimiter}"; '.join(parts)

    def _create_windows_batch(self) -> str:
        """Generate Windows PowerShell batch command."""
        parts = []
        for cmd in self._commands:
            # Extract the actual command from powershell -c "..." wrapper if present
            # Unwrap PowerShell commands; the batch re-wraps them as one script.
            inner_cmd = powershell_script(cmd.command_str) or cmd.command_str

            parts.append(f"b {{{inner_cmd}; $global:ok = $?}}")

        # Join with delimiter output between commands
        delimiter_cmd = f"Write-Host '{self._delimiter}'"
        return powershell(_PS_RUN % self._exit_markers + f"; {delimiter_cmd}; ".join(parts))

    def parse_batch_output(self, output: str) -> list[Any]:
        """Parse the combined output back to individual command results.

        Args:
            output: The raw output from executing the batch command

        Returns:
            List of parsed results, one per command in the batch,
            in the same order they were added. None for a command that failed and
            whose parser does not take the exit code (e.g. file_info of a missing path).
        """
        if not self._commands:
            return []

        results = []
        segments = output.split(self._delimiter)

        for i, segment in enumerate(segments):
            if i >= len(self._commands):
                break

            pending = self._commands[i]

            # Extract exit code from segment
            cmd_output, exit_code = self._extract_exit_code(segment)

            # Call the command's parser with appropriate arguments
            result = self._parse_command_output(pending, cmd_output, exit_code)
            results.append(result)

        return results

    def _extract_exit_code(self, segment: str) -> tuple[str, int]:
        """Extract the exit code from a command output segment.

        Args:
            segment: Raw output segment including exit code marker

        Returns:
            Tuple of (cleaned output, exit code); without an exit code, the command
            did not run to its end: that's a failure (1)
        """
        start, end = self._exit_markers
        if start in segment:
            parts = segment.rsplit(start, 1)
            cmd_output = parts[0]
            # Extract exit code, removing the end marker
            exit_str = parts[1].split(end)[0].strip()
            try:
                exit_code = int(exit_str)
            except ValueError:
                exit_code = 1
        else:
            cmd_output = segment
            exit_code = 1

        return cmd_output.strip(), exit_code

    def _parse_command_output(self, pending: PendingCommand, output: str, exit_code: int) -> Any:
        """Parse a single command's output using its parser.

        Handles the different parse_command signatures by inspecting
        what arguments the parser expects.

        Args:
            pending: The pending command with its original args
            output: The command's output
            exit_code: The command's exit code

        Returns:
            The parsed result from the command's parser, or None (see `parse_batch_output`)
        """
        command = pending.command
        params = list(inspect.signature(command.parse_command).parameters)
        if "exit_code" in params:
            return command.parse_command(output, exit_code)
        # A listing is still useful if part of it failed (e.g. an unreadable subdirectory).
        partial = bool(output) and isinstance(command, FindCommand | ListDirectoryCommand)
        if exit_code != 0 and not partial:
            return None
        # The other parsers take the first argument of the command (its path), if any.
        create = inspect.signature(command.create_command)
        arguments = create.bind(*pending.args, **pending.kwargs).arguments
        if len(params) > 1 and arguments:
            return command.parse_command(output, next(iter(arguments.values())))
        return command.parse_command(output)

    def clear(self) -> None:
        """Clear all pending commands from the batch."""
        self._commands.clear()

    def __len__(self) -> int:
        """Return the number of pending commands."""
        return len(self._commands)


def _detect_platform() -> Literal["unix", "windows"]:
    """Detect the current platform for batch command generation."""
    if platform.system() == "Windows":
        return "windows"
    return "unix"
