"""Tests for Signal / BoundSignal."""

import asyncio
import gc
from typing import Any
import weakref

import pytest

from anyenv.signals import Signal


class Model:
    """Has a signal."""

    changed = Signal[int]()


class AsyncHandler:
    """An object whose __call__ is async."""

    def __init__(self) -> None:
        self.calls: list[int] = []

    async def __call__(self, value: int) -> None:
        """Note the value."""
        self.calls.append(value)


@pytest.mark.parametrize("is_async", [False, True])
async def test_callback_may_disconnect_itself(is_async: bool):
    """A one-shot callback doesn't make the next one miss the event."""
    model = Model()
    log: list[tuple[str, int]] = []

    def once(value: int) -> None:
        log.append(("once", value))
        model.changed.disconnect(connected)

    async def once_async(value: int) -> None:
        once(value)

    def other(value: int) -> None:
        log.append(("other", value))

    async def other_async(value: int) -> None:
        other(value)

    connected = once_async if is_async else once
    model.changed.connect(connected)
    model.changed.connect(other_async if is_async else other)
    await model.changed.emit(1)
    await model.changed.emit(2)
    assert log == [("once", 1), ("other", 1), ("other", 2)]


@pytest.mark.parametrize("is_async", [False, True])
async def test_callback_disconnected_during_emit_is_not_called(is_async: bool):
    """A callback may disconnect a later one, also for the event being emitted."""
    model = Model()
    log: list[str] = []

    def later(value: int) -> None:
        log.append("later")

    async def later_async(value: int) -> None:
        later(value)

    connected = later_async if is_async else later

    def first(value: int) -> None:
        log.append("first")
        model.changed.disconnect(connected)

    async def first_async(value: int) -> None:
        first(value)

    model.changed.connect(first_async if is_async else first)
    model.changed.connect(connected)
    await model.changed.emit(1)
    assert log == ["first"]


async def test_object_with_async_call_is_awaited():
    """`emit` and `emit_bg` run the body of an async ``__call__``."""
    model, handler = Model(), AsyncHandler()
    assert model.changed.connect(handler) is handler
    await model.changed.emit(1)
    await asyncio.gather(*model.changed.emit_bg(2))
    assert handler.calls == [1, 2]
    model.changed.disconnect(handler)
    await model.changed.emit(3)
    assert handler.calls == [1, 2]


async def test_coroutine_returned_by_a_sync_callback_is_awaited():
    """A lambda around an async function runs that function."""
    model, handler = Model(), AsyncHandler()
    model.changed.connect(lambda value: handler(value))
    await model.changed.emit(1)
    await asyncio.gather(*model.changed.emit_bg(2))
    assert handler.calls == [1, 2]


async def test_task_returned_by_a_sync_callback_is_not_awaited():
    """`emit` doesn't wait for what a sync callback started on purpose."""
    model = Model()
    release = asyncio.Event()
    tasks: list[asyncio.Task[Any]] = []

    def start(value: int) -> asyncio.Task[Any]:
        tasks.append(asyncio.create_task(release.wait()))
        return tasks[0]

    model.changed.connect(start)
    await model.changed.emit(1)
    assert not tasks[0].done()
    release.set()
    await tasks[0]


async def test_class_with_async_call_is_a_sync_callback():
    """Connecting a class constructs it, whatever its instances' ``__call__`` is."""
    created: list[int] = []

    class Recorder:
        def __init__(self, value: int) -> None:
            created.append(value)

        async def __call__(self, value: int) -> None: ...

    model = Model()
    model.changed.connect(Recorder)
    await model.changed.emit(1)
    assert created == [1]


async def test_emit_bg_tasks_survive_garbage_collection():
    """The tasks are kept until done, also if the caller drops the returned list."""
    model = Model()
    waiting: list[weakref.ref[asyncio.Future[Any]]] = []
    finished = asyncio.Event()

    async def handler(value: int) -> None:
        # A future nothing else references: only the task keeps it (and itself) alive.
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        waiting.append(weakref.ref(future))
        await future
        finished.set()

    model.changed.connect(handler)
    model.changed.emit_bg(1)
    await asyncio.sleep(0)
    gc.collect()
    future = waiting[0]()
    assert future is not None, "the handler's task was garbage-collected"
    future.set_result(None)
    await asyncio.wait_for(finished.wait(), 1)
