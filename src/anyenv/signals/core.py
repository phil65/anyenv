"""Core signal classes for type-safe async event handling."""

import asyncio
from collections.abc import Callable, Coroutine
import inspect
from typing import Any, TypeVarTuple, Unpack, overload
from weakref import ref

from anyenv._handlers import call_handler, is_async_callable, keep_until_done


Ts = TypeVarTuple("Ts")

type AsyncCallback[*Ts] = Callable[[Unpack[Ts]], Coroutine[Any, Any, Any]]
type SyncCallback[*Ts] = Callable[[Unpack[Ts]], Any]

# Global registry for auto-registered signals
_global_registry: dict[type, list[BoundSignal]] = {}  # type: ignore[type-arg]


class BoundSignal[*Ts]:
    """Instance-bound signal holding connections."""

    __slots__ = ("_async_callbacks", "_sync_callbacks")

    def __init__(self) -> None:
        self._async_callbacks: list[AsyncCallback[*Ts]] = []
        self._sync_callbacks: list[SyncCallback[*Ts]] = []

    @overload
    def connect(self, callback: AsyncCallback[*Ts]) -> AsyncCallback[*Ts]: ...

    @overload
    def connect(self, callback: SyncCallback[*Ts]) -> SyncCallback[*Ts]: ...

    def connect(
        self, callback: AsyncCallback[*Ts] | SyncCallback[*Ts]
    ) -> AsyncCallback[*Ts] | SyncCallback[*Ts]:
        """Connect callback. Can be used as decorator. Auto-detects sync/async."""
        if is_async_callable(callback):
            self._async_callbacks.append(callback)
        else:
            self._sync_callbacks.append(callback)
        return callback

    def disconnect(self, callback: AsyncCallback[*Ts] | SyncCallback[*Ts]) -> None:
        """Remove callback."""
        try:
            self._async_callbacks.remove(callback)
        except ValueError:
            self._sync_callbacks.remove(callback)

    async def emit(self, *args: *Ts) -> None:
        """Emit signal, call all handlers sequentially."""
        # Copies: a callback may disconnect itself or others while it runs. Those that were
        # disconnected before their turn are not called any more.
        for callback in tuple(self._sync_callbacks):
            if callback in self._sync_callbacks:
                await call_handler(callback, *args)
        for callback in tuple(self._async_callbacks):
            if callback in self._async_callbacks:
                await callback(*args)

    def emit_bg(self, *args: *Ts) -> list[asyncio.Task[Any]]:
        """Emit signal, create tasks for all handlers (fire-and-forget)."""
        tasks = [asyncio.create_task(_call_in_thread(cb, *args)) for cb in self._sync_callbacks]
        tasks.extend(asyncio.create_task(cb(*args)) for cb in self._async_callbacks)
        return [keep_until_done(task) for task in tasks]


async def _call_in_thread(callback: Callable[..., Any], *args: Any) -> Any:
    """Call a sync callback in a thread; a coroutine it returns is awaited here."""
    result = await asyncio.to_thread(callback, *args)
    return await result if inspect.iscoroutine(result) else result


class _SignalStore(dict["Signal[*tuple[Any, ...]]", BoundSignal[*tuple[Any, ...]]]):
    """The bound signals of one object (its ``owner``), kept in the object's ``__dict__``."""

    __slots__ = ("owner",)

    def __init__(self, owner: object = None) -> None:
        # Weak: a store that is never connected to anything makes no reference cycle.
        self.owner = ref(owner) if owner is not None else None

    def __reduce__(self) -> tuple[type[_SignalStore], tuple[()]]:
        # A deep-copied or unpickled object starts without connections.
        return _SignalStore, ()


_STORE = "_anyenv_signals"


class Signal[*Ts]:
    """Descriptor: define at class level, get BoundSignal per instance.

    The connections live on the instance, so an object whose handlers refer back to it
    is an ordinary reference cycle for the garbage collector.

    Example:
        class MyClass:
            changed = Signal[str]()
    """

    __slots__ = ("_bound_signals", "_name", "_weak_refs")

    def __init__(self) -> None:
        self._name: str = ""
        # Only for objects without a __dict__ (classes with __slots__).
        self._bound_signals: dict[int, BoundSignal[*Ts]] = {}
        self._weak_refs: dict[int, ref[object]] = {}

    def __set_name__(self, owner: type, name: str) -> None:
        self._name = name

    def __get__(self, obj: object | None, owner: type | None = None) -> BoundSignal[*Ts]:
        if obj is None:
            # Class-level access - return a dummy for introspection
            return BoundSignal()
        attributes = getattr(obj, "__dict__", None)
        if not isinstance(attributes, dict):
            return self._get_slotted(obj)
        store = attributes.get(_STORE)
        if store is None or store.owner is None or store.owner() is not obj:
            # None yet, or one that copy.copy() took over from another object.
            new = _SignalStore(obj)
            if store is None:
                store = attributes.setdefault(_STORE, new)  # two threads: the first one wins
            else:
                store = attributes[_STORE] = new
        # setdefault: if two threads get here, both use the one stored first.
        return store.get(self) or store.setdefault(self, BoundSignal[*Ts]())

    def _get_slotted(self, obj: object) -> BoundSignal[*Ts]:
        obj_id = id(obj)
        if obj_id not in self._bound_signals:
            # Set up cleanup callback when obj is garbage collected.
            # Create the weakref before storing anything so objects without
            # __weakref__ raise TypeError without leaking a BoundSignal.
            def cleanup(_: object) -> None:
                self._bound_signals.pop(obj_id, None)
                self._weak_refs.pop(obj_id, None)

            weak_ref = ref(obj, cleanup)

            # setdefault: if two threads get here, both use the one stored first.
            new = BoundSignal[*Ts]()
            if self._bound_signals.setdefault(obj_id, new) is not new:
                return self._bound_signals[obj_id]

            # Store the weak reference to keep it alive
            self._weak_refs[obj_id] = weak_ref
        return self._bound_signals[obj_id]


def create_signal[E](event_type: type[E]) -> Signal[*tuple[E]]:
    """Create a signal and auto-register it globally.

    Args:
        event_type: The event type for this signal.

    Returns:
        A new Signal instance configured for the event type.

    Example:
        ```python
        class User: ...
        class FileEvent: ...

        type AppEvents = User | FileEvent

        def create_app_signal[E: AppEvents](event_type: type[E]) -> Signal[*tuple[E]]:
            return create_signal(event_type)

        # Usage with type constraint
        user_signal = create_app_signal(User)  # ✅ OK
        invalid = create_app_signal(dict)      # ❌ Type error
        ```
    """
    signal = Signal[*tuple[E]]()

    # Auto-register with global registry
    if event_type not in _global_registry:
        _global_registry[event_type] = []

    # Note: We can't easily register the Signal descriptor itself,
    # but we could register a factory or metadata here

    return signal


def get_global_signals(event_type: type) -> list[BoundSignal]:  # type: ignore[type-arg]
    """Get all globally registered signals for an event type.

    Args:
        event_type: The event type to look up.

    Returns:
        List of bound signals registered for this event type.
    """
    return _global_registry.get(event_type, [])


def clear_global_registry() -> None:
    """Clear the global signal registry (useful for testing)."""
    _global_registry.clear()
