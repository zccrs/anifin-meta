#!/usr/bin/env python3
"""Collect per-episode download sources without replacing curated files.

Quality scoring adapted from Anifin tools/collect_download_sources.py.
"""
import argparse
import concurrent.futures
import datetime as dt
import gzip
import html as _html
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

import meta_core as MC

TRUSTED_GROUPS = (
    "lolihouse", "喵萌", "豌豆", "桜都", "樱都", "nekomoe", "ani", "千夏", "幻樱",
    "极影", "dmg", "cass", "caso", "vcb", "dbd", "ai-raws", "shr", "诸神",
    "天月", "雪飘", "白月", "星空", "花语", "轻之国度", "漫猫", "爱恋", "kita",
    "北宇治", "sweetsub", "霜庭", "动漫国", "天使动漫", "haruhana", "mce",
    "记录", "loli", "7³acg", "xy-sub", "comicat", "sakurato", "subsplease",
)

BAD_TOKENS = (
    "预告", "pv", "cm ", "ncop", "nced", "menu", "ost", "ova", "oad",
    "特典", "sp", "总集篇", "總集篇", "剧场版", "劇場版", "广告", "广告片段",
)

REJECT_QUALITY = ("cam", "ts版", "枪版", "槍版", "广告", "watermark", "水印")

def reject_release(title):
    low = str(title or "").lower()
    t = str(title or "")
    if any(x in low for x in REJECT_QUALITY):
        return True
    for b in BAD_TOKENS:
        if b == "sp":
            if re.search(r"(?<![a-z])sp(?![a-z])", low):
                return True
        elif b in low:
            return True
    if "vostfr" in low and not any(x in t for x in ("简", "繁", "中字", "中文字幕", "内嵌", "内封", "双语")):
        return True
    return False

def quality_info(title):
    t = str(title or "")
    low = t.lower()
    sc = 0
    q = {}
    reasons = []
    if "2160p" in low or "4k" in low:
        sc += 1000
        q["resolution"] = "2160p"
        reasons.append("4K/2160p")
    elif "1080p" in low or "1080" in low:
        sc += 500
        q["resolution"] = "1080p"
        reasons.append("1080p")
    elif "720p" in low:
        sc += 150
        q["resolution"] = "720p"
        reasons.append("720p")
    elif "480p" in low:
        sc += 30
        q["resolution"] = "480p"
        reasons.append("480p")
    if any(x in low for x in ("10bit", "hi10", "ma10")):
        sc += 160
        q["bit_depth"] = 10
        reasons.append("10bit")
    elif "8bit" in low:
        q["bit_depth"] = 8
    if "hevc" in low or "x265" in low or "h.265" in low:
        sc += 25
        q["video_codec"] = "HEVC"
        reasons.append("HEVC")
    elif "avc" in low or "x264" in low or "h.264" in low:
        q["video_codec"] = "AVC"
    if "bdrip" in low or "bd-rip" in low or re.search(r"\bbd\b", low):
        sc += 80
        q["media"] = "BDRip"
        reasons.append("BDRip")
    elif "webrip" in low or "web-dl" in low or "webdl" in low or "web dl" in low:
        sc += 50
        q["media"] = "WEB-DL"
        reasons.append("WEB-DL")
    if any(x in t for x in ("简", "繁", "中字", "中文字幕", "简体", "繁体", "内嵌", "内封")):
        sc += 70
        q["subtitles"] = "中文"
        reasons.append("中文字幕")
    if any(x in t for x in ("双语", "双語", "简日", "繁日", "简繁", "繁简")):
        sc += 20
        reasons.append("双语/多语")
    if "4k" in low and any(x in t for x in ("修复", "修復", "重制", "重製", "remaster")):
        sc += 300
        reasons.append("4K修复/重制")
    grp = ""
    m = re.match(r"\s*[\[【]([^\]】]{1,32})[\]】]", t)
    if m:
        grp = m.group(1)
        q["group"] = grp
        if any(g in grp.lower() for g in TRUSTED_GROUPS):
            sc += 50
            reasons.append("可信字幕组")
    return sc, q, reasons

def candidate_from_item(source, item, ep, batch=False, ep_range=None, season=1):
    title = str(item.get("title") or "").strip()
    if not title or reject_release(title):
        return None
    torrent = str(item.get("torrent") or "").strip()
    infohash = str(item.get("infohash") or "").strip()
    magnet = torrent if torrent.startswith("magnet:") else ""
    if not magnet and infohash:
        dn = urllib.parse.quote(title[:80])
        magnet = f"magnet:?xt=urn:btih:{infohash}&dn={dn}"
    if not magnet and torrent and not torrent.startswith("http"):
        return None
    if not magnet and not (torrent.startswith("http://") or torrent.startswith("https://")):
        return None
    sc, q, reasons = quality_info(title)
    size = item.get("size")
    try:
        size = int(size) if size else None
    except Exception:
        size = None
    out = {
        "source": source["id"],
        "season": int(season or 1),
        "release_title": title,
        "magnet": magnet,
        "infohash": infohash,
        "torrent_url": "" if magnet else torrent,
        "size": size or 0,
        "pub": str(item.get("pub") or ""),
        "page_url": str(item.get("link") or "").strip(),
        "score": sc,
        "quality": q,
    }
    if batch:
        out["batch"] = True
        out["episode_range"] = list(ep_range) if ep_range else None
    else:
        out["episode"] = ep
    return out

# Each site lists mirror URLs in preference order; a host that times out or
# refuses the connection falls through to the next mirror (mikanime.tv is often
# unreachable while mikanani.me answers, and vice versa).
SITES = {
    "mikan_cn": (
        "https://mikanime.tv/RSS/Search?searchstr={query}",
        "https://mikanani.me/RSS/Search?searchstr={query}",
    ),
    "dmhy": (
        "https://www.dmhy.org/topics/rss/rss.xml?keyword={query}",
    ),
    "acg_rip": (
        "https://acg.rip/.xml?term={query}",
    ),
    "nyaa": (
        "https://nyaa.si/?page=rss&q={query}&c=1_2",
    ),
}
STATE = "automation/video-source-state.json"
CATALOG = "catalog.json.gz"
UA = "AnifinMetadata/1.0 (+https://github.com/zccrs/anifin-meta)"


EXTRA_SITES = ("anime_garden", "anibt")


# 一个站点在本轮扫描里连续失败这么多次（非 HTTPError 的宿主级错误），
# 就认为它在本次运行内不可用，后面所有作品都不再逐个等它的超时。
DEAD_AFTER = 3


class SiteHealth(object):
    """Per-run circuit breaker for public source sites.

    A dead host (DNS/TLS/timeout) fails identically for every work, so each
    work would otherwise pay the full socket timeout.  We only mark a site
    dead after several consecutive host-level failures inside one run, and
    any successful response resets its counter.
    """

    def __init__(self, threshold=DEAD_AFTER):
        self.threshold = max(1, int(threshold))
        self._lock = threading.Lock()
        self._fatal = {}
        self.dead = set()

    def is_dead(self, site):
        return site in self.dead

    def record_ok(self, site):
        with self._lock:
            self._fatal.pop(site, None)

    def record_fatal(self, site):
        with self._lock:
            count = self._fatal.get(site, 0) + 1
            self._fatal[site] = count
            if count >= self.threshold:
                self.dead.add(site)


def rss_items(data):
    root = ET.fromstring(data)
    if root.tag.rsplit("}", 1)[-1] not in ("rss", "RDF", "feed"):
        raise ValueError("not an RSS or Atom feed")
    out = []
    for item in root.iter():
        if item.tag.rsplit("}", 1)[-1] not in ("item", "entry"):
            continue
        fields = {e.tag.rsplit("}", 1)[-1]: (e.text or "").strip() for e in item}
        torrent = ""
        size = 0
        for e in item:
            tag = e.tag.rsplit("}", 1)[-1]
            if tag == "enclosure" or (tag == "link" and e.get("rel") == "enclosure"):
                torrent = e.get("url") or e.get("href") or ""
                try:
                    size = int(e.get("length") or 0)
                except ValueError:
                    pass
                break
        if not torrent:
            link = fields.get("link", "")
            if link.startswith("magnet:") or link.endswith(".torrent"):
                torrent = link
        ih = fields.get("infoHash") or fields.get("infohash") or ""
        if not ih and torrent.startswith("magnet:"):
            match = re.search(r"urn:btih:([0-9a-fA-F]{40})", torrent)
            ih = match.group(1) if match else ""
        out.append({"title": fields.get("title", ""), "torrent": torrent,
                    "infohash": ih, "size": size,
                    "link": fields.get("link") or "",
                    "pub": fields.get("pubDate") or fields.get("published") or fields.get("updated") or ""})
    return out


def search_urls(site, title):
    query = urllib.parse.quote(title, safe="")
    return [template.format(query=query) for template in SITES[site]]


def search(site, title):
    last = None
    for url in search_urls(site, title):
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/rss+xml, application/xml, text/xml, */*"})
        try:
            with urllib.request.urlopen(req, timeout=20) as response:
                data = response.read(8_000_001)
            if len(data) > 8_000_000:
                raise ValueError("RSS response too large")
            return rss_items(data)
        except (TimeoutError, socket.timeout, urllib.error.URLError, OSError, ValueError) as exc:
            last = exc
            continue
    raise last if last is not None else RuntimeError("no mirror configured for " + site)


def normalized(text):
    return re.sub(r"[\W_]+", "", str(text or "").casefold())


def episode_number(title):
    for pattern in (r"\bS\d{1,2}E(\d{1,4})\b", r"\bEP?\s*(\d{1,4})\b",
                    r"第\s*(\d{1,4})\s*[话話集]",
                    r"[-–—]\s*(\d{1,4})\s*(?:[\[\(（【]|$)",
                    r"[\[\(（【](\d{1,3})[\]\)）】]"):
        match = re.search(pattern, title, re.I)
        if match:
            n = int(match.group(1))
            return n if 1 <= n <= 300 else None
    return None


def release_season(title):
    match = re.search(r"\bS(\d{1,2})E\d+", title, re.I)
    if not match:
        match = re.search(r"\b(?:season|s)\s*(\d{1,2})\b", title, re.I)
    if match:
        return int(match.group(1))
    match = re.search(r"第\s*([0-9一二三四五六七八九十百]+)\s*季", title)
    if match:
        return _cn_num(match.group(1))
    match = re.search(r"(?<!\d)(\d{1,2})\s*期", title)
    if match:
        return int(match.group(1))
    match = re.search(r"[ⅡⅢⅣⅤⅥⅦⅧⅨ]", title)
    if match:
        return {"Ⅱ": 2, "Ⅲ": 3, "Ⅳ": 4, "Ⅴ": 5, "Ⅵ": 6, "Ⅶ": 7, "Ⅷ": 8, "Ⅸ": 9}[match.group(0)]
    return None


def release_year(title):
    """Extract the release year from a torrent title, ignoring resolutions."""
    text = re.sub(r"\b\d{3,4}\s*[xX×]\s*\d{3,4}\b", " ", str(title or ""))
    match = re.search(r"(?<!\d)(19\d{2}|20\d{2})(?!\d)", text)
    return int(match.group(1)) if match else None


def older_release(title, work):
    """True when a season-less release predates the catalog entry's season."""
    declared = title_season(work)
    year = str(work.get("year") or "").strip()
    if not declared or declared <= 1 or not year.isdigit():
        return False
    released = release_year(title)
    return bool(released and released < int(year) - 1)


def matches_title(title, aliases):
    release = normalized(title)
    return any((len(a) >= 4 or (len(a) >= 3 and re.search(r"[\u3400-\u9fff]", a)))
               and a in release for a in (normalized(x) for x in aliases))


def _cn_num(text):
    text = str(text or "")
    if text.isdigit():
        return int(text)
    digits = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
              "六": 6, "七": 7, "八": 8, "九": 9}
    if text == "十":
        return 10
    if text.startswith("十"):
        return 10 + digits.get(text[1:], 0)
    if "十" in text:
        a, _, b = text.partition("十")
        return digits.get(a, 1) * 10 + digits.get(b, 0)
    return digits.get(text)


def title_season(work):
    """Return the absolute season number shown in the catalog title, if any."""
    title = str(work.get("title") or "")
    m = re.search(r"第\s*([0-9一二三四五六七八九十百]+)\s*[季部期]", title)
    if m:
        return _cn_num(m.group(1))
    m = re.search(r"\b(?:Season|Part)\s*(\d+)", title, re.I)
    if m:
        return int(m.group(1))
    m = re.search(r"\bS(\d{1,2})\b", title, re.I)
    return int(m.group(1)) if m else None


def season_mapping(work, seasons):
    """Map a single-entry catalog entry's absolute release season to its internal season."""
    if len(seasons) != 1:
        return {}
    internal = next(iter(seasons))
    absolute = title_season(work)
    if absolute and absolute != internal:
        return {absolute: internal}
    return {}


def episode_files(root, extra_paths=()):
    # The index includes paths omitted by sparse checkout.
    paths = set(MC.git_tracked_paths(root)) | set(extra_paths)
    root = Path(root)
    if not paths and root.is_dir():
        # Local update layer is a plain directory, not a Git checkout.
        try:
            paths = {p.relative_to(root).as_posix() for p in root.rglob("*.strm")}
        except OSError:
            paths = set()
    result = {}
    for path in paths:
        match = re.fullmatch(r"(.*)/Season (\d+)/.+?S(\d+)E(\d+)(?:.*)?\.strm", path)
        if not match or int(match[2]) != int(match[3]):
            continue
        key = (match[1], int(match[3]), int(match[4]))
        result.setdefault(key, []).append(path[:-5] + ".sources.json")
    # Existing curated source files must never be overwritten.
    return result, {p for p in paths if p.endswith(".sources.json")}


def _filename_aliases(root, work):
    """Original-language titles from episode file names (e.g. romaji names).

    The catalog title and tvshow.nfo often hold only the Chinese title, while
    release sites index the show by its romaji/Japanese name. Episode NFO and
    .strm file names keep that name ("Code Geass  Dakkan no Rozé - S01E01.nfo").
    """
    out = []
    try:
        seasons = sorted((root / work["path"]).glob("Season *"))
    except (OSError, KeyError, TypeError):
        return out
    for folder in seasons[:3]:
        try:
            files = sorted(folder.glob("*.nfo"))[:1] + sorted(folder.glob("*.strm"))[:1]
        except OSError:
            continue
        for path in files:
            stem = re.sub(r"\s*-\s*S\d{1,2}E\d{1,3}.*$", "", path.stem)
            stem = re.sub(r"\s*\(\d{4}\)$", "", stem)
            stem = re.sub(r"\s+", " ", stem).strip()
            if stem:
                out.append(stem)
        if out:
            break
    return out


def aliases_for(root, work):
    aliases = [work.get("title") or ""]
    try:
        node = ET.parse(root / work["path"] / "tvshow.nfo").getroot()
        aliases += [node.findtext("originaltitle") or "", node.findtext("title") or "",
                    node.findtext("sorttitle") or ""]
    except (OSError, ET.ParseError):
        pass
    # Episode file names keep the original (romaji/Japanese) title even when
    # tvshow.nfo only carries the Chinese one, which release sites do not index.
    aliases += _filename_aliases(root, work)
    # Some sites (notably Mikan) index a sequel under its base title, e.g.
    # "独步万古" while the catalog title is "独步万古 第二季".
    title = str(work.get("title") or "").strip()
    base = re.sub(r"\s*(?:第\s*[0-9一二三四五六七八九十百]+\s*[季部期]|Season\s*\d+|S\d+).*$", "", title, flags=re.I).strip()
    if base and base != title:
        aliases.append(base)
    # Subtitles in catalogue titles (e.g. 无职转生 第二季 ～到了异世界…～) often
    # sit between the franchise name and the season marker; add the head and
    # the bare franchise name so search can find releases with either order.
    for sep in ("～", "〜", "~"):
        if sep in title:
            head = title.split(sep, 1)[0].strip()
            if head:
                aliases.append(head)
            head_root = re.sub(r"\s*(?:第\s*[0-9一二三四五六七八九十百]+\s*[季部期]|Season\s*\d+|S\d+).*$", "", head, flags=re.I).strip()
            if head_root:
                aliases.append(head_root)
            break
    return list(dict.fromkeys(x.strip() for x in aliases if x.strip()))


def resolve_season(work, title, seasons):
    season = release_season(title)
    if season is None:
        if len(seasons) != 1:
            return None
        declared = title_season(work)
        if declared and declared > 1:
            # A short alias can match season-1 releases; never assign a
            # season-less release to a catalogue entry declaring a later season.
            return None
        # Season-less releases are often an earlier season of a
        # long-running show (e.g. a 2018 release matched against
        # "星辰变 第六季" from 2025), so skip ones that predate it.
        if older_release(title, work):
            return None
        season = next(iter(seasons))
    return season_mapping(work, seasons).get(season, season)


def _mikan_html_items(base, searchstr):
    import urllib.request
    url = base.rstrip("/") + "/Home/Search?searchstr=" + urllib.parse.quote(searchstr)
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,*/*"})
    return urllib.request.urlopen(req, timeout=25).read().decode("utf-8", "ignore")


def _mikan_entries(html_text):
    out = []
    seen = set()
    for m in re.finditer(r'<a[^>]+href="(/Home/Bangumi/(\d+))"[^>]*>(.*?)</a>', html_text, re.S):
        bid = m.group(2)
        title = _html.unescape(re.sub(r"<[^>]+>", "", m.group(3))).strip()
        if bid in seen or not title:
            continue
        seen.add(bid)
        out.append({"id": bid, "title": title, "href": m.group(1)})
    return out


def _title_key_parts(title):
    t = str(title or "")
    m = re.search(r"第\s*([0-9一二三四五六七八九十]+)\s*[季期]", t)
    sn = _cn_num(m.group(1)) if m else None
    if sn is None:
        m = re.search(r"[ⅡⅢⅣⅤⅥ]", t)
        if m:
            sn = {"Ⅱ": 2, "Ⅲ": 3, "Ⅳ": 4, "Ⅴ": 5, "Ⅵ": 6}[m.group(0)]
    if sn is None:
        m = re.search(r"\b(?:Season|S)\s*(\d{1,2})\b", t, re.I)
        if m:
            sn = int(m.group(1))
    part = 1
    mp = re.search(r"第\s*(\d+)\s*部分|Part\s*(\d+)", t, re.I)
    if mp:
        part = int(mp.group(1) or mp.group(2) or 1)
    return sn, part


def _pick_mikan_entry(entries, aliases):
    if not entries:
        return None
    wanted = {normalized(a) for a in aliases if normalized(a)}
    want_parts = {_title_key_parts(a) for a in aliases}
    specific_parts = {p for p in want_parts if p[0] is not None and p[1] > 1}
    best, best_score = None, -1
    for e in entries:
        ep = _title_key_parts(e["title"])
        score = 0
        if ep in want_parts and ep[0] is not None:
            score += 100
        if specific_parts and ep in specific_parts:
            score += 50
        if normalized(e["title"]) in wanted:
            score += 30
        base_e = normalized(re.sub(r"[ⅡⅢⅣⅤⅥ]", "", e["title"]))
        for a in aliases:
            na = normalized(re.sub(r"[ⅡⅢⅣⅤⅥ]", "", a))
            if na and (na in base_e or base_e in na):
                score += 5 + min(len(na), 10)
        if score > best_score:
            best, best_score = e, score
    return best if best_score >= 50 else None

def _mikan_bangumi_items(aliases, year=None):
    """Port Ani-RSS Mikan lookup: search HTML -> /Home/Bangumi/<id> -> all subgroup rows/magnets."""
    bases = []
    for tpl in SITES.get("mikan_cn", ()):
        b = tpl.split("/RSS/", 1)[0]
        if b and b not in bases:
            bases.append(b)
    # prefer mikanani.me (Ani-RSS default) then mikanime.tv
    bases.sort(key=lambda b: 0 if "mikanani.me" in b else 1)
    for base in bases:
        try:
            entries = None
            for q in [a for a in aliases if a][:4]:
                entries = _mikan_entries(_mikan_html_items(base, q))
                if entries:
                    break
            if not entries:
                continue
            ent = _pick_mikan_entry(entries, aliases)
            if not ent:
                continue
            try:
                page = urllib.request.urlopen(urllib.request.Request(
                    base + ent["href"], headers={"User-Agent": UA, "Accept": "text/html,*/*"}), timeout=20).read().decode("utf-8", "ignore")
            except Exception:
                page = ""
            out = []
            for gm in re.finditer(r'<a[^>]*class="subgroup-name[^"]*"[^>]*data-anchor="#(\d+)"[^>]*>(.*?)</a>', page, re.S):
                gid = gm.group(1)
                gname = _html.unescape(re.sub(r"<[^>]+>", "", gm.group(2))).strip()
                anchor = page.find(f'id="{gid}"')
                if anchor < 0:
                    continue
                tb = page.find("<tbody", anchor)
                te = page.find("</tbody>", tb if tb > 0 else anchor)
                if tb < 0 or te < 0:
                    continue
                tbody = page[tb:te]
                for row in re.findall(r"<tr[^>]*>(.*?)</tr>", tbody, re.S):
                    title_m = re.search(r'<a[^>]*class="magnet-link-wrap"[^>]*>(.*?)</a>', row, re.S)
                    magnet_m = re.search(r'data-clipboard-text="([^"]+)"', row)
                    if not title_m or not magnet_m:
                        continue
                    title = _html.unescape(re.sub(r"<[^>]+>", "", title_m.group(1))).strip()
                    magnet = _html.unescape(magnet_m.group(1)).strip()
                    if not title or not magnet:
                        continue
                    size_m = re.search(r">\s*(\d+(?:\.\d+)?)\s*([KMGT]B)\s*<", row, re.I)
                    size = 0
                    if size_m:
                        mult = {"KB": 1024, "MB": 1024**2, "GB": 1024**3, "TB": 1024**4}.get(size_m.group(2).upper(), 1)
                        try:
                            size = int(float(size_m.group(1)) * mult)
                        except ValueError:
                            size = 0
                    date_m = re.search(r"(\d{4}/\d{2}/\d{2}(?:\s+\d{2}:\d{2}(?::\d{2})?)?)", row)
                    pub = date_m.group(1) if date_m else ""
                    out.append({"title": title, "torrent": magnet, "infohash": "", "size": size,
                                "link": base + "/Home/Episode/" + (re.search(r'/Home/Episode/([0-9a-f]+)', row).group(1) if re.search(r'/Home/Episode/([0-9a-f]+)', row) else ""),
                                "pub": pub, "subgroup": gname})
            # Mikan 的番剧页只列每个字幕组最近的若干条（例如 LoliHouse 的
            # 无职转生 2 期 只列到 10 集），但站内搜索能搜到 11-13 集。
            # 用同一组搜索别名补全并按磁力去重，避免同一字幕组只有 10 集。
            seen = {(it.get("torrent") or it.get("link") or it.get("title")) for it in out}
            _queries, _seenq = [], set()
            _short = sorted([a for a in aliases if a], key=len)[:1]
            for _a in _short:
                for _q in (_a, re.sub(r"第\s*([0-9一二三四五六七八九十]+)\s*季",
                                       lambda m: str(_cn_num(m.group(1))) + "期", _a)):
                    if _q and _q not in _seenq:
                        _seenq.add(_q); _queries.append(_q)
            for q in _queries[:2]:
                try:
                    sp = _mikan_html_items(base, q)
                except Exception:
                    continue
                for row in re.findall(r"<tr[^>]*>(.*?)</tr>", sp, re.S):
                    title_m = re.search(r'<a[^>]*class="magnet-link-wrap"[^>]*>(.*?)</a>', row, re.S)
                    magnet_m = re.search(r'data-clipboard-text="([^"]+)"', row)
                    if not title_m or not magnet_m:
                        continue
                    title = _html.unescape(re.sub(r"<[^>]+>", "", title_m.group(1))).strip()
                    magnet = _html.unescape(magnet_m.group(1)).strip()
                    key = magnet or title
                    if not title or not magnet or key in seen:
                        continue
                    if not matches_title(title, aliases + _queries):
                        continue
                    seen.add(key)
                    size_m = re.search(r">\s*(\d+(?:\.\d+)?)\s*([KMGT]B)\s*<", row, re.I)
                    size = 0
                    if size_m:
                        mult = {"KB": 1024, "MB": 1024**2, "GB": 1024**3, "TB": 1024**4}.get(size_m.group(2).upper(), 1)
                        try:
                            size = int(float(size_m.group(1)) * mult)
                        except ValueError:
                            size = 0
                    date_m = re.search(r"(\d{4}/\d{2}/\d{2}(?:\s+\d{2}:\d{2}(?::\d{2})?)?)", row)
                    pub = date_m.group(1) if date_m else ""
                    if year:
                        ym = re.search(r"(19|20)\d{2}", str(year))
                        pm = re.search(r"(19|20)\d{2}", pub)
                        if ym and pm and ym.group(0) != pm.group(0):
                            continue
                    ep_m = re.search(r"/Home/Episode/([0-9a-f]+)", row)
                    out.append({"title": title, "torrent": magnet, "infohash": "", "size": size,
                                "link": base + "/Home/Episode/" + (ep_m.group(1) if ep_m else ""),
                                "pub": pub, "subgroup": ""})
            if out:
                return out
        except Exception:
            continue
    return []


def _work_bgm_id(root, work):
    try:
        txt = (Path(root) / str(work.get("path") or "") / "tvshow.nfo").read_text(encoding="utf-8", errors="ignore")
        m = re.search(r"<bangumiid>\s*(\d+)\s*</bangumiid>", txt, re.I)
        if not m:
            m = re.search(r"bgm\.tv/subject/(\d+)", txt)
        return m.group(1) if m else ""
    except Exception:
        return ""


def _anime_garden_items(bgm_id, api_host="https://api.animes.garden"):
    if not bgm_id:
        return []
    # GET + query string is required: POST form currently ignores `subject`
    # and returns the global latest feed (polluting every work with random titles).
    query = urllib.parse.urlencode({"subject": str(bgm_id), "pageSize": "200", "duplicate": "false"})
    req = urllib.request.Request(api_host.rstrip("/") + "/resources?" + query,
                                 headers={"User-Agent": UA, "Accept": "application/json"})
    try:
        d = json.loads(urllib.request.urlopen(req, timeout=20).read() or b"{}")
    except Exception:
        return []
    out = []
    for x in d.get("resources") or []:
        if not isinstance(x, dict):
            continue
        title = str(x.get("title") or "").strip()
        magnet = str(x.get("magnet") or "").strip()
        if not title or not magnet:
            continue
        fansub = x.get("fansub") if isinstance(x.get("fansub"), dict) else {}
        out.append({"title": title, "torrent": magnet, "infohash": "", "size": x.get("size") or 0,
                    "link": str(x.get("href") or ""), "pub": str(x.get("createdAt") or ""),
                    "subgroup": str(fansub.get("name") or "")})
    return out


def _anibt_items(bgm_id, host="https://anibt.net"):
    if not bgm_id:
        return []
    url = host.rstrip("/") + "/api/anime/groups?" + urllib.parse.urlencode({"bgmId": str(bgm_id)})
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
        d = json.loads(urllib.request.urlopen(req, timeout=20).read() or b"{}")
    except Exception:
        return []
    data = d.get("data") if isinstance(d.get("data"), dict) else {}
    out = []
    for g in data.get("groups") or []:
        if not isinstance(g, dict):
            continue
        gname = str(g.get("name") or "")
        for x in g.get("items") or []:
            if not isinstance(x, dict):
                continue
            title = str(x.get("title") or "").strip()
            magnet = str(x.get("magnet") or "").strip()
            if not title or not magnet:
                continue
            out.append({"title": title, "torrent": magnet, "infohash": "", "size": x.get("size") or 0,
                        "link": "", "pub": str(x.get("publishedAt") or ""), "subgroup": gname})
    return out


def collect_work(root, work, missing, search_fn=search, site_health=None):


    aliases = aliases_for(root, work)
    found = {}
    errors = []
    seasons = {s for s, n in missing}
    season_map = season_mapping(work, seasons)
    bgm_id = _work_bgm_id(root, work)
    for site in list(SITES) + list(EXTRA_SITES):
        items = []
        trusted = False
        if site_health is not None and site_health.is_dead(site):
            # 本轮内已证实宿主不可达：跳过但保留错误印记，避免被当成
            # 「明确无公开候选」而拉长退避到 7 天。
            errors.append(f"{site}: skipped_dead_host")
            continue
        if site == "mikan_cn" and search_fn is search:
            items = _mikan_bangumi_items(aliases, work.get("year"))
            aliases_to_search = []
            trusted = True
        elif site == "anime_garden" and search_fn is search:
            items = _anime_garden_items(bgm_id)
            aliases_to_search = []
            trusted = True
        elif site == "anibt" and search_fn is search:
            items = _anibt_items(bgm_id)
            aliases_to_search = []
            trusted = True
        else:
            aliases_to_search = aliases[:6]
        for alias in aliases_to_search:
            got = []
            try:
                got = search_fn(site, alias)
                items.extend(got)
            except Exception as exc:
                errors.append(f"{site}: {type(exc).__name__}")
                fatal = not isinstance(exc, urllib.error.HTTPError)
                if fatal and site_health is not None:
                    site_health.record_fatal(site)
                # A dead host (DNS/TLS/timeout) fails for every alias; only an
                # HTTP error can be specific to the query, so keep trying then.
                if fatal:
                    break
            else:
                if site_health is not None:
                    site_health.record_ok(site)
            # Only stop on a usable single-episode hit; a season-batch result
            # has a matching title but no episode number and must not suppress
            # trying shorter aliases.
            usable = False
            for item in got:
                t = str(item.get("title") or "")
                if not trusted and not matches_title(t, aliases):
                    continue
                if re.search(r"(?:S\d+E\d+\s*[-~–]\s*E?\d+|\d{1,3}\s*[-~–]\s*\d{1,3}|全集|合集|batch|complete series)", t, re.I):
                    continue
                _ep = episode_number(t)
                _season = resolve_season(work, t, seasons)
                if _ep and _season is not None and (_season, _ep) in missing:
                    usable = True
                    break
        for item in items:
            title = str(item.get("title") or "")
            if not trusted and not matches_title(title, aliases):
                continue
            if re.search(r"(?:S\d+E\d+\s*[-~–]\s*E?\d+|\d{1,3}\s*[-~–]\s*\d{1,3}|全集|合集|batch|complete series)", title, re.I):
                continue
            ep = episode_number(title)
            season = resolve_season(work, title, seasons)
            if season is None or ep is None:
                continue
            if (season, ep) not in missing:
                continue
            candidate = candidate_from_item({"id": site}, item, ep, season=season)
            if candidate:
                found.setdefault((season, ep), []).append(candidate)
    for key, candidates in found.items():
        unique, seen = [], set()
        for c in sorted(candidates, key=lambda c: (c["score"], c["size"]), reverse=True):
            identity = c.get("infohash") or c.get("magnet") or c.get("torrent_url")
            if identity in seen:
                continue
            seen.add(identity)
            unique.append(c)
        # 保留全局前 3 个候选（下载择优），同时为每个字幕组保留一条最佳候选。
        # 只截断到 3 条会让“字幕组候选组”在后续集数里整组消失，界面误报缺集。
        picked, picked_ids = [], set()
        for c in unique[:3]:
            identity = c.get("infohash") or c.get("magnet") or c.get("torrent_url")
            picked.append(c); picked_ids.add(identity)
        per_group = {}
        for c in unique:
            g = str((c.get("quality") or {}).get("group") or "").strip()
            if g and g not in per_group:
                per_group[g] = c
        for g in sorted(per_group):
            c = per_group[g]
            identity = c.get("infohash") or c.get("magnet") or c.get("torrent_url")
            if identity in picked_ids:
                continue
            picked.append(c); picked_ids.add(identity)
            if len(picked) >= 12:
                break
        found[key] = picked
    return found, sorted(set(errors))


def _recency_key(work):
    """Sort helper: newer works first, then newer episode air dates."""
    year = 0
    raw_year = str(work.get("year") or "")
    m = re.search(r"(19|20)\d{2}", raw_year)
    if m:
        try:
            year = int(m.group(0))
        except ValueError:
            year = 0
    latest = ""
    for season in work.get("seasons") or []:
        for ep in season.get("episodes") or []:
            aired = str(ep.get("aired") or "")
            if aired > latest:
                latest = aired
    return year, latest


def source_document(work, season, episode, sources):
    """Build a `.sources.json` document (shared by online and local refresh)."""
    info = MC.attribution("public-rss")
    sites = sorted({str(s.get("source") or "") for s in sources if isinstance(s, dict)} - {""})
    return {
        "schema": 1, "work_id": work.get("id"), "title": work.get("title"),
        "year": str(work.get("year") or ""), "tmdb": str(work.get("tmdb") or ""),
        "path": work.get("path"), "season": int(season), "episode": int(episode),
        "default_index": 0, "sources": sources,
        "license": info["license"],
        "provenance": {"source": "public-rss", "sites": sites,
                       "license": info["license"], "notice": "NOTICE.md"},
    }


def plan(root, extra_paths, now, limit, search_fn=search, catalog=None, all_works=False):
    root = Path(root)
    extra_paths = set(extra_paths)
    new_sources = {p[:-5] + ".sources.json" for p in extra_paths if p.endswith(".strm")}
    if catalog is None:
        catalog = json.loads(gzip.decompress((root / CATALOG).read_bytes()))
    state_path = root / STATE
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    entries = state.setdefault("works", {})
    files, existing = episode_files(root, extra_paths)
    tasks = []
    airing_ids = None if all_works else MC.airing_ids(root)
    try:
        retry_hours_plan = float(os.environ.get("ANIFIN_SOURCE_RETRY_HOURS") or "168")
    except ValueError:
        retry_hours_plan = 168.0
    try:
        refresh_hours = float(os.environ.get("ANIFIN_SOURCE_REFRESH_HOURS") or "24")
    except ValueError:
        refresh_hours = 24.0
    for work in catalog["works"]:
        wid = str(work.get("id"))
        if airing_ids is not None and wid not in airing_ids:
            continue
        prev = entries.get(wid, {})
        missing = {}
        all_targets = {}
        for season in work.get("seasons") or []:
            sn = int(season["season"])
            for ep in season.get("episodes") or []:
                key = (work["path"], sn, int(ep["ep"]))
                paths = files.get(key, [])
                if len(paths) == 1:
                    path = paths[0]
                    all_targets[(sn, int(ep["ep"]))] = path
                    if path not in existing and not (root / path).exists():
                        missing[(sn, int(ep["ep"]))] = path
        if not all_targets:
            continue
        last_refresh = int(prev.get("last_refresh", 0) or 0)
        whole_refresh = (not prev) or (now >= last_refresh + int(refresh_hours * 3600))
        if whole_refresh:
            # 更新中的作品：整部剧（含历史集）周期性重查来源，而不是只补缺文件。
            target_map = dict(all_targets)
            refresh = True
        else:
            if not missing:
                continue
            target_map = dict(missing)
            refresh = False
        old_missing = {tuple(x) for x in prev.get("missing", [])}
        new = set(missing) - old_missing
        if not refresh and prev and not new:
            retry_after = int(prev.get("retry_after", 0) or 0)
            last_attempt = int(prev.get("last_attempt", 0) or 0)
            # 历史全量轮转时，旧代码留下的 7 天退避不应继续挡住重试；按当前重试窗口重新判断
            if all_works and last_attempt and now >= last_attempt + int(retry_hours_plan * 3600):
                retry_after = 0
            if now < retry_after:
                continue
        priority = 0 if new_sources.intersection(target_map.values()) else 1 if prev and new else 2
        tasks.append((priority, int(prev.get("last_attempt", 0)), wid, work, target_map, refresh))
    def _task_key(t):
        year, latest = _recency_key(t[3])
        latest_key = 0
        if latest:
            try:
                latest_key = -int(latest.replace("-", ""))
            except ValueError:
                latest_key = 0
        return (-year, latest_key, t[0], t[1], t[2])
    tasks.sort(key=_task_key)
    writes = {}
    selected = tasks[:limit]
    site_health = SiteHealth()

    def run_task(task):
        return collect_work(root, task[3], task[4], search_fn, site_health=site_health)
    try:
        workers = int(os.environ.get("ANIFIN_SOURCES_WORKERS") or "6")
    except ValueError:
        workers = 6
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(12, workers))) as pool:
        results = list(pool.map(run_task, selected))
    prov_entries = []
    for (_, _, wid, work, missing, refresh), (found, errors) in zip(selected, results):
        for (sn, ep), sources in found.items():
            path = missing[(sn, ep)]
            obj = source_document(work, sn, ep, sources)
            writes[path] = (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode()
            prov_entries.append({
                "path": path, "work_id": str(wid), "season": int(sn), "episode": int(ep),
                "sources": len(sources),
                "sites": sorted({str(s.get("source") or "") for s in sources
                                 if isinstance(s, dict)} - {""}),
                "source": "public-rss", "license": MC.attribution("public-rss")["license"],
            })
        remaining = set(missing) - set(found)
        retry_hours = float(os.environ.get("ANIFIN_SOURCE_RETRY_HOURS") or "168")
        prev_attempts = int((entries.get(wid) or {}).get("attempts") or 0)
        attempts = 0 if found else prev_attempts + 1
        if not found and not errors and attempts >= 3:
            # 连续 3 次明确无公开候选：拉长退避，避免每 15 分钟空转刷屏
            delay = 7 * 24 * 3600
        else:
            delay = 6 * 3600 if errors else int(retry_hours * 3600)
        entry = {"last_attempt": now, "retry_after": now + delay,
                 "attempts": attempts,
                 "missing": sorted([list(x) for x in remaining]), "errors": errors}
        if refresh:
            entry["last_refresh"] = now
        entries[wid] = entry
        print(f"{wid}: found {len(found)}/{len(missing)}, errors={','.join(errors) or 'none'}", flush=True)
    if prov_entries:
        MC.merge_provenance(root, writes, "episode_sources", prov_entries,
                            key_fields=("path",),
                            source="public-rss",
                            license=MC.attribution("public-rss")["license"])
    if tasks:
        writes[STATE] = (json.dumps(state, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()
    dead = ",".join(sorted(site_health.dead))
    print(f"Source scan: eligible={len(tasks)}, attempted={min(limit, len(tasks))}, files={len(writes)}, dead_sites={dead or 'none'}", flush=True)
    return writes


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=".")
    parser.add_argument("--input-paths")
    parser.add_argument("--paths-file")
    parser.add_argument("--limit", type=int, default=30)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--all", action="store_true", help="扫描全部作品（不仅 airing.json 在播）")
    args = parser.parse_args()
    root = Path(args.root).resolve()
    extra = Path(args.input_paths).read_bytes().decode().split("\0") if args.input_paths else []
    writes = plan(root, extra, int(time.time()), max(0, args.limit), all_works=args.all)
    if args.apply:
        MC.apply_writes(root, writes)
        if args.paths_file:
            Path(args.paths_file).write_bytes(MC.paths_bytes(writes))


if __name__ == "__main__":
    main()
