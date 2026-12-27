"""Tests for Signal / BoundSignal."""

import asyncio
import copy
import dataclasses
import gc
import pickle
from typing import TYPE_CHECKING, Any
import weakref

import pytest

from anyenv.signals import Signal


if TYPE_CHECKING:
    from collections.abc import Callable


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


@dataclasses.dataclass(frozen=True)
class FrozenModel:
    """Has a signal, but no attributes can be set."""

    value: int = 1
    changed = Signal[int]()


class SlottedModel:
    """Has a signal, but no ``__dict__``."""

    __slots__ = ("__weakref__", "calls")
    changed = Signal[int]()

    def __init__(self) -> None:
        self.calls: list[int] = []


class SelfConnected:
    """Handles its own signal."""

    changed = Signal[int]()

    def __init__(self) -> None:
        self.calls: list[int] = []
        self.changed.connect(self.on_changed)

    def on_changed(self, value: int) -> None:
        """Note the value."""
        self.calls.append(value)


async def test_objects_whose_handlers_refer_back_are_freed():
    """The handlers live as long as the object, not the other way round."""
    model = SelfConnected()
    await model.changed.emit(1)
    assert model.calls == [1]
    first, second = Model(), Model()
    first.other = second  # type: ignore[attr-defined]  # ty: ignore[unresolved-attribute]
    second.changed.connect(lambda _value, first=first: None)
    refs = [weakref.ref(obj) for obj in (model, first, second)]
    del model, first, second
    gc.collect()
    assert [ref() for ref in refs] == [None] * 3


@pytest.mark.parametrize("cls", [Model, FrozenModel, SlottedModel])
async def test_connections_belong_to_one_object(cls: type[Any]):
    """Each object has connections of its own."""
    first, second = cls(), cls()
    calls: list[int] = []
    first.changed.connect(calls.append)
    assert first.changed is first.changed
    await first.changed.emit(1)
    await second.changed.emit(2)
    assert calls == [1]


@pytest.mark.parametrize(
    "duplicate", [copy.copy, copy.deepcopy, lambda obj: pickle.loads(pickle.dumps(obj))]
)
async def test_copied_objects_have_no_connections(duplicate: Callable[[Any], Any]):
    """A copy doesn't share the connections, and changes nothing for the original."""
    original = SelfConnected()
    copied = duplicate(original)
    copied.calls = []
    await copied.changed.emit(1)
    assert copied.calls == original.calls == []
    copied.changed.connect(copied.on_changed)
    await copied.changed.emit(2)
    await original.changed.emit(3)
    assert (copied.calls, original.calls) == ([2], [3])


def test_frozen_dataclasses_with_connections_stay_equal():
    """The connections are no field."""
    connected = FrozenModel()
    connected.changed.connect(print)
    assert connected == FrozenModel()
    assert dataclasses.asdict(connected) == {"value": 1}


def test_slotted_without_weakref_does_not_leak_bound_signal():
    """Failed weakref creation leaves no leaked BoundSignal in the descriptor."""

    class SlottedNoWeakref:
        __slots__ = ("x",)
        changed = Signal[int]()

    obj = SlottedNoWeakref()
    descriptor = SlottedNoWeakref.__dict__["changed"]

    with pytest.raises(TypeError, match="weak reference"):
        _ = obj.changed

    assert descriptor._bound_signals == {}  # noqa: SLF001
    assert descriptor._weak_refs == {}  # noqa: SLF001

    with pytest.raises(TypeError, match="weak reference"):
        _ = obj.changed

    assert descriptor._bound_signals == {}  # noqa: SLF001
    assert descriptor._weak_refs == {}  # noqa: SLF001
