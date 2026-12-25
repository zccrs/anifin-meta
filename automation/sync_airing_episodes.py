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
from pathlib import Path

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


def _tmdb_new(work, today):
    tid = str(work.get("tmdb") or "").strip()
    if not tid.isdigit():
        return []
    rows = _ep_rows(work)
    dates = {r["aired"] for r in rows if r["aired"]}
    latest = max(dates) if dates else ""
    season = int(work.get("season_number") or (work.get("seasons") or [{}])[0].get("season") or 1)
    candidates = [season] + ([1] if season != 1 else [])
    for sn in candidates:
        try:
            page = _http(f"https://www.themoviedb.org/tv/{tid}/season/{sn}?language=zh-CN").decode("utf-8", "ignore")
        except Exception:
            continue
        eps = parse_tmdb_season(page, sn)
        if not eps:
            continue
        new = [e for e in eps if e["aired"] and e["aired"] > latest and e["aired"] <= today]
        if new:
            return new
    return []


def _bangumi_new(work, today):
    title = str(work.get("title") or work.get("name") or "").strip()
    if not title:
        return []
    base = re.sub(r"\s*第\s*[0-9一二三四五六七八九十百]+\s*[季部期].*$", "", title).strip()
    base = re.sub(r"\s*(?:Season|S)\s*\d+.*$", "", base, flags=re.I).strip() or title
    try:
        q = urllib.parse.quote(base)
        data = json.loads(_http(f"https://api.bgm.tv/search/subject/{q}?type=2&responseGroup=small&max_results=5", timeout=15))
        subs = data.get("list") if isinstance(data, dict) else (data or [])
        sid = None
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
            if year and x.get("air_date") and str(x.get("air_date"))[:4] != year:
                sc -= 5
            scored.append((sc, x.get("id")))
        scored.sort(key=lambda z: -z[0])
        if scored:
            sid = scored[0][1]
        if not sid:
            return []
        eps = json.loads(_http(f"https://api.bgm.tv/v0/episodes?subject_id={sid}&type=0&limit=100&offset=0", timeout=45))
        rows = _ep_rows(work)
        latest = max([r["aired"] for r in rows if r["aired"]] or [""])
        out = []
        for e in eps.get("data") or []:
            ep = int(e.get("sort") or e.get("ep") or 0)
            ad = _date(e.get("airdate"))
            if ep and ad and ad > latest and ad <= today:
                out.append({"ep": ep, "name": str(e.get("name") or f"第{ep}集"), "plot": "",
                            "aired": ad, "rating": ""})
        return sorted(out, key=lambda x: x["air_date"] if "air_date" in x else x["aired"])
    except Exception:
        return []


def sync_work(work, today):
    new = _tmdb_new(work, today) or _bangumi_new(work, today)
    if not new:
        return 0
    rows = _ep_rows(work)
    max_ep = max([r["ep"] for r in rows] or [0])
    target = None
    for si, s in enumerate(work.get("seasons") or []):
        if isinstance(s, dict) and int(s.get("season") or si + 1) == int((work.get("seasons") or [{}])[0].get("season") or 1):
            target = s
            break
    if target is None:
        target = (work.get("seasons") or [{"season": 1, "episodes": []}])[0]
    eps = target.setdefault("episodes", [])
    added = 0
    for item in sorted(new, key=lambda x: x.get("aired") or ""):
        max_ep += 1
        eps.append({"ep": max_ep, "name": item.get("name") or f"第{max_ep}集",
                     "plot": item.get("plot") or "", "aired": item.get("aired") or "",
                     "rating": item.get("rating") or "", "thumb": ""})
        added += 1
    if added:
        work["episodes"] = len(eps)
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
    total = changed = 0
    for w in cand:
        try:
            n = sync_work(w, today)
        except Exception:
            n = 0
        if n:
            total += n
            changed += 1
            print(f"{w.get('title')}: +{n}")
    if args.apply and total:
        raw = json.dumps(catalog, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        tmp = cat_path.with_name(cat_path.name + ".tmp")
        tmp.write_bytes(gzip.compress(raw, mtime=0))
        tmp.replace(cat_path)
        if args.paths_file:
            args.paths_file.parent.mkdir(parents=True, exist_ok=True)
            args.paths_file.write_text("catalog.json.gz\n")
        print(f"catalog updated: works={changed}, new episodes={total}")
    else:
        print(f"dry-run: works={changed}, new episodes={total}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
