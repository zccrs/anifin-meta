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
import meta_core as MC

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
    return MC.git_index_blobs(root)


def subject_ids(root, catalog, fallback_roots=()):
    roots = [Path(root)] + [Path(x) for x in fallback_roots]
    state = None
    for base in roots:
        path = base / "automation/bangumi-state.json"
        if path.exists():
            state = json.loads(path.read_text())
            break
    if state is None:
        if fallback_roots:
            state = {"subjects": {}}
        else:
            state = json.loads((Path(root) / "automation/bangumi-state.json").read_text())
    by_work = {}
    for sid, row in state.get("subjects", {}).items():
        wid = row.get("work_id")
        if sid.isdigit() and wid:
            by_work.setdefault(wid, set()).add(sid)
    result = {}
    unresolved = []
    for work in catalog["works"]:
        ids = set(by_work.get(work["id"], set()))
        for base in roots:
            nfo = base / work["path"] / "tvshow.nfo"
            if not nfo.exists():
                continue
            try:
                node = ET.parse(nfo).getroot()
            except (OSError, ET.ParseError):
                continue
            sid = (node.findtext("bangumiid") or "").strip()
            if not sid:
                sid = next(((n.text or "").strip() for n in node.findall("uniqueid")
                            if (n.get("type") or "").lower() == "bangumi"), "")
            if sid.isdigit():
                ids = ids | {sid}
            break
        if len(ids) == 1:
            result[work["id"]] = next(iter(ids))
        elif not ids:
            unresolved.append(work["id"])
    if unresolved:
        from subject_map import mapped_subject_ids
        mapped = {}
        for base in roots:
            mapped = mapped_subject_ids(base, catalog)
            if mapped:
                break
        for wid in unresolved:
            if wid in mapped:
                result[wid] = mapped[wid]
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


def plan(root, extra_paths, template, token, now, limit=10, fetch_fn=fetch,
         catalog=None, fallback_roots=()):
    if not template:
        print("Danmaku sync disabled: DANMAKU_FEED_URL is not configured")
        return {}
    if "{bangumi_id}" not in template or urllib.parse.urlsplit(template).scheme != "https":
        raise ValueError("DANMAKU_FEED_URL must be an HTTPS template with {bangumi_id}")
    if catalog is None:
        catalog = json.loads(gzip.decompress((root / "catalog.json.gz").read_bytes()))
    ids = subject_ids(root, catalog, fallback_roots=fallback_roots)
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
    prov_entries = []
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
                if len(data) > MAX_RESPONSE:
                    raise ValueError("episode exceeds GitHub file size limit")
                sha = blob_hash(data)
                if current != ("100644", sha):
                    writes[path] = data
                    prov_entries.append({
                        "path": path, "work_id": str(wid), "bangumi_id": str(sid),
                        "season": ep["season"], "episode": ep["episode"],
                        "source": feed["source"].get("name") or "",
                        "license": feed["source"].get("license") or "",
                    })
                managed[path] = sha
        except (OSError, ValueError, TypeError, KeyError, ET.ParseError) as exc:
            # Never log a URL or token supplied by the operator.
            print(f"Danmaku {wid}: {type(exc).__name__}")
            error = True
        entries[wid] = {"last_attempt": now, "retry_after": now + (6 * 3600 if error else 7 * 86400),
                        "episodes": sorted([list(k) for k in paths]), "managed": managed}
    if prov_entries:
        MC.merge_provenance(root, writes, "danmaku_feed", prov_entries,
                            key_fields=("path",), source="licensed-feed")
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
    rows, seen = [], set()
    for page in range(1, 501):
        url = ("https://api.bilibili.com/pgc/season/index/result?season_type=1&page=%d&pagesize=50"
               "&sort=0&type=1&area=-1&style_id=-1&season_version=-1&spoken_language_type=-1" % page)
        d = _json(url)
        if d.get("code", 0) != 0 or not isinstance(d.get("data"), dict):
            raise ValueError("Bilibili index request failed")
        data = d.get("data") or {}
        items = data.get("list") or []
        fresh = [item for item in items if item.get("season_id") not in seen]
        if items and not fresh:
            raise ValueError("Bilibili index repeated a page")
        for item in fresh:
            sid = item.get("season_id")
            if sid not in seen:
                seen.add(sid)
                rows.append(item)
        if not items or not data.get("has_next"):
            break
        time.sleep(0.15)
    else:
        raise ValueError("Bilibili index pagination incomplete")
    return rows


def _bili_season(sid):
    data = _json("https://api.bilibili.com/pgc/view/web/season?season_id=%d" % int(sid))
    if data.get("code", 0) != 0 or not isinstance(data.get("result"), dict):
        raise ValueError("Bilibili season request failed")
    return data["result"]


def _bili_xml(cid):
    raw = _http("https://comment.bilibili.com/%s.xml" % cid, timeout=30)
    if not raw:
        return ""
    if len(raw) > MAX_RESPONSE:
        raise ValueError("compressed danmaku exceeds size limit")
    if raw.lstrip().startswith(b"<"):
        decoded = raw
    else:
        wrapped = len(raw) >= 2 and raw[0] & 15 == 8 and (raw[0] * 256 + raw[1]) % 31 == 0
        decoder = zlib.decompressobj(31 if raw[:2] == b"\x1f\x8b" else 15 if wrapped else -15)
        decoded = decoder.decompress(raw, MAX_RESPONSE + 1)
        if len(decoded) > MAX_RESPONSE or not decoder.eof or decoder.unused_data:
            raise ValueError("incomplete or oversized danmaku")
    if len(decoded) > MAX_RESPONSE:
        raise ValueError("danmaku exceeds size limit")
    xml = decoded.decode("utf-8")
    if ET.fromstring(xml).tag != "i":
        raise ValueError("invalid danmaku XML")
    return xml


def _bili_ep_no(ep, idx=None):
    for key in ("title", "long_title", "share_copy"):
        value = str(ep.get(key) or "").strip()
        m = re.fullmatch(r"(\d{1,4})", value) or re.search(
            r"(?:第\s*|\b(?:EP|E)\s*)(\d{1,4})(?:\s*[话話集]|\b)", value, re.I)
        if m:
            n = int(m.group(1))
            if 0 < n <= 999:
                return n
    return None


def _platform_bili_refs(root, work_id):
    path = root / "platforms.json"
    if not path.exists():
        return []
    try:
        rows = json.loads(path.read_text())
    except (OSError, ValueError):
        return []
    row = rows.get(work_id) if isinstance(rows, dict) else None
    refs = []
    for item in (row or {}).get("platforms") or []:
        if not isinstance(item, dict) or item.get("site") != "bilibili":
            continue
        m = re.search(r"/(md|ss)(\d+)", str(item.get("url") or ""))
        if m:
            refs.append((m.group(1), int(m.group(2))))
    return refs


def _bili_media_season(media_id):
    data = _json("https://api.bilibili.com/pgc/review/user?media_id=%d" % int(media_id))
    if data.get("code", 0) != 0:
        raise ValueError("Bilibili media request failed")
    sid = (((data.get("result") or {}).get("media") or {}).get("season_id"))
    if not sid:
        raise ValueError("Bilibili media has no season")
    return int(sid)


def _match_platform_season(seasons, refs, season_fn, media_fn):
    """仅对单季作品、平台链接唯一且集数完全一致时采用平台映射。"""
    if len(seasons) != 1 or not refs:
        return {}
    sids = set()
    for kind, num in refs:
        sids.add(num if kind == "ss" else int(media_fn(num)))
    if len(sids) != 1:
        return {}
    sid = sids.pop()
    season = season_fn(sid)
    eps = [e for e in (season.get("episodes") or []) if e.get("cid")]
    want = len(seasons[0].get("episodes") or [])
    if not want or len(eps) != want:
        return {}
    return {int(seasons[0].get("season") or 1): sid}


def _match_bili_season(work, seasons, index_rows):
    aliases = []
    title0 = str(work.get("title") or "")
    if title0:
        aliases.append(title0)
    for k in ("original_title", "originaltitle"):
        if work.get(k):
            aliases.append(str(work.get(k)))
    if not aliases:
        return {}
    sn_map = {int(s.get("season") or 1): set() for s in seasons}
    multi = len(seasons) > 1
    for item in index_rows:
        it_title = str(item.get("title") or "")
        it_base = _norm_title(it_title)
        it_sn = _season_no(it_title)
        if not it_base or not item.get("season_id"):
            continue
        for alias in aliases:
            a_base = _norm_title(alias)
            if not a_base or a_base != it_base:
                continue
            a_sn = _season_no(alias)
            for sn in list(sn_map):
                # 单季作品按作品标题里的季号匹配（例如「转生就是剑 第二季」seasons=[2]）；
                # 多季作品必须严格匹配内部季号；索引标题无季号视为第1季。
                if multi:
                    if it_sn != sn:
                        continue
                else:
                    want = a_sn or sn
                    if it_sn != want:
                        continue
                sn_map[sn].add(int(item.get("season_id")))
    return {sn: next(iter(ids)) for sn, ids in sn_map.items() if len(ids) == 1}


def danmaku_document(wid, bangumi_id, season, episode, source, xml):
    """Build the default Bilibili XML sidecar document."""
    info = MC.attribution("bilibili_danmaku")
    return {"schema": 1, "work_id": wid, "bangumi_id": bangumi_id,
            "season": season, "episode": episode, "source": source,
            "license": source.get("license") or info["license"],
            "provenance": {"name": info["name"], "url": info["url"],
                           "license": source.get("license") or info["license"]},
            "format": "xml", "revision": str(int(time.time())), "data": xml}


def plan_bilibili(root, extra_paths, now, limit=10, index_fn=_bili_index, season_fn=_bili_season,
                  xml_fn=_bili_xml, media_fn=_bili_media_season,
                  catalog=None, fallback_roots=()):
    """默认弹幕模式：自动从 B站番剧索引匹配作品，按集 cid 下载 B站 XML 弹幕。"""
    if catalog is None:
        catalog = json.loads(gzip.decompress((root / "catalog.json.gz").read_bytes()))
    ids = subject_ids(root, catalog, fallback_roots=fallback_roots)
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
    prov_entries = []
    for _, wid, work, seasons, paths, pending in tasks[:limit]:
        prev = entries.get(wid, {})
        managed = dict(prev.get("managed") or {})
        err = False
        try:
            smap = _match_bili_season(work, seasons, index_rows)
            if not smap:
                try:
                    refs = _platform_bili_refs(root, wid)
                    smap = _match_platform_season(seasons, refs, season_fn, media_fn)
                except (OSError, ValueError, TypeError, KeyError) as exc:
                    print(f"Danmaku {wid} platform: {type(exc).__name__}")
                    smap = {}
            if not smap:
                raise ValueError("no bilibili season match")
            for sn, sid in smap.items():
                season = season_fn(sid)
                eps = season.get("episodes") or []
                ep_map = {}
                for idx, ep in enumerate(eps, 1):
                    cid = ep.get("cid")
                    number = _bili_ep_no(ep)
                    if not cid or number is None:
                        continue
                    # Duplicate episode numbers are ambiguous, including specials.
                    ep_map[number] = cid if number not in ep_map else None
                for (psn, pn), path in list(pending.items()):
                    if psn != sn:
                        continue
                    cid = ep_map.get(pn)
                    if not cid:
                        continue
                    xml = xml_fn(cid)
                    if not xml:
                        continue
                    source = {"name": "哔哩哔哩", "url": "https://www.bilibili.com/bangumi/play/ss%s" % sid,
                              "cid": int(cid), "license": "哔哩哔哩弹幕网用户使用协议"}
                    obj = danmaku_document(wid, ids.get(wid, ""), psn, pn, source, xml)
                    data = encode(obj)
                    if len(data) > MAX_RESPONSE:
                        raise ValueError("episode too large")
                    sha = blob_hash(data)
                    cur = index.get(path)
                    if cur and (cur[0] != "100644" or managed.get(path) != cur[1]):
                        continue
                    if cur != ("100644", sha):
                        writes[path] = data
                        prov_entries.append({
                            "path": path, "work_id": str(wid),
                            "bangumi_id": str(ids.get(wid, "")),
                            "season": psn, "episode": pn, "cid": int(cid),
                            "source": "bilibili",
                            "license": source["license"],
                        })
                    managed[path] = sha
        except Exception as exc:
            print(f"Danmaku {wid}: {type(exc).__name__}")
            err = True
        entries[wid] = {"last_attempt": now, "retry_after": now + (6 * 3600 if err else 7 * 86400),
                        "episodes": sorted([list(k) for k in paths]), "managed": managed}
    if prov_entries:
        MC.merge_provenance(root, writes, "danmaku_bilibili", prov_entries,
                            key_fields=("path",), source="bilibili",
                            license=MC.attribution("bilibili_danmaku")["license"])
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
        MC.apply_writes(root, writes)
        if args.paths_file:
            Path(args.paths_file).write_bytes(MC.paths_bytes(writes))


if __name__ == "__main__":
    main()
