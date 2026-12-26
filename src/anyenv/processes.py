"""Process ceation utilities."""

import asyncio
import contextlib
import sys
from typing import TYPE_CHECKING, Literal


if TYPE_CHECKING:
    from asyncio.subprocess import Process
    import os


_EXIT_POLL_INTERVAL = 0.05

Mode = Literal["pipe", "stdout", "devnull"]

MAP: dict[Mode, int] = {
    "pipe": asyncio.subprocess.PIPE,
    "stdout": asyncio.subprocess.STDOUT,
    "devnull": asyncio.subprocess.DEVNULL,
}


async def create_process(
    command: str | os.PathLike[str],
    *args: str | os.PathLike[str],
    stdin: Mode | None = None,
    stdout: Mode | None = None,
    stderr: Mode | None = None,
    limit: int = 10 * 1024 * 1024,
    env: dict[str, str] | None = None,
    cwd: str | os.PathLike[str] | None = None,
    start_new_session: bool = False,
) -> Process:
    """Small create_subprocess_exec wrapper."""
    return await asyncio.create_subprocess_exec(
        command,
        *args,
        stdin=MAP[stdin] if stdin else None,
        stdout=MAP[stdout] if stdout else None,
        stderr=MAP[stderr] if stderr else None,
        limit=limit,
        cwd=cwd,
        env=env,
        start_new_session=start_new_session,
    )


async def create_shell_process(
    command: str,
    stdin: Mode | None = None,
    stdout: Mode | None = None,
    stderr: Mode | None = None,
    limit: int = 10 * 1024 * 1024,
    cwd: str | os.PathLike[str] | None = None,
    env: dict[str, str] | None = None,
    start_new_session: bool = False,
) -> Process:
    """Small create_subprocess_shell wrapper."""
    return await asyncio.create_subprocess_shell(
        command,
        stdin=MAP[stdin] if stdin else None,
        stdout=MAP[stdout] if stdout else None,
        stderr=MAP[stderr] if stderr else None,
        limit=limit,
        cwd=cwd,
        env=env,
        start_new_session=start_new_session,
    )


async def wait_for_exit(process: Process) -> int:
    """Wait for a process to end, and return its exit code.

    On Python 3.14, ``process.wait()`` also waits for the stdio pipes to close, which can
    take forever if a background child inherited them.
    """
    if process.returncode is not None:
        return process.returncode
    wait_task = asyncio.create_task(process.wait())
    try:
        while process.returncode is None:
            done, _ = await asyncio.wait({wait_task}, timeout=_EXIT_POLL_INTERVAL)
            if done:
                return wait_task.result()
        return process.returncode
    finally:
        if not wait_task.done():
            wait_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await wait_task


async def hard_kill(
    process: Process,
    *,
    graceful_timeout: float = 5.0,
    force_timeout: float = 2.0,
) -> None:
    """Kill a process with graceful termination followed by force kill if needed.

    Args:
        process: The subprocess to terminate
        graceful_timeout: Timeout for graceful termination (default: 5.0s)
        force_timeout: Timeout for force kill (default: 2.0s)

    This function handles cross-platform process termination:
    - Windows: Uses terminate() then kill() as fallback
    - Unix: SIGTERM, then SIGKILL after `graceful_timeout`. When the process leads
      its own process group (started with `start_new_session=True`), the signals go
      to the whole group, so its children die too; they get the whole
      `graceful_timeout` even when the leader exits first. Otherwise only the process itself
      is signalled: its group is the caller's own.
    """
    if process.returncode is not None:
        # Process already terminated
        return

    try:
        if sys.platform == "win32":
            # On Windows, terminate the process directly
            process.terminate()
            try:
                # Wait with timeout, then force kill if needed
                await asyncio.wait_for(wait_for_exit(process), timeout=graceful_timeout)
            except TimeoutError:
                # Force kill if graceful termination failed
                process.kill()
                await asyncio.wait_for(wait_for_exit(process), timeout=force_timeout)
        else:
            await _kill_unix(process, graceful_timeout, force_timeout)

    except TimeoutError, ProcessLookupError, OSError:
        # Process already dead or force kill timed out
        pass


async def _kill_unix(process: Process, graceful_timeout: float, force_timeout: float) -> None:
    import os
    import signal

    try:
        pgid = os.getpgid(process.pid)
    except ProcessLookupError:
        pgid = None
    # Signalling the group of a process that doesn't lead one would hit the caller.
    group = pgid if pgid == process.pid and pgid != os.getpgid(0) else None

    def send(sig: signal.Signals) -> None:
        try:
            if group is not None:
                os.killpg(group, sig)
            else:
                process.send_signal(sig)
        except ProcessLookupError:
            pass

    loop = asyncio.get_running_loop()
    deadline = loop.time() + graceful_timeout
    send(signal.SIGTERM)
    try:
        await asyncio.wait_for(wait_for_exit(process), timeout=graceful_timeout)
    except TimeoutError:
        send(signal.SIGKILL)
        await asyncio.wait_for(wait_for_exit(process), timeout=force_timeout)
    if group is None:
        return
    # The leader is gone; its children get the rest of graceful_timeout to exit.
    await _end_group(group, deadline)


class _Group:
    """A process group whose leader is gone."""

    def __init__(self, pgid: int) -> None:
        self.pgid = pgid
        self._running: int | None = None  # a member: saves looking at all processes again

    def alive(self) -> bool:
        """Whether it has members that are running and can be signalled."""
        import os

        try:
            os.killpg(self.pgid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:  # members we can't signal (setuid): not ours to end
            return False
        return sys.platform != "linux" or not self._all_exited()

    def _all_exited(self) -> bool:
        """Whether all members have exited and only wait to be reaped.

        That is up to PID 1, which in a container is often a program that doesn't do it.
        False without any members, too: then ``/proc`` doesn't show them.
        """
        import pathlib

        if self._running is not None and _exited(self._running, self.pgid) is False:
            return False
        found = False
        for folder in pathlib.Path("/proc").iterdir():
            if not folder.name.isdecimal():
                continue
            match _exited(int(folder.name), self.pgid):
                case True:
                    found = True
                case False:
                    self._running = int(folder.name)
                    return False
        return found


def _exited(pid: int, pgid: int) -> bool | None:
    """Whether a member of the group has exited, None if the process is no member (Linux)."""
    import pathlib

    try:
        stat = pathlib.Path(f"/proc/{pid}/stat").read_bytes()
    except OSError:
        return None
    # pid (name) state ppid pgrp ...: the name can contain anything, also spaces and brackets.
    fields = stat.rpartition(b")")[2].split()
    if int(fields[2]) != pgid:
        return None
    # A process whose first thread has ended is shown as a zombie while others are running.
    return fields[0] in (b"Z", b"X") and int(fields[17]) <= 1


async def _end_group(pgid: int, deadline: float) -> None:
    """Wait until ``deadline`` (loop time) for the group to empty, then SIGKILL the rest."""
    import os
    import signal

    loop = asyncio.get_running_loop()
    group = _Group(pgid)
    while group.alive() and loop.time() < deadline:
        await asyncio.sleep(0.05)
    # Only a group that still has members: an empty group's id can be reused.
    if group.alive():
        with contextlib.suppress(ProcessLookupError):
            os.killpg(pgid, signal.SIGKILL)


async def kill_process_group(pgid: int, *, graceful_timeout: float = 5.0) -> None:
    """End what is left of a process group whose leader already exited (Unix only).

    For a process started with ``start_new_session=True`` that exited but left
    children behind (a shell's ``server &``): SIGTERM to the group, SIGKILL after
    ``graceful_timeout`` to the members still there. A group without members gets no
    signal (its id may belong to someone else by now), nor does one while a process
    with the id ``pgid`` lives (the leader didn't exit, or its pid was reused: a pid is
    only free for reuse once its group is empty). On Windows this does nothing.

    Args:
        pgid: The process group id (the leader's pid, already reaped)
        graceful_timeout: Seconds the members get to exit after SIGTERM
    """
    if sys.platform == "win32":
        return
    import os
    import signal

    try:
        os.kill(pgid, 0)
    except ProcessLookupError:
        pass  # the leader is gone: the group's members are what's left
    except OSError:
        return
    else:
        return
    if not _Group(pgid).alive():
        return

    deadline = asyncio.get_running_loop().time() + graceful_timeout
    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        return
    await _end_group(pgid, deadline)
