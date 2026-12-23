"""Shared, persistent request pacing and search caching for media providers."""

import fcntl
import math
import socket
import sqlite3
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import httpx

from app.db import storage_path

from .media import ProductionError
from .storage_files import atomic_json, fingerprint, read_json

# Host-level pacing plus rolling limits for APIs with published request budgets.
_INTERVALS = {"commons.wikimedia.org": 0.6, "upload.wikimedia.org": 0.6}
_LIMITS = {
    "api.pexels.com": ((3600, 200), (30 * 86400, 20_000)),
    "pixabay.com": ((60, 100),),
    "api.openverse.org": ((60, 5), (86400, 100)),
}
_INLINE_WAIT = 2.0
_RETRYABLE = {408, 429, 500, 502, 503, 504}
_LAST_TIMESTAMP = datetime(9999, 12, 31, tzinfo=UTC).timestamp()


class RetryLater(ProductionError):
    def __init__(self, message, retry_at):
        super().__init__(message)
        self.retry_at = retry_at


def _grant(host, *, block_until=None):
    """Reserve a slot under SQLite's writer lock, or return the next available time."""
    path = storage_path("provider_cache", "rate.sqlite3")
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=10)
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "CREATE TABLE IF NOT EXISTS host_state (host TEXT PRIMARY KEY, ready REAL)"
            )
            db.execute("CREATE TABLE IF NOT EXISTS requests (host TEXT, sent REAL)")
            db.execute(
                "CREATE INDEX IF NOT EXISTS request_time ON requests (host, sent)"
            )
            now = time.time()
            row = db.execute(
                "SELECT ready FROM host_state WHERE host=?", (host,)
            ).fetchone()
            ready = max(now, row[0]) if row else now
            if block_until is not None:
                ready = max(ready, block_until)
            else:
                limits = _LIMITS.get(host, ())
                if limits:
                    db.execute(
                        "DELETE FROM requests WHERE host=? AND sent<=?",
                        (host, now - limits[-1][0]),
                    )
                for period, limit in limits:
                    last = db.execute(
                        "SELECT sent FROM requests WHERE host=? AND sent>? "
                        "ORDER BY sent DESC LIMIT 1 OFFSET ?",
                        (host, now - period, limit - 1),
                    ).fetchone()
                    if last:
                        ready = max(ready, last[0] + period)
                if ready == now:
                    if limits:
                        db.execute("INSERT INTO requests VALUES (?, ?)", (host, now))
                    db.execute(
                        "INSERT OR REPLACE INTO host_state VALUES (?, ?)",
                        (host, now + _INTERVALS.get(host, 0.25)),
                    )
                    return None
                return ready
            db.execute("INSERT OR REPLACE INTO host_state VALUES (?, ?)", (host, ready))
            return ready
    finally:
        db.close()


def retry_deadline(headers, now):
    value = headers.get("Retry-After", "").strip()
    if value:
        try:
            seconds = float(value)
            if math.isfinite(seconds) and 0 <= seconds <= _LAST_TIMESTAMP - now:
                return now + seconds
        except ValueError:
            try:
                date = parsedate_to_datetime(value)
                return max(now, date.replace(tzinfo=date.tzinfo or UTC).timestamp())
            except (TypeError, ValueError, OverflowError):
                pass
    reset = headers.get("X-RateLimit-Reset", "").strip()
    try:
        seconds = float(reset)
    except ValueError:
        return None
    if not math.isfinite(seconds) or seconds < 0 or seconds > _LAST_TIMESTAMP:
        return None
    return max(now, seconds if seconds >= 1_000_000_000 else now + seconds)


def request(url, send):
    """Retry idempotent reads without parking a worker during long cooldowns."""
    host = urlsplit(url).hostname
    for attempt in range(3):
        wait_limit = time.time() + _INLINE_WAIT
        while (ready := _grant(host)) is not None:
            delay = ready - time.time()
            if ready > wait_limit:
                raise RetryLater(f"{host} media requests are cooling down", ready)
            if delay > 0:
                time.sleep(delay)
        try:
            result = send()
            if isinstance(result, httpx.Response):
                result.raise_for_status()
                if result.headers.get("X-RateLimit-Remaining") == "0":
                    reset = retry_deadline(result.headers, time.time())
                    if reset is not None:
                        _grant(host, block_until=reset)
            return result
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            if status not in _RETRYABLE:
                raise
            detail = f"HTTP {status} from {host}"
            now = time.time()
            ready = retry_deadline(error.response.headers, now)
            if ready is None:
                ready = now + (30 if status == 429 else 2**attempt)
            if status == 429 or error.response.headers.get("Retry-After"):
                ready = _grant(host, block_until=ready)
        except (httpx.TransportError, TimeoutError, ConnectionError, socket.gaierror):
            detail = f"Media connection failed for {host}"
            ready = time.time() + 2**attempt
        if attempt == 2 or ready - time.time() > _INLINE_WAIT:
            raise RetryLater(detail, ready)
        time.sleep(max(0, ready - time.time()))


def cached_search(provider, key, fetch, *, ttl=86400):
    """Share a successful query response, including empty lists, across workers."""
    digest = key if provider == "pixabay" else fingerprint(key)
    path = storage_path("provider_cache", f"{provider}-{digest}.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    # A fixed set of stripes bounds lock files and coalesces identical cache misses.
    with path.with_name(f".search-{digest[:2]}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            fresh = time.time() - path.stat().st_mtime < ttl
        except FileNotFoundError:
            fresh = False
        cached = read_json(path) if fresh else None
        if isinstance(cached, list):
            return cached
        rows = fetch()
        if not isinstance(rows, list):
            raise ProductionError(f"{provider} returned an invalid search result")
        atomic_json(path, rows)
    prune_expired_searches(path.parent)
    return rows


def prune_expired_searches(directory):
    """Bound expired response files without holding the network or quota locks."""
    with (directory / ".search-prune").open("a+") as marker:
        try:
            fcntl.flock(marker, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        marker.seek(0)
        now = time.time()
        try:
            last = float(marker.read().strip())
        except ValueError:
            last = 0
        if now - last < 3600:
            return
        for path in directory.glob("*.json"):
            prefix, separator, digest = path.stem.rpartition("-")
            if not separator or prefix not in {
                "commons",
                "pexels",
                "pixabay",
                "openverse",
                "archive",
            }:
                continue
            try:
                if now - path.stat().st_mtime < 86400:
                    continue
                with directory.joinpath(f".search-{digest[:2]}.lock").open("a") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    if now - path.stat().st_mtime >= 86400:
                        path.unlink()
            except (FileNotFoundError, BlockingIOError):
                continue
        marker.seek(0)
        marker.truncate()
        marker.write(str(now))
