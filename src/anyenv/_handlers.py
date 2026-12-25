"""Helpers shared by the event-handler implementations (signals, executors)."""

import asyncio
import inspect
from typing import TYPE_CHECKING, Any


if TYPE_CHECKING:
    from collections.abc import Callable


# asyncio keeps only weak references to tasks: running handler tasks live here.
_handler_tasks: set[asyncio.Task[Any]] = set()


def keep_until_done[TaskT: asyncio.Task[Any]](task: TaskT) -> TaskT:
    """Hold a reference to a handler's task while it runs.

    An exception nobody retrieves is still logged by asyncio.
    """
    _handler_tasks.add(task)
    task.add_done_callback(_handler_tasks.discard)
    return task


def is_async_callable(handler: Callable[..., Any]) -> bool:
    """Whether a handler is an async function or an object with an async ``__call__``."""
    # The type's __call__ is the one a call uses (a class as handler is sync: it's constructed).
    return inspect.iscoroutinefunction(handler) or (
        callable(handler) and inspect.iscoroutinefunction(type(handler).__call__)
    )


def is_same_handler(handler: Callable[..., Any], other: Callable[..., Any]) -> bool:
    """Whether a handler is the one that was connected.

    Each access of `obj.method` gives another, equal object. Objects without a hash are
    mutable: two of them are different handlers, also while they are equal.
    """
    if handler is other:
        return True
    try:
        hash(handler)
    except TypeError:
        return False
    return bool(handler == other)


async def call_handler(handler: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Call a sync or async handler, awaiting the coroutine a sync one may return.

    Other awaitables returned by a sync handler (e.g. a task it started) are not awaited.
    """
    result = handler(*args, **kwargs)
    if is_async_callable(handler) or inspect.iscoroutine(result):
        return await result
    return result
