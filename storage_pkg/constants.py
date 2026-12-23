"""Shared storage constants and compact proxy hashing."""

import hashlib

CATEGORIES = [
    "ELITE-RESIDENTIAL",
    "ELITE-MOBILE",
    "ANON-MOBILE",
    "ANON-RESIDENTIAL",
    "ISP-UNVERIFIED",
    "ELITE-DATACENTER",
    "ANON-DATACENTER",
    "LOW-LIVE",
    "TOXIC",
    "BOT-RISK",
    "TRANSPARENT",
    "UNKNOWN",
]

CLEAN_PRIORITY = [
    "ELITE-RESIDENTIAL",
    "ELITE-MOBILE",
    "ANON-MOBILE",
    "ANON-RESIDENTIAL",
    "ISP-UNVERIFIED",
    "ELITE-DATACENTER",
    "ANON-DATACENTER",
    "LOW-LIVE",
]

ALL_PRIORITY = CLEAN_PRIORITY + ["UNKNOWN", "TOXIC", "BOT-RISK", "TRANSPARENT"]


def hash_proxy(proxy: str) -> bytes:
    return hashlib.blake2b(proxy.encode("utf-8", errors="ignore"), digest_size=8).digest()
