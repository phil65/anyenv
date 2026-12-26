"""@method_spawner on objects that don't allow new attributes."""

from dataclasses import dataclass, replace

import pytest

from anyenv import method_spawner


class _Methods:
    __slots__ = ()

    @method_spawner
    async def get(self) -> int:
        return self.value  # type: ignore[attr-defined]

    @method_spawner
    async def items(self):
        yield self.value  # type: ignore[attr-defined]


@dataclass(frozen=True)
class _Frozen(_Methods):
    value: int


@dataclass(frozen=True, slots=True)
class _Slots(_Methods):
    value: int


@pytest.mark.parametrize("cls", [_Frozen, _Slots])
async def test_methods_can_be_called(cls: type[_Frozen | _Slots]):
    """Frozen dataclasses and classes with __slots__ work like others."""
    obj = cls(1)
    other = replace(obj, value=2)
    assert await obj.get() == 1
    assert await other.get() == 2  # noqa: PLR2004
    assert [item async for item in obj.items()] == [1]
    assert await obj.get.task() == 1
    assert obj == cls(1)


def test_sync_calls():
    """sync() works without a cache, too."""
    assert _Slots(1).get.sync() == 1
    assert list(_Slots(1).items.sync()) == [1]


async def test_handlers_of_a_frozen_object():
    """They are kept with the object."""
    seen: list[int] = []
    obj = _Frozen(3)
    obj.get.connect(seen.append)
    await obj.get()
    await _Frozen(4).get()
    assert seen == [3]


def test_handlers_need_a_place():
    """Better an error than handlers that are never called."""
    for method in (_Slots(3).get, _Slots(3).items):
        with pytest.raises(TypeError, match="__slots__"):
            method.connect(print)
        with pytest.raises(TypeError, match="__slots__"):
            method[int].connect(print)
