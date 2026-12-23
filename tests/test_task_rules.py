from datetime import datetime

import pytest

from app.task_rules import CLOSED, OPEN, TaskError, close, due, overdue, reopen

NOON = datetime(2026, 12, 23, 12)


def test_deadlines():
    assert due(NOON, expired_product=True, critical=True) == datetime(2026, 12, 23, 20)
    assert due(NOON.replace(hour=21), expired_product=True, critical=True) == datetime(2026, 12, 23, 22)
    assert due(NOON, expired_product=False, critical=True) == datetime(2026, 12, 24, 20)
    assert due(NOON, expired_product=False, critical=False) == datetime(2026, 12, 26, 20)


def test_close_only_with_a_photo():
    with pytest.raises(TaskError):
        close(OPEN, 0)
    assert close(OPEN, 1) == CLOSED
    with pytest.raises(TaskError):
        close(CLOSED, 1)


def test_reopen_needs_a_reason():
    with pytest.raises(TaskError):
        reopen(CLOSED, "  ")
    with pytest.raises(TaskError):
        reopen(OPEN, "переделать")
    assert reopen(CLOSED, "не видно полку") == OPEN


def test_overdue_is_counted():
    assert overdue(OPEN, NOON, NOON.replace(minute=1))
    assert not overdue(OPEN, NOON, NOON)
    assert not overdue(CLOSED, NOON, NOON.replace(hour=23))
