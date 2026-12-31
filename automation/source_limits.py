#!/usr/bin/env python3
"""Per-source request pacing, retry, cooldown and circuit breaking.

Used by the full source backfill workflow (automation/source_backfill.py).
The gate is intentionally optional in the existing collectors: when no gate is
installed they keep their previous behavior (Airing refresh, collaboration
sync, app local refresh).
"""
from __future__ import annotations

import contextlib
import random
import socket
import threading
import time
import urllib.error
import urllib.request

UA = "AnifinMetadata/1.0 (+https://github.com/zccrs/anifin-meta)"

# Conservative pacing: at most one in-flight request per host and a minimum
# gap between requests.  See docs/full-source-backfill.md §3.4.
DEFAULT_MIN_INTERVALS = {
    "mikan_cn": 2.0,
    "dmhy": 2.0,
    "nyaa": 2.0,
    "acg_rip": 2.0,
    "anime_garden": 1.5,
    "anibt": 2.0,
    # Bilibili risk-controls aggressively (v_voucher after a few calls);
    # 8s minimum gap with 0-20% jitter stays well below that threshold.
    "bilibili": 8.0,
}
# Per-source, per-run request budget.  When a source exhausts its budget the
# rest of the run skips requests to it (deferred, not an error); the budget
# resets on the next run.  See docs/full-source-backfill.md §3.4.
# Sized for convergence: 12 runs/day * 30-day cycle = 360 runs; worst case
# ~30 requests/work * 4330 works = ~130k requests, so 400/run leaves headroom
# (144k capacity) within CYCLE_MAX_AGE while pacing stays ~53 min at 8s+20%.
DEFAULT_RUN_BUDGETS = {
    "bilibili": 400,
}
RATE_LIMIT_CODES = (429, 500, 502, 503, 504)
BLOCKED_CODES = (401, 403)


class SourceError(RuntimeError):
    """A request-level source failure with optional HTTP status/cooldown."""

    def __init__(self, site, message, status=None, retry_after=None,
                 fatal=True, blocked=False):
        self.site = str(site or "")
        self.message = str(message or "")
        self.status = status
        self.retry_after = retry_after
        self.fatal = bool(fatal)
        self.blocked = bool(blocked)
        super().__init__(f"{self.site}: {self.message}")

    def __str__(self):
        return f"{self.site}: {self.message}"


def _retry_after_seconds(exc):
    try:
        value = exc.headers.get("Retry-After") if exc.headers else None
    except Exception:                                      # noqa: BLE001
        value = None
    if not value:
        return None
    try:
        return max(0.0, float(str(value).strip()))
    except (TypeError, ValueError):
        return None


class RequestGate:
    """Thread-safe per-source request scheduler and health tracker."""

    def __init__(self, min_intervals=None, jitter=0.2, max_retries=2,
                 backoff=(5.0, 15.0, 45.0), cooldowns=None,
                 dead_threshold=3, blocked_cooldown=1800.0,
                 rate_limit_cooldown=600.0, run_budgets=None,
                 now_fn=time.time, clock=time.monotonic, sleep=time.sleep,
                 rng=None):
        self.min_intervals = dict(DEFAULT_MIN_INTERVALS)
        if min_intervals:
            self.min_intervals.update({str(k): float(v) for k, v in min_intervals.items()})
        self.run_budgets = dict(DEFAULT_RUN_BUDGETS)
        if run_budgets:
            self.run_budgets.update({str(k): int(v) for k, v in run_budgets.items()})
        self.jitter = max(0.0, float(jitter))
        self.max_retries = max(0, int(max_retries))
        self.backoff = tuple(float(x) for x in (backoff or ()))
        self.dead_threshold = max(1, int(dead_threshold))
        self.blocked_cooldown = float(blocked_cooldown)
        self.rate_limit_cooldown = float(rate_limit_cooldown)
        self.now_fn = now_fn
        self.clock = clock
        self.sleep = sleep
        self._rng = rng or random.Random()

        self.cooldowns = {}
        for site, until in (cooldowns or {}).items():
            try:
                value = float(until or 0)
            except (TypeError, ValueError):
                value = 0.0
            if value > 0:
                self.cooldowns[str(site)] = value

        self._meta_lock = threading.Lock()
        self._site_locks = {}
        self._next_allowed = {}
        self._fatal = {}
        self._dead = set()
        self._stats = {}
        # Per-thread site leases: a work admitted before the budget was
        # exhausted is allowed to finish its own request sequence.
        self._local = threading.local()

    # ---------------- stats / health ----------------
    def _stat(self, site):
        with self._meta_lock:
            row = self._stats.get(site)
            if row is None:
                row = {
                    "requests": 0, "ok": 0, "empty": 0, "errors": 0,
                    "rate_limited": 0, "disabled": False,
                    "skipped_cooldown": 0, "skipped_dead": 0,
                    "skipped_budget": 0,
                }
                self._stats[site] = row
            return row

    def _bump(self, site, key, amount=1):
        with self._meta_lock:
            row = self._stats.get(site)
            if row is None:
                row = {
                    "requests": 0, "ok": 0, "empty": 0, "errors": 0,
                    "rate_limited": 0, "disabled": False,
                    "skipped_cooldown": 0, "skipped_dead": 0,
                    "skipped_budget": 0,
                }
                self._stats[site] = row
            row[key] = row.get(key, 0) + amount

    def _site_lock(self, site):
        with self._meta_lock:
            lock = self._site_locks.get(site)
            if lock is None:
                lock = threading.Lock()
                self._site_locks[site] = lock
            return lock

    def cooldown_until(self, site):
        with self._meta_lock:
            return float(self.cooldowns.get(site) or 0)

    def _in_cooldown(self, site):
        until = self.cooldown_until(site)
        return until > 0 and self.now_fn() < until

    def _budget_leased(self, site):
        return site in getattr(self._local, "leased", ())

    def budget_exhausted(self, site):
        if self._budget_leased(site):
            return False
        budget = self.run_budgets.get(site)
        if budget is None or budget <= 0:
            return budget is not None
        with self._meta_lock:
            row = self._stats.get(site)
            used = int(row.get("requests") or 0) if row else 0
        return used >= budget

    @contextlib.contextmanager
    def budget_lease(self, site):
        """Let one admitted work finish even if it crosses the run budget."""
        leased = getattr(self._local, "leased", None)
        if leased is None:
            leased = set()
            self._local.leased = leased
        added = site not in leased
        if added:
            leased.add(site)
        try:
            yield
        finally:
            if added:
                leased.discard(site)

    def is_dead(self, site):
        with self._meta_lock:
            dead = site in self._dead
        return dead or self._in_cooldown(site) or self.budget_exhausted(site)

    def skip_reason(self, site):
        with self._meta_lock:
            dead = site in self._dead
        if dead:
            return "skipped_dead_host"
        if self._in_cooldown(site):
            return "skipped_cooldown"
        if self.budget_exhausted(site):
            return "skipped_budget"
        return ""

    def _bump_skip(self, site, reason):
        if reason == "skipped_cooldown":
            self._bump(site, "skipped_cooldown")
        elif reason == "skipped_budget":
            self._bump(site, "skipped_budget")
        else:
            self._bump(site, "skipped_dead")

    def note_skip(self, site, reason):
        """Record a top-level skip (caller short-circuited before fetch)."""
        self._bump_skip(str(site or ""), str(reason or "skipped_dead_host"))

    def record_ok(self, site):
        with self._meta_lock:
            self._fatal.pop(site, None)

    def record_fatal(self, site):
        with self._meta_lock:
            count = self._fatal.get(site, 0) + 1
            self._fatal[site] = count
            if count >= self.dead_threshold:
                self._dead.add(site)
                self.cooldowns[site] = self.now_fn() + self.blocked_cooldown
                row = self._stats.get(site)
                if row is not None:
                    row["disabled"] = True

    def record_error(self, site):
        self._bump(site, "errors")

    def record_empty(self, site):
        self._bump(site, "empty")

    def note_blocked(self, site, cooldown=None):
        delay = self.blocked_cooldown if cooldown is None else float(cooldown)
        with self._meta_lock:
            self.cooldowns[site] = self.now_fn() + delay
            row = self._stats.get(site)
            if row is not None:
                row["disabled"] = True

    def set_cooldown(self, site, until):
        with self._meta_lock:
            try:
                value = float(until or 0)
            except (TypeError, ValueError):
                value = 0.0
            if value > 0:
                self.cooldowns[site] = value
            else:
                self.cooldowns.pop(site, None)

    def snapshot(self):
        with self._meta_lock:
            stats = {site: dict(row) for site, row in self._stats.items()}
            cooldowns = dict(self.cooldowns)
        return stats, cooldowns

    # ---------------- pacing / fetching ----------------
    def _wait_turn(self, site):
        interval = self.min_intervals.get(site, 2.0)
        now = self.clock()
        with self._meta_lock:
            next_at = float(self._next_allowed.get(site) or 0.0)
        wait = next_at - now
        if wait > 0:
            self.sleep(wait)
            now = self.clock()
        jitter = self._rng.uniform(0.0, self.jitter) if self.jitter else 0.0
        with self._meta_lock:
            self._next_allowed[site] = now + interval * (1.0 + jitter)

    def fetch(self, site, url, headers=None, timeout=20):
        site = str(site or "")
        if self.is_dead(site):
            reason = self.skip_reason(site) or "skipped_dead_host"
            self._bump_skip(site, reason)
            raise SourceError(site, reason, fatal=False)
        hdr = {"User-Agent": UA, "Accept": "*/*"}
        if headers:
            hdr.update(headers)
        lock = self._site_lock(site)
        with lock:
            attempt = 0
            while True:
                if self.is_dead(site):
                    reason = self.skip_reason(site) or "skipped_dead_host"
                    self._bump_skip(site, reason)
                    raise SourceError(site, reason, fatal=False)
                self._wait_turn(site)
                self._bump(site, "requests")
                req = urllib.request.Request(url, headers=hdr)
                try:
                    with urllib.request.urlopen(req, timeout=timeout) as resp:
                        data = resp.read(8_000_001)
                    if len(data) > 8_000_000:
                        raise SourceError(site, "response too large", fatal=True)
                    self._bump(site, "ok")
                    return data
                except SourceError:
                    self._bump(site, "errors")
                    raise
                except urllib.error.HTTPError as exc:
                    code = int(exc.code or 0)
                    self._bump(site, "errors")
                    if code == 429:
                        self._bump(site, "rate_limited")
                    retry_after = _retry_after_seconds(exc)
                    if code in RATE_LIMIT_CODES and attempt < self.max_retries:
                        if retry_after is not None:
                            delay = retry_after
                        else:
                            idx = min(attempt, len(self.backoff) - 1) if self.backoff else 0
                            delay = self.backoff[idx] if self.backoff else 5.0
                        jitter = self._rng.uniform(0.0, self.jitter) if self.jitter else 0.0
                        self.sleep(delay * (1.0 + jitter))
                        attempt += 1
                        continue
                    if code in RATE_LIMIT_CODES:
                        self.set_cooldown(site, self.now_fn() + self.rate_limit_cooldown)
                        raise SourceError(site, f"HTTP {code}", status=code,
                                          retry_after=retry_after, fatal=True)
                    if code in BLOCKED_CODES:
                        self.note_blocked(site, self.blocked_cooldown)
                        raise SourceError(site, f"HTTP {code}", status=code,
                                          fatal=True, blocked=True)
                    raise SourceError(site, f"HTTP {code}", status=code,
                                      fatal=False)
                except (TimeoutError, socket.timeout, urllib.error.URLError, OSError) as exc:
                    self._bump(site, "errors")
                    name = type(exc).__name__
                    if isinstance(exc, urllib.error.URLError) and exc.reason:
                        name = type(exc).__name__
                    raise SourceError(site, name, fatal=True)
                except Exception as exc:                  # noqa: BLE001
                    self._bump(site, "errors")
                    raise SourceError(site, f"{type(exc).__name__}: {str(exc)[:60]}",
                                      fatal=True)

    def request(self, site, fn):
        """Run an arbitrary request callable under the same pacing/health rules."""
        site = str(site or "")
        if self.is_dead(site):
            reason = self.skip_reason(site) or "skipped_dead_host"
            self._bump_skip(site, reason)
            raise SourceError(site, reason, fatal=False)
        with self._site_lock(site):
            if self.is_dead(site):
                reason = self.skip_reason(site) or "skipped_dead_host"
                self._bump_skip(site, reason)
                raise SourceError(site, reason, fatal=False)
            self._wait_turn(site)
            self._bump(site, "requests")
            try:
                result = fn()
            except urllib.error.HTTPError as exc:
                self._bump(site, "errors")
                if exc.code in BLOCKED_CODES:
                    self.note_blocked(site, self.blocked_cooldown)
                raise SourceError(site, f"HTTP {exc.code}", status=exc.code,
                                  fatal=exc.code in RATE_LIMIT_CODES + BLOCKED_CODES)
            except Exception as exc:                      # noqa: BLE001
                self._bump(site, "errors")
                raise SourceError(site, type(exc).__name__, fatal=True)
            self._bump(site, "ok")
            return result
