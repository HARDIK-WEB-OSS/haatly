import base64
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from hypothesis import given
from hypothesis import strategies as st

from haatly.platform.public import (
    Cursor,
    InvalidCursorError,
    decode_cursor,
    encode_cursor,
    page_of,
)


@given(st.datetimes(timezones=st.just(UTC)), st.uuids())
def test_a_cursor_round_trips(created_at: datetime, identifier: UUID) -> None:
    cursor = Cursor(created_at, identifier)
    assert decode_cursor(encode_cursor(cursor)) == cursor


@pytest.mark.parametrize(
    "text",
    [
        "",
        "x" * 201,
        "!!!!",
        "bm90LWEtY3Vyc29y",
        "MjAyNi0wMS0wMVQwMDowMDowMCswMDowMHxub3QtYS11dWlk",
    ],
)
def test_garbage_is_refused(text: str) -> None:
    with pytest.raises(InvalidCursorError):
        decode_cursor(text)


def test_a_naive_timestamp_is_refused() -> None:
    raw = f"2026-01-01T00:00:00|{uuid4()}".encode()
    text = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    with pytest.raises(InvalidCursorError):
        decode_cursor(text)


def key(value: int) -> Cursor:
    return Cursor(datetime(2026, 1, 1, tzinfo=UTC), UUID(int=value))


def test_a_page_points_at_its_last_item_only_when_more_rows_exist() -> None:
    assert page_of([1, 2, 3], 2, key).next == key(2)
    assert page_of([1, 2, 3], 2, key).items == (1, 2)
    assert page_of([1, 2], 2, key).next is None
    assert page_of([], 2, key).next is None
