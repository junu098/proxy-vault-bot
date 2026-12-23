"""Backward-compatible facade re-exporting storage_pkg."""

from storage_pkg import (  # noqa: F401
    ALL_PRIORITY,
    CATEGORIES,
    CLEAN_PRIORITY,
    VaultDB,
    get_db,
    hash_proxy,
    reset_db_singleton,
)
