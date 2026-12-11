"""ThreadGroup module."""

import asyncio
import concurrent.futures

# Import from the defining module: on Python 3.15, `concurrent.futures` exposes its
# executors as lazy imports, which some import hooks (e.g. PySide6/shiboken) hand
# out unresolved ("cannot create 'lazy_import' instances").
from concurrent.futures.thread import ThreadPoolExecutor
import contextvars
import logging
from typing import TYPE_CHECKING, Any


if TYPE_CHECKING:
    from collections.abc import Callable
    from types import TracebackType


class ThreadGroup[R = Any]:
    """Class that executes functions in parallel, with TaskGroup-like API."""

    def __init__(
        self,
        max_workers: int | None = None,
        raise_exceptions: bool = True,
        preserve_context: bool = False,
    ) -> None:
        """Thread task group that executes functions in parallel.

        Supports both sync and async context managers.

        Args:
            max_workers: Maximum number of worker threads
            raise_exceptions: If True, raises exceptions from tasks
            preserve_context: If True, every task sees the context variables as they
                were when the group was created; if False, every task starts with an
                empty context (also on free-threaded builds, whose new threads
                inherit the caller's context by default).
        """
        self.max_workers = max_workers
        self.raise_exceptions = raise_exceptions
        self.preserve_context = preserve_context
        self._context = contextvars.copy_context() if preserve_context else None
        self.executor = ThreadPoolExecutor(max_workers=self.max_workers)

        self.futures: list[concurrent.futures.Future[R]] = []
        self._results: list[R] = []
        self._exceptions: list[Exception] = []
        self._logger = logging.getLogger(self.__class__.__name__)

    def spawn(
        self, func: Callable[..., R], *args: Any, **kwargs: Any
    ) -> concurrent.futures.Future[R]:
        """Submit a task immediately to the executor.

        Args:
            func: The function to execute
            *args: Positional arguments to pass to the function
            **kwargs: Keyword arguments to pass to the function

        Returns:
            Future object representing the execution of the function
        """
        # each task runs in its own context: changes don't leak between tasks
        context = self._context.copy() if self._context is not None else contextvars.Context()

        def call() -> R:
            return context.run(func, *args, **kwargs)

        future = self.executor.submit(call)
        self.futures.append(future)
        return future

    def __enter__(self) -> ThreadGroup[R]:
        """Enter the context manager."""
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        """Exit the context manager: wait for all tasks and shut the executor down.

        Results are collected in spawn order. On the first failure (with
        ``raise_exceptions``) tasks that haven't started are cancelled, the running
        ones are waited for, then the first failure in spawn order is raised.
        """
        futures, self.futures = self.futures, []
        try:
            done, _ = concurrent.futures.wait(
                futures, return_when=concurrent.futures.FIRST_EXCEPTION
            )
            if self.raise_exceptions and any(
                not f.cancelled() and f.exception() is not None for f in done
            ):
                for future in futures:
                    future.cancel()
            concurrent.futures.wait(futures)
        finally:
            self.executor.shutdown(wait=True)

        first_error: Exception | None = None
        for future in futures:
            if future.cancelled():
                continue
            try:
                self._results.append(future.result())
            except Exception as e:
                self._exceptions.append(e)
                self._logger.exception("Task error")
                first_error = first_error or e
        if first_error is not None and self.raise_exceptions:
            raise first_error

    async def __aenter__(self) -> ThreadGroup[R]:
        """Enter the async context manager."""
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        """Exit the async context manager, waiting without blocking the event loop."""
        await asyncio.to_thread(self.__exit__, exc_type, exc_val, exc_tb)

    def shutdown(self) -> None:
        """Shutdown the executor when done with the ThreadGroup."""
        self.executor.shutdown()

    @property
    def results(self) -> list[R]:
        """List of results from completed tasks."""
        return self._results

    @property
    def exceptions(self) -> list[Exception]:
        """List of exceptions raised by tasks."""
        return self._exceptions


if __name__ == "__main__":
    # Example using context variables
    ctx_var = contextvars.ContextVar("example", default="default")

    def test_with_context() -> str:
        """Test for context preservation."""
        return ctx_var.get()

    # Set a value in the main thread
    ctx_var.set("main thread value")

    # Without context preservation
    with ThreadGroup[str](preserve_context=False) as tg:
        tg.spawn(test_with_context)
    print("Without context:", tg.results)

    # With context preservation
    with ThreadGroup[str](preserve_context=True) as tg:
        tg.spawn(test_with_context)
    print("With context:", tg.results)
