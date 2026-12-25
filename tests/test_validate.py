"""Tests for validate_json_data."""

import datetime as dt
import enum
from typing import Any, Literal, TypedDict
import uuid

import pytest

from anyenv import load_json, load_toml, validate


class Info(TypedDict):
    """Sample TypedDict."""

    name: str


@pytest.fixture(params=[True, False], ids=["pydantic", "no-pydantic"])
def pydantic_mode(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> bool:
    """Run with and without Pydantic validation."""
    monkeypatch.setattr(validate, "_has_pydantic", request.param)
    return bool(request.param)


def test_typeddict(pydantic_mode: bool) -> None:
    """TypedDicts validate without Pydantic."""
    assert validate.validate_json_data({"name": "x"}, Info) == {"name": "x"}


def test_typeddict_in_dict(pydantic_mode: bool) -> None:
    """TypedDicts nested in generics validate without Pydantic."""
    data = {"a": {"name": "x"}}
    assert validate.validate_json_data(data, dict[str, Info]) == data


def test_typeddict_rejects_non_dict(pydantic_mode: bool) -> None:
    """Non-dict data is rejected for TypedDicts."""
    with pytest.raises(TypeError):
        validate.validate_json_data(["x"], Info)


def test_literal(pydantic_mode: bool) -> None:
    """Typing constructs don't crash without Pydantic."""
    assert validate.validate_json_data("a", Literal["a", "b"]) == "a"  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("data", "return_type", "expected"),
    [
        (3, float, 3.0),
        ([1, 1], set, {1}),
        ([1, 1], tuple, (1, 1)),
        ([3], list[float], [3.0]),
        ([1, 1], set[int], {1}),
    ],
)
def test_json_types_are_converted(
    pydantic_mode: bool, data: object, return_type: type[Any], expected: object
) -> None:
    """JSON has one type for numbers and one for sequences."""
    result = validate.validate_json_data(data, return_type)
    assert result == expected
    assert type(result) is type(expected)
    assert repr(result) == repr(expected)


@pytest.mark.parametrize(
    ("data", "return_type"),
    [
        (True, float),
        ("3", float),
        (10**400, float),
        (3.0, int),
        ([[1]], set),
        ("ab", tuple),
        ({"a": 1}, list),
        ((1,), set),
    ],
)
def test_other_types_are_rejected(
    pydantic_mode: bool, data: object, return_type: type[Any]
) -> None:
    """Nothing else is converted."""
    with pytest.raises(TypeError, match=f"Expected {return_type.__name__}, got"):
        validate.validate_json_data(data, return_type)


class Color(enum.Enum):
    """A color."""

    RED = "red"


def test_strict_models_accept_the_json_form_of_values() -> None:
    """Like `model_validate_json()`: JSON has no dates, enums, UUIDs, tuples and sets."""
    pydantic = pytest.importorskip("pydantic")

    class Event(pydantic.BaseModel, strict=True):  # type: ignore[name-defined,misc]
        day: dt.date
        color: Color
        uid: uuid.UUID
        items: tuple[int, ...]
        count: int = 0

    uid = uuid.UUID(int=1)
    text = f'{{"day": "2026-01-01", "color": "red", "uid": "{uid}", "items": [1, 2]'
    event = Event(day=dt.date(2026, 1, 1), color=Color.RED, uid=uid, items=(1, 2))
    assert load_json(text + "}", return_type=Event) == event
    assert load_json(f"[{text}}}]", return_type=list[Event]) == [event]
    assert load_json(text + "}", return_type=Event | None) == event
    # Still strict, and only what is wrong is reported.
    for return_type in (Event, list[Event], Event | None):
        with pytest.raises(TypeError, match="count") as info:
            load_json(text + ', "count": "1"}', return_type=return_type)
        assert "valid date" not in str(info.value)


def test_strict_models_from_toml_and_python_data() -> None:
    """TOML has dates of its own; data which isn't JSON raises the original error."""
    pydantic = pytest.importorskip("pydantic")

    class Event(pydantic.BaseModel, strict=True):  # type: ignore[name-defined,misc]
        day: dt.date

    assert load_toml("day = 2026-01-01", return_type=Event).day == dt.date(2026, 1, 1)
    with pytest.raises(TypeError, match="day"):
        load_toml('day = "2026-01-01"', return_type=Event)
    with pytest.raises(TypeError, match="valid date"):
        validate.validate_json_data({"day": object()}, Event)
