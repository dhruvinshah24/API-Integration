"""PHP framework adapter registry (GenericPhpAdapter, LaravelAdapter, SymfonyAdapter)."""

from app.services.analysis.adapters.base import BasePhpFrameworkAdapter
from app.services.analysis.adapters.generic_php import GenericPhpAdapter
from app.services.analysis.adapters.laravel import LaravelAdapter
from app.services.analysis.adapters.registry import (
    FrameworkAdapterRegistry,
    detect_primary_framework_candidate,
    select_framework_adapter,
)
from app.services.analysis.adapters.symfony import SymfonyAdapter

__all__ = [
    "BasePhpFrameworkAdapter",
    "FrameworkAdapterRegistry",
    "GenericPhpAdapter",
    "LaravelAdapter",
    "SymfonyAdapter",
    "detect_primary_framework_candidate",
    "select_framework_adapter",
]
