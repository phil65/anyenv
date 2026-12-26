"""Tests for anyenv.processes."""

import asyncio
import os
import shlex
import signal
import subprocess
import sys
import textwrap

import pytest

from anyenv.processes import create_process, create_shell_process, hard_kill


pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="process groups are Unix")

IGNORE_TERM = textwrap.dedent(
    """
    import signal, time
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    print("ready", flush=True)
    time.sleep(30)
    """
)


def test_hard_kill_spares_caller_sharing_the_process_group():
    """A child in the caller's process group must not take the caller down with it."""
    script = textwrap.dedent(
        """
        import asyncio
        from anyenv.processes import create_process, hard_kill

        async def main():
            proc = await create_process("sleep", "30")
            await hard_kill(proc, graceful_timeout=2)
            print("alive", proc.returncode, flush=True)

        asyncio.run(main())
        """
    )
    # Own session, so a regression kills only this helper, not pytest.
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=30,
        start_new_session=True,
        check=False,
    )
    assert result.returncode == 0, (result.returncode, result.stderr)
    assert result.stdout.split() == ["alive", str(-signal.SIGTERM)]


# The children below get their own session: a regression must not SIGKILL pytest.


async def test_hard_kill_terminates_gracefully_first(tmp_path):
    """SIGTERM comes first, so the process can clean up."""
    marker = tmp_path / "terminated"
    script = textwrap.dedent(
        f"""
        import signal, sys, time
        def on_term(*_):
            open({str(marker)!r}, "w").close()
            sys.exit(0)
        signal.signal(signal.SIGTERM, on_term)
        print("ready", flush=True)
        for _ in range(300):  # a signal right before a sleep doesn't end it
            time.sleep(0.1)
        """
    )
    proc = await create_process(sys.executable, "-c", script, stdout="pipe", start_new_session=True)
    assert proc.stdout
    await proc.stdout.readline()
    await hard_kill(proc, graceful_timeout=5)
    assert marker.exists()
    assert proc.returncode == 0


async def test_hard_kill_kills_when_term_is_ignored():
    """After graceful_timeout, SIGKILL follows."""
    proc = await create_process(
        sys.executable, "-c", IGNORE_TERM, stdout="pipe", start_new_session=True
    )
    assert proc.stdout
    await proc.stdout.readline()
    await hard_kill(proc, graceful_timeout=0.2)
    assert proc.returncode == -signal.SIGKILL


async def _gone(pid: int) -> bool:
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        await asyncio.sleep(0.05)
    return False


async def _start_group(child_script: str) -> tuple[asyncio.subprocess.Process, int]:
    """A shell leading its own group, with a Python child that has printed "ready"."""
    child = shlex.join([sys.executable, "-c", child_script])
    proc = await create_shell_process(
        f"{child} & echo pid:$!; wait", stdout="pipe", start_new_session=True
    )
    assert proc.stdout
    pid, ready = None, False
    # The shell's echo and the child's "ready" share the pipe in either order.
    while pid is None or not ready:
        raw = await asyncio.wait_for(proc.stdout.readline(), timeout=10)
        assert raw, "the shell exited before its child was ready"
        line = raw.decode().strip()
        if line.startswith("pid:"):
            pid = int(line.removeprefix("pid:"))
        elif line == "ready":
            ready = True
    return proc, pid


async def test_hard_kill_kills_own_process_group():
    """A group leader's children die with it, even if they ignore SIGTERM."""
    proc, grandchild = await _start_group(IGNORE_TERM)
    await hard_kill(proc, graceful_timeout=0.5)
    assert await _gone(grandchild)


async def test_hard_kill_gives_group_children_the_graceful_timeout(tmp_path):
    """The leader exiting on SIGTERM doesn't cut its children's cleanup short."""
    marker = tmp_path / "cleaned"
    script = textwrap.dedent(
        f"""
        import signal, sys, time
        def on_term(*_):
            time.sleep(0.5)
            open({str(marker)!r}, "w").close()
            sys.exit(0)
        signal.signal(signal.SIGTERM, on_term)
        print("ready", flush=True)
        for _ in range(300):  # a signal right before a sleep doesn't end it
            time.sleep(0.1)
        """
    )
    proc, grandchild = await _start_group(script)
    await hard_kill(proc, graceful_timeout=5)
    assert await _gone(grandchild)
    assert marker.exists()


async def test_kill_process_group_leaves_a_live_leader_alone():
    """While a process holds the group's id (leader alive, or a reused pid) nothing is sent."""
    from anyenv.processes import kill_process_group

    proc = await create_process(
        sys.executable, "-c", "import time; time.sleep(30)", start_new_session=True
    )
    try:
        await kill_process_group(proc.pid, graceful_timeout=0.1)
        await asyncio.sleep(0.2)
        assert proc.returncode is None
    finally:
        await hard_kill(proc)


async def test_kill_process_group_ends_what_an_exited_leader_left():
    """The children of a reaped group leader get SIGTERM."""
    from anyenv.processes import kill_process_group

    proc = await create_shell_process(
        "sleep 30 >/dev/null 2>&1 & echo $!", stdout="pipe", start_new_session=True
    )
    out, _ = await proc.communicate()
    child = int(out)
    await kill_process_group(proc.pid, graceful_timeout=2)
    assert await _gone(child)


async def test_hard_kill_does_not_wait_for_open_pipes():
    """A daemon with a session of its own may keep them open."""
    daemon = shlex.join([
        sys.executable,
        "-c",
        "import os, time; os.setsid(); print(os.getpid(), flush=True); time.sleep(60)",
    ])
    proc = await create_shell_process(
        f"{daemon} & exec sleep 60", stdout="pipe", start_new_session=True
    )
    assert proc.stdout
    pid = int(await proc.stdout.readline())
    try:
        async with asyncio.timeout(20):
            await hard_kill(proc, graceful_timeout=60)
        assert proc.returncode == -signal.SIGTERM
    finally:
        os.kill(pid, signal.SIGKILL)


@pytest.mark.skipif(sys.platform != "linux", reason="needs a subreaper")
def test_exited_children_that_nobody_reaps_are_not_waited_for(tmp_path):
    """In many containers, PID 1 is a program that doesn't reap orphans."""
    script = textwrap.dedent(
        """
        import asyncio, os
        from anyenv.processes import create_shell_process, hard_kill, kill_process_group

        FINISH = "trap 'sleep 0.3; echo > finished; exit' TERM; while :; do sleep 0.05; done"

        async def main():
            for command in ("sleep 60; true", f"({FINISH}) & sleep 60; true"):
                proc = await create_shell_process(command, start_new_session=True)
                await asyncio.sleep(0.3)
                await hard_kill(proc, graceful_timeout=60)
            print(os.listdir())
            proc = await create_shell_process("sleep 60 & true", start_new_session=True)
            await proc.wait()
            await kill_process_group(proc.pid, graceful_timeout=60)
            print("done")

        asyncio.run(main())
        """
    )
    # Orphans go to this program, which waits only for the one it has started.
    reaper = textwrap.dedent(
        """
        import ctypes, subprocess, sys
        PR_SET_CHILD_SUBREAPER = 36
        assert ctypes.CDLL(None).prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) == 0
        sys.exit(subprocess.Popen(sys.argv[1:]).wait())
        """
    )
    result = subprocess.run(
        [sys.executable, "-c", reaper, sys.executable, "-c", script],
        stdout=subprocess.PIPE,
        text=True,
        timeout=30,
        check=False,
        cwd=tmp_path,
    )
    assert result.stdout.splitlines() == ["['finished']", "done"]
