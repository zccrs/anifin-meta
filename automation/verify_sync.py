#!/usr/bin/env python3
"""Verify the exact staged files and that existing catalog data was preserved."""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
import re
import subprocess
import xml.etree.ElementTree as ET

from sync_bangumi import BASE, CAT


def git(*args):
    return subprocess.check_output(["git", *args])


def catalog(data):
    obj = json.loads(gzip.decompress(data))
    works = obj["works"]
    if obj.get("count") != len(works):
        raise ValueError("catalog count mismatch")
    result, paths = {}, set()
    for w in works:
        if w["id"] in result or w["path"] in paths:
            raise ValueError("duplicate work ID or path")
        result[w["id"]] = w
        paths.add(w["path"])
        for season in w.get("seasons") or []:
            nums = [e["ep"] for e in season.get("episodes") or []]
            if len(nums) != len(set(nums)):
                raise ValueError("duplicate episode: " + w["path"])
    return result


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--paths-file", required=True)
    args = p.parse_args()
    expected = set(Path(args.paths_file).read_bytes().decode().split("\0")) - {""}
    changed = set(git("diff", "--cached", "--name-only", "--no-renames", "-z").decode().split("\0")) - {""}
    if changed != expected:
        raise ValueError(f"staged path mismatch: missing={len(expected-changed)} extra={len(changed-expected)}")
    if git("diff", "--cached", "--diff-filter=D", "--no-renames", "--name-only", "-z"):
        raise ValueError("automatic deletion is forbidden")
    modified = git("diff", "--cached", "--diff-filter=M", "--no-renames", "--name-only", "-z").decode().split("\0")
    if any(name.endswith(".sources.json") for name in modified):
        raise ValueError("automatic replacement of curated sources is forbidden")
    index = {}
    for entry in git("ls-files", "-s", "-z").decode().split("\0"):
        if entry:
            meta, name = entry.split("\t", 1)
            mode, sha, stage = meta.split()
            if stage != "0":
                raise ValueError("unmerged index")
            index[name] = (mode, sha)
    streams_by_episode = {}
    for name in index:
        match = re.fullmatch(r"(.*)/Season (\d+)/.+ - S(\d+)E(\d+)\.strm", name)
        if match and int(match.group(2)) == int(match.group(3)):
            streams_by_episode.setdefault((match.group(1), int(match.group(3)), int(match.group(4))), []).append(name)
    for name in expected:
        data = Path(name).read_bytes()
        blob = hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
        if index.get(name) != ("100644", blob):
            raise ValueError("staged content mismatch: " + name)
        if name == "platforms.json":
            obj = json.loads(data)
            if not isinstance(obj, dict) or not obj:
                raise ValueError("empty platforms")
            from urllib.parse import urlsplit
            for wid, record in obj.items():
                if not wid or record.get("source") != "bangumi-data" or record.get("license") != "CC BY 4.0":
                    raise ValueError("invalid platform attribution")
                for platform in record.get("platforms") or []:
                    url = urlsplit(platform.get("url") or "")
                    if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password:
                        raise ValueError("invalid platform URL")
        if name.endswith(".nfo"):
            ET.fromstring(data)
        if name.endswith(".strm") and not data.decode().strip().startswith(BASE + "/v/placeholder/"):
            raise ValueError("invalid stream: " + name)
        if name.endswith(".sources.json"):
            obj = json.loads(data)
            match = re.search(r"/Season (\d+)/.+?S(\d+)E(\d+)(?:[^/]*)\.sources\.json$", name)
            if (not match or not isinstance(obj, dict) or obj.get("schema") != 1
                    or obj.get("season") != int(match[1])
                    or int(match[1]) != int(match[2]) or obj.get("episode") != int(match[3])
                    or obj.get("default_index") != 0 or not isinstance(obj.get("sources"), list)
                    or not 1 <= len(obj["sources"]) <= 12):
                raise ValueError("invalid episode sources: " + name)
            for source in obj["sources"]:
                if not isinstance(source, dict):
                    raise ValueError("invalid episode sources: " + name)
                url = source.get("magnet") or source.get("torrent_url") or ""
                if not url.startswith(("magnet:?", "https://", "http://")):
                    raise ValueError("invalid source URL: " + name)
        if name.endswith(".danmaku.json"):
            from sync_danmaku import validate_feed
            obj = json.loads(data)
            match = re.search(r"/Season (\d+)/.+?S(\d+)E(\d+)(?:[^/]*)\.danmaku\.json$", name)
            if not isinstance(obj, dict):
                raise ValueError("invalid danmaku sidecar: " + name)
            # 两种合法格式：旧 feed sidecar 的 episode 为对象；默认B站自动采集为顶层字段。
            if isinstance(obj.get("episode"), dict):
                ep = obj["episode"]
            else:
                ep = {"season": obj.get("season"), "episode": obj.get("episode"),
                      "format": obj.get("format"), "data": obj.get("data")}
            if (not match or obj.get("schema") != 1 or not obj.get("work_id")
                    or int(match[1]) != int(match[2]) or ep.get("season") != int(match[1])
                    or ep.get("episode") != int(match[3])):
                raise ValueError("invalid danmaku sidecar: " + name)
            fmt, payload = ep.get("format"), ep.get("data")
            if fmt == "xml":
                if not isinstance(payload, str):
                    raise ValueError("invalid danmaku xml: " + name)
                ET.fromstring(payload)
            elif fmt == "json":
                if not isinstance(payload, (list, dict)):
                    raise ValueError("invalid danmaku json: " + name)
            else:
                raise ValueError("invalid danmaku format: " + name)
            src = obj.get("source") or {}
            if not isinstance(src, dict) or not all(isinstance(src.get(k), str) and src[k].strip()
                                                     for k in ("name", "url", "license")):
                raise ValueError("missing danmaku source attribution: " + name)
        if re.fullmatch(r"动漫/.+/cast\.json", name):
            obj = json.loads(data)
            if (not isinstance(obj, dict) or obj.get("source") != "bangumi"
                    or not isinstance(obj.get("subject_id"), int)
                    or not isinstance(obj.get("actors"), list)):
                raise ValueError("invalid cast sidecar: " + name)
            for actor in obj["actors"]:
                if (not isinstance(actor, dict)
                        or not isinstance(actor.get("name"), str) or not actor["name"].strip()
                        or not isinstance(actor.get("role"), str)
                        or not isinstance(actor.get("image"), str)):
                    raise ValueError("invalid cast actor: " + name)
                image = actor["image"]
                if not image:
                    continue
                match = re.fullmatch(r"/api/img\?path=cast%2[Ff]([0-9A-Za-z_.-]+)\.webp", image)
                if not match:
                    raise ValueError("invalid cast image reference: " + name)
                ref = "cast/" + match.group(1) + ".webp"
                if ref not in index and ref not in expected:
                    raise ValueError("missing cast image: " + ref)
        if re.fullmatch(r"cast/[0-9A-Za-z_.-]+\.webp", name) and data[:4] != b"RIFF":
            raise ValueError("invalid cast image: " + name)
        if re.fullmatch(r"cast/[0-9A-Za-z_.-]+\.webp", name) and data[8:12] != b"WEBP":
            raise ValueError("invalid cast image: " + name)
    if CAT in expected:
        before = catalog(git("show", "HEAD:" + CAT))
        after = catalog(Path(CAT).read_bytes())
        for wid, old in before.items():
            if wid not in after:
                raise ValueError("removed work: " + wid)
            new = after[wid]
            for key, value in old.items():
                if key not in ("seasons", "episodes") and new.get(key) != value:
                    raise ValueError("changed curated work field: " + wid + "/" + key)
            for season in old.get("seasons") or []:
                target = next((s for s in new.get("seasons") or [] if s["season"] == season["season"]), {})
                new_eps = {e["ep"]: e for e in target.get("episodes") or []}
                if any(new_eps.get(e["ep"]) != e for e in season.get("episodes") or []):
                    raise ValueError("changed curated episode: " + wid)
        for wid, w in after.items():
            previous = before.get(wid, {})
            old_eps = {(s["season"], e["ep"]) for s in previous.get("seasons") or []
                       for e in s.get("episodes") or []}
            if wid not in before and w["path"] + "/tvshow.nfo" not in index:
                raise ValueError("missing show NFO: " + w["path"])
            for season in w.get("seasons") or []:
                for ep in season.get("episodes") or []:
                    n = ep["ep"]
                    if (season["season"], n) in old_eps:
                        continue
                    streams = streams_by_episode.get((w["path"], season["season"], n), [])
                    if len(streams) != 1 or streams[0][:-5] + ".nfo" not in index:
                        raise ValueError(f"missing or ambiguous episode files: {w['path']} S{season['season']}E{n}")
    print(f"Verified {len(expected)} staged files; catalog preservation checks passed")


if __name__ == "__main__":
    main()
