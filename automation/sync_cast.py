#!/usr/bin/env python3
"""Import Bangumi character/voice-actor metadata into per-work cast.json sidecars."""
import argparse
import gzip
import json
import os
import socket
import time
import urllib.error
import urllib.request
import urllib.parse
from pathlib import Path

from sync_danmaku import subject_ids

STATE = "automation/cast-state.json"
API = "https://api.bgm.tv"
UA = "AnifinMetadataSync/1.0 (+https://github.com/zccrs/anifin-meta)"


DEFAULT_TIMEOUT = 25


def _timeout():
    """Per-request timeout; overridable for slow links via ANIFIN_CAST_TIMEOUT."""
    raw = os.environ.get("ANIFIN_CAST_TIMEOUT", "").strip()
    if raw:
        try:
            value = float(raw)
        except ValueError:
            value = 0
        if value > 0:
            return value
    return DEFAULT_TIMEOUT


RETRIES = 1


def _get(url, binary=False):
    """Fetch a URL, retrying once on timeout/connection errors.

    api.bgm.tv (Cloudflare) intermittently stalls a single request while the
    same subject answers instantly on a retry, so a transient timeout should
    not burn the work's six-hour retry window.
    """
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    data = None
    for attempt in range(RETRIES + 1):
        try:
            with urllib.request.urlopen(req, timeout=_timeout()) as r:
                data = r.read(16 * 1024 * 1024 + 1)
            break
        except (TimeoutError, socket.timeout, urllib.error.URLError) as exc:
            if isinstance(exc, urllib.error.URLError) and not isinstance(
                    getattr(exc, "reason", None), (TimeoutError, socket.timeout)):
                raise
            if attempt >= RETRIES:
                raise
            time.sleep(0.5)
    if len(data) > 16 * 1024 * 1024:
        raise ValueError("response too large")
    return data if binary else json.loads(data)


def _image_url(actor):
    imgs = actor.get("images") or {}
    return imgs.get("small") or imgs.get("medium") or imgs.get("grid") or ""


def _fetch_webp(root, aid, url, fetch_bytes):
    if not url:
        return "", b""
    rel = f"cast/{aid}.webp"
    dest = root / rel
    if dest.exists() and dest.stat().st_size > 100:
        return "/api/img?path=" + urllib.parse.quote("cast/" + str(aid) + ".webp", safe=""), b""
    try:
        raw = fetch_bytes(url)
        if len(raw) < 100:
            return "", b""
        from PIL import Image  # type: ignore
        import io
        im = Image.open(io.BytesIO(raw)).convert("RGB")
        if max(im.size) > 240:
            im.thumbnail((240, 240))
        buf = io.BytesIO()
        im.save(buf, "WEBP", quality=86)
        raw = buf.getvalue()
        return "/api/img?path=" + urllib.parse.quote("cast/" + str(aid) + ".webp", safe=""), raw
    except Exception:
        return "", b""


def plan_cast(root, now, limit=30, chars_fn=None, img_fn=None):
    root = Path(root)
    limit = max(0, int(limit))
    catalog = json.loads(gzip.decompress((root / "catalog.json.gz").read_bytes()))
    ids = subject_ids(root, catalog)
    state_path = root / STATE
    state = json.loads(state_path.read_text()) if state_path.exists() else {"works": {}}
    entries = state.setdefault("works", {})
    tasks = []
    for work in catalog["works"]:
        wid = work["id"]
        if wid not in ids:
            continue
        cast_path = work["path"] + "/cast.json"
        if (root / cast_path).exists():
            continue
        prev = entries.get(wid, {})
        if now < int(prev.get("retry_after", 0)):
            continue
        tasks.append((int(prev.get("last_attempt", 0)), wid, work, ids[wid]))
    tasks.sort(key=lambda x: (x[0], x[1]))
    writes = {}
    if chars_fn is None:
        chars_fn = lambda sid: _get(f"{API}/v0/subjects/{sid}/characters")
    if img_fn is None:
        img_fn = lambda url: _get(url, binary=True)
    for _, wid, work, sid in tasks[:limit]:
        pending_imgs = {}
        prev = entries.get(wid, {})
        try:
            chars = chars_fn(sid) or []
            actors, seen = [], set()
            for ch in chars:
                if not isinstance(ch, dict) or ch.get("type", 1) != 1:
                    continue
                role = str(ch.get("name") or "")
                for actor in ch.get("actors") or []:
                    if not isinstance(actor, dict):
                        continue
                    name = str(actor.get("name") or "")
                    if not name or (name, role) in seen:
                        continue
                    seen.add((name, role))
                    aid = str(actor.get("id") or "")
                    if not aid.isdigit():
                        import hashlib
                        aid = "h" + hashlib.sha1(name.encode()).hexdigest()[:12]
                    image, img_data = _fetch_webp(root, aid, _image_url(actor), img_fn)
                    if img_data:
                        pending_imgs[f"cast/{aid}.webp"] = img_data
                    actors.append({"name": name, "role": role, "image": image})
                    if len(actors) >= 30:
                        break
                if len(actors) >= 30:
                    break
            if actors:
                writes.update(pending_imgs)
                pending_imgs.clear()
                obj = {"source": "bangumi", "subject_id": int(sid), "actors": actors}
                writes[work["path"] + "/cast.json"] = (
                    json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
                entries[wid] = {"last_attempt": now, "retry_after": now + 7 * 86400, "cast_count": len(actors)}
            else:
                entries[wid] = {"last_attempt": now, "retry_after": now + 7 * 86400, "cast_count": 0}
        except Exception as exc:
            print(f"Cast {wid}: {type(exc).__name__}")
            entries[wid] = {"last_attempt": now, "retry_after": now + 6 * 3600}
    if tasks and limit:
        writes[STATE] = (json.dumps(state, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()
    print(f"Cast scan: eligible={len(tasks)}, attempted={min(max(0, limit), len(tasks))}, files={len(writes)}")
    return writes


def apply_writes(root, writes):
    root = Path(root).resolve()
    for name, data in writes.items():
        dest = root / name
        if not dest.resolve().is_relative_to(root) or dest.is_symlink():
            raise ValueError("unsafe destination: " + name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".anifin-tmp")
        tmp.write_bytes(data)
        os.replace(tmp, dest)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=".")
    ap.add_argument("--limit", type=int, default=30)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--paths-file")
    a = ap.parse_args()
    writes = plan_cast(Path(a.root), int(time.time()), a.limit)
    if a.apply:
        apply_writes(a.root, writes)
        if a.paths_file:
            Path(a.paths_file).write_bytes(b"".join(p.encode() + b"\0" for p in writes))


if __name__ == "__main__":
    main()
