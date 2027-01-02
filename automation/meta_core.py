#!/usr/bin/env python3
"""Shared metadata helpers used by online sync scripts and the local app refresh.

Both the GitHub Actions automation (``builtin_meta/automation``) and the app's
local refresh (``app/meta_auto.py``) go through this module for:

* reading ``catalog.json.gz`` / ``airing.json``;
* resolving airing works by id;
* writing files atomically;
* source/license attribution and ``provenance/*.json`` bookkeeping;
* tolerating checkouts (or local overlay folders) that are not Git repositories.
"""
from __future__ import annotations

import gzip
import json
import os
import subprocess
import time
from pathlib import Path

CATALOG = "catalog.json.gz"
AIRING = "airing.json"
PROVENANCE_DIR = "provenance"

# Attribution used in generated sidecars and provenance records.  These are
# metadata facts (not a relicensing of third-party content); see NOTICE.md.
ATTRIBUTION = {
    "bangumi": {
        "name": "Bangumi 番组计划",
        "url": "https://bgm.tv/",
        "license": "CC BY-SA 3.0",
        "terms": "https://bgm.tv/about/copyright",
    },
    "bilibili_danmaku": {
        "name": "哔哩哔哩",
        "url": "https://www.bilibili.com/",
        "license": "哔哩哔哩弹幕网用户使用协议",
        "terms": "https://www.bilibili.com/protocal/licence.html",
    },
    "bangumi-data": {
        "name": "bangumi-data",
        "url": "https://github.com/bangumi-data/bangumi-data",
        "license": "CC BY 4.0",
        "terms": "https://creativecommons.org/licenses/by/4.0/",
    },
    "public-rss": {
        "name": "公开 RSS 索引",
        "url": "",
        "license": "来源站点公开 RSS（仅保存链接与元数据，详见 NOTICE.md）",
        "terms": "",
    },
}


def attribution(source):
    """Return a copy of a known source attribution record."""
    return dict(ATTRIBUTION.get(str(source or ""), {}))


def license_fields(source):
    """Convenience mapping for adding provenance/license fields to sidecars."""
    info = attribution(source)
    out = {}
    if info.get("license"):
        out["license"] = info["license"]
    if info.get("url"):
        out["source_url"] = info["url"]
    return out


def load_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as fh:
            value = json.load(fh)
    except (OSError, ValueError):
        return default
    return value


def load_catalog(root):
    """Load ``catalog.json.gz`` from a metadata root (str or Path)."""
    path = Path(root) / CATALOG
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        return json.load(fh)


def airing_path(root, explicit=None):
    """Locate ``airing.json``: explicit path, env override, then root."""
    candidates = []
    if explicit:
        candidates.append(Path(explicit))
    env = os.environ.get("ANIFIN_AIRING_FILE", "").strip()
    if env:
        p = Path(env)
        candidates.append(p if p.is_absolute() else Path(root) / p)
    candidates.append(Path(root) / AIRING)
    for p in candidates:
        if p.is_file():
            return p
    return None


def load_airing(root, explicit=None):
    """Return the decoded airing.json document, or None when unavailable."""
    path = airing_path(root, explicit)
    if path is None:
        return None
    data = load_json(path)
    if not isinstance(data, dict) or not isinstance(data.get("works"), list):
        return None
    return data


def airing_ids(root, explicit=None):
    """Return the set of works listed in airing.json, or None when missing."""
    data = load_airing(root, explicit)
    if data is None:
        return None
    return {str(x.get("id")) for x in data["works"]
            if isinstance(x, dict) and x.get("id")}


def git_tracked_paths(root):
    """Paths tracked by Git, or an empty set for non-Git local layers."""
    try:
        raw = subprocess.check_output(["git", "-C", str(root), "ls-files", "-z"],
                                      stderr=subprocess.DEVNULL)
    except (OSError, subprocess.CalledProcessError, FileNotFoundError):
        return set()
    return set(raw.decode("utf-8", "replace").split("\0")) - {""}


def git_index_blobs(root):
    """Return ``{path: (mode, sha)}`` for the Git index; empty outside Git."""
    try:
        raw = subprocess.check_output(["git", "-C", str(root), "ls-files", "-s", "-z"],
                                      stderr=subprocess.DEVNULL)
    except (OSError, subprocess.CalledProcessError, FileNotFoundError):
        return {}
    result = {}
    for row in raw.decode("utf-8", "replace").split("\0"):
        if not row:
            continue
        meta, name = row.split("\t", 1)
        parts = meta.split()
        if len(parts) < 3 or parts[2] != "0":
            raise ValueError("unmerged index")
        result[name] = (parts[0], parts[1])
    return result


def ensure_relative(root, name):
    """Validate that ``name`` stays inside ``root`` and is not a symlink."""
    root = Path(root).resolve()
    rel = Path(str(name))
    if rel.is_absolute() or ".." in rel.parts:
        raise ValueError("unsafe destination: " + str(name))
    dest = root / rel
    resolved = dest.resolve()
    if not resolved.is_relative_to(root):
        raise ValueError("unsafe destination: " + str(name))
    if dest.is_symlink():
        raise ValueError("unsafe destination: " + str(name))
    # Reject writing through a symlinked parent directory.
    cur = root
    for part in rel.parts[:-1]:
        cur = cur / part
        if cur.is_symlink():
            raise ValueError("unsafe destination: " + str(name))
    return dest


def apply_writes(root, writes):
    """Atomically write ``{relative_path: bytes}`` under ``root``."""
    root = Path(root)
    for name, data in writes.items():
        dest = ensure_relative(root, name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".anifin-tmp")
        tmp.write_bytes(data)
        os.replace(tmp, dest)


def paths_bytes(writes):
    return b"".join(str(p).encode() + b"\0" for p in writes)


def _prov_key(entry, fields):
    return tuple(str(entry.get(f, "")) for f in fields)


def merge_provenance(root, writes, kind, entries, key_fields=("path",),
                     source="", license="", existing_root=None):
    """Merge provenance entries into ``provenance/<kind>.json`` in ``writes``.

    Existing entries (from ``writes`` when chained in one run, or from disk under
    ``existing_root`` / ``root``) are preserved and de-duplicated by ``key_fields``.
    Returns the relative path added to ``writes``, or ``""`` when there is
    nothing to record.
    """
    entries = [e for e in (entries or []) if isinstance(e, dict)]
    if not entries:
        return ""
    rel = f"{PROVENANCE_DIR}/{kind}.json"
    base = None
    if rel in writes:
        try:
            base = json.loads(writes[rel].decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            base = None
    if base is None:
        for base_root in (existing_root, root):
            if not base_root:
                continue
            path = Path(base_root) / rel
            if path.is_file():
                base = load_json(path)
                if base is not None:
                    break
    base = base if isinstance(base, dict) else {}
    old_entries = base.get("entries") if isinstance(base.get("entries"), list) else []
    result, index = [], {}
    if not isinstance(old_entries, list):
        old_entries = []
    for row in old_entries:
        if not isinstance(row, dict):
            continue
        key = _prov_key(row, key_fields)
        if key not in index:
            index[key] = len(result)
            result.append(row)
    for row in entries:
        key = _prov_key(row, key_fields)
        if key in index:
            result[index[key]] = row
        else:
            index[key] = len(result)
            result.append(row)
    doc = {
        "schema": 1,
        "kind": kind,
        "source": source or base.get("source") or "",
        "license": license or base.get("license") or "",
        "updated": time.strftime("%Y-%m-%d"),
        "count": len(result),
        "entries": result,
    }
    writes[rel] = (json.dumps(doc, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()
    return rel
