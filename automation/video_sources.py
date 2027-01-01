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
import bilibili_sources as BS

TRUSTED_GROUPS = (
    "lolihouse", "喵萌", "豌豆", "桜都", "樱都", "nekomoe", "ani", "千夏", "幻樱",
    "极影", "dmg", "cass", "caso", "vcb", "dbd", "ai-raws", "shr", "诸神",
    "天月", "雪飘", "白月", "星空", "花语", "轻之国度", "漫猫", "爱恋", "kita",
    "北宇治", "sweetsub", "霜庭", "动漫国", "天使动漫", "haruhana", "mce",
    "记录", "loli", "7³acg", "xy-sub", "comicat", "sakurato", "subsplease",
)

# 发布站点常用繁体/旧字形，catalog 标题通常为简体；仅需覆盖常见动画标题用字。
_T2S = str.maketrans({a: b for a, b in (
    ("牆", "墙"), ("墻", "墙"), ("葉", "叶"), ("國", "国"), ("騎", "骑"),
    ("樹", "树"), ("雙", "双"), ("語", "语"), ("簡", "简"), ("體", "体"),
    ("內", "内"), ("異", "异"), ("轉", "转"), ("聖", "圣"), ("隱", "隐"),
    ("瞞", "瞒"), ("稱", "称"), ("號", "号"), ("劍", "剑"), ("龍", "龙"),
    ("門", "门"), ("夢", "梦"), ("樂", "乐"), ("園", "园"), ("劇", "剧"),
    ("場", "场"), ("傷", "伤"), ("戰", "战"), ("記", "记"), ("錄", "录"),
    ("戀", "恋"), ("愛", "爱"), ("與", "与"), ("這", "这"), ("來", "来"),
    ("遠", "远"), ("裡", "里"), ("為", "为"), ("於", "于"), ("從", "从"),
    ("們", "们"), ("個", "个"), ("會", "会"), ("說", "说"), ("對", "对"),
    ("錯", "错"), ("過", "过"), ("還", "还"), ("無", "无"), ("敵", "敌"),
    ("殺", "杀"), ("擊", "击"), ("頭", "头"), ("髮", "发"), ("東", "东"),
    ("車", "车"), ("話", "话"), ("電", "电"), ("視", "视"), ("聽", "听"),
    ("聲", "声"), ("區", "区"), ("間", "间"), ("時", "时"), ("節", "节"),
    ("實", "实"), ("際", "际"), ("線", "线"), ("組", "组"), ("緣", "缘"),
    ("狀", "状"), ("現", "现"), ("萬", "万"), ("歲", "岁"), ("醫", "医"),
    ("藥", "药"), ("術", "术"), ("師", "师"), ("學", "学"), ("邊", "边"),
    ("達", "达"), ("進", "进"), ("運", "运"), ("選", "选"), ("連", "连"),
    ("遊", "游"), ("製", "制"), ("產", "产"), ("業", "业"), ("鳥", "鸟"),
    ("魚", "鱼"), ("風", "风"), ("雲", "云"), ("飛", "飞"), ("點", "点"),
    ("傳", "传"), ("統", "统"), ("續", "续"), ("終", "终"), ("結", "结"),
    ("純", "纯"), ("級", "级"), ("約", "约"), ("紅", "红"), ("綠", "绿"),
    ("藍", "蓝"), ("銀", "银"), ("鐵", "铁"), ("鋼", "钢"), ("鐘", "钟"),
    ("長", "长"), ("開", "开"), ("關", "关"), ("陰", "阴"), ("陽", "阳"),
    ("靈", "灵"), ("響", "响"), ("頁", "页"), ("顯", "显"), ("類", "类"),
    ("動", "动"), ("勞", "劳"), ("裝", "装"), ("補", "补"), ("觸", "触"),
    ("認", "认"), ("識", "识"), ("證", "证"), ("讚", "赞"), ("賞", "赏"),
    ("價", "价"), ("質", "质"), ("購", "购"), ("買", "买"), ("賣", "卖"),
    ("讀", "读"), ("寫", "写"), ("畫", "画"), ("貓", "猫"), ("豬", "猪"),
    ("馬", "马"), ("雞", "鸡"), ("鴨", "鸭"), ("蟲", "虫"), ("貝", "贝"),
    ("發", "发"), ("滅", "灭"), ("燒", "烧"), ("熱", "热"), ("燈", "灯"),
    ("營", "营"), ("爭", "争"), ("權", "权"), ("勝", "胜"), ("負", "负"),
    ("敗", "败"), ("鬥", "斗"), ("勢", "势"), ("勵", "励"), ("勸", "劝"),
    ("戲", "戏"), ("觀", "观"), ("覺", "觉"), ("親", "亲"), ("絕", "绝"),
    ("讓", "让"), ("樣", "样"),
)})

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
    if not title:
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
    "nyaa": (
        # c=1_0 = 全部动画分类：c=1_2 仅英文翻译，会漏掉中文/生肉发布。
        "https://nyaa.si/?page=rss&q={query}&c=1_0",
    ),
}
STATE = "automation/video-source-state.json"
CATALOG = "catalog.json.gz"
UA = "AnifinMetadata/1.0 (+https://github.com/zccrs/anifin-meta)"


EXTRA_SITES = ("anime_garden", "anibt")
# Optional sites are never enabled by the default SITES/EXTRA_SITES scan, so
# Airing refresh and collaboration sync behavior stays unchanged.  They are
# only queried when a caller explicitly passes them in ``sites``.
OPTIONAL_SITES = ("acg_rip",)
OPTIONAL_SITE_URLS = {
    "acg_rip": ("https://acg.rip/.xml?term={query}",),
}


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
    templates = SITES.get(site) or OPTIONAL_SITE_URLS.get(site)
    if not templates:
        raise KeyError(site)
    return [template.format(query=query) for template in templates]


def _open_bytes(site, url, headers=None, timeout=20, gate=None):
    """Fetch URL bytes through the optional request gate (or plain urlopen)."""
    hdr = {"User-Agent": UA, "Accept": "*/*"}
    if headers:
        hdr.update(headers)
    if gate is not None:
        return gate.fetch(site, url, headers=hdr, timeout=timeout)
    req = urllib.request.Request(url, headers=hdr)
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return response.read(8_000_001)


def _format_source_error(site, exc):
    text = str(exc)
    if text.startswith(site + ":"):
        return text
    if isinstance(exc, urllib.error.HTTPError):
        return f"{site}: HTTP {exc.code}"
    return f"{site}: {type(exc).__name__}"


SKIP_ERROR_MARKERS = ("skipped_dead_host", "skipped_cooldown")


def _is_skip_error(message):
    text = str(message or "")
    return any(marker in text for marker in SKIP_ERROR_MARKERS)


def _is_fatal_error(exc):
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in (401, 403, 429, 500, 502, 503, 504)
    fatal = getattr(exc, "fatal", None)
    if fatal is not None:
        return bool(fatal)
    return True


def search(site, title, gate=None):
    last = None
    headers = {"Accept": "application/rss+xml, application/xml, text/xml, */*"}
    for url in search_urls(site, title):
        try:
            data = _open_bytes(site, url, headers=headers, timeout=20, gate=gate)
            if len(data) > 8_000_000:
                raise ValueError("RSS response too large")
            return rss_items(data)
        except (TimeoutError, socket.timeout, urllib.error.URLError, OSError, ValueError) as exc:
            last = exc
            continue
        except Exception as exc:                      # noqa: BLE001
            last = exc
            if gate is not None and (gate.is_dead(site) or "skipped_" in str(exc)):
                break
            if gate is not None and getattr(exc, "fatal", False) and getattr(exc, "blocked", False):
                break
            continue
    raise last if last is not None else RuntimeError("no mirror configured for " + site)


def normalized(text):
    return re.sub(r"[\W_]+", "", str(text or "").translate(_T2S).casefold())


def episode_number(title):
    for pattern in (r"\bS\d{1,2}E(\d{1,4})\b", r"\bEP?\s*(\d{1,4})\b",
                    r"第\s*(\d{1,4})\s*[话話集]",
                    r"[-–—]\s*(\d{1,4})\s*(?:[\[\(（【]|$)",
                    r"[\[\(（【](\d{1,3})[\]\)）】]"):
        match = re.search(pattern, title, re.I)
        if match:
            n = int(match.group(1))
            return n if 1 <= n <= 9999 else None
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
    # Bare Arabic "2期" is used as a season marker in catalog titles, but
    # occurs as ordinary text in episode/program names too. Count it only as
    # a terminal title marker; numbered phrases in the middle are not season
    # drift evidence.
    m = re.search(r"(?<!\d)(\d{1,2})\s*期\s*$", title)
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


_CATALOG_CACHE = {}


def _catalog_works(root):
    path = Path(root) / CATALOG
    try:
        key = (str(Path(root).resolve()), path.stat().st_mtime_ns, path.stat().st_size)
    except OSError:
        return []
    if key in _CATALOG_CACHE:
        return _CATALOG_CACHE[key]
    try:
        data = json.loads(gzip.decompress(path.read_bytes()))
        works = data.get("works") or []
    except (OSError, ValueError):
        works = []
    _CATALOG_CACHE[key] = works
    return works


def _parse_date(value):
    text = str(value or "").strip()
    if not text:
        return None
    match = re.search(r"(?:19|20)\d{2}[-/]\d{1,2}[-/]\d{1,2}", text)
    if match:
        parts = re.split(r"[-/]", match.group(0))
        try:
            return dt.date(int(parts[0]), int(parts[1]), int(parts[2]))
        except ValueError:
            return None
    for fmt in ("%a, %d %b %Y %H:%M:%S %z", "%a, %d %b %Y %H:%M:%S", "%d %b %Y"):
        try:
            return dt.datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _base_series_title(title):
    return normalized(re.sub(
        r"\s*(?:第\s*[0-9一二三四五六七八九十百]+\s*[季部期]|Season\s*\d+|S\d+|Part\s*\d+).*$",
        "", str(title or ""), flags=re.I).strip())


def _absolute_season(work):
    declared = title_season(work)
    if declared:
        return declared
    rows = [s for s in (work.get("seasons") or []) if isinstance(s, dict)]
    if len(rows) == 1:
        try:
            return int(rows[0].get("season") or 1)
        except (TypeError, ValueError):
            return None
    return None


def _global_index(root, name):
    """Find a root-repo index also when running against meta/<year>."""
    root = Path(root)
    for base in (root, root.parent, root.parent.parent):
        path = base / name
        if path.is_file():
            return path
    return root / name


def _bgm_mapping(root, work, absolute, bgm_id=""):
    path = _global_index(root, "bangumi_tmdb.json")
    if not path.is_file():
        return 0
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    tmdb = str(work.get("tmdb") or "").strip()
    for bid, row in (data.items() if isinstance(data, dict) else ()):
        if not isinstance(row, dict):
            continue
        targets = row.get("targets") if isinstance(row.get("targets"), list) else []
        matched = bool(bgm_id and str(bid) == str(bgm_id))
        if not matched and tmdb:
            matched = any(isinstance(t, dict) and str(t.get("id") or "") == tmdb
                          for t in targets)
        if not matched:
            continue
        for rule in row.get("rules") or []:
            if not isinstance(rule, dict):
                continue
            try:
                season = int(rule.get("season") or 0)
                start = int(rule.get("start") or 0)
                ep_start = int(rule.get("episodeStart") or 0)
            except (TypeError, ValueError):
                continue
            if season == absolute and start >= ep_start >= 1:
                return start - ep_start
    return 0


def episode_offset(root, work, bgm_id=""):
    """Absolute episode offset for a sequel (S2E01 is absolute release #15)."""
    absolute = _absolute_season(work)
    if not absolute or absolute <= 1:
        return 0
    if not bgm_id:
        bgm_id = _work_bgm_id(root, work)
    tmdb = str(work.get("tmdb") or "").strip()
    base = _base_series_title(work.get("title"))
    counts = {}
    for other in _catalog_works(root):
        if not isinstance(other, dict):
            continue
        oid = str(other.get("id") or "")
        if oid and oid == str(work.get("id") or ""):
            continue
        other_tmdb = str(other.get("tmdb") or "").strip()
        if tmdb and other_tmdb:
            if other_tmdb != tmdb:
                continue
        elif base:
            if _base_series_title(other.get("title")) != base:
                continue
        else:
            continue
        other_abs = _absolute_season(other)
        if not other_abs or other_abs >= absolute:
            continue
        rows = [s for s in (other.get("seasons") or []) if isinstance(s, dict)]
        count = 0
        for row in rows:
            try:
                row_season = int(row.get("season") or 1)
            except (TypeError, ValueError):
                continue
            if len(rows) == 1 or row_season == other_abs:
                count = max(count, len(row.get("episodes") or []))
        if count:
            counts[other_abs] = max(counts.get(other_abs, 0), count)
    offset = sum(counts.get(s, 0) for s in range(1, absolute))
    if offset:
        return offset
    return _bgm_mapping(root, work, absolute, bgm_id)


def _season_episode_info(work, season):
    out = {}
    for row in work.get("seasons") or []:
        if not isinstance(row, dict):
            continue
        try:
            row_season = int(row.get("season") or 1)
        except (TypeError, ValueError):
            continue
        if row_season != int(season):
            continue
        for ep in row.get("episodes") or []:
            if not isinstance(ep, dict):
                continue
            try:
                number = int(ep.get("ep") or ep.get("episode") or 0)
            except (TypeError, ValueError):
                continue
            if number > 0:
                out[number] = _parse_date(ep.get("aired"))
    return out


def resolve_release(work, title, seasons, pub=None, offset=0):
    """Resolve a release title to (internal season, episode) or None.

    Handles season-less absolute episode numbering (e.g. sequel releases
    numbered 15-27 while the catalog season has 1-13) using the series offset
    from earlier seasons; the release date only picks the closest
    absolute/local episode mapping, never rejects a matching candidate.
    """
    ep = episode_number(title)
    if ep is None:
        return None
    rel_season = release_season(title)
    if rel_season is not None:
        season = season_mapping(work, seasons).get(rel_season, rel_season)
        if season not in seasons:
            return None
        return season, ep
    if len(seasons) != 1:
        return None
    internal = next(iter(seasons))
    declared = title_season(work) or internal
    if declared > 1:
        info = _season_episode_info(work, internal)
        candidates = []
        if offset > 0:
            mapped = ep - offset
            if mapped >= 1 and (not info or mapped in info):
                candidates.append(mapped)
        if ep >= 1 and (not info or ep in info):
            candidates.append(ep)
        candidates = list(dict.fromkeys(candidates))
        if not candidates:
            return None
        pub_date = _parse_date(pub)
        if pub_date is not None and info:
            scored = []
            for candidate in candidates:
                aired = info.get(candidate)
                if aired is None:
                    continue
                scored.append((abs((pub_date - aired).days), candidate))
            if scored:
                scored.sort(key=lambda x: (x[0], x[1]))
                return internal, scored[0][1]
        if offset > 0:
            mapped = ep - offset
            if mapped in candidates:
                return internal, mapped
        return internal, candidates[0]
    return internal, ep


def episode_files(root, extra_paths=()):
    # The index includes paths omitted by sparse checkout.
    paths = set(MC.git_tracked_paths(root)) | set(extra_paths)
    root = Path(root)
    if not paths and root.is_dir():
        # Local update layer is a plain directory, not a Git checkout.
        try:
            paths = set()
            for pattern in ("*.strm", "*.sources.json"):
                paths |= {p.relative_to(root).as_posix()
                          for p in root.rglob(pattern)}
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
            compact = re.sub(r"[～〜~][^～〜~]*[～〜~]", " ", title)
            compact = re.sub(r"\s+", " ", compact).strip()
            # Retain a season-qualified form after stripping a subtitle.
            # A bare parent franchise alias remains intentionally excluded.
            if compact and title_season({"title": compact}) is not None:
                aliases.append(compact)
            head = title.split(sep, 1)[0].strip()
            # Only add the prefix before a subtitle when it carries its own
            # season marker (e.g. "无职转生 第二季 ～...～").  Otherwise the
            # head is the parent franchise title: adding it would match
            # releases of the main series/spin-offs to this work (e.g.
            # "葬送的芙莉莲 ～●●的魔法～2期" vs "葬送的芙莉莲 第二季").
            if head and title_season({"title": head}) is not None:
                aliases.append(head)
                head_root = re.sub(r"\s*(?:第\s*[0-9一二三四五六七八九十百]+\s*[季部期]|Season\s*\d+|S\d+).*$", "", head, flags=re.I).strip()
                if head_root:
                    aliases.append(head_root)
            break
    return list(dict.fromkeys(x.strip() for x in aliases if x.strip()))


def _mikan_html_items(base, searchstr, gate=None):
    url = base.rstrip("/") + "/Home/Search?searchstr=" + urllib.parse.quote(searchstr)
    data = _open_bytes("mikan_cn", url, headers={"Accept": "text/html,*/*"},
                       timeout=25, gate=gate)
    return data.decode("utf-8", "ignore")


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
            score += 50
        base_e = normalized(re.sub(r"[ⅡⅢⅣⅤⅥ]", "", e["title"]))
        containment = 0
        for a in aliases:
            na = normalized(re.sub(r"[ⅡⅢⅣⅤⅥ]", "", a))
            if na and (na in base_e or base_e in na):
                containment = max(containment, 5 + min(len(na), 10))
        score += containment
        if score > best_score:
            best, best_score = e, score
    return best if best_score >= 40 else None

def _mikan_bangumi_items(aliases, year=None, errors=None, gate=None):
    """Port Ani-RSS Mikan lookup: search HTML -> /Home/Bangumi/<id> -> all subgroup rows/magnets."""
    local_errors = []

    def _err(msg):
        # Errors from a failed mirror/fallback query are only surfaced when no
        # mirror returned usable items; a successful fallback is not partial.
        local_errors.append(msg)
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
                try:
                    html = (_mikan_html_items(base, q) if gate is None
                            else _mikan_html_items(base, q, gate=gate))
                except Exception as exc:              # noqa: BLE001
                    _err(_format_source_error("mikan_cn", exc))
                    if gate is not None and (gate.is_dead("mikan_cn") or "skipped_" in str(exc)):
                        break
                    continue
                entries = _mikan_entries(html)
                if entries:
                    break
            if gate is not None and gate.is_dead("mikan_cn"):
                break
            if not entries:
                continue
            ent = _pick_mikan_entry(entries, aliases)
            if not ent:
                continue
            try:
                if gate is None:
                    page = urllib.request.urlopen(urllib.request.Request(
                        base + ent["href"], headers={"User-Agent": UA, "Accept": "text/html,*/*"}), timeout=20).read().decode("utf-8", "ignore")
                else:
                    page = _open_bytes("mikan_cn", base + ent["href"],
                                       headers={"Accept": "text/html,*/*"},
                                       timeout=20, gate=gate).decode("utf-8", "ignore")
            except Exception as exc:                  # noqa: BLE001
                _err(_format_source_error("mikan_cn", exc))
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
                    sp = (_mikan_html_items(base, q) if gate is None
                          else _mikan_html_items(base, q, gate=gate))
                except Exception as exc:              # noqa: BLE001
                    _err(_format_source_error("mikan_cn", exc))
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
        except Exception as exc:                      # noqa: BLE001
            _err(_format_source_error("mikan_cn", exc))
            if gate is not None and (gate.is_dead("mikan_cn") or "skipped_" in str(exc)):
                break
            continue
    if errors is not None and local_errors:
        for msg in dict.fromkeys(local_errors):
            errors.append(msg)
    return []


def _mapped_bgm_id(root, work):
    """Resolve a Bangumi subject from local TMDB mapping indexes when nfo lacks it."""
    index_path = _global_index(root, "bangumi_tmdb.json")
    if not index_path.is_file():
        return ""
    tmdb = str(work.get("tmdb") or "").strip()
    if not tmdb:
        tmdb_map = _global_index(root, "tmdb_ids.json")
        if tmdb_map.is_file():
            try:
                row = json.loads(tmdb_map.read_text(encoding="utf-8")).get(str(work.get("id") or ""))
                if isinstance(row, dict) and row.get("tmdb") is not None:
                    tmdb = str(row.get("tmdb") or "").strip()
            except (OSError, ValueError):
                tmdb = ""
    if not tmdb.isdigit():
        return ""
    rows = [s for s in (work.get("seasons") or []) if isinstance(s, dict)]
    if len(rows) > 1:
        return ""
    try:
        season = int(rows[0].get("season") or 1) if rows else None
    except (TypeError, ValueError):
        season = None
    try:
        data = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    ids = set()
    for bid, row in (data.items() if isinstance(data, dict) else ()):
        if not isinstance(row, dict):
            continue
        for target in row.get("targets") or []:
            if not isinstance(target, dict):
                continue
            if target.get("type") not in ("tv", "movie"):
                continue
            if str(target.get("id") or "") != tmdb:
                continue
            target_season = target.get("season")
            if season is not None and target_season is not None:
                try:
                    if int(target_season) != season:
                        continue
                except (TypeError, ValueError):
                    continue
            ids.add(str(bid))
    return next(iter(ids)) if len(ids) == 1 else ""


def _work_bgm_id(root, work):
    try:
        txt = (Path(root) / str(work.get("path") or "") / "tvshow.nfo").read_text(encoding="utf-8", errors="ignore")
        m = re.search(r"<bangumiid>\s*(\d+)\s*</bangumiid>", txt, re.I)
        if not m:
            m = re.search(r"bgm\.tv/subject/(\d+)", txt)
        if m:
            return m.group(1)
    except Exception:
        pass
    return _mapped_bgm_id(root, work)


def _anime_garden_items(bgm_id, api_host="https://api.animes.garden",
                        errors=None, gate=None):
    if not bgm_id:
        return []
    # GET + query string is required: POST form currently ignores `subject`
    # and returns the global latest feed (polluting every work with random titles).
    query = urllib.parse.urlencode({"subject": str(bgm_id), "pageSize": "200", "duplicate": "false"})
    url = api_host.rstrip("/") + "/resources?" + query
    try:
        if gate is None:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
            raw = urllib.request.urlopen(req, timeout=20).read()
        else:
            raw = gate.fetch("anime_garden", url,
                             headers={"Accept": "application/json"}, timeout=20)
        d = json.loads(raw or b"{}")
    except Exception as exc:                          # noqa: BLE001
        if errors is not None:
            errors.append(_format_source_error("anime_garden", exc))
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


def _anibt_items(bgm_id, host="https://anibt.net", errors=None, gate=None):
    if not bgm_id:
        return []
    url = host.rstrip("/") + "/api/anime/groups?" + urllib.parse.urlencode({"bgmId": str(bgm_id)})
    try:
        if gate is None:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
            raw = urllib.request.urlopen(req, timeout=20).read()
        else:
            raw = gate.fetch("anibt", url,
                             headers={"Accept": "application/json"}, timeout=20)
        d = json.loads(raw or b"{}")
    except Exception as exc:                          # noqa: BLE001
        status = getattr(exc, "status", None)
        if isinstance(exc, urllib.error.HTTPError):
            status = exc.code
        if int(status or 0) == 404:
            # AniBT has no entry for this Bangumi id: deterministic empty,
            # not a transient source failure.
            return []
        if errors is not None:
            errors.append(_format_source_error("anibt", exc))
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


def collect_work(root, work, missing, search_fn=search, site_health=None,
                 sites=None, bilibili_fn=None, bili_cookies=None,
                 gate=None, source_stats=None):

    aliases = aliases_for(root, work)
    found = {}
    errors = []
    seasons = {s for s, n in missing}
    season_map = season_mapping(work, seasons)
    bgm_id = _work_bgm_id(root, work)
    offset = episode_offset(root, work, bgm_id)
    active_sites = (set(sites) if sites is not None
                    else set(SITES) | set(EXTRA_SITES) | {"bilibili"})
    kept_by_site = {}
    for site in list(SITES) + list(EXTRA_SITES) + list(OPTIONAL_SITES):
        if site not in active_sites:
            continue
        items = []
        trusted = False
        if site_health is not None and site_health.is_dead(site):
            # 本轮内已证实宿主不可达/冷却：跳过但保留错误印记，
            # 避免被当成「明确无公开候选」而拉长退避到 7 天。
            reason = (site_health.skip_reason(site)
                      if hasattr(site_health, "skip_reason") else "")
            reason = reason or "skipped_dead_host"
            if hasattr(site_health, "note_skip"):
                site_health.note_skip(site, reason)
            errors.append(f"{site}: {reason}")
            continue
        special = False
        attempted = False
        site_errors = []
        if site == "mikan_cn" and search_fn is search:
            items = _mikan_bangumi_items(aliases, work.get("year"),
                                         errors=site_errors, gate=gate)
            aliases_to_search = []
            trusted = True
            special = True
            attempted = True
        elif site == "anime_garden" and search_fn is search:
            items = _anime_garden_items(bgm_id, errors=site_errors, gate=gate)
            aliases_to_search = []
            trusted = True
            special = True
            attempted = bool(bgm_id)
        elif site == "anibt" and search_fn is search:
            items = _anibt_items(bgm_id, errors=site_errors, gate=gate)
            aliases_to_search = []
            trusted = True
            special = True
            attempted = bool(bgm_id)
        else:
            aliases_to_search = aliases[:6]
            attempted = bool(aliases_to_search)
        if special:
            errors.extend(site_errors)
            if site_errors:
                if site_health is not None and not all(
                        _is_skip_error(e) for e in site_errors):
                    site_health.record_fatal(site)
            else:
                if site_health is not None:
                    site_health.record_ok(site)
        for alias in aliases_to_search:
            got = []
            try:
                if gate is not None and search_fn is search:
                    got = search_fn(site, alias, gate=gate)
                else:
                    got = search_fn(site, alias)
                items.extend(got)
            except Exception as exc:                  # noqa: BLE001
                msg = _format_source_error(site, exc)
                errors.append(msg)
                if _is_skip_error(msg):
                    # Cooldown/dead skip: stop this site's aliases but
                    # never count it as a fatal request failure.
                    break
                fatal = _is_fatal_error(exc)
                if gate is not None and gate.is_dead(site):
                    fatal = True
                if fatal and site_health is not None:
                    site_health.record_fatal(site)
                # A dead host (DNS/TLS/timeout) fails for every alias; only an
                # HTTP error can be specific to the query, so keep trying then.
                if fatal:
                    break
            else:
                if site_health is not None:
                    site_health.record_ok(site)
        kept = 0
        for item in items:
            title = str(item.get("title") or "")
            if not trusted and not matches_title(title, aliases):
                continue
            if re.search(r"(?:S\d+E\d+\s*[-~–]\s*E?\d+|\d{1,3}\s*[-~–]\s*\d{1,3}|全集|合集|batch|complete series)", title, re.I):
                continue
            resolved = resolve_release(work, title, seasons, item.get("pub"), offset)
            if resolved is None:
                continue
            season, ep = resolved
            if (season, ep) not in missing:
                continue
            candidate = candidate_from_item({"id": site}, item, ep, season=season)
            if candidate:
                found.setdefault((season, ep), []).append(candidate)
                kept += 1
        if attempted:
            kept_by_site[site] = kept
    run_bili = ("bilibili" in active_sites
                and (bilibili_fn is not None or search_fn is search))
    bili_found, bili_errors = {}, []
    if run_bili:
        try:
            if bilibili_fn is not None:
                bili_found, bili_errors = bilibili_fn(
                    work, aliases, set(missing), bili_cookies)
            else:
                bili_found, bili_errors = BS.collect_for_work(
                    work, aliases=aliases, wanted=set(missing),
                    cookies=bili_cookies, quality_fn=quality_info, gate=gate)
        except Exception as exc:                      # noqa: BLE001
            bili_found, bili_errors = {}, [f"bilibili: {str(exc)[:100]}"]
    for key, candidates in found.items():
        unique, seen = [], set()
        for c in sorted(candidates, key=lambda c: (c["score"], c["size"]), reverse=True):
            # 仅折叠同一站点内完全相同的抓取重复项；跨站同一资源保留为
            # 多个来源，不同发布标题/不同链接全部保留，不做质量或数量截断。
            identity = (str(c.get("source") or ""),
                        str(c.get("release_title") or ""),
                        c.get("infohash") or c.get("magnet") or c.get("torrent_url")
                        or c.get("page_url"))
            if identity in seen:
                continue
            seen.add(identity)
            unique.append(c)
        found[key] = unique
    if run_bili:
        for key, candidates in (bili_found or {}).items():
            if key not in missing:
                continue
            fresh, seen = [], set()
            for c in sorted(candidates or [],
                            key=lambda c: (c.get("score") or 0,
                                           c.get("size") or 0), reverse=True):
                bili_ep = c.get("bili_ep") if isinstance(c.get("bili_ep"), dict) else {}
                ident = (str(c.get("source") or ""),
                         str(c.get("release_title") or ""),
                         str(c.get("page_url") or bili_ep.get("bvid")
                             or bili_ep.get("ep_id") or ""))
                if ident in seen:
                    continue
                seen.add(ident)
                fresh.append(c)
            found[key] = list(found.get(key) or []) + fresh
        errors.extend(bili_errors or [])
        bili_skip_only = bool(bili_errors) and all(
            _is_skip_error(e) for e in bili_errors)
        if bili_errors:
            if not bili_skip_only and site_health is not None:
                site_health.record_fatal("bilibili")
        elif site_health is not None:
            site_health.record_ok("bilibili")
        if source_stats is not None:
            source_stats["bilibili"] = sum(
                len(v or []) for v in (bili_found or {}).values())
    if source_stats is not None:
        for site, count in kept_by_site.items():
            source_stats[site] = count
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
    files_by_path = {}
    for (fpath, fsn, fep), paths in files.items():
        files_by_path.setdefault(fpath, []).append((fsn, fep, paths))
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
        catalog_eps = 0
        for season in work.get("seasons") or []:
            sn = int(season["season"])
            episodes = season.get("episodes") or []
            catalog_eps += len(episodes)
            for ep in episodes:
                key = (work["path"], sn, int(ep["ep"]))
                paths = files.get(key, [])
                if len(paths) == 1:
                    path = paths[0]
                    all_targets[(sn, int(ep["ep"]))] = path
                    if path not in existing and not (root / path).exists():
                        missing[(sn, int(ep["ep"]))] = path
        if not all_targets and catalog_eps:
            # Catalog season numbers can differ from directory/filename
            # seasons (e.g. Season 00 specials or a re-numbered mini series).
            # Fall back to the unique episode files under the work directory
            # instead of silently skipping the whole work.
            for fsn, fep, paths in files_by_path.get(str(work.get("path") or ""), ()):
                if len(paths) != 1:
                    continue
                path = paths[0]
                all_targets[(fsn, fep)] = path
                if path not in existing and not (root / path).exists():
                    missing[(fsn, fep)] = path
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
