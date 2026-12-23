from pathlib import Path
from typing import Optional

from config import DB_FILE
from storage_pkg.auth_repo import AuthRepoMixin
from storage_pkg.constants import ALL_PRIORITY, CATEGORIES, CLEAN_PRIORITY, hash_proxy
from storage_pkg.meta_repo import MetaRepoMixin
from storage_pkg.proxies_repo import ProxiesRepoMixin
from storage_pkg.schema import DBBase


class VaultDB(DBBase, ProxiesRepoMixin, MetaRepoMixin, AuthRepoMixin):
    """Thread-safe SQLite (WAL) store composed from cohesive repository mixins."""


_vault_singleton: Optional[VaultDB] = None


def get_db() -> VaultDB:
    global _vault_singleton
    if _vault_singleton is None:
        _vault_singleton = VaultDB(DB_FILE)
    return _vault_singleton


def reset_db_singleton(db_path: Optional[Path] = None) -> VaultDB:
    global _vault_singleton
    if _vault_singleton is not None:
        _vault_singleton.close()
    _vault_singleton = VaultDB(db_path or DB_FILE)
    return _vault_singleton


__all__ = ["ALL_PRIORITY", "CATEGORIES", "CLEAN_PRIORITY", "VaultDB", "get_db", "hash_proxy", "reset_db_singleton"]
