#!/usr/bin/env python3
"""Import complete episode danmaku from an explicitly configured licensed feed."""
import argparse
import concurrent.futures
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zlib

from video_sources import episode_files

STATE = "automation/danmaku-state.json"
MAX_RESPONSE = 32 * 1024 * 1024


def encode(obj):
    return (json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()


def blob_hash(data):
    return hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()


class SameOriginRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        a, b = urllib.parse.urlsplit(req.full_url), urllib.parse.urlsplit(newurl)
        if (a.scheme, a.netloc) != (b.scheme, b.netloc):
            raise ValueError("cross-origin redirect rejected")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(template, token, bangumi_id):
    if "{bangumi_id}" not in template:
        raise ValueError("feed URL must contain {bangumi_id}")
    url = template.replace("{bangumi_id}", str(int(bangumi_id)))
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("feed must use HTTPS without URL credentials")
    headers = {"Accept": "application/json", "User-Agent": "AnifinMetadata/1.0"}
    if token:
        headers["Authorization"] = "Bearer " + token
    opener = urllib.request.build_opener(SameOriginRedirect())
    with opener.open(urllib.request.Request(url, headers=headers), timeout=45) as response:
        data = response.read(MAX_RESPONSE + 1)
    if len(data) > MAX_RESPONSE:
        raise ValueError("feed response exceeds size limit; no partial data imported")
    return json.loads(data)


def index_blobs(root):
    data = subprocess.check_output(["git", "-C", str(root), "ls-files", "-s", "-z"]).decode()
    result = {}
    for row in data.split("\0"):
        if row:
            meta, path = row.split("\t", 1)
            mode, sha, stage = meta.split()
            if stage != "0":
                raise ValueError("unmerged index")
            result[path] = (mode, sha)
    return result


def subject_ids(root, catalog):
    state = json.loads((root / "automation/bangumi-state.json").read_text())
    by_work = {}
    for sid, row in state.get("subjects", {}).items():
        wid = row.get("work_id")
        if sid.isdigit() and wid:
            by_work.setdefault(wid, set()).add(sid)
    result = {}
    for work in catalog["works"]:
        ids = by_work.get(work["id"], set())
        try:
            node = ET.parse(root / work["path"] / "tvshow.nfo").getroot()
            sid = (node.findtext("bangumiid") or "").strip()
            if not sid:
                sid = next(((n.text or "").strip() for n in node.findall("uniqueid")
                            if (n.get("type") or "").lower() == "bangumi"), "")
            if sid.isdigit():
                ids = ids | {sid}
        except (OSError, ET.ParseError):
            pass
        if len(ids) == 1:
            result[work["id"]] = next(iter(ids))
    return result


def validate_feed(feed, sid):
    if not isinstance(feed, dict) or str(feed.get("bangumi_id")) != sid:
        raise ValueError("feed subject mismatch")
    source = feed.get("source")
    if not isinstance(source, dict) or not all(isinstance(source.get(k), str) and source[k].strip()
                                               for k in ("name", "url", "license")):
        raise ValueError("source attribution and license required")
    if not isinstance(feed.get("episodes"), list):
        raise ValueError("invalid episodes")
    seen = set()
    for ep in feed["episodes"]:
        if not isinstance(ep, dict):
            raise ValueError("invalid episode")
        sn, n = ep.get("season"), ep.get("episode")
        if type(sn) is not int or type(n) is not int or sn < 1 or n < 1 or (sn, n) in seen:
            raise ValueError("invalid or duplicate episode number")
        seen.add((sn, n))
        fmt, payload = ep.get("format"), ep.get("data")
        if fmt == "xml":
            if not isinstance(payload, str):
                raise ValueError("XML payload must be a string")
            ET.fromstring(payload)
        elif fmt == "json":
            if not isinstance(payload, (list, dict)):
                raise ValueError("JSON payload must be an array or object")
        else:
            raise ValueError("unsupported payload format")


def plan(root, extra_paths, template, token, now, limit=10, fetch_fn=fetch):
    if not template:
        print("Danmaku sync disabled: DANMAKU_FEED_URL is not configured")
        return {}
    if "{bangumi_id}" not in template or urllib.parse.urlsplit(template).scheme != "https":
        raise ValueError("DANMAKU_FEED_URL must be an HTTPS template with {bangumi_id}")
    catalog = json.loads(gzip.decompress((root / "catalog.json.gz").read_bytes()))
    ids = subject_ids(root, catalog)
    files, _ = episode_files(root, extra_paths)
    index = index_blobs(root)
    state_path = root / STATE
    state = json.loads(state_path.read_text()) if state_path.exists() else {"works": {}}
    entries = state.setdefault("works", {})
    tasks = []
    for work in catalog["works"]:
        wid = work["id"]
        if wid not in ids:
            continue
        paths = {}
        for season in work.get("seasons") or []:
            sn = int(season["season"])
            for ep in season.get("episodes") or []:
                n = int(ep["ep"])
                candidates = files.get((work["path"], sn, n), [])
                if len(candidates) == 1:
                    paths[(sn, n)] = candidates[0][:-len(".sources.json")] + ".danmaku.json"
        if not paths:
            continue
        prev = entries.get(wid, {})
        old = {tuple(x) for x in prev.get("episodes", [])}
        if now < int(prev.get("retry_after", 0)) and not (set(paths) - old):
            continue
        tasks.append((int(prev.get("last_attempt", 0)), wid, ids[wid], paths))
    tasks.sort(key=lambda x: (x[0], x[1]))
    writes = {}
    for _, wid, sid, paths in tasks[:limit]:
        prev = entries.get(wid, {})
        managed = dict(prev.get("managed") or {})
        error = False
        try:
            feed = fetch_fn(template, token, sid)
            validate_feed(feed, sid)
            for ep in feed["episodes"]:
                key = (ep["season"], ep["episode"])
                path = paths.get(key)
                if not path:
                    continue
                current = index.get(path)
                # Preserve manually created or edited files.
                if current and (current[0] != "100644" or managed.get(path) != current[1]):
                    continue
                if not current and (root / path).exists():
                    continue
                obj = {"schema": 1, "work_id": wid, "bangumi_id": sid,
                       "source": feed["source"], "episode": ep}
                data = encode(obj)
                if len(data) >= 95 * 1024 * 1024:
                    raise ValueError("episode exceeds GitHub file size limit")
                sha = blob_hash(data)
                if current != ("100644", sha):
                    writes[path] = data
                managed[path] = sha
        except (OSError, ValueError, TypeError, KeyError, ET.ParseError) as exc:
            # Never log a URL or token supplied by the operator.
            print(f"Danmaku {wid}: {type(exc).__name__}")
            error = True
        entries[wid] = {"last_attempt": now, "retry_after": now + (6 * 3600 if error else 7 * 86400),
                        "episodes": sorted([list(k) for k in paths]), "managed": managed}
    if tasks and limit:
        writes[STATE] = encode(state)
    print(f"Danmaku: eligible={len(tasks)}, attempted={min(limit, len(tasks))}, files={len(writes)}")
    return writes


def _norm_title(value):
    t = re.sub(r"<[^>]+>", "", str(value or ""))
    t = re.sub(r"\s*(?:第\s*[0-9一二三四五六七八九十]+\s*[季部期]|Season\s*\d+)\s*$", "", t, flags=re.I)
    return re.sub(r"[\W_]+", "", t.casefold())


def _season_no(value):
    t = str(value or "")
    m = re.search(r"第\s*([0-9一二三四五六七八九十]+)\s*[季部期]", t)
    if m:
        v = m.group(1)
        return int(v) if v.isdigit() else {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}.get(v, 1)
    m = re.search(r"Season\s*(\d+)", t, re.I)
    return int(m.group(1)) if m else 1


def _http(url, timeout=25):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 AnifinMetadata/1.0",
        "Referer": "https://www.bilibili.com/", "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read(32 * 1024 * 1024 + 1)


def _json(url):
    raw = _http(url)
    if len(raw) > 32 * 1024 * 1024:
        raise ValueError("response too large")
    return json.loads(raw)


def _bili_index():
    rows = []
    for page in range(1, 80):
        url = ("https://api.bilibili.com/pgc/season/index/result?season_type=1&page=%d&pagesize=50"
               "&sort=0&type=1&area=-1&style_id=-1&season_version=-1&spoken_language_type=-1" % page)
        d = _json(url)
        data = d.get("data") or {}
        items = data.get("list") or []
        rows.extend(items)
        if not items or not data.get("has_next"):
            break
        time.sleep(0.15)
    return rows


def _bili_season(sid):
    return _json("https://api.bilibili.com/pgc/view/web/season?season_id=%d" % int(sid)).get("result") or {}


def _bili_xml(cid):
    raw = _http("https://comment.bilibili.com/%s.xml" % cid, timeout=30)
    if not raw:
        return ""
    try:
        if raw[:2] == b"\x1f\x8b":
            import gzip as _gz
            xml = _gz.decompress(raw).decode("utf-8", "ignore")
        else:
            xml = zlib.decompress(raw, -15).decode("utf-8", "ignore")
    except Exception:
        xml = raw.decode("utf-8", "ignore")
    return xml if "<i" in xml else ""


def _bili_ep_no(ep, idx):
    for key in ("title", "long_title", "share_copy"):
        m = re.search(r"(\d{1,4})", str(ep.get(key) or ""))
        if m:
            n = int(m.group(1))
            if 0 < n <= 999:
                return n
    return idx


def _match_bili_season(work, seasons, index_rows):
    aliases = []
    try:
        root_title = str(work.get("title") or "")
        aliases.append(root_title)
        # originaltitle from nfo is available to aliases_for elsewhere; cheaply add work fields
        for k in ("original_title", "originaltitle"):
            if work.get(k):
                aliases.append(str(work.get(k)))
    except Exception:
        pass
    if not aliases:
        return {}
    base_set = {_norm_title(a) for a in aliases if _norm_title(a)}
    sn_map = {}
    for s in seasons:
        sn = int(s.get("season") or 1)
        sn_map[sn] = None
    # exact / base match with season number
    for item in index_rows:
        it_title = str(item.get("title") or "")
        it_norm = _norm_title(it_title)
        if not it_norm:
            continue
        for alias in aliases:
            a_norm = _norm_title(alias)
            if not a_norm:
                continue
            if it_norm == a_norm or it_norm == _norm_title(alias + " " + ("第%d季" % _season_no(alias))):
                # exact title: season from item title if work has one season, else map by title
                if len(seasons) == 1:
                    sn_map[int(seasons[0].get("season") or 1)] = int(item.get("season_id"))
                else:
                    sn = _season_no(it_title)
                    if sn in sn_map:
                        sn_map[sn] = int(item.get("season_id"))
                break
        # base title matches for multi-season: item title contains alias and season marker
        for sn in list(sn_map):
            if sn_map[sn] is not None:
                continue
            for alias in aliases:
                a_norm = _norm_title(alias)
                if a_norm and a_norm in it_norm:
                    it_sn = _season_no(it_title)
                    if (len(seasons) > 1 and it_sn == sn) or (len(seasons) == 1 and it_sn in (0, 1, sn)):
                        sn_map[sn] = int(item.get("season_id"))
                        break
        if all(v is not None for v in sn_map.values()):
            break
    return {sn: sid for sn, sid in sn_map.items() if sid}


def plan_bilibili(root, extra_paths, now, limit=10, index_fn=_bili_index, season_fn=_bili_season, xml_fn=_bili_xml):
    """默认弹幕模式：自动从 B站番剧索引匹配作品，按集 cid 下载 B站 XML 弹幕。"""
    catalog = json.loads(gzip.decompress((root / "catalog.json.gz").read_bytes()))
    ids = subject_ids(root, catalog)
    files, _ = episode_files(root, extra_paths)
    index = index_blobs(root)
    state_path = root / STATE
    state = json.loads(state_path.read_text()) if state_path.exists() else {"works": {}}
    entries = state.setdefault("works", {})
    try:
        index_rows = index_fn()
    except Exception as exc:
        print(f"Danmaku Bilibili index failed: {type(exc).__name__}")
        return {}
    tasks = []
    for work in catalog["works"]:
        wid = work["id"]
        seasons = [s for s in (work.get("seasons") or []) if isinstance(s, dict)]
        paths = {}
        for season in seasons:
            sn = int(season["season"])
            for ep in season.get("episodes") or []:
                n = int(ep["ep"])
                candidates = files.get((work["path"], sn, n), [])
                if len(candidates) == 1:
                    paths[(sn, n)] = candidates[0][:-len(".sources.json")] + ".danmaku.json"
        if not paths:
            continue
        prev = entries.get(wid, {})
        old = {tuple(x) for x in prev.get("episodes", [])}
        if now < int(prev.get("retry_after", 0)) and not (set(paths) - old):
            continue
        # Only works with at least one episode missing a danmaku file.
        pending = {}
        for (sn, n), path in paths.items():
            cur = index.get(path)
            if cur and cur[0] == "100644" and (prev.get("managed") or {}).get(path) == cur[1]:
                continue
            if not cur and (root / path).exists():
                continue
            pending[(sn, n)] = path
        if pending:
            tasks.append((int(prev.get("last_attempt", 0)), wid, work, seasons, paths, pending))
    tasks.sort(key=lambda x: (x[0], x[1]))
    writes = {}
    for _, wid, work, seasons, paths, pending in tasks[:limit]:
        prev = entries.get(wid, {})
        managed = dict(prev.get("managed") or {})
        err = False
        try:
            smap = _match_bili_season(work, seasons, index_rows)
            if not smap:
                raise ValueError("no bilibili season match")
            for sn, sid in smap.items():
                season = season_fn(sid)
                eps = season.get("episodes") or []
                ep_map = {}
                for idx, ep in enumerate(eps, 1):
                    cid = ep.get("cid") or ep.get("id")
                    if not cid:
                        continue
                    ep_map[_bili_ep_no(ep, idx)] = cid
                for (psn, pn), path in list(pending.items()):
                    if psn != sn:
                        continue
                    cid = ep_map.get(pn)
                    if not cid:
                        continue
                    xml = xml_fn(cid)
                    if not xml:
                        continue
                    obj = {"schema": 1, "work_id": wid, "bangumi_id": ids.get(wid, ""),
                           "season": psn, "episode": pn,
                           "source": {"name": "哔哩哔哩", "url": "https://www.bilibili.com/bangumi/play/ss%s" % sid,
                                      "cid": int(cid), "license": "哔哩哔哩弹幕网用户使用协议"},
                           "format": "xml", "revision": str(int(time.time())), "data": xml}
                    data = encode(obj)
                    if len(data) >= 95 * 1024 * 1024:
                        raise ValueError("episode too large")
                    sha = blob_hash(data)
                    cur = index.get(path)
                    if cur and (cur[0] != "100644" or managed.get(path) != cur[1]):
                        continue
                    if cur != ("100644", sha):
                        writes[path] = data
                    managed[path] = sha
        except Exception as exc:
            print(f"Danmaku {wid}: {type(exc).__name__}")
            err = True
        entries[wid] = {"last_attempt": now, "retry_after": now + (6 * 3600 if err else 7 * 86400),
                        "episodes": sorted([list(k) for k in paths]), "managed": managed}
    if tasks and limit:
        writes[STATE] = encode(state)
    print(f"Danmaku Bilibili: eligible={len(tasks)}, attempted={min(limit, len(tasks))}, files={len(writes)}")
    return writes


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=".")
    parser.add_argument("--input-paths")
    parser.add_argument("--paths-file")
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    root = Path(args.root).resolve()
    extra = Path(args.input_paths).read_bytes().decode().split("\0") if args.input_paths else []
    feed_url = os.getenv("DANMAKU_FEED_URL", "")
    if feed_url:
        writes = plan(root, extra, feed_url, os.getenv("DANMAKU_FEED_TOKEN", ""),
                      int(time.time()), max(0, args.limit))
    else:
        writes = plan_bilibili(root, extra, int(time.time()), max(0, args.limit))
    if args.apply:
        for name, data in writes.items():
            dest = root / name
            if not dest.resolve().is_relative_to(root) or dest.is_symlink():
                raise ValueError("unsafe destination")
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(dest.name + ".anifin-tmp")
            tmp.write_bytes(data)
            os.replace(tmp, dest)
        if args.paths_file:
            Path(args.paths_file).write_bytes(b"".join(p.encode() + b"\0" for p in writes))


if __name__ == "__main__":
    main()
