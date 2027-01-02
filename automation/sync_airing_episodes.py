#!/usr/bin/env python3
"""Automatic new-episode sync for airing works in the metadata repository.

Runs in GitHub Actions (airing-refresh.yml). Mirrors app/meta_auto's sources:
- TMDB first (works even when no Bangumi mapping exists; handles merged seasons by matching existing air dates);
- Bangumi public search/API fallback for works without TMDB id.
Only appends newly aired episodes to catalog.json.gz; never overwrites existing episodes.
"""
import argparse
import datetime as dt
import gzip
import html
import json
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

import meta_core as MC
import sync_bangumi as SB

ROOT = Path(__file__).resolve().parent.parent
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36"


def _http(url, timeout=25):
    last = None
    for i in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
            return urllib.request.urlopen(req, timeout=timeout).read()
        except Exception as exc:
            last = exc
            time.sleep(1 + i)
    raise last


def _date(value):
    m = re.search(r"(\d{4})\D+(\d{1,2})\D+(\d{1,2})", str(value or ""))
    return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}" if m else ""


def _strip(text):
    return html.unescape(re.sub(r"<[^>]+>", " ", text or "")).strip()


def _season_number_text(value):
    """Extract a season number from a Bangumi subject title."""
    t = str(value or "")
    m = re.search(r"第\s*([0-9一二三四五六七八九十]+)\s*[季部期]", t)
    if not m:
        m = re.search(r"Season\s*(\d+)", t, re.I)
    if not m:
        return 0
    v = m.group(1)
    if v.isdigit():
        return int(v)
    return {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7,
            "八": 8, "九": 9, "十": 10}.get(v, 0)


def _work_season(work):
    """Season number of the work's primary catalog season (seasons[0].season first)."""
    seasons = work.get("seasons") or []
    for item in seasons:
        if isinstance(item, dict) and item.get("season") is not None:
            try:
                return int(item["season"])
            except (TypeError, ValueError):
                pass
    try:
        return int(work.get("season_number") or 1)
    except (TypeError, ValueError):
        return 1


def _target_season(work):
    """Return (season_number, season_dict) for the work's primary season."""
    seasons = work.get("seasons") or []
    want = _work_season(work)
    for item in seasons:
        if not isinstance(item, dict):
            continue
        try:
            if int(item.get("season") or 1) == want:
                return want, item
        except (TypeError, ValueError):
            continue
    for item in seasons:
        if isinstance(item, dict):
            try:
                return int(item.get("season") or 1), item
            except (TypeError, ValueError):
                continue
    season = {"season": want, "episodes": []}
    work["seasons"] = [season]
    return want, season


def parse_tmdb_season(page, season):
    out = []
    for part in (page or "").split('<div class="card" ')[1:]:
        me = re.search(r'data-episode-number="(\d+)"', part)
        if not me:
            continue
        ep = int(me.group(1))
        mt = re.search(r'<div class="episode_title">.*?<h3[^>]*>\s*<a[^>]*>(.*?)</a>', part, re.S)
        mo = re.search(r'<div class="overview">\s*<p>(.*?)</p>', part, re.S)
        md = re.search(r'<span class="date">([^<]*)</span>', part)
        mr = re.search(r'episode_rating_[^>]*>.*?star[^>]*></span>\s*(\d+)', part, re.S)
        out.append({"ep": ep, "name": _strip(mt.group(1)) if mt else f"第{ep}集",
                    "plot": _strip(mo.group(1)) if mo else "",
                    "aired": _date(md.group(1)) if md else "",
                    "rating": (f"{float(mr.group(1)) / 10:.1f}" if mr else "")})
    d = {x["ep"]: x for x in out}
    return [d[k] for k in sorted(d)]


def _ep_rows(work):
    rows = []
    for si, s in enumerate(work.get("seasons") or []):
        if not isinstance(s, dict):
            continue
        sn = int(s.get("season") or si + 1)
        for e in s.get("episodes") or []:
            if isinstance(e, dict):
                rows.append({"sn": sn, "ep": int(e.get("ep") or 0), "aired": _date(e.get("aired"))})
    return rows


def _select_new(candidates, existing_eps, today):
    """Filter upstream candidates down to genuinely new, already-aired episodes.

    * Skip entirely when there is no baseline (no existing episodes and no dates):
      otherwise a missing ``latest`` date would re-append the whole season.
    * Always diff by episode number, and additionally require air dates newer than
      the latest existing air date when dates are available.
    """
    existing_nums = set()
    existing_dates = []
    for e in existing_eps or []:
        if not isinstance(e, dict):
            continue
        num = str(e.get("ep", "")).strip()
        if num.isdigit():
            existing_nums.add(int(num))
        aired = _date(e.get("aired"))
        if aired:
            existing_dates.append(aired)
    latest = max(existing_dates) if existing_dates else ""
    if not existing_nums and not latest:
        return []
    out, seen = [], set()
    for item in sorted(candidates or [], key=lambda x: (x.get("aired") or "", int(x.get("ep") or 0))):
        try:
            ep = int(item.get("ep") or 0)
        except (TypeError, ValueError):
            continue
        aired = _date(item.get("aired"))
        if ep <= 0 or ep in existing_nums or ep in seen:
            continue
        if not aired or aired > today:
            continue
        if latest and aired <= latest:
            continue
        seen.add(ep)
        out.append(item)
    return out


def _tmdb_new(work, today):
    tid = str(work.get("tmdb") or "").strip()
    if not tid.isdigit():
        return []
    season, target = _target_season(work)
    try:
        page = _http(f"https://www.themoviedb.org/tv/{tid}/season/{season}?language=zh-CN").decode("utf-8", "ignore")
    except Exception:
        return []
    eps = parse_tmdb_season(page, season)
    if not eps:
        return []
    return _select_new(eps, target.get("episodes") or [], today)


def _known_bangumi_id(work, root):
    """Reuse an existing bangumi-state mapping or tvshow.nfo bangumiid when present."""
    wid = str(work.get("id") or "")
    if root is not None and wid:
        state = MC.load_json(Path(root) / "automation" / "bangumi-state.json")
        subjects = state.get("subjects") if isinstance(state, dict) else None
        if isinstance(subjects, dict):
            for sid in sorted(subjects, key=lambda x: str(x)):
                item = subjects[sid]
                if isinstance(item, dict) and str(item.get("work_id") or "") == wid:
                    return str(sid)
    path = str(work.get("path") or "").strip()
    if root is not None and path:
        nfo = Path(root) / path / "tvshow.nfo"
        try:
            node = ET.parse(nfo).getroot()
            bangumi = node.findtext("bangumiid") or ""
            if not bangumi:
                bangumi = next((n.text or "" for n in node.findall("uniqueid")
                                if n.get("type", "").lower() == "bangumi"), "")
            if str(bangumi).strip():
                return str(bangumi).strip()
        except (OSError, ET.ParseError):
            pass
    return ""


def _bangumi_new(work, today, root=None):
    title = str(work.get("title") or work.get("name") or "").strip()
    if not title:
        return []
    sid = _known_bangumi_id(work, root)
    if not sid:
        base = re.sub(r"\s*第\s*[0-9一二三四五六七八九十百]+\s*[季部期].*$", "", title).strip()
        base = re.sub(r"\s*(?:Season|S)\s*\d+.*$", "", base, flags=re.I).strip() or title
        season = _work_season(work)
        try:
            q = urllib.parse.quote(base)
            data = json.loads(_http(f"https://api.bgm.tv/search/subject/{q}?type=2&responseGroup=small&max_results=5", timeout=15))
            subs = data.get("list") if isinstance(data, dict) else (data or [])
            year = str(work.get("year") or "")
            scored = []
            for x in subs or []:
                nm = str(x.get("name_cn") or x.get("name") or "")
                if not nm:
                    continue
                if title and (nm == title or title in nm):
                    sc = 30
                elif base and base in nm:
                    sc = 10
                else:
                    continue
                cand_season = _season_number_text(nm)
                if not cand_season:
                    cand_season = _season_number_text(x.get("name"))
                if season > 1:
                    if cand_season != season:
                        continue
                elif cand_season not in (0, 1):
                    continue
                if year and x.get("air_date") and str(x.get("air_date"))[:4] != year:
                    sc -= 5
                scored.append((sc, x.get("id")))
            scored.sort(key=lambda z: -z[0])
            if not scored:
                return []
            sid = scored[0][1]
        except Exception:
            return []
    if not sid:
        return []
    try:
        eps = json.loads(_http(f"https://api.bgm.tv/v0/episodes?subject_id={sid}&type=0&limit=100&offset=0", timeout=45))
        _, target = _target_season(work)
        candidates = []
        raw_eps = eps.get("data") or []
        for e in raw_eps:
            ep = SB.episode_number(e, raw_eps)
            ad = _date(e.get("airdate"))
            if ep and ad:
                candidates.append({"ep": ep, "name": str(e.get("name") or f"第{ep}集"),
                                   "plot": "", "aired": ad, "rating": ""})
        return _select_new(candidates, target.get("episodes") or [], today)
    except Exception:
        return []


def _episode_nfo(work, ep, season):
    return SB.xml_bytes("episodedetails", [
        ("title", ep.get("name")), ("plot", ep.get("plot")), ("rating", ep.get("rating")),
        ("year", work.get("year")), ("showtitle", work.get("title")),
        ("episode", ep.get("ep")), ("season", season), ("aired", ep.get("aired"))])


def _episode_prefix(tracked, path, season):
    pattern = re.compile(r"^" + re.escape(path) + rf"/Season {season:02d}/(.+) - S{season:02d}E\d+\.strm$")
    for rel in sorted(tracked or ()):
        m = pattern.match(str(rel))
        if m:
            return m.group(1)
    return ""


def _put_sidecar(root, writes, tracked, rel, data):
    """Write a placeholder sidecar without overwriting tracked or existing files."""
    if rel in (tracked or ()) or rel in writes:
        return False
    if root is not None and (Path(root) / rel).exists():
        return False
    writes[rel] = data
    return True


def sync_work(work, today, root=None, writes=None, tracked=None, api=None):
    """Append newly aired episodes to ``work``; optionally stage placeholder sidecars."""
    if api is None:
        api = SB.API()
    new = _tmdb_new(work, today) or _bangumi_new(work, today, root=root)
    if not new:
        return 0
    season_num, target = _target_season(work)
    eps = target.setdefault("episodes", [])
    existing = set()
    max_ep = 0
    for e in eps:
        if not isinstance(e, dict):
            continue
        num = str(e.get("ep", "")).strip()
        if num.isdigit():
            existing.add(int(num))
            max_ep = max(max_ep, int(num))
    path = str(work.get("path") or "").strip()
    if tracked is None:
        tracked = MC.git_tracked_paths(root) if root is not None else set()
    prefix = _episode_prefix(tracked, path, season_num) or str(work.get("title") or "episode")
    if writes is None:
        writes = {}
    added = 0
    for item in sorted(new, key=lambda x: (x.get("aired") or "", int(x.get("ep") or 0))):
        try:
            num = int(item.get("ep") or 0)
        except (TypeError, ValueError):
            num = 0
        if num <= 0 or num in existing:
            num = max_ep + 1
        if num in existing:
            continue
        ep_name = item.get("name") or f"第{num}集"
        ep_plot = item.get("plot") or ""
        untranslated = []
        translated = {}
        for field, value in (("name", ep_name), ("plot", ep_plot)):
            try:
                translated[field], pending = SB._translate_field(api, value)
            except Exception:
                translated[field] = value
                pending = bool(value) and not SB.chinese(value)
            if pending:
                untranslated.append(field)
        ep = {"ep": num, "name": translated["name"],
              "plot": translated["plot"], "aired": item.get("aired") or "",
              "rating": item.get("rating") or "", "thumb": ""}
        if untranslated:
            ep["untranslated"] = untranslated
        eps.append(ep)
        existing.add(num)
        max_ep = max(max_ep, num)
        added += 1
        if root is not None and path:
            stem = f"{path}/Season {season_num:02d}/{prefix} - S{season_num:02d}E{num:02d}"
            _put_sidecar(root, writes, tracked, stem + ".nfo", _episode_nfo(work, ep, season_num))
            _put_sidecar(root, writes, tracked, stem + ".strm",
                         f"{SB.BASE}/v/placeholder/{work.get('id')}/S{season_num:02d}E{num:02d}\n".encode())
    if added:
        eps.sort(key=lambda e: int(e.get("ep") or 0) if str(e.get("ep", "")).isdigit() else 0)
        total = 0
        for se in work.get("seasons") or []:
            if isinstance(se, dict):
                total += len(se.get("episodes") or [])
        work["episodes"] = max(int(work.get("episodes") or 0), total)
    return added


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, default=ROOT)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--paths-file", type=Path)
    args = ap.parse_args()
    root = args.root.resolve()
    cat_path = root / "catalog.json.gz"
    catalog = json.loads(gzip.decompress(cat_path.read_bytes()).decode("utf-8"))
    today = dt.date.today().isoformat()
    airing = set()
    apath = root / "airing.json"
    if apath.is_file():
        try:
            airing = {str(x.get("id")) for x in json.loads(apath.read_text(encoding="utf-8")).get("works") or []}
        except Exception:
            airing = set()
    works = catalog.get("works") or []
    cand = [w for w in works if not airing or str(w.get("id")) in airing]
    if args.limit:
        cand = cand[:args.limit]
    tracked = MC.git_tracked_paths(root)
    writes = {}
    api = SB.API()
    total = changed = 0
    for w in cand:
        try:
            n = sync_work(w, today, root=root, writes=writes, tracked=tracked, api=api)
        except Exception:
            n = 0
        if n:
            total += n
            changed += 1
            print(f"{w.get('title')}: +{n}")
    if total:
        catalog["count"] = len(works)
        raw = json.dumps(catalog, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        writes["catalog.json.gz"] = gzip.compress(raw, mtime=0)
    if args.apply and total:
        MC.apply_writes(root, writes)
        if args.paths_file:
            args.paths_file.parent.mkdir(parents=True, exist_ok=True)
            args.paths_file.write_bytes(MC.paths_bytes(writes))
        print(f"catalog updated: works={changed}, new episodes={total}")
    else:
        print(f"dry-run: works={changed}, new episodes={total}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
