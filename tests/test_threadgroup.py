"""Tests for ThreadGroup."""

import contextvars

import pytest

from anyenv.calling import ThreadGroup


def test_threadgroup():
    """Test the ThreadGroup class."""
    ctx_var = contextvars.ContextVar("example", default="default")

    def test_with_context():
        return ctx_var.get()

    # Set a value in the main thread
    ctx_var.set("main thread value")

    # Without context preservation
    with ThreadGroup[str](preserve_context=False) as tg:
        tg.spawn(test_with_context)
    assert tg.results == ["default"]

    # With context preservation
    with ThreadGroup[str](preserve_context=True) as tg:
        tg.spawn(test_with_context)
    assert tg.results == ["main thread value"]


def test_threadgroup_tasks_do_not_share_context_changes():
    """A task's context changes stay in that task (also with one worker thread)."""
    ctx_var = contextvars.ContextVar("counter", default=0)

    def bump() -> int:
        ctx_var.set(ctx_var.get() + 1)
        return ctx_var.get()

    with ThreadGroup[int](max_workers=1) as tg:
        tg.spawn(bump)
        tg.spawn(bump)
    assert tg.results == [1, 1]


if __name__ == "__main__":
    pytest.main([__file__])
