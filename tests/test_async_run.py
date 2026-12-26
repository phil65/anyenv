"""Tests for sync and async callables passed to execute."""

import asyncio

import pytest

from anyenv.async_run import execute


@pytest.mark.parametrize("use_thread", [False, True])
async def test_execute_awaits_callable_results(use_thread: bool):
    """Resolve async calls and wrappers once and preserve plain return values."""

    class Increment:
        async def __call__(self, value: int) -> int:
            return value + 1

    expected = 2
    assert await execute(Increment(), 1, use_thread=use_thread) == expected
    assert (
        await execute(lambda: asyncio.sleep(0, result=expected), use_thread=use_thread) == expected
    )
    assert await execute(int, "2", use_thread=use_thread) == expected
