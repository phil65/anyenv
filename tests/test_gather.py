"""Tests for anyenv.gather."""

import asyncio
import inspect
from typing import TYPE_CHECKING, Any

import pytest

import anyenv


if TYPE_CHECKING:
    from collections.abc import Coroutine


async def ok(value: int = 1, delay: float = 0) -> int:
    """Return value after a delay."""
    await asyncio.sleep(delay)
    return value


async def boom() -> int:
    """Fail."""
    raise ValueError("boom")


async def test_gather_keeps_order():
    """Results line up with the awaitables, not with completion order."""
    assert list(await anyenv.gather(ok(1, 0.02), ok(2))) == [1, 2]


async def test_gather_raises_the_error_itself():
    """Like asyncio.gather: the child's exception, not an ExceptionGroup."""
    with pytest.raises(ValueError, match="boom"):
        await anyenv.gather(ok(), boom())


async def test_gather_keeps_exception_groups_of_children():
    """A child that raises an ExceptionGroup itself keeps it whole."""

    async def group() -> int:
        raise ExceptionGroup("inner", [KeyError("k")])

    with pytest.raises(ExceptionGroup, match="inner"):
        await anyenv.gather(group())


async def test_gather_return_exceptions():
    """With return_exceptions, errors come back as results."""
    results = await anyenv.gather(ok(), boom(), return_exceptions=True)
    assert results[0] == 1
    assert isinstance(results[1], ValueError)


async def test_gather_return_exceptions_propagates_cancellation():
    """Cancelling the caller is not stored as a result."""
    task = asyncio.create_task(anyenv.gather(ok(1, 10), return_exceptions=True))
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_call_and_gather_raises_the_error_itself():
    """call_and_gather inherits gather's behaviour."""
    with pytest.raises(ValueError, match="boom"):
        await anyenv.call_and_gather([ok, boom])


@pytest.mark.parametrize("limit", [None, 1, 2, 5])
async def test_call_and_gather_failure_ends_the_other_calls(limit: int | None):
    """When it raises, every other call has ended or will never start."""
    forever = asyncio.Event()
    coros: list[Coroutine[Any, Any, Any]] = []

    def waiting() -> Coroutine[Any, Any, Any]:
        coros.append(forever.wait())
        return coros[-1]

    with pytest.raises(ValueError, match="boom"):
        await anyenv.call_and_gather([boom, waiting, waiting, waiting], limit=limit)
    assert [inspect.getcoroutinestate(c) for c in coros] == [inspect.CORO_CLOSED] * 3


@pytest.mark.parametrize("limit", [None, 1])
async def test_call_and_gather_cancelled_before_the_calls_start(limit: int | None):
    """Calls that never start are closed, not reported as never awaited."""
    coros: list[Coroutine[Any, Any, Any]] = []

    def call() -> Coroutine[Any, Any, Any]:
        coros.append(ok())
        return coros[-1]

    task = asyncio.create_task(anyenv.call_and_gather([call, call, call], limit=limit))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert [inspect.getcoroutinestate(c) for c in coros] == [inspect.CORO_CLOSED] * 3


@pytest.mark.parametrize("return_exceptions", [False, True])
async def test_call_and_gather_limit_raises_when_a_call_was_cancelled(return_exceptions: bool):
    """Its result is missing: that is not reported as None."""
    coros: list[Coroutine[Any, Any, Any]] = []

    async def cancelled() -> int:
        raise asyncio.CancelledError

    def waiting() -> Coroutine[Any, Any, Any]:
        coros.append(asyncio.Event().wait())
        return coros[-1]

    calls = [cancelled, waiting, waiting]
    with pytest.raises(asyncio.CancelledError):
        await anyenv.call_and_gather(calls, return_exceptions=return_exceptions, limit=2)
    assert [inspect.getcoroutinestate(c) for c in coros] == [inspect.CORO_CLOSED] * 2


async def test_call_and_gather_limit():
    """At most ``limit`` calls run at once; the results keep the order of the calls."""
    running = peak = 0

    async def call(value: int) -> int:
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        running -= 1
        if value == 3:  # noqa: PLR2004
            raise ValueError("boom")
        return value

    results = await anyenv.call_and_gather(
        [call] * 6, [(i,) for i in range(6)], [{}] * 6, return_exceptions=True, limit=2
    )
    assert peak == 2  # noqa: PLR2004
    assert isinstance(results[3], ValueError)
    assert [r for r in results if isinstance(r, int)] == [0, 1, 2, 4, 5]


async def test_call_and_gather_rejects_a_limit_below_one():
    """A limit of 0 would never start a call."""
    with pytest.raises(ValueError, match="at least 1"):
        await anyenv.call_and_gather([ok], limit=0)


@pytest.mark.parametrize("return_exceptions", [False, True])
async def test_gather_raises_when_an_awaitable_was_cancelled(return_exceptions: bool):
    """Like asyncio.gather, instead of returning None for it."""
    task = asyncio.create_task(asyncio.sleep(9))
    asyncio.get_running_loop().call_soon(task.cancel)
    with pytest.raises(asyncio.CancelledError):
        await anyenv.gather(task, ok(), return_exceptions=return_exceptions)
    with pytest.raises(asyncio.CancelledError):
        await anyenv.call_and_gather([lambda: task, ok], return_exceptions=return_exceptions)
    current = asyncio.current_task()
    assert current
    assert not current.cancelling()
