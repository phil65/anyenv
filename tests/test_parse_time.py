"""Tests for parse_time_period()."""

from datetime import timedelta

import pytest

from anyenv.http.session import parse_ttl
from anyenv.parse_time import parse_time_period


@pytest.mark.parametrize(
    ("period", "expected"),
    [
        ("0s", timedelta(0)),
        ("5m", timedelta(minutes=5)),
        ("+5m", timedelta(minutes=5)),
        ("-5m", timedelta(minutes=-5)),
        ("1.5h", timedelta(hours=1.5)),
        ("1w 2d 3h 4m 5s", timedelta(weeks=1, days=2, hours=3, minutes=4, seconds=5)),
        ("1h, 30m", timedelta(hours=1, minutes=30)),
    ],
)
def test_parse_time_period_valid(period: str, expected: timedelta) -> None:
    """Valid time period strings resolve to the expected timedelta."""
    assert parse_time_period(period) == expected


@pytest.mark.parametrize("period", ["", "   ", "+", "-", " + ", " - ", "|", "|5m", "invalid"])
def test_parse_time_period_rejects_invalid(period: str) -> None:
    """Empty strings, bare signs, leading pipes, and unknown formats raise ValueError."""
    with pytest.raises(ValueError, match="Unsupported time format"):
        parse_time_period(period)


@pytest.mark.parametrize("ttl", ["", "   ", "+", "-", "|", "|5m"])
def test_parse_ttl_rejects_invalid(ttl: str) -> None:
    """parse_ttl propagates ValueError for empty or malformed period strings."""
    with pytest.raises(ValueError, match="Unsupported time format"):
        parse_ttl(ttl)
