"""Atomic slot lock manager.

Uses Redis SETNX when REDIS_URL is configured, otherwise an in-process
asyncio-based lock store. Both implementations are atomic: two concurrent
callers can never acquire the same key.
"""
import asyncio
import json
import time
from typing import Dict, List, Optional, Tuple

from config import settings


class MemoryLockManager:
    def __init__(self):
        self._locks: Dict[str, Tuple[str, float]] = {}
        self._holds: Dict[str, Tuple[str, float]] = {}
        self._mutex = asyncio.Lock()

    async def acquire(self, key: str, token: str, ttl: int) -> bool:
        async with self._mutex:
            now = time.time()
            existing = self._locks.get(key)
            if existing and existing[1] > now:
                return False
            self._locks[key] = (token, now + ttl)
            return True

    async def release(self, key: str, token: Optional[str] = None) -> bool:
        async with self._mutex:
            existing = self._locks.get(key)
            if not existing:
                return False
            if token and existing[0] != token:
                return False
            del self._locks[key]
            return True

    async def exists(self, key: str) -> bool:
        async with self._mutex:
            existing = self._locks.get(key)
            if existing and existing[1] > time.time():
                return True
            self._locks.pop(key, None)
            return False

    async def set_hold(self, key: str, value: dict, ttl: int):
        async with self._mutex:
            self._holds[key] = (json.dumps(value), time.time() + ttl)

    async def get_hold(self, key: str) -> Optional[dict]:
        async with self._mutex:
            item = self._holds.get(key)
            if not item:
                return None
            raw, exp = item
            if exp <= time.time():
                self._holds.pop(key, None)
                return None
            return json.loads(raw)

    async def delete(self, key: str):
        async with self._mutex:
            self._holds.pop(key, None)
            self._locks.pop(key, None)

    async def scan_holds(self, prefix: str) -> List[Tuple[str, dict]]:
        async with self._mutex:
            now = time.time()
            out = []
            for k in list(self._holds.keys()):
                raw, exp = self._holds[k]
                if exp <= now:
                    self._holds.pop(k, None)
                    continue
                if k.startswith(prefix):
                    out.append((k, json.loads(raw)))
            return out

    async def clear(self):
        async with self._mutex:
            self._locks.clear()
            self._holds.clear()


class RedisLockManager:
    def __init__(self, url: str):
        import redis.asyncio as redis
        self.redis = redis.from_url(url, decode_responses=True)

    async def acquire(self, key: str, token: str, ttl: int) -> bool:
        return bool(await self.redis.set(key, token, nx=True, ex=ttl))

    async def release(self, key: str, token: Optional[str] = None) -> bool:
        if token:
            current = await self.redis.get(key)
            if current != token:
                return False
        return bool(await self.redis.delete(key))

    async def exists(self, key: str) -> bool:
        return bool(await self.redis.exists(key))

    async def set_hold(self, key: str, value: dict, ttl: int):
        await self.redis.setex(key, ttl, json.dumps(value))

    async def get_hold(self, key: str) -> Optional[dict]:
        raw = await self.redis.get(key)
        return json.loads(raw) if raw else None

    async def delete(self, key: str):
        await self.redis.delete(key)

    async def scan_holds(self, prefix: str) -> List[Tuple[str, dict]]:
        out = []
        async for key in self.redis.scan_iter(f"{prefix}*"):
            raw = await self.redis.get(key)
            if raw:
                out.append((key, json.loads(raw)))
        return out

    async def clear(self):
        await self.redis.flushdb()


_manager = None


def get_lock_manager():
    global _manager
    if _manager is None:
        if settings.REDIS_URL:
            try:
                _manager = RedisLockManager(settings.REDIS_URL)
            except Exception:
                _manager = MemoryLockManager()
        else:
            _manager = MemoryLockManager()
    return _manager
