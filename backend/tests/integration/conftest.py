"""Fail before database fixtures run if their isolated target is ambiguous."""

from app.core.config import get_settings
from tests.isolated_database import pin_test_database

pin_test_database(get_settings())
