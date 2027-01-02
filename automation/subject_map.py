#!/usr/bin/env python3
"""Derive Bangumi subject IDs from local cross-site mapping indexes.

Used as a *fallback only* for works that have no curated Bangumi subject ID in
``automation/bangumi-state.json`` or ``tvshow.nfo``.  The lookup is strictly
high confidence:

* the work must be single-season in the catalog (season-split works are left
  to curated mappings);
* the work needs a TMDB id (either in ``catalog.json.gz`` or ``tmdb_ids.json``);
* the local ``bangumi_tmdb.json`` index (produced by
  ``import_bangumi_tmdb.py``) must map that TMDB id to exactly one Bangumi
  subject, and that subject's declared target season (if any) must not
  contradict the catalog season number.

Ambiguous, conflicting or missing records are skipped so callers keep their
existing behaviour.
"""
from __future__ import annotations

import json
from pathlib import Path

_CACHE: dict = {}


def _season_number(value):
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def _load(root: Path):
    root = Path(root)
    path = root / "bangumi_tmdb.json"
    if not path.is_file():
        return None
    tmdb_path = root / "tmdb_ids.json"
    try:
        key = (str(root.resolve()), path.stat().st_mtime_ns, path.stat().st_size,
               tmdb_path.stat().st_mtime_ns if tmdb_path.is_file() else None)
    except OSError:
        return None
    if key in _CACHE:
        return _CACHE[key]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    reverse: dict = {}
    if isinstance(data, dict):
        for bid, row in data.items():
            if not str(bid).isdigit() or not isinstance(row, dict):
                continue
            for target in row.get("targets") or []:
                if not isinstance(target, dict):
                    continue
                media = target.get("type")
                tid = target.get("id")
                if media not in ("tv", "movie") or tid is None:
                    continue
                reverse.setdefault((media, str(tid)), set()).add(
                    (str(bid), _season_number(target.get("season"))))
    tmdb_map = {}
    if tmdb_path.is_file():
        try:
            loaded = json.loads(tmdb_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                tmdb_map = loaded
        except (OSError, ValueError):
            tmdb_map = {}
    value = (reverse, tmdb_map)
    _CACHE[key] = value
    return value


def work_tmdb_id(work: dict, tmdb_map: dict) -> str:
    tmdb = work.get("tmdb")
    if not tmdb:
        row = tmdb_map.get(work.get("id"))
        if isinstance(row, dict):
            tmdb = row.get("tmdb")
    if tmdb is None or isinstance(tmdb, bool):
        return ""
    tmdb = str(tmdb).strip()
    return tmdb if tmdb.isdigit() else ""


def _match_subject(reverse: dict, tmdb_id: str, season):
    candidates = (reverse.get(("tv", tmdb_id), set()) |
                  reverse.get(("movie", tmdb_id), set()))
    ids = {bid for bid, _ in candidates}
    if len(ids) != 1:
        return ""
    if season is not None:
        mismatch = any(s is not None and s != season for _, s in candidates)
        if mismatch:
            return ""
    return next(iter(ids))


def subject_id_for_tmdb(root, tmdb_id, season=None) -> str:
    """Resolve one TMDB id to a unique Bangumi subject id, or "" when ambiguous."""
    indexes = _load(root)
    if not indexes:
        return ""
    reverse, _ = indexes
    tid = str(tmdb_id or "").strip()
    if not tid.isdigit():
        return ""
    return _match_subject(reverse, tid, _season_number(season))


def mapped_subject_ids(root, catalog) -> dict:
    indexes = _load(root)
    if not indexes:
        return {}
    reverse, tmdb_map = indexes
    result = {}
    for work in (catalog or {}).get("works") or []:
        if not isinstance(work, dict) or not work.get("id"):
            continue
        seasons = [s for s in (work.get("seasons") or []) if isinstance(s, dict)]
        if len(seasons) > 1:
            continue
        tid = work_tmdb_id(work, tmdb_map)
        if not tid:
            continue
        season = _season_number(seasons[0].get("season")) if seasons else None
        subject_id = _match_subject(reverse, tid, season)
        if subject_id:
            result[work["id"]] = subject_id
    return result
