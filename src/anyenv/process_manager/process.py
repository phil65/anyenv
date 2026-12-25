"""Process management for background command execution."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

from anyenv.log import get_logger
from anyenv.process_manager.models import ProcessOutput
from anyenv.processes import hard_kill, kill_process_group, wait_for_exit


if TYPE_CHECKING:
    import asyncio
    from pathlib import Path


logger = get_logger(__name__)


@dataclass
class RunningProcess:
    """Represents a running background process."""

    process_id: str
    command: str
    args: list[str]
    process: asyncio.subprocess.Process
    cwd: Path | None = None
    env: dict[str, str] = field(default_factory=dict)
    created_at: datetime = field(default_factory=datetime.now)
    output_limit: int | None = None
    process_group: int | None = None
    """The id of the process group the process leads (started in a session of its own)."""
    _chunks: list[tuple[str, str]] = field(default_factory=list)
    """(stream, text) in the order it was read."""
    _output_size: int = 0
    _truncated: bool = False

    def add_output(self, stdout: str = "", stderr: str = "") -> None:
        """Add output to buffers, applying size limits."""
        for stream, text in (("stdout", stdout), ("stderr", stderr)):
            if text:
                self._chunks.append((stream, text))
                self._output_size += len(text.encode())

        # Apply truncation if limit exceeded
        if self.output_limit and self._output_size > self.output_limit:
            self._truncate_output()
            self._truncated = True

    def _truncate_output(self) -> None:
        """Drop output from the beginning, keeping the combined tail within the limit.

        The budget (90% of the limit, in bytes) is shared: a stream that needs less
        than half keeps all of it, the other gets the rest.
        """
        if not self.output_limit:
            return

        sizes = {"stdout": 0, "stderr": 0}
        for stream, text in self._chunks:
            sizes[stream] += len(text.encode())
        budget = int(self.output_limit * 0.9)  # Keep 90% of limit
        stderr = min(sizes["stderr"], max(budget // 2, budget - sizes["stdout"]))
        left = {"stderr": stderr, "stdout": budget - stderr}
        kept: list[tuple[str, str]] = []
        for stream, text in reversed(self._chunks):
            data = text.encode()
            if len(data) > left[stream]:
                text = _tail(data, left[stream])
                left[stream] = 0
            else:
                left[stream] -= len(data)
            if text:
                kept.append((stream, text))
        self._chunks = kept[::-1]
        self._output_size = sum(len(text.encode()) for _, text in self._chunks)

    def get_output(self) -> ProcessOutput:
        """Get current process output."""
        stdout = "".join(text for stream, text in self._chunks if stream == "stdout")
        stderr = "".join(text for stream, text in self._chunks if stream == "stderr")
        combined = "".join(text for _, text in self._chunks)
        return ProcessOutput(
            stdout=stdout,
            stderr=stderr,
            combined=combined,
            truncated=self._truncated,
            exit_code=self.process.returncode,
            signal=None,  # TODO: Extract signal info if available,
        )

    async def is_running(self) -> bool:
        """Check if process is still running."""
        return self.process.returncode is None

    async def wait_for_exit(self) -> int:
        """Wait for process to complete and return exit code."""
        return await wait_for_exit(self.process)

    async def kill(self) -> None:
        """Terminate the process and its children (SIGTERM, then SIGKILL).

        With a `process_group`, children the process left behind when it exited
        (a shell's ``server &``) are ended too.
        """
        if await self.is_running():
            await hard_kill(self.process)
        elif self.process_group is not None:
            await kill_process_group(self.process_group)


def _tail(data: bytes, size: int) -> str:
    """The last `size` bytes of data, decoded; a character cut in half is dropped."""
    if size <= 0:
        return ""
    return data[-size:].decode("utf-8", errors="ignore")
