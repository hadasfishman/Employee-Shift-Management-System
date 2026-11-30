"""Unit tests for pure time-parsing and shift-overlap helper functions in app.py.

Demonstrates:
- Basic pytest discovery (test_*.py / test_* functions) and plain `assert`
- @pytest.mark.parametrize for data-driven boundary testing
- pytest.raises for negative/exception testing

Run just this file:
    pytest test_time_helpers.py -v --tb=short
"""

from datetime import time
import pytest
from app import (
    parse_time,
    is_overlapping,
    is_overnight_shift,
    shift_duration_minutes,
    _extract_day_number,
)


def test_parse_time_valid():
    """Happy path: valid 'HH:MM' string parses to the expected datetime.time."""
    # Use `pytest -v -s` to see print() output live during test execution
    print("parsed 08:30 successfully")
    assert parse_time("08:30") == time(8, 30)


# @pytest.mark.parametrize runs this single function once per tuple (5 separate test cases)
@pytest.mark.parametrize("s1, e1, s2, e2, expected", [
    ("08:00", "16:00", "12:00", "20:00", True),   # partial day overlap
    ("08:00", "16:00", "16:00", "22:00", False),  # boundary: back-to-back day shifts (no overlap)
    ("08:00", "12:00", "14:00", "18:00", False),  # completely separate shifts
    ("22:00", "06:00", "00:00", "04:00", True),   # overnight shift overlapping midnight
    ("22:00", "06:00", "06:00", "14:00", False),  # boundary: back-to-back night -> morning (no overlap)
])
def test_is_overlapping_cases(s1, e1, s2, e2, expected):
    """Verify shift overlap logic across daytime, overnight, and boundary cases."""
    # Use `is` (not `==`) to strictly verify a boolean return value
    assert is_overlapping(s1, e1, s2, e2) is expected


@pytest.mark.parametrize("bad_time", ["25:00", "not-a-time", "", "08:99"])
def test_parse_time_invalid(bad_time):
    """Negative test: malformed or out-of-range time strings must raise ValueError."""
    with pytest.raises(ValueError):
        parse_time(bad_time)


@pytest.mark.parametrize("start, end, expected_minutes", [
    ("08:00", "16:00", 8 * 60),    # standard 8h daytime shift
    ("20:00", "08:00", 12 * 60),   # standard 12h overnight shift
    ("08:00", "00:00", 16 * 60),   # boundary: max allowed 16h shift
    ("16:00", "15:00", 23 * 60),   # invalid 23h wrap-around shift
    ("08:00", "08:00", 0),         # zero-length / identical start & end
])
def test_shift_duration_minutes(start, end, expected_minutes):
    """Verify shift duration calculation for daytime, overnight, boundary, and zero-length shifts."""
    assert shift_duration_minutes(start, end) == expected_minutes


@pytest.mark.parametrize("start, end, expected", [
    ("20:00", "08:00", True),    # standard overnight
    ("08:00", "20:00", False),   # standard daytime
    ("00:00", "08:00", False),   # starts at midnight (same day)
    ("23:59", "00:00", True),    # crosses midnight by 1 minute
    ("08:00", "08:00", False),   # identical start and end
])
def test_is_overnight_shift(start, end, expected):
    """FR4 unit test: overnight shift detection depends strictly on end < start."""
    assert is_overnight_shift(start, end) is expected


@pytest.mark.parametrize("day_name, expected", [
    ("יום 7", 7),
    ("Day 14", 14),
    ("", 0),
    (None, 0),
    ("Sunday", 0),
])
def test_extract_day_number(day_name, expected):
    """FR5 unit test: extract numeric day index safely from Hebrew, English, or empty strings."""
    assert _extract_day_number(day_name) == expected


