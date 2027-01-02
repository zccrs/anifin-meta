#!/usr/bin/env python3
"""Rate-limited backfill of missing posters and episode stills in a sync work tree."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
import subject_map as SM

STATE = "automation/image-backfill-state.json"
REPORT = "automation/image-backfill-report.json"
IMAGE_EXT = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}


def _get(url: str, headers=None, timeout=20) -> bytes:
    request = urllib.request.Request(url, headers=headers or {"User-Agent": "anifin-meta/1.0"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def _nfo_ids(work_dir: Path):
    """Return the explicit (bangumi, tmdb) ids from tvshow.nfo/movie.nfo."""
    bangumi = tmdb = ""
    for name in ("tvshow.nfo", "movie.nfo"):
        try:
            root = ET.parse(work_dir / name).getroot()
        except (OSError, ET.ParseError):
            continue
        value = (root.findtext("bangumiid") or "").strip()
        if value.isdigit() and not bangumi:
            bangumi = value
        value = (root.findtext("tmdbid") or "").strip()
        if value.isdigit() and not tmdb:
            tmdb = value
        for node in root.findall("uniqueid"):
            kind = (node.get("type") or "").lower()
            value = (node.text or "").strip()
            if not value.isdigit():
                continue
            if kind == "bangumi" and not bangumi:
                bangumi = value
            elif kind == "tmdb" and not tmdb:
                tmdb = value
    return bangumi, tmdb


def _image_present(directory: Path, stem: str, names=None) -> bool:
    """Images live in the media repo; the meta checkout keeps .anifin-stat sidecars."""
    if names is None:
        try:
            names = {p.name for p in directory.iterdir()}
        except OSError:
            return False
    if any(f"{stem}{ext}" in names for ext in IMAGE_EXT):
        return True
    prefix = stem + "."
    return any(name.startswith(prefix) and name.endswith(".anifin-stat")
               for name in names)


def _resolve_bangumi_id(root: Path, mapped_ids: dict, work: dict,
                        nfo_bangumi: str, nfo_tmdb: str) -> str:
    wid = str(work.get("id") or "")
    mapped = str(mapped_ids.get(wid) or "")
    if mapped:
        return mapped
    if nfo_bangumi:
        return nfo_bangumi
    if not nfo_tmdb:
        return ""
    seasons = [s for s in (work.get("seasons") or []) if isinstance(s, dict)]
    if len(seasons) > 1:
        return ""
    season = seasons[0].get("season") if seasons else None
    return SM.subject_id_for_tmdb(root, nfo_tmdb, season)


def _image_name(data: bytes, preferred=""):
    if data.startswith(b"\xff\xd8\xff"):
        return preferred if preferred.endswith(".jpg") else "image.jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image.png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image.webp"
    raise ValueError("upstream response is not a recognized image")


def _episode_targets(work_dir: Path, season: int):
    season_dir = work_dir / f"Season {season:02d}"
    if not season_dir.is_dir():
        return {}
    found = {}
    for p in sorted(season_dir.glob("*.nfo")):
        m = re.search(r"S(\d{2})E(\d{2})\.nfo$", p.name, re.I)
        if m and int(m.group(1)) == season:
            found.setdefault(int(m.group(2)), p)
    return found


def _write_image(work_dir: Path, path: Path, data: bytes, preferred: str):
    ext = Path(_image_name(data, preferred)).suffix
    target = path.with_suffix(ext)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return target


def run(root: Path, limit=10, posters=True, stills=True, tmdb_key="", request_delay=1.0,
        timeout=20, now=None, only_years=None, max_stills_per_work=20):
    root = Path(root)
    state_path = root / STATE
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {"schema": 1, "works": {}}
    entries = state.setdefault("works", {})
    import gzip
    try:
        data = json.loads(gzip.decompress((root / "catalog.json.gz").read_bytes()))
    except (OSError, ValueError) as exc:
        raise RuntimeError("missing or invalid merged catalog.json.gz") from exc
    catalog = [(str(work.get("year") or ""), work) for work in data.get("works") or []]
    mapped_ids = SM.mapped_subject_ids(root, data)
    candidates = []
    skipped_no_bangumi = 0
    dir_names = {}

    def _names(directory: Path):
        if directory not in dir_names:
            try:
                dir_names[directory] = {p.name for p in directory.iterdir()}
            except OSError:
                dir_names[directory] = set()
        return dir_names[directory]

    restrict_years = only_years is not None
    only_years = {str(y) for y in (only_years or [])}
    for order, (year, work) in enumerate(catalog):
        if restrict_years and year not in only_years:
            continue
        rel = str(work.get("path") or "").strip("/")
        d = root / rel
        if not rel or not d.is_dir():
            continue
        poster_missing = posters and not _image_present(d, "poster", _names(d))
        ep_missing = []
        tmdb = str(work.get("tmdb") or "").strip()
        if stills and tmdb_key and tmdb:
            for season in work.get("seasons") or []:
                sn = int(season.get("season") or 1)
                targets = _episode_targets(d, sn)
                for ep in season.get("episodes") or []:
                    en = int(ep.get("ep") or 0)
                    nfo = targets.get(en)
                    if (en and nfo and not _image_present(
                            nfo.parent, nfo.stem + "-thumb", _names(nfo.parent))):
                        ep_missing.append((sn, en, nfo))
        if not poster_missing and not ep_missing:
            continue
        bid = ""
        if poster_missing:
            nfo_bangumi, nfo_tmdb = _nfo_ids(d)
            bid = _resolve_bangumi_id(root, mapped_ids, work, nfo_bangumi, nfo_tmdb)
            if not bid:
                skipped_no_bangumi += 1
                continue
        candidates.append((0 if poster_missing else 1, order, year, work, d,
                           poster_missing,
                           ep_missing[:max(0, int(max_stills_per_work))], bid))
    # Poster candidates first, then stills-only; stable within each tier.
    eligible = []
    stamp = int(now or time.time())
    for item in sorted(candidates, key=lambda row: (row[0], row[1])):
        wid = str(item[3].get("id") or item[3].get("path"))
        row = entries.get(wid) or {}
        if int(row.get("retry_after") or 0) > stamp:
            continue
        eligible.append(item)
    report = {"started_at": dt.datetime.fromtimestamp(stamp, dt.timezone.utc).isoformat(),
              "selected": 0, "poster_written": 0, "stills_written": 0,
              "failed": 0, "skipped": skipped_no_bangumi,
              "skipped_no_bangumi_id": skipped_no_bangumi,
              "skipped_no_cover": 0,
              "tmdb_enabled": bool(tmdb_key), "works": []}
    last_request = 0.0
    max_selected = max(0, int(limit))
    for (_priority, _order, year, work, d, poster_missing, ep_missing, bid) in eligible:
        if report["selected"] >= max_selected:
            break
        wid = str(work.get("id") or work.get("path"))
        result = {"id": wid, "bangumi_id": bid, "year": year,
                  "path": work.get("path"), "poster": "skip", "stills": 0}
        errors = []
        try:
            if poster_missing:
                url = f"https://api.bgm.tv/v0/subjects/{bid}"
                time.sleep(max(0, request_delay - (time.monotonic() - last_request)))
                subject = json.loads(_get(url, timeout=timeout))
                last_request = time.monotonic()
                image = (subject.get("images") or {}).get("large") or (subject.get("images") or {}).get("common")
                if not image or urllib.parse.urlsplit(image).scheme != "https":
                    # No cover upstream: do not let it consume this run's image
                    # limit or count as a failed work; recheck after a week.
                    entries[wid] = {
                        "year": year, "path": work.get("path"),
                        "status": "skipped_no_cover",
                        "retry_after": stamp + 7 * 86400,
                        "error": "Bangumi subject has no valid HTTPS cover",
                    }
                    report["skipped_no_cover"] += 1
                    report["skipped"] += 1
                    continue
                time.sleep(max(0, request_delay - (time.monotonic() - last_request)))
                data = _get(image, timeout=timeout)
                last_request = time.monotonic()
                suffix = Path(urllib.parse.urlparse(image).path).suffix.lower()
                name = "poster" + (suffix if suffix in IMAGE_EXT else ".jpg")
                _write_image(d, d / name, data, name)
                result["poster"] = "written"
                report["poster_written"] += 1
            for sn, en, nfo in ep_missing:
                tid = str(work.get("tmdb") or "")
                if not tid:
                    raise ValueError("no TMDB series id in catalog")
                url = f"https://api.themoviedb.org/3/tv/{urllib.parse.quote(tid)}/season/{sn}/episode/{en}"
                headers = {"Accept": "application/json"}
                if len(tmdb_key) > 64:
                    headers["Authorization"] = f"Bearer {tmdb_key}"
                else:
                    url += "?api_key=" + urllib.parse.quote(tmdb_key)
                time.sleep(max(0, request_delay - (time.monotonic() - last_request)))
                info = json.loads(_get(url, headers=headers, timeout=timeout))
                last_request = time.monotonic()
                still = info.get("still_path")
                if not still:
                    raise ValueError(f"TMDB has no still for S{sn:02d}E{en:02d}")
                time.sleep(max(0, request_delay - (time.monotonic() - last_request)))
                data = _get("https://image.tmdb.org/t/p/original" + still, timeout=timeout)
                last_request = time.monotonic()
                out = nfo.with_name(nfo.stem + "-thumb.jpg")
                _write_image(d, out, data, out.name)
                result["stills"] += 1
                report["stills_written"] += 1
            entries[wid] = {"year": year, "path": work.get("path"), "status": "ok",
                            "updated_at": dt.datetime.fromtimestamp(stamp, dt.timezone.utc).isoformat()}
        except (OSError, ValueError, urllib.error.URLError, json.JSONDecodeError) as exc:
            errors.append(str(exc)[:300])
            entries[wid] = {"year": year, "path": work.get("path"), "status": "failed",
                            "retry_after": stamp + 86400, "error": errors[0]}
            report["failed"] += 1
        report["selected"] += 1
        result["errors"] = errors
        report["works"].append(result)
    state["updated_at"] = dt.datetime.fromtimestamp(stamp, dt.timezone.utc).isoformat()
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    (root / REPORT).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report
