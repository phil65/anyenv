"""``.sync()`` sees the context variables of its caller."""

import contextvars

import pytest

from anyenv import function_spawner


user = contextvars.ContextVar("user", default="nobody")


@function_spawner
async def who() -> str:
    """Return the user."""
    return user.get()


@function_spawner
async def stream():
    """Yield the user."""
    yield user.get()
    yield user.get()


def _call_with_user() -> tuple[str, list[str]]:
    user.set("alice")
    return who.sync(), list(stream.sync())


def test_without_a_running_loop():
    """Both run a loop of their own."""
    context = contextvars.copy_context()
    assert context.run(_call_with_user) == ("alice", ["alice", "alice"])


@pytest.mark.filterwarnings("ignore:Calling .sync")
async def test_within_a_running_loop():
    """The function runs in another thread."""
    context = contextvars.copy_context()
    assert context.run(_call_with_user) == ("alice", ["alice", "alice"])
