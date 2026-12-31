"""Assertions and sparse doubles for typed tests."""
from types import SimpleNamespace
from typing import cast


def required[T](value: T | None) -> T:
    """Fail at the missing evidence instead of a subsequent attribute access."""
    assert value is not None
    return value


def sparse[T](cls: type[T], **fields: object) -> T:
    """Supply just the attributes used by a unit under test. Others raise AttributeError."""
    return cast(T, SimpleNamespace(**fields))
