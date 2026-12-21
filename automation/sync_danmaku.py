#!/usr/bin/env python3
"""Import complete episode danmaku from an explicitly configured licensed feed."""
import argparse
import concurrent.futures
import gzip
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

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
    writes = plan(root, extra, os.getenv("DANMAKU_FEED_URL", ""), os.getenv("DANMAKU_FEED_TOKEN", ""),
                  int(time.time()), max(0, args.limit))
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
