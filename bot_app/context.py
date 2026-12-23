"""AppContext dependency container stored in application.bot_data['ctx']."""

import asyncio
import logging
import os
import time
from dataclasses import dataclass, field

from telegram.ext import Application

from config import Settings
from storage import VaultDB


@dataclass
class AppContext:
    settings: Settings
    db: VaultDB
    logger: logging.Logger
    app: Application | None = None
    cooldowns: dict[int, float] = field(default_factory=dict)
    user_locks: dict[int, asyncio.Lock] = field(default_factory=dict)

    @property
    def owner_id(self) -> int:
        return int(self.settings.owner_id or 0)

    @property
    def log_group_id(self) -> str:
        return str(os.getenv("LOG_GROUP_ID") or self.settings.log_group_id or "").strip()

    @property
    def file_channel_id(self) -> str:
        return str(os.getenv("FILE_CHANNEL_ID") or self.settings.file_channel_id or "").strip()

    def is_owner(self, user_id: int) -> bool:
        return bool(self.owner_id) and user_id == self.owner_id

    def is_rate_limited(self, user_id: int, cooldown_seconds: float = 1.0) -> bool:
        if self.is_owner(user_id):
            return False
        now = time.monotonic()
        last = self.cooldowns.get(user_id, 0.0)
        if now - last < cooldown_seconds:
            return True
        self.cooldowns[user_id] = now
        if len(self.cooldowns) > 10_000:
            cutoff = now - (cooldown_seconds * 10)
            for k, ts in list(self.cooldowns.items()):
                if ts < cutoff:
                    self.cooldowns.pop(k, None)
        return False

    def get_user_lock(self, uid: int) -> asyncio.Lock:
        lock = self.user_locks.get(uid)
        if lock is None:
            lock = asyncio.Lock()
            self.user_locks[uid] = lock
        if len(self.user_locks) > 10_000:
            for k in list(self.user_locks.keys())[:5000]:
                if not self.user_locks[k].locked():
                    self.user_locks.pop(k, None)
        return lock


def get_ctx(application_or_context) -> AppContext:
    bot_data = getattr(application_or_context, "bot_data", None)
    if bot_data is None:
        bot_data = application_or_context.application.bot_data
    return bot_data["ctx"]
