#!/usr/bin/env python3
"""Full-catalog, resumable download-source backfill (查漏补缺).

Design: docs/full-source-backfill.md

Unlike automation/video_sources.py --all (missing sidecars only), this module
rescans every work in the catalog across cycles, appends missing candidates to
existing per-episode .sources.json files without reordering or deleting
existing entries, persists a cycle/cursor/retry state file, and emits a
coverage report that can prove every work was inspected.

State is the single source of truth:
  automation/source-backfill/state.json
Latest report:
  automation/source-backfill/latest-report.json
"""
from __future__ import annotations

import argparse
import base64
import concurrent.futures
import datetime as dt
import gzip
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

import meta_core as MC
import source_limits as SL
import video_sources as VS

STATE = "automation/source-backfill/state.json"
REPORT = "automation/source-backfill/latest-report.json"
DEFAULT_SOURCES = ("mikan_cn", "dmhy", "nyaa", "anime_garden", "anibt", "bilibili")
OPTIONAL_SOURCES = ("acg_rip",)
ALL_SOURCES = DEFAULT_SOURCES + OPTIONAL_SOURCES
MAX_ATTEMPTS = 3
RETRY_DELAYS = (2 * 3600, 12 * 3600, 24 * 3600)
# Slower Bilibili pacing (20s + jitter) needs a longer cycle to converge:
# 12 runs/day * 90 days capacity covers worst-case ~244k Bilibili requests
# (7,400 current target works * ~30 requests = ~222k).
CYCLE_MAX_AGE = 90 * 86400
SKIP_COOLDOWN_RETRY = 600
GAP_WHOLE_SEASON = 0
GAP_EPISODE = 1
GAP_COMPLETE = 2
BACKLOG_TOP = 20


def _iso(ts):
    return dt.datetime.fromtimestamp(float(ts), dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _year_int(work):
    m = re.search(r"(19|20)\d{2}", str(work.get("year") or ""))
    return int(m.group(0)) if m else 0


def load_catalog(root):
    path = Path(root) / VS.CATALOG
    data = json.loads(gzip.decompress(path.read_bytes()))
    return data.get("works") or []


def catalog_digest(works):
    ids = sorted(str(w.get("id") or "") for w in works)
    return "sha256:" + hashlib.sha256("\n".join(ids).encode()).hexdigest()


def load_state(root, state_rel=STATE):
    path = Path(root) / state_rel
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    if not isinstance(data, dict):
        data = {}
    data.setdefault("schema", 1)
    data.setdefault("cycle", "")
    data.setdefault("cycle_started_at", "")
    data.setdefault("catalog_digest", "")
    data.setdefault("updated_at", "")
    if not isinstance(data.get("sources"), dict):
        data["sources"] = {}
    if not isinstance(data.get("works"), dict):
        data["works"] = {}
    return data


def _next_cycle(old, now):
    base = dt.datetime.fromtimestamp(float(now), dt.timezone.utc).strftime("%Y-%m")
    old = str(old or "")
    if not old or base != old:
        return base
    suffix = 1
    m = re.fullmatch(re.escape(base) + r"-(\d+)", old)
    if m:
        suffix = int(m.group(1)) + 1
    return f"{base}-{suffix}"


def _targets_by_work(root, works):
    files, _existing = VS.episode_files(root)
    by_path = {}
    for (path, sn, ep), paths in files.items():
        by_path.setdefault(path, {})[(sn, ep)] = paths
    out = {}
    for work in works:
        wid = str(work.get("id") or "")
        path = str(work.get("path") or "")
        episodes = sum(len(s.get("episodes") or []) for s in (work.get("seasons") or [])
                       if isinstance(s, dict))
        targets = {}
        ambiguous = False
        for key, paths in (by_path.get(path) or {}).items():
            if len(paths) == 1:
                targets[key] = paths[0]
            else:
                ambiguous = True
        exempt = ""
        if episodes == 0:
            exempt = "no_episodes"
        elif ambiguous and not targets:
            exempt = "ambiguous_strm"
        elif not targets:
            exempt = "no_strm"
        elif ambiguous:
            # Some episodes are ambiguous while others have a unique target:
            # keep the unambiguous ones and report the work as partially
            # ambiguous?  Existing tools require len(paths)==1 per episode, so
            # the unambiguous episodes are safe to process.
            pass
        out[wid] = {"work": work, "targets": targets, "exempt": exempt,
                    "ambiguous": ambiguous, "episodes": episodes}
    return out


def _entry_in_cycle(entry, cycle):
    return isinstance(entry, dict) and str(entry.get("cycle") or "") == str(cycle)


def _sidecar_has_sources(path):
    try:
        obj = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (isinstance(obj, dict) and isinstance(obj.get("sources"), list)
            and bool(obj["sources"]))


def _fair_year_order(candidates):
    """Interleave years inside each (retry, gap) tier.

    Whole-season/episode gaps still outrank complete works, but no year is
    pushed behind all other years: each batch advances every year with pending
    work in the tier.
    """
    tiers = {}
    for item in candidates:
        key = (1 if item["retry"] else 0, item["gap_rank"])
        tiers.setdefault(key, []).append(item)
    ordered = []
    for key in sorted(tiers):
        rows = sorted(tiers[key], key=lambda item: (
            item["year"], -item["gap_missing"],
            str(item["work"].get("path") or ""),
            str(item["work"].get("id") or "")))
        by_year = {}
        for item in rows:
            by_year.setdefault(item["year"], []).append(item)
        years = sorted(by_year)
        while True:
            moved = False
            for year in years:
                bucket = by_year[year]
                if bucket:
                    ordered.append(bucket.pop(0))
                    moved = True
            if not moved:
                break
    return ordered


def _gap_priority(root, targets):
    """Classify a work's current source gaps for queue prioritisation.

    Returns ``(rank, missing_episodes, whole_seasons)`` where rank 0 is a
    whole season with no usable sidecars, 1 is partial episode gaps and 2 is
    complete.  Empty/invalid sidecars count as missing, matching CI health.
    """
    if not targets:
        return GAP_COMPLETE, 0, 0
    season_total = {}
    season_missing = {}
    missing_total = 0
    for (season, _ep), rel in targets.items():
        sn = int(season)
        season_total[sn] = season_total.get(sn, 0) + 1
        if not _sidecar_has_sources(Path(root) / rel):
            missing_total += 1
            season_missing[sn] = season_missing.get(sn, 0) + 1
    whole = sum(1 for sn, count in season_missing.items()
                if count == season_total.get(sn))
    if whole:
        return GAP_WHOLE_SEASON, missing_total, whole
    if missing_total:
        return GAP_EPISODE, missing_total, 0
    return GAP_COMPLETE, 0, 0


def compute_coverage(works, state, targets_map=None, root=None):
    if targets_map is None:
        targets_map = _targets_by_work(root, works)
    cycle = str(state.get("cycle") or "")
    entries = state.get("works") or {}
    totals = {"total": 0, "covered": 0, "exempt": 0, "pending": 0, "blocked": 0}
    by_year = {}
    missing = []
    for work in works:
        wid = str(work.get("id") or "")
        info = targets_map.get(wid) or {}
        year = str(work.get("year") or "")
        row = by_year.setdefault(year, {"total": 0, "covered": 0, "exempt": 0,
                                        "pending": 0, "blocked": 0})
        totals["total"] += 1
        row["total"] += 1
        if info.get("exempt"):
            totals["exempt"] += 1
            row["exempt"] += 1
            continue
        entry = entries.get(wid)
        if _entry_in_cycle(entry, cycle) and entry.get("status") == "ok":
            totals["covered"] += 1
            row["covered"] += 1
            continue
        attempts = int((entry or {}).get("attempts") or 0) if _entry_in_cycle(entry, cycle) else 0
        if _entry_in_cycle(entry, cycle) and entry.get("status") in ("partial", "error") \
                and attempts >= MAX_ATTEMPTS:
            totals["blocked"] += 1
            row["blocked"] += 1
            status = entry.get("status")
        else:
            totals["pending"] += 1
            row["pending"] += 1
            status = (entry or {}).get("status") or "unchecked"
            if not _entry_in_cycle(entry, cycle):
                status = "unchecked"
        missing.append({
            "work_id": wid, "title": str(work.get("title") or ""),
            "path": str(work.get("path") or ""), "year": year,
            "status": status, "attempts": attempts,
            "errors": list((entry or {}).get("source_errors") or [])[:3],
        })
    inspected = totals["covered"] + totals["exempt"]
    totals["inspected"] = inspected
    totals["ratio"] = round(inspected / totals["total"], 6) if totals["total"] else 0.0
    totals["missing_count"] = len(missing)
    return {"totals": totals, "by_year": by_year, "missing": missing,
            "cycle": cycle}


def _maybe_roll_cycle(state, works, root, now):
    cov = compute_coverage(works, state, root=root)
    cycle = str(state.get("cycle") or "")
    started = state.get("cycle_started_at") or ""
    roll = False
    if not cycle:
        roll = True
    else:
        t = cov["totals"]
        if t["total"] and t["pending"] == 0 and t["blocked"] == 0:
            roll = True
        else:
            try:
                started_ts = dt.datetime.fromisoformat(started.replace("Z", "+00:00")).timestamp()
            except (TypeError, ValueError):
                started_ts = 0
            if started_ts and now - started_ts > CYCLE_MAX_AGE:
                roll = True
    if roll:
        state["cycle"] = _next_cycle(cycle, now) if cycle else \
            dt.datetime.fromtimestamp(float(now), dt.timezone.utc).strftime("%Y-%m")
        state["cycle_started_at"] = _iso(now)
    return state


def _normalized_infohash(cand):
    ih = str(cand.get("infohash") or "").strip().lower()
    if not ih:
        m = re.search(r"urn:btih:([0-9a-fA-F]{40}|[A-Z2-7a-z]{32})",
                      str(cand.get("magnet") or ""))
        if m:
            ih = m.group(1).lower()
    if re.fullmatch(r"[2-7a-z]{32}", ih):
        try:
            ih = base64.b32decode(ih.upper()).hex()
        except Exception:                                  # noqa: BLE001
            return ""
    if re.fullmatch(r"[0-9a-f]{40}", ih):
        return ih
    return ""


def candidate_identity(cand):
    return (str(cand.get("source") or ""),
            str(cand.get("release_title") or cand.get("title") or ""),
            cand.get("infohash") or cand.get("magnet") or cand.get("torrent_url")
            or cand.get("page_url") or "")


def _bili_key(cand):
    be = cand.get("bili_ep") if isinstance(cand.get("bili_ep"), dict) else {}
    return str(cand.get("page_url") or be.get("bvid") or be.get("ep_id") or "")


def _candidate_sort_key(cand):
    try:
        score = int(cand.get("score") or 0)
    except (TypeError, ValueError):
        score = 0
    try:
        size = int(cand.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    return (-score, -size, str(cand.get("source") or ""),
            str(cand.get("release_title") or ""))


def merge_missing_sources(existing_doc, work, season, episode, new_candidates):
    """Append only new unique candidates; never delete/reorder existing ones.

    Returns ``(new_doc_or_None, added_count)``.  ``None`` means no change.
    """
    fresh = [c for c in (new_candidates or []) if isinstance(c, dict)]
    fresh.sort(key=_candidate_sort_key)
    if existing_doc is None:
        seen, seen_ih, seen_bili, merged = set(), set(), set(), []
        for cand in fresh:
            ident = candidate_identity(cand)
            ih = _normalized_infohash(cand)
            bkey = _bili_key(cand) if str(cand.get("source") or "") == "bilibili" else ""
            if ident in seen:
                continue
            if ih and ("ih", str(cand.get("source") or ""), ih) in seen_ih:
                continue
            if bkey and bkey in seen_bili:
                continue
            seen.add(ident)
            if ih:
                seen_ih.add(("ih", str(cand.get("source") or ""), ih))
            if bkey:
                seen_bili.add(bkey)
            merged.append(cand)
        if not merged:
            return None, 0
        doc = VS.source_document(work, season, episode, merged)
        return doc, len(merged)

    doc = dict(existing_doc)
    old = [c for c in (doc.get("sources") or []) if isinstance(c, dict)]
    seen = {candidate_identity(c) for c in old}
    seen_ih = set()
    seen_bili = set()
    for c in old:
        ih = _normalized_infohash(c)
        if ih:
            seen_ih.add(("ih", str(c.get("source") or ""), ih))
        if str(c.get("source") or "") == "bilibili":
            bkey = _bili_key(c)
            if bkey:
                seen_bili.add(bkey)
    appended = []
    for cand in fresh:
        ident = candidate_identity(cand)
        ih = _normalized_infohash(cand)
        bkey = _bili_key(cand) if str(cand.get("source") or "") == "bilibili" else ""
        if ident in seen:
            continue
        if ih and ("ih", str(cand.get("source") or ""), ih) in seen_ih:
            continue
        if bkey and bkey in seen_bili:
            continue
        seen.add(ident)
        if ih:
            seen_ih.add(("ih", str(cand.get("source") or ""), ih))
        if bkey:
            seen_bili.add(bkey)
        appended.append(cand)
    if not appended:
        return None, 0
    doc["sources"] = old + appended
    prov = doc.get("provenance")
    if isinstance(prov, dict):
        sites = set(prov.get("sites") or [])
        sites.update(str(c.get("source") or "") for c in appended if c.get("source"))
        prov = dict(prov)
        prov["sites"] = sorted(sites)
        doc["provenance"] = prov
    doc.setdefault("schema", 1)
    doc.setdefault("work_id", work.get("id"))
    doc.setdefault("title", work.get("title"))
    doc.setdefault("year", str(work.get("year") or ""))
    doc.setdefault("tmdb", str(work.get("tmdb") or ""))
    doc.setdefault("path", work.get("path"))
    doc.setdefault("season", int(season))
    doc.setdefault("episode", int(episode))
    doc.setdefault("default_index", 0)
    return doc, len(appended)


def _read_sidecar(root, rel):
    path = Path(root) / rel
    if not path.is_file():
        return None, None
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"invalid sidecar {rel}: {type(exc).__name__}"
    if not isinstance(obj, dict):
        return None, f"invalid sidecar {rel}: not an object"
    return obj, None


def _default_collect(root, work, missing, active_sites, gate, bili_cookies=None):
    source_stats = {}
    found, errors = VS.collect_work(
        root, work, missing, site_health=gate, sites=active_sites,
        gate=gate, bili_cookies=bili_cookies, source_stats=source_stats)
    return found, errors, source_stats


def _collect_one(root, work, targets, active_sites, gate, collect_fn,
                 bili_cookies=None):
    try:
        if collect_fn is None:
            return _default_collect(root, work, targets, active_sites, gate,
                                    bili_cookies=bili_cookies)
        return collect_fn(root, work, targets, active_sites, gate)
    except Exception as exc:                              # noqa: BLE001
        return {}, [f"work: {type(exc).__name__}: {str(exc)[:100]}"], {}


def _apply_result(root, work, targets, found, errors, writes, prov_entries):
    wid = str(work.get("id") or "")
    added_total = 0
    files_created = 0
    files_updated = 0
    sidecar_errors = list(errors or [])
    for key, cands in (found or {}).items():
        try:
            sn, ep = int(key[0]), int(key[1])
        except (TypeError, ValueError, IndexError):
            continue
        rel = targets.get((sn, ep))
        if not rel or not cands:
            continue
        existing, err = _read_sidecar(root, rel)
        if err:
            sidecar_errors.append(err)
            continue
        if existing is None and (Path(root) / rel).exists():
            # Exists but unreadable; already reported above.
            continue
        doc, added = merge_missing_sources(existing, work, sn, ep, cands)
        if doc is None or added <= 0:
            continue
        writes[rel] = (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode()
        added_total += added
        if existing is None:
            files_created += 1
        else:
            files_updated += 1
        sites = sorted({str(s.get("source") or "") for s in doc.get("sources") or []
                        if isinstance(s, dict)} - {""})
        prov_entries.append({
            "path": rel, "work_id": wid, "season": sn, "episode": ep,
            "sources": len(doc.get("sources") or []), "sites": sites,
            "source": "public-rss",
            "license": MC.attribution("public-rss")["license"],
        })
    return added_total, files_created, files_updated, sidecar_errors


def _retry_delay(attempts):
    idx = max(0, min(int(attempts or 1) - 1, len(RETRY_DELAYS) - 1))
    return RETRY_DELAYS[idx]


def _derive_retry_queue(state, cycle, now):
    rows = []
    for wid, entry in (state.get("works") or {}).items():
        if not _entry_in_cycle(entry, cycle):
            continue
        if entry.get("status") not in ("partial", "error"):
            continue
        attempts = int(entry.get("attempts") or 0)
        if attempts >= MAX_ATTEMPTS:
            continue
        rows.append({
            "work_id": wid,
            "title": entry.get("title") or "",
            "path": entry.get("path") or "",
            "attempts": attempts,
            "next_retry_at": _iso(entry.get("next_retry_at") or 0)
            if entry.get("next_retry_at") else "",
            "errors": list(entry.get("source_errors") or [])[:5],
        })
    rows.sort(key=lambda r: (r.get("next_retry_at") or "", r["work_id"]))
    return rows


def _source_report(gate, enabled_sites, state):
    stats, cooldowns = gate.snapshot()
    out = {}
    for site in enabled_sites:
        row = dict(stats.get(site) or {})
        for key in ("requests", "ok", "empty", "errors", "rate_limited",
                    "skipped_cooldown", "skipped_dead"):
            row.setdefault(key, 0)
        row.setdefault("disabled", False)
        until = cooldowns.get(site) or (state.get("sources", {}).get(site, {})
                                        .get("cooldown_until") or 0)
        row["cooldown_until"] = _iso(until) if until else ""
        out[site] = row
    return out


def build_report(state, works, root, run_stats, gate, enabled_sites,
                 deferred_years, now, cycle_rolled=False, backlog=None):
    cov = compute_coverage(works, state, root=root)
    totals = cov["totals"]
    missing = cov["missing"]
    return {
        "schema": 1,
        "generated_at": _iso(now),
        "cycle": state.get("cycle") or "",
        "catalog_digest": state.get("catalog_digest") or "",
        "catalog": {
            "total_works": totals["total"],
            "target_works": totals["total"] - totals["exempt"],
            "exempt": totals["exempt"],
        },
        "cycle_coverage": {
            "total": totals["total"],
            "covered": totals["covered"],
            "exempt": totals["exempt"],
            "inspected": totals["inspected"],
            "pending": totals["pending"],
            "blocked": totals["blocked"],
            "ratio": totals["ratio"],
            "missing_count": totals["missing_count"],
            "by_year": cov["by_year"],
            "cycle_rolled": bool(cycle_rolled),
        },
        "run": run_stats,
        "sources": _source_report(gate, enabled_sites, state),
        "retry_queue": _derive_retry_queue(state, state.get("cycle") or "", now),
        "deferred_years": sorted(str(y) for y in (deferred_years or ())),
        "missing_for_coverage": missing[:50],
        "backlog": backlog or {},
    }


def _empty_run_stats():
    return {"selected": 0, "attempted": 0, "ok": 0, "partial": 0, "error": 0,
            "not_started": 0, "added_candidates": 0, "files_created": 0,
            "files_updated": 0, "works_with_new": 0, "deferred_cooldown": 0}


def run(root, limit=0, max_minutes=90, only_years=(), sources=None, workers=2,
        apply=False, now=None, collect_fn=None, gate=None, defer_years=(),
        bili_cookies=None, state_rel=STATE, report_rel=REPORT,
        clock=time.monotonic, only_work_ids=()):
    root = Path(root)
    now = float(now if now is not None else time.time())
    works = load_catalog(root)
    state = load_state(root, state_rel)
    old_cycle = str(state.get("cycle") or "")
    state["catalog_digest"] = catalog_digest(works)
    state = _maybe_roll_cycle(state, works, root, now)
    cycle_rolled = old_cycle != str(state.get("cycle") or "")

    enabled = []
    for raw in (sources if sources is not None else DEFAULT_SOURCES):
        site = str(raw or "").strip()
        if site and site in ALL_SOURCES and site not in enabled:
            enabled.append(site)
    if not enabled:
        enabled = list(DEFAULT_SOURCES)
    enabled_set = set(enabled)

    if gate is None:
        cooldowns = {}
        for site, row in (state.get("sources") or {}).items():
            if isinstance(row, dict) and row.get("cooldown_until"):
                cooldowns[site] = row.get("cooldown_until")
        # `now` is fixed for the duration of one batch: a source tripped during
        # this run stays cooling down until the next scheduled run.
        gate = SL.RequestGate(cooldowns=cooldowns, now_fn=lambda: now)
    for site in ALL_SOURCES:
        row = state["sources"].setdefault(site, {})
        row["enabled"] = site in enabled_set

    targets_map = _targets_by_work(root, works)
    entries = state["works"]
    deferred = {str(y) for y in (defer_years or ())}
    only = {str(y) for y in (only_years or ()) if str(y)}
    only_ids = {str(x) for x in (only_work_ids or ()) if str(x)}

    gap_info = {}
    for work in works:
        wid = str(work.get("id") or "")
        info = targets_map.get(wid) or {}
        if info.get("exempt"):
            continue
        gap_info[wid] = _gap_priority(root, info["targets"])

    candidates = []
    for work in works:
        wid = str(work.get("id") or "")
        info = targets_map.get(wid) or {}
        year = str(work.get("year") or "")
        if only and year not in only:
            continue
        if only_ids and wid not in only_ids:
            continue
        if year in deferred:
            continue
        entry = entries.get(wid)
        if info.get("exempt"):
            # Record the exempt outcome once per cycle (does not count as a
            # source query, but is needed for coverage accounting).
            if not (_entry_in_cycle(entry, state["cycle"])
                    and entry.get("status") == "ok_empty"
                    and entry.get("exempt") == info["exempt"]):
                entries[wid] = {
                    "cycle": state["cycle"], "status": "ok_empty",
                    "exempt": info["exempt"], "title": str(work.get("title") or ""),
                    "path": str(work.get("path") or ""), "year": year,
                    "last_checked_at": _iso(now), "attempts": 0,
                    "next_retry_at": 0, "added": 0, "files_written": 0,
                    "source_errors": [],
                }
            continue
        retry = False
        if _entry_in_cycle(entry, state["cycle"]):
            status = entry.get("status")
            if status == "ok":
                continue
            if status in ("partial", "error"):
                attempts = int(entry.get("attempts") or 0)
                if attempts >= MAX_ATTEMPTS:
                    continue
                if float(entry.get("next_retry_at") or 0) > now:
                    continue
                retry = True
        gap_rank, gap_missing, whole_seasons = gap_info.get(
            wid, (GAP_COMPLETE, 0, 0))
        # Never-attempted works go before retries so a source that is cooling
        # down (skip-only partials keep attempts=0) cannot occupy the batch
        # head and starve the rest of the catalog.  Inside each group, works
        # with whole-season zero-source gaps come first, then episode gaps,
        # then complete works; years are interleaved so neither legacy nor
        # recent gaps sit behind all other years.
        candidates.append({
            "retry": retry, "work": work, "targets": info["targets"],
            "gap_rank": gap_rank, "gap_missing": gap_missing,
            "whole_seasons": whole_seasons, "year": _year_int(work),
        })
    candidates = _fair_year_order(candidates)

    # Backlog is a full-catalog inventory (not limited to --only-year or
    # --only-work-id), matching the CI metadata health counts.
    pending_by_gap = {"whole_season_zero": 0, "episode_gaps": 0, "complete": 0}
    gap_works = []
    for work in works:
        wid = str(work.get("id") or "")
        info = gap_info.get(wid)
        if info is None:
            continue
        gap_rank, gap_missing, whole_seasons = info
        if gap_rank == GAP_WHOLE_SEASON:
            pending_by_gap["whole_season_zero"] += 1
        elif gap_rank == GAP_EPISODE:
            pending_by_gap["episode_gaps"] += 1
        else:
            pending_by_gap["complete"] += 1
            continue
        gap_works.append((work, gap_rank, gap_missing, whole_seasons))
    gap_works.sort(key=lambda row: (
        row[1], -_year_int(row[0]), -row[2],
        str(row[0].get("path") or ""), str(row[0].get("id") or "")))
    top_gaps = [{
        "work_id": str(work.get("id") or ""),
        "title": str(work.get("title") or ""),
        "year": str(work.get("year") or ""),
        "path": str(work.get("path") or ""),
        "whole_seasons": whole_seasons,
        "missing_episodes": gap_missing,
    } for work, _rank, gap_missing, whole_seasons in gap_works[:BACKLOG_TOP]]
    backlog = {"pending_by_gap": pending_by_gap, "top_gaps": top_gaps}

    stats = _empty_run_stats()
    selected = candidates[:limit] if limit and limit > 0 else candidates
    stats["selected"] = len(selected)
    writes = {}
    prov_entries = []
    start_clock = clock()
    deadline = (start_clock + float(max_minutes) * 60
                if max_minutes and max_minutes > 0 else None)

    def task(item):
        return item, _collect_one(
            root, item["work"], item["targets"], enabled_set, gate, collect_fn,
            bili_cookies=bili_cookies)

    results = []
    submitted = 0
    if workers and workers > 1 and len(selected) > 1:
        max_workers = max(1, int(workers))
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
            pending = {}
            it = iter(selected)
            while True:
                while len(pending) < max_workers:
                    if deadline is not None and clock() >= deadline:
                        break
                    try:
                        item = next(it)
                    except StopIteration:
                        break
                    pending[pool.submit(task, item)] = item
                    submitted += 1
                if not pending:
                    break
                done, _not_done = concurrent.futures.wait(
                    pending, return_when=concurrent.futures.FIRST_COMPLETED)
                for fut in done:
                    pending.pop(fut, None)
                    results.append(fut.result())
    else:
        for item in selected:
            if deadline is not None and clock() >= deadline:
                break
            results.append(task(item))
            submitted += 1
    # selected but not submitted before --max-minutes deadline (next run picks them).
    stats["not_started"] = len(selected) - submitted

    for item, (found, errors, source_stats) in results:
        work = item["work"]
        targets = item["targets"]
        wid = str(work.get("id") or "")
        year = str(work.get("year") or "")
        prev = entries.get(wid) if _entry_in_cycle(entries.get(wid), state["cycle"]) else {}
        prev_attempts = int((prev or {}).get("attempts") or 0)
        added, created, updated, sidecar_errors = _apply_result(
            root, work, targets, found, errors, writes, prov_entries)
        all_errors = sorted(set(list(sidecar_errors or [])))
        skip_only = bool(all_errors) and all(
            ("skipped_dead_host" in e or "skipped_cooldown" in e) for e in all_errors)
        if sidecar_errors and any(e.startswith("invalid sidecar") for e in sidecar_errors):
            status = "error"
        elif all_errors:
            status = "partial"
        else:
            status = "ok"
        if status == "ok":
            attempts = 0
            next_retry = 0
        else:
            attempts = prev_attempts + (0 if skip_only else 1)
            if skip_only:
                next_retry = now + SKIP_COOLDOWN_RETRY
            else:
                next_retry = now + _retry_delay(attempts)
        entries[wid] = {
            "cycle": state["cycle"], "status": status,
            "title": str(work.get("title") or ""),
            "path": str(work.get("path") or ""), "year": year,
            "last_checked_at": _iso(now), "attempts": attempts,
            "next_retry_at": int(next_retry) if next_retry else 0,
            "added": added, "files_written": created + updated,
            "source_errors": all_errors[:10],
        }
        stats["attempted"] += 1
        stats[status] = stats.get(status, 0) + 1
        stats["added_candidates"] += added
        stats["files_created"] += created
        stats["files_updated"] += updated
        if added > 0:
            stats["works_with_new"] += 1
        # Per-source empty accounting (only sites that actually attempted a
        # request for this work; skipped/no-id sites are not "empty").
        for site in enabled:
            if site not in (source_stats or {}):
                continue
            if any(e.startswith(site + ":") for e in all_errors):
                continue
            if int((source_stats or {}).get(site) or 0) == 0:
                gate.record_empty(site)
        if skip_only:
            stats["deferred_cooldown"] += 1

    stats_, cooldowns = gate.snapshot()
    for site in ALL_SOURCES:
        row = state["sources"].setdefault(site, {})
        until = float(cooldowns.get(site) or 0)
        if until > now:
            row["cooldown_until"] = until
        else:
            row.pop("cooldown_until", None)
    state["updated_at"] = _iso(now)

    report = build_report(state, works, root, stats, gate, enabled, deferred,
                          now, cycle_rolled=cycle_rolled, backlog=backlog)
    if apply:
        if prov_entries:
            MC.merge_provenance(
                root, writes, "episode_sources", prov_entries,
                key_fields=("path",), source="public-rss",
                license=MC.attribution("public-rss")["license"])
        writes[state_rel] = (json.dumps(state, ensure_ascii=False,
                                        sort_keys=True, indent=2) + "\n").encode()
        writes[report_rel] = (json.dumps(report, ensure_ascii=False,
                                         indent=2) + "\n").encode()
        MC.apply_writes(root, writes)
    return report, state


def verify_coverage(root, state_rel=STATE, now=None):
    root = Path(root)
    works = load_catalog(root)
    state = load_state(root, state_rel)
    cov = compute_coverage(works, state, root=root)
    totals = cov["totals"]
    ok = (totals["total"] > 0 and totals["pending"] == 0 and totals["blocked"] == 0)
    return ok, cov


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", default=".")
    ap.add_argument("--state", default=STATE)
    ap.add_argument("--report", default=REPORT)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--max-minutes", type=float, default=90)
    ap.add_argument("--only-year", action="append", default=[])
    ap.add_argument("--only-work-id", action="append", default=[])
    ap.add_argument("--sources", default=",".join(DEFAULT_SOURCES))
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--bilibili-cookies", default=None)
    ap.add_argument("--defer-year", action="append", default=[])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--verify-coverage", action="store_true")
    ap.add_argument("--artifact-report", default="")
    ap.add_argument("--now", type=float, default=None)
    args = ap.parse_args(argv)
    root = Path(args.root).resolve()
    if args.verify_coverage:
        ok, cov = verify_coverage(root, args.state, now=args.now)
        print(json.dumps(cov, ensure_ascii=False, indent=2))
        return 0 if ok else 1
    sources = [x.strip() for x in str(args.sources or "").split(",") if x.strip()]
    report, _state = run(
        root, limit=args.limit, max_minutes=args.max_minutes,
        only_years=args.only_year, sources=sources, workers=args.workers,
        apply=args.apply, now=args.now, defer_years=args.defer_year,
        bili_cookies=args.bilibili_cookies, state_rel=args.state,
        report_rel=args.report, only_work_ids=args.only_work_id)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.artifact_report:
        Path(args.artifact_report).write_text(text + "\n", encoding="utf-8")
    totals = report["cycle_coverage"]
    print(f"cycle={report['cycle']} selected={report['run']['selected']} "
          f"attempted={report['run']['attempted']} ok={report['run']['ok']} "
          f"partial={report['run']['partial']} error={report['run']['error']} "
          f"added={report['run']['added_candidates']} "
          f"files=+{report['run']['files_created']}/~{report['run']['files_updated']} "
          f"coverage={totals['inspected']}/{totals['total']} "
          f"pending={totals['pending']} blocked={totals['blocked']} "
          f"apply={args.apply}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
