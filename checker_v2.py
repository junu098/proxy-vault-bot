"""Backward-compatible facade re-exporting checker_pkg."""

from checker_pkg import (  # noqa: F401
    GEOIP_DIR,
    _connector_url,
    _effective_proto,
    _ip_of,
    _label_from,
    _lookup_mmdb_sync,
    _run_go_stream,
    _safe_gunzip,
    _valid_ip_str,
    check_bulk_async,
    check_stream_async,
    check_vault_async,
    classify_batch_async,
    enrich_ips_bulk_async,
    ensure_mmdb_readers,
    find_go_checker_bin,
    lookup_country_code_sync,
    normalize_proxy_url,
    proxy_proto,
)
