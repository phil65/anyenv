"""Copies of objects with @method_spawner methods are independent of the original."""

import copy
import pickle

import pytest

from anyenv import function_spawner, method_spawner


class Counter:
    """Has a spawner coroutine and a spawner generator."""

    def __init__(self, value: int) -> None:
        self.value = value

    @method_spawner
    async def get(self) -> int:
        """Return the value."""
        return self.value

    @method_spawner
    async def add(self) -> None:
        """Change the object."""
        self.value += 1

    @method_spawner
    async def items(self):
        """Yield the value."""
        yield self.value


@function_spawner
async def spawner(value: int) -> int:
    """Return the value."""
    return value


@pytest.mark.parametrize(
    "copier",
    [copy.copy, copy.deepcopy, lambda obj: pickle.loads(pickle.dumps(obj))],
    ids=["copy", "deepcopy", "pickle"],
)
async def test_copy_runs_methods_on_itself(copier):
    """The methods used before the copy (their executors are cached) and the others."""
    original = Counter(1)
    seen: list[int] = []
    original.get.connect(seen.append)
    assert await original.get() == 1
    assert [x async for x in original.items()] == [1]

    duplicate = copier(original)
    duplicate.value = 100
    await duplicate.add()  # first used on the copy
    assert await duplicate.get() == 101  # noqa: PLR2004
    assert [x async for x in duplicate.items()] == [101]
    assert original.value == 1
    await original.add()
    assert original.value == 2  # noqa: PLR2004

    # Observers belong to the object they were connected to, and it keeps them.
    assert seen == [1]
    assert duplicate.get.observer_count == 0
    await original.get()
    assert seen == [1, 2]


@pytest.mark.parametrize("copier", [copy.copy, copy.deepcopy])
async def test_executor_itself_can_be_copied(copier):
    """Its ``__getattr__`` doesn't recurse while the copy is still empty."""
    assert await copier(spawner)(3) == 3  # noqa: PLR2004
    bound = copier(Counter(1).get)
    assert await bound() == 1
