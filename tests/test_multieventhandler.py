"""Tests for MultiEventHandler debouncing."""

import asyncio
import dataclasses
import gc

import pytest

from anyenv import MultiEventHandler


async def test_superseded_caller_gets_the_result_not_cancelled():
    """A call replaced by a later one resolves with that call's result."""
    calls: list[int] = []

    def handler(x: int) -> int:
        calls.append(x)
        return x * 10

    manager = MultiEventHandler([handler], debounce_delay=0.05)
    first = asyncio.create_task(manager(1))
    await asyncio.sleep(0.01)
    second = asyncio.create_task(manager(2))
    assert await first == [20]
    assert await second == [20]
    assert calls == [2]  # debounced: only the last call ran
    assert not first.cancelled()


async def test_running_round_is_not_cancelled_by_a_new_call():
    """Once its delay is over, a round runs to completion for its callers."""
    started = asyncio.Event()

    async def handler(x: int) -> int:
        started.set()
        await asyncio.sleep(0.05)
        return x

    manager = MultiEventHandler([handler], debounce_delay=0.01)
    first = asyncio.create_task(manager(1))
    await started.wait()
    second = asyncio.create_task(manager(2))
    assert await first == [1]
    assert await second == [2]


async def test_cancelling_a_caller_leaves_the_others():
    """Cancelling one waiting caller doesn't cancel the round."""
    manager = MultiEventHandler([lambda x: x], debounce_delay=0.03)
    first = asyncio.create_task(manager(1))
    await asyncio.sleep(0)
    second = asyncio.create_task(manager(2))
    await asyncio.sleep(0)
    first.cancel()
    assert await second == [2]
    assert first.cancelled()


async def test_handler_error_reaches_every_caller():
    """A failing round raises its error in all of its callers."""

    def handler(x: int) -> int:
        raise ValueError(x)

    manager = MultiEventHandler([handler], debounce_delay=0.02)
    first = asyncio.create_task(manager(1))
    await asyncio.sleep(0)
    second = asyncio.create_task(manager(2))
    for task in (first, second):
        with pytest.raises(ValueError, match="2"):
            await task


async def test_handler_may_remove_itself():
    """In every mode, a one-shot handler doesn't make the next one miss the event."""
    for mode in ("sequential", "parallel", "task"):
        log: list[str] = []

        def once(x: int) -> None:
            log.append("once")  # noqa: B023
            manager.remove_handler(once)  # noqa: B023

        def other(x: int) -> None:
            log.append("other")  # noqa: B023

        manager = MultiEventHandler([once, other])
        result = await manager.call_handlers(mode, 1)
        if mode == "task":
            await asyncio.gather(*result)
        assert log == ["once", "other"], mode


async def test_handler_removed_before_its_turn_is_not_called():
    """Sequential mode: a handler may remove a later one."""
    log: list[str] = []

    def first(x: int) -> str:
        log.append("first")
        manager.remove_handler(later)
        return "first"

    def later(x: int) -> str:
        log.append("later")
        return "later"

    manager = MultiEventHandler([first, later], "sequential")
    assert await manager(1) == ["first"]
    assert log == ["first"]


async def test_handler_task_error_is_logged():
    """Keeping a handler's task does not hide its exception."""
    logged: list[object] = []
    loop = asyncio.get_running_loop()
    loop.set_exception_handler(lambda _loop, context: logged.append(context.get("exception")))

    async def handler(x: int) -> None:
        raise ValueError(x)

    await MultiEventHandler([handler]).call_handlers("task", 1)
    await asyncio.sleep(0)  # the task runs
    await asyncio.sleep(0)  # its done callbacks run
    gc.collect()
    assert [type(e) for e in logged] == [ValueError]


async def test_coroutine_returned_by_a_sync_handler_is_awaited():
    """E.g. a lambda around an async function."""
    saved: list[int] = []

    async def save(value: int) -> str:
        saved.append(value)
        return "saved"

    handlers = MultiEventHandler([lambda value: save(value)])
    assert await handlers(1) == ["saved"]
    (task,) = await handlers.call_handlers("task", value=2)
    assert await task == "saved"
    assert saved == [1, 2]


@dataclasses.dataclass
class Counter:
    """A handler without a hash, which is equal to others with the same count."""

    count: int = 0

    def __call__(self, _value: int) -> None:
        """Count."""
        self.count += 1


async def test_handlers_without_hash():
    """Each one is a handler of its own, and can be removed."""
    first, second = Counter(), Counter()
    handlers = MultiEventHandler([first, second, first])
    await handlers(1)
    assert (first.count, second.count) == (1, 1)
    handlers.remove_handler(second)
    handlers.remove_handler(Counter(1))
    await handlers(1)
    assert (first.count, second.count) == (2, 1)
    handlers.remove_handler(first)
    assert not handlers


async def test_bound_methods_are_added_once_and_can_be_removed():
    """Each access of a method gives another object."""
    calls: list[int] = []
    handlers = MultiEventHandler([calls.append, calls.append])
    await handlers(1)
    assert calls == [1]
    handlers.remove_handler(calls.append)
    assert not handlers
