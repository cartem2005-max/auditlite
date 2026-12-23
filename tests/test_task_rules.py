from datetime import datetime

import pytest

from app.task_rules import CLOSED, OPEN, REVIEW, TaskError, accept, due, overdue, reopen, submit

NOON = datetime(2026, 12, 23, 12)


def test_deadlines():
    assert due(NOON, expired_product=True, critical=True) == datetime(2026, 12, 23, 20)
    assert due(NOON.replace(hour=21), expired_product=True, critical=True) == datetime(2026, 12, 23, 22)
    assert due(NOON, expired_product=False, critical=True) == datetime(2026, 12, 24, 20)
    assert due(NOON, expired_product=False, critical=False) == datetime(2026, 12, 26, 20)


def test_photo_then_manager_accepts():
    with pytest.raises(TaskError):
        submit(OPEN, 0)
    assert submit(OPEN, 1) == REVIEW
    with pytest.raises(TaskError):
        submit(REVIEW, 1)
    with pytest.raises(TaskError):
        accept(OPEN)
    assert accept(REVIEW) == CLOSED


def test_reopen_needs_a_reason():
    with pytest.raises(TaskError):
        reopen(REVIEW, "  ")
    with pytest.raises(TaskError):
        reopen(OPEN, "переделать")
    assert reopen(REVIEW, "не видно полку") == reopen(CLOSED, "не видно полку") == OPEN


def test_overdue_is_counted():
    assert overdue(OPEN, NOON, NOON.replace(minute=1))
    assert not overdue(OPEN, NOON, NOON)
    assert not overdue(REVIEW, NOON, NOON.replace(hour=23))
    assert not overdue(CLOSED, NOON, NOON.replace(hour=23))
