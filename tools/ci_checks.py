#!/usr/bin/env python3
"""Structural CI checks for anifin metadata repositories.

Usage: python tools/ci_checks.py [root|meta|media] [--changed-only]
       [--health-report] [--write-health-baseline] [--write-metadata-quality-baseline]
Warnings are emitted as GitHub annotations; certain structural errors fail CI.
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import gzip
import hashlib
import json
import re
import statistics
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

LATIN = re.compile(r"^[\W\d_]*[A-Za-z][A-Za-z\W\d_]*$", re.UNICODE)
KANA = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff]")
CHINESE = re.compile(r"[\u3400-\u9fff]")


ROOT_LEGACY_LIBRARY_DIRS = ("动漫", "电影", "电视剧")


def legacy_root_layout_errors(root: Path) -> list[str]:
    """The split root repository must not keep legacy top-level library dirs.

    Annual metadata/media repositories own ``动漫/``, ``电影/`` and
    ``电视剧/``.  A leftover directory in the root makes the split root look
    like a nearly empty library (for example the app repo's ``builtin_meta``
    submodule) and hides the real ``meta/<year>`` submodules.
    """
    errors = []
    for name in ROOT_LEGACY_LIBRARY_DIRS:
        path = root / name
        if path.exists():
            errors.append(
                f"根仓不应包含旧布局目录 {name}/；拆分后的元数据在 meta/<year> 子模块中，"
                "顶层目录会让人误以为媒体/元数据为空")
    return errors


def is_chinese_text(value: str) -> bool:
    text = str(value or "")
    cjk = len(CHINESE.findall(text))
    if not cjk:
        return False
    kana = len(KANA.findall(text))
    return kana == 0 or (cjk >= 8 and cjk >= kana * 2)


def is_untranslated_title(value: str) -> bool:
    """Match episode titles that are entirely kana or Latin without Chinese text."""
    return bool(value and not is_chinese_text(value) and (KANA.search(value) or LATIN.fullmatch(value)))


def title_script(value: str) -> str:
    return "Japanese" if KANA.search(value) else "English"
EPISODE = re.compile(r" - S\d{2}E\d{2,3}\.")
EPISODE_SEASON = re.compile(r" - S(\d{2})E(\d{2,3})\.")
SEASON_DIR = re.compile(r"^Season (\d{2})$")
WORK_ID = re.compile(r"^[0-9a-f]{12}$", re.IGNORECASE)
IMDB_ID = re.compile(r"^tt\d{6,10}$")
PART_OR_SPECIAL = re.compile(r"(?:第\s*[一二三四五六七八九十\d]+\s*部(?:分)?|part\s*\d+|上篇|下篇|上部|下部|NHK|序章|EXTRA|额外|えくすとら|(?:秘境|妖剑)篇|特别篇|特別編|ミニアニメ|暴走列車編)", re.IGNORECASE)
SEASON_LABEL_NUMBER = re.compile(r"第\s*([0-9一二三四五六七八九十]+)\s*季")
TITLE_SEASON_HINT = re.compile(r"(?:第\s*[0-9一二三四五六七八九十]+\s*(?:季|期|部分)|\bSeason\s*\d+\b|\bS\d{1,2}\b)", re.IGNORECASE)
SERIES_ID_MISSING_ALLOWLIST = {
    "我爱我": ("TMDB IDs 16941 and 106840 identify separate season-level records; "
                "no shared series-level TMDB/TVDB ID is verified."),
    "猫猫的呢喃": ("TMDB series lookup has no verified series ID (tmdb_ids source=fail); "
                   "Bangumi 707667 is not an allowed series_id namespace under the current policy."),
    "path:meta/2011/动漫/2011年-冬季番/吸血丸 第二期 (2011)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 吸血丸 第二期 (Bangumi 46078); retain warning until a verified series mapping is added.",
    "path:meta/2011/动漫/2011年-冬季番/银河铁道999 超越时空的能量之旅 第2季 (2011)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 银河铁道999 超越时空的能量之旅 第2季 (Bangumi 485622); retain warning until a verified series mapping is added.",
    "path:meta/2011/动漫/2011年-夏季番/好帅好可爱宣言! 第2期 (2011)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 好帅好可爱宣言! 第2期 (Bangumi 20528); retain warning until a verified series mapping is added.",
    "path:meta/2011/动漫/2011年-秋季番/产品用途拟人化剧场 pure skin jelly 滋润的众人 第二季 (2011)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 产品用途拟人化剧场 pure skin jelly 滋润的众人 第二季 (Bangumi 210763); retain warning until a verified series mapping is added.",
    "path:meta/2011/动漫/2011年-秋季番/拖线狂想曲第三季 (2011)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 拖线狂想曲第三季 (Bangumi 111249); retain warning until a verified series mapping is added.",
    "path:meta/2012/动漫/2012年-夏季番/Bad Days Season 1 (2012)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 糟糕日子 第一季 (Bangumi 77084); retain warning until a verified series mapping is added.",
    "path:meta/2013/动漫/2013年-冬季番/Bad Days Season 2 (2013)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 糟糕的一天 第二季 (Bangumi 77085); retain warning until a verified series mapping is added.",
    "path:meta/2013/动漫/2013年-春季番/一千零一夜 第二季 (2013)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 一千零一夜 第二季 (Bangumi 713895); retain warning until a verified series mapping is added.",
    "path:meta/2014/动漫/2014年-夏季番/蛋计划 第一季 (2014)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 蛋计划 第一季 (Bangumi 582445); retain warning until a verified series mapping is added.",
    "path:meta/2014/动漫/2014年-秋季番/大吉成长记 第一季 (2014)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 大吉成长记 第一季 (Bangumi 630315); retain warning until a verified series mapping is added.",
    "path:meta/2015/动漫/2015年-冬季番/WASIMO 第二季 (2015)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for WASIMO 第二季 (Bangumi 183496); retain warning until a verified series mapping is added.",
    "path:meta/2015/动漫/2015年-冬季番/美食大冒险 第二季 (2015)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 美食大冒险 第二季 (Bangumi 452017); retain warning until a verified series mapping is added.",
    "path:meta/2015/动漫/2015年-夏季番/5.5频道 第二季 (2015)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 5.5频道 第二季 (Bangumi 238441); retain warning until a verified series mapping is added.",
    "path:meta/2015/动漫/2015年-夏季番/乐高：生化战士 第二季 (2015)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 乐高：生化战士 第二季 (Bangumi 559862); retain warning until a verified series mapping is added.",
    "path:meta/2015/动漫/2015年-夏季番/探险活宝 第六季短篇 (2015)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 探险活宝 第六季短篇 (Bangumi 200548); retain warning until a verified series mapping is added.",
    "path:meta/2015/动漫/2015年-夏季番/新大头儿子和小头爸爸 第三季 (2015)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 新大头儿子和小头爸爸 第三季 (Bangumi 566082); retain warning until a verified series mapping is added.",
    "path:meta/2015/动漫/2015年-夏季番/气球狗迪尼 第二期 (2015)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 气球狗迪尼 第二期 (Bangumi 132770); retain warning until a verified series mapping is added.",
    "path:meta/2015/动漫/2015年-夏季番/泡芙小姐 第六季 感爱季 (2015)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 泡芙小姐 第六季 感爱季 (Bangumi 207416); retain warning until a verified series mapping is added.",
    "path:meta/2015/动漫/2015年-夏季番/海底小纵队 第四季 (2015)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 海底小纵队 第四季 (Bangumi 640917); retain warning until a verified series mapping is added.",
    "path:meta/2015/动漫/2015年-夏季番/爆笑星际 第四季 (2015)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 爆笑星际 第四季 (Bangumi 230900); retain warning until a verified series mapping is added.",
    "path:meta/2015/动漫/2015年-春季番/反斗小王子 第18季 (2015)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 反斗小王子 第18季 (Bangumi 416208); retain warning until a verified series mapping is added.",
    "path:meta/2015/动漫/2015年-春季番/土豆侠 第二季 (2015)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 土豆侠 第二季 (Bangumi 696164); retain warning until a verified series mapping is added.",
    "path:meta/2015/动漫/2015年-春季番/螺丝钉 第三季 (2015)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 螺丝钉 第三季 (Bangumi 658356); retain warning until a verified series mapping is added.",
    "path:meta/2016/动漫/2016年-冬季番/火线小剧场 第一季 (2016)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 火线小剧场 第一季 (Bangumi 205534); retain warning until a verified series mapping is added.",
    "path:meta/2016/动漫/2016年-夏季番/私たち、らくろじ部！ 2期 (2016)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 我们是乐逻部！第2期 (Bangumi 259628); retain warning until a verified series mapping is added.",
    "path:meta/2016/动漫/2016年-春季番/忍者乱太郎 第24季 (2016)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 忍者乱太郎 第24季 (Bangumi 180288); retain warning until a verified series mapping is added.",
    "path:meta/2016/动漫/2016年-春季番/快递侠 第二季 (2016)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 快递侠 第二季 (Bangumi 185211); retain warning until a verified series mapping is added.",
    "path:meta/2016/动漫/2016年-春季番/爆笑星际2 第五季 (2016)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 爆笑星际2 第五季 (Bangumi 230901); retain warning until a verified series mapping is added.",
    "path:meta/2016/动漫/2016年-秋季番/猪迪克之古怪岛大冒险 第1季 (2016)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 猪迪克之古怪岛大冒险 第1季 (Bangumi 248886); retain warning until a verified series mapping is added.",
    "path:meta/2017/动漫/2017年-冬季番/Mickey and the Roadster Racers Season 1 (2017)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 米奇妙妙车队 第一季 (Bangumi 709294); retain warning until a verified series mapping is added.",
    "path:meta/2017/动漫/2017年-冬季番/天降美食 第一季 (2017)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 天降美食 第一季 (Bangumi 530442); retain warning until a verified series mapping is added.",
    "path:meta/2017/动漫/2017年-夏季番/成为英雄吧 第一季 (2017)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 成为英雄吧 第一季 (Bangumi 627297); retain warning until a verified series mapping is added.",
    "path:meta/2017/动漫/2017年-春季番/恶搞柴犬 第二季 (2017)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 恶搞柴犬 第二季 (Bangumi 313063); retain warning until a verified series mapping is added.",
    "path:meta/2021/动漫/2021年-夏季番/Gabby's Dollhouse Season 2 (2021)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 盖比的娃娃屋 第二季 (Bangumi 736304); retain warning until a verified series mapping is added.",
    "path:meta/2021/动漫/2021年-夏季番/The Casagrandes Season 3 (2021)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 卡萨格兰德一家 第三季 (Bangumi 736237); retain warning until a verified series mapping is added.",
    "path:meta/2021/动漫/2021年-夏季番/吃鸡大作战 第4季 (2021)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 吃鸡大作战 第4季 (Bangumi 340940); retain warning until a verified series mapping is added.",
    "path:meta/2021/动漫/2021年-夏季番/派乐萌奇 第三季 (2021)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 派乐萌奇 第三季 (Bangumi 656872); retain warning until a verified series mapping is added.",
    "path:meta/2021/动漫/2021年-春季番/Trash Truck Season 2 (2021)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 小汉克和垃圾车 第二季 (Bangumi 736329); retain warning until a verified series mapping is added.",
    "path:meta/2021/动漫/2021年-春季番/あはれ！名作くん シーズン6 (2021)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 做得很好！名作君 第六季 (Bangumi 663691); retain warning until a verified series mapping is added.",
    "path:meta/2021/动漫/2021年-春季番/动物合唱团 第二季 (2021)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 动物合唱团 第二季 (Bangumi 469995); retain warning until a verified series mapping is added.",
    "path:meta/2021/动漫/2021年-春季番/小马宝莉之魔力新世界 第二季 (2021)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 小马宝莉之魔力新世界 第二季 (Bangumi 419826); retain warning until a verified series mapping is added.",
    "path:meta/2021/动漫/2021年-春季番/未來宅急便 第一季 (2021)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 未來宅急便 第一季 (Bangumi 497258); retain warning until a verified series mapping is added.",
    "path:meta/2021/动漫/2021年-春季番/迷你小洞 第1季 (2021)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 迷你小洞 第1季 (Bangumi 490300); retain warning until a verified series mapping is added.",
    "path:meta/2021/动漫/2021年-秋季番/面包理发店第三季 (2021)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 面包理发店第三季 (Bangumi 544905); retain warning until a verified series mapping is added.",
    "path:meta/2023/动漫/2023年-冬季番/小松鼠的欢乐生活 (2023)/tvshow.nfo": "Bangumi 条目无 bangumi_tmdb target，TMDB series ID 未验证；保留 warning。",
    "path:meta/2023/动漫/2023年-冬季番/混世闲喵 试播集 (2023)/tvshow.nfo": "Bangumi 条目无 bangumi_tmdb target，TMDB series ID 未验证；保留 warning。",
    "path:meta/2023/动漫/2023年-冬季番/RWBY Chibi Season 4 (2023)/tvshow.nfo": "Bangumi 条目无 bangumi_tmdb target，TMDB series ID 未验证；保留 warning。",
    "path:meta/2023/动漫/2023年-春季番/Integra Type S_ Chiaki’s Journey II (2023)/tvshow.nfo": "Bangumi 条目无 bangumi_tmdb target，TMDB series ID 未验证；保留 warning。",
    "path:meta/2023/动漫/2023年-春季番/青蛙和蟾蜍 (2023)/tvshow.nfo": "Bangumi 条目无 bangumi_tmdb target，TMDB series ID 未验证；保留 warning。",
    "path:meta/2023/动漫/2023年-春季番/你会进入梦境世界吗？ (2023)/tvshow.nfo": "Bangumi 条目无 bangumi_tmdb target，TMDB series ID 未验证；保留 warning。",
    "path:meta/2025/动漫/2025年-春季番/飞哥与小佛 第五季 (2025)/tvshow.nfo": "Bangumi 条目无 bangumi_tmdb target，TMDB series ID 未验证；保留 warning。",
    "path:meta/2025/动漫/2025年-春季番/熊猫和甘米熊 (2025)/tvshow.nfo": "Bangumi 条目无 bangumi_tmdb target，TMDB series ID 未验证；保留 warning。",
    "path:meta/2025/动漫/2025年-春季番/煤气灯区 (2025)/tvshow.nfo": "Bangumi 条目无 bangumi_tmdb target，TMDB series ID 未验证；保留 warning。",
    "path:meta/2025/动漫/2025年-春季番/蜘蛛侠与他的神奇朋友们 第四季 (2025)/tvshow.nfo": "Bangumi 条目无 bangumi_tmdb target，TMDB series ID 未验证；保留 warning。",
    "path:meta/2025/动漫/2025年-春季番/Wylde Pak (2025)/tvshow.nfo": "Bangumi 条目无 bangumi_tmdb target，TMDB series ID 未验证；保留 warning。",
    "path:meta/2025/动漫/2025年-春季番/Marvel's Meet Spidey and his Amazing Friends Season 4 (2025)/tvshow.nfo": "Bangumi 条目无 bangumi_tmdb target，TMDB series ID 未验证；保留 warning。",
    "path:meta/2025/动漫/2025年-夏季番/钢铁侠和他超棒的朋友们 (2025)/tvshow.nfo": "Bangumi 条目无 bangumi_tmdb target，TMDB series ID 未验证；保留 warning。",
    "path:meta/2025/动漫/2025年-夏季番/变形金刚：赛博世界 (2025)/tvshow.nfo": "Bangumi 条目无 bangumi_tmdb target，TMDB series ID 未验证；保留 warning。",
    "path:meta/2025/动漫/2025年-夏季番/桂妮维亚骑士团 (2025)/tvshow.nfo": "Bangumi 条目无 bangumi_tmdb target，TMDB series ID 未验证；保留 warning。",
    "path:meta/2025/动漫/2025年-秋季番/微笑朋友 第三季 (2025)/tvshow.nfo": "Bangumi 条目无 bangumi_tmdb target，TMDB series ID 未验证；保留 warning。",
    "path:meta/2025/动漫/2025年-秋季番/低危营地生存秀：汤姆和杰克 第二季 (2025)/tvshow.nfo": "Bangumi 条目无 bangumi_tmdb target，TMDB series ID 未验证；保留 warning。",
    'path:meta/2025/动漫/2025年-冬季番/风物妖厨 (2025)/tvshow.nfo': 'Bangumi 434800 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-冬季番/cocoon ～来自夏日的少女～ (2025)/tvshow.nfo': 'Bangumi 443168 has no verified TMDB TV-series mapping; its available TMDB target is not a TV series target.',
    'path:meta/2025/动漫/2025年-冬季番/摩动核大作战 (2025)/tvshow.nfo': 'Bangumi 467672 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-冬季番/赛几传说 (2025)/tvshow.nfo': 'Bangumi 493752 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-冬季番/小小守艺人 (2025)/tvshow.nfo': 'Bangumi 499548 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-冬季番/ギャラクシーアパート☆コスモヒルズ (2025)/tvshow.nfo': 'Bangumi 508392 has no verified TMDB TV-series mapping; its available TMDB target is not a TV series target.',
    'path:meta/2025/动漫/2025年-冬季番/星の子どもとはじまりの樹 (2025)/tvshow.nfo': 'Bangumi 508393 has no verified TMDB TV-series mapping; its available TMDB target is not a TV series target.',
    'path:meta/2025/动漫/2025年-冬季番/TRUST (2025)/tvshow.nfo': 'Bangumi 508394 has no verified TMDB TV-series mapping; its available TMDB target is not a TV series target.',
    'path:meta/2025/动漫/2025年-冬季番/ダイブイン！ (2025)/tvshow.nfo': 'Bangumi 508395 has no verified TMDB TV-series mapping; its available TMDB target is not a TV series target.',
    'path:meta/2025/动漫/2025年-冬季番/小动物三国之将星篇 (2025)/tvshow.nfo': 'Bangumi 516075 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-冬季番/双胞胎阳奈妃莉 (2025)/tvshow.nfo': 'Bangumi 528439 has no verified TMDB TV-series mapping; its available TMDB target is not a TV series target.',
    'path:meta/2025/动漫/2025年-冬季番/ミニミニ minini (2025)/tvshow.nfo': 'Bangumi 529580 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-冬季番/想变成猫的田万川君 (2025)/tvshow.nfo': 'Bangumi 532061 has no verified TMDB TV-series mapping; its available TMDB target is not a TV series target.',
    'path:meta/2025/动漫/2025年-冬季番/航海王动画原创故事_路飞、罗 (2025)/tvshow.nfo': 'Bangumi 534455 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-冬季番/快龙与小邮递员 (2025)/tvshow.nfo': 'Bangumi 536271 has no verified TMDB TV-series mapping; its available TMDB target is not a TV series target.',
    'path:meta/2025/动漫/2025年-冬季番/冰球旋风 第2季 (2025)/tvshow.nfo': 'Bangumi 538958 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-冬季番/忍者乱太郎 第33季 (2025)/tvshow.nfo': 'Bangumi 541423 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-冬季番/AnimeCanvas コンセプトムービー (2025)/tvshow.nfo': 'Bangumi 542763 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-冬季番/有趣的成语故事 (2025)/tvshow.nfo': 'Bangumi 547734 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-冬季番/幸福公寓 (2025)/tvshow.nfo': 'Bangumi 547751 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-冬季番/赤のキヲク (2025)/tvshow.nfo': 'Bangumi 548218 has no verified TMDB TV-series mapping; its available TMDB target is not a TV series target.',
    'path:meta/2025/动漫/2025年-冬季番/TAMAYA アニメCM「ジブンイロ」玉家質店 Original Animation cm (2025)/tvshow.nfo': 'Bangumi 550520 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-冬季番/LOS ANGELES LAKERS x ONE PIECE Collab Anime (2025)/tvshow.nfo': 'Bangumi 550769 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-冬季番/嘿，托玛 (2025)/tvshow.nfo': 'Bangumi 554233 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-冬季番/森林盒子 (2025)/tvshow.nfo': 'Bangumi 554337 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-冬季番/聿日笺秋 (2025)/tvshow.nfo': 'Bangumi 555860 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-冬季番/アニエホン「ねえねえ あのね」 (2025)/tvshow.nfo': 'Bangumi 561807 has no verified TMDB TV-series mapping; its available TMDB target is not a TV series target.',
    'path:meta/2025/动漫/2025年-冬季番/グローエンブレイス (2025)/tvshow.nfo': 'Bangumi 598065 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-冬季番/折叠的唐诗 (2025)/tvshow.nfo': 'Bangumi 629655 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-冬季番/偶像大师 百万现场！总集篇 (2025)/tvshow.nfo': 'Bangumi 630131 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-冬季番/「与你相恋到生命尽头」样片 (2025)/tvshow.nfo': 'Bangumi 633260 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-冬季番/おじゃる丸 第28シリーズ (2025)/tvshow.nfo': 'Bangumi 636047 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-冬季番/Imprisoned XII (2025)/tvshow.nfo': 'Bangumi 665762 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-冬季番/Kiff_ Lore of the Ring Light (2025)/tvshow.nfo': 'Bangumi 709325 has no verified TMDB TV-series mapping; its available TMDB target is not a TV series target.',
    'path:meta/2025/动漫/2025年-冬季番/RoboGobo (2025)/tvshow.nfo': 'Bangumi 735165 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-冬季番/Cocomelon Lane Season 4 (2025)/tvshow.nfo': 'Bangumi 736288 has no verified TMDB TV-series mapping in the audited local sources.',
    "path:meta/2025/动漫/2025年-冬季番/Gabby's Dollhouse Season 11 (2025)/tvshow.nfo": 'Bangumi 736314 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-冬季番/天黑看戏 (2025)/tvshow.nfo': 'Bangumi 736806 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-春季番/水晶岛守卫者 (2025)/tvshow.nfo': 'Bangumi 452821 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-春季番/老马与小白 (2025)/tvshow.nfo': 'Bangumi 456301 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-春季番/熊猫和高卢鸡 (2025)/tvshow.nfo': 'Bangumi 507423 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-春季番/武神主宰 虚空篇 (2025)/tvshow.nfo': 'Bangumi 532412 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-春季番/再见星上人 (2025)/tvshow.nfo': 'Bangumi 538839 has no verified TMDB TV-series mapping; its available TMDB target is not a TV series target.',
    'path:meta/2025/动漫/2025年-春季番/无法抑制之情是否唤作爱 (2025)/tvshow.nfo': 'Bangumi 541942 has no verified TMDB TV-series mapping; its available TMDB target is not a TV series target.',
    'path:meta/2025/动漫/2025年-春季番/战斗机甲萨芬格尔SIDE L (2025)/tvshow.nfo': 'Bangumi 547518 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-春季番/The Star Seekers 星を追う少年たち (2025)/tvshow.nfo': 'Bangumi 549657 has no verified TMDB TV-series mapping; its available TMDB target is not a TV series target.',
    'path:meta/2025/动漫/2025年-春季番/7FATES_ CHAKHO (2025)/tvshow.nfo': 'Bangumi 549658 has no verified TMDB TV-series mapping; its available TMDB target is not a TV series target.',
    'path:meta/2025/动漫/2025年-春季番/爱丽丝梦游仙境：白兔 (2025)/tvshow.nfo': 'Bangumi 553356 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-春季番/宝可梦生态一日记 (2025)/tvshow.nfo': 'Bangumi 554228 has no verified TMDB TV-series mapping; its available TMDB target is not a TV series target.',
    'path:meta/2025/动漫/2025年-春季番/きかせてほしい きみのこと (2025)/tvshow.nfo': 'Bangumi 554456 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-春季番/TSUBOMiMi (2025)/tvshow.nfo': 'Bangumi 554973 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-春季番/新星Galverse (2025)/tvshow.nfo': 'Bangumi 557430 has no verified TMDB TV-series mapping; its available TMDB target is not a TV series target.',
    'path:meta/2025/动漫/2025年-春季番/1分钟动画剧场 (2025)/tvshow.nfo': 'Bangumi 557464 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-春季番/限界OL霧切ギリ子 (2025)/tvshow.nfo': 'Bangumi 560704 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-春季番/烈火(REKKA)コンセプトムービー (2025)/tvshow.nfo': 'Bangumi 561841 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-春季番/爱丽丝梦游仙境：微笑猫 (2025)/tvshow.nfo': 'Bangumi 561910 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-春季番/宝可梦奇遇沙滩节 (2025)/tvshow.nfo': 'Bangumi 561933 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-春季番/我的师尊是悟空 (2025)/tvshow.nfo': 'Bangumi 564521 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-春季番/在 Google Play 上开超无双？！转生成为 Android 用户 (2025)/tvshow.nfo': 'Bangumi 564930 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-春季番/映栄杉さん家はお侍 (2025)/tvshow.nfo': 'Bangumi 565401 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-春季番/龅牙的快乐生活 (2025)/tvshow.nfo': 'Bangumi 565452 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-春季番/棉花糖和云朵妈妈 爱的点心盒子 (2025)/tvshow.nfo': 'Bangumi 566104 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-春季番/开心锤锤世界 (2025)/tvshow.nfo': 'Bangumi 572689 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-春季番/そろ谷のけいばっち シーズン2 (2025)/tvshow.nfo': 'Bangumi 613379 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-春季番/美乐蒂和酷洛米的关系 (2025)/tvshow.nfo': 'Bangumi 632320 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-春季番/LIMBO (2025)/tvshow.nfo': 'Bangumi 633177 has no verified TMDB TV-series mapping; its available TMDB target is not a TV series target.',
    'path:meta/2025/动漫/2025年-春季番/海底小纵队 第十季 (2025)/tvshow.nfo': 'Bangumi 640943 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-春季番/叶罗丽时之痕 (2025)/tvshow.nfo': 'Bangumi 643950 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-春季番/猫和老鼠：开心课堂 (2025)/tvshow.nfo': 'Bangumi 663488 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-春季番/Holiday Heroes (2025)/tvshow.nfo': 'Bangumi 715375 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-春季番/小羊肖恩 第七季 (2025)/tvshow.nfo': 'Bangumi 720224 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-春季番/The Creature Cases Chapter 5 (2025)/tvshow.nfo': 'Bangumi 736298 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-夏季番/王者荣耀：荣耀之章 命运篇 特别篇章 (2025)/tvshow.nfo': 'Bangumi 561670 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-夏季番/追放白魔導師 ～ミニアニメ～ (2025)/tvshow.nfo': 'Bangumi 563152 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-夏季番/无上神帝 第五季 (2025)/tvshow.nfo': 'Bangumi 565601 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-夏季番/凌天独尊 (2025)/tvshow.nfo': 'Bangumi 566125 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-夏季番/SUGAR SUGAR RUNE\u3000Les deux sorcières (2025)/tvshow.nfo': 'Bangumi 568245 has no verified TMDB TV-series mapping; its available TMDB target is not a TV series target.',
    'path:meta/2025/动漫/2025年-夏季番/にゃんデレ (2025)/tvshow.nfo': 'Bangumi 568790 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-夏季番/鬼灭之刃 柱训练篇 特別编集版 (2025)/tvshow.nfo': 'Bangumi 569579 has no verified TMDB TV-series mapping; its available TMDB target is not a TV series target.',
    'path:meta/2025/动漫/2025年-夏季番/是假千金，也要手握团宠剧本 (2025)/tvshow.nfo': 'Bangumi 572988 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-夏季番/致那一天开始培育我的你 (2025)/tvshow.nfo': 'Bangumi 573786 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-夏季番/饿狼传说 × 街头霸王 _ 动画预告 (2025)/tvshow.nfo': 'Bangumi 576071 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-夏季番/有山灵 (2025)/tvshow.nfo': 'Bangumi 579816 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-夏季番/明日之所在 (2025)/tvshow.nfo': 'Bangumi 580615 has no verified TMDB TV-series mapping; its available TMDB target is not a TV series target.',
    'path:meta/2025/动漫/2025年-夏季番/インプる君の存在しないお仕事 (2025)/tvshow.nfo': 'Bangumi 593000 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-夏季番/鸣潮1分钟动画剧场 (2025)/tvshow.nfo': 'Bangumi 597099 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-夏季番/奶龙和暴暴龙 (2025)/tvshow.nfo': 'Bangumi 613040 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-夏季番/父与子3D版 (2025)/tvshow.nfo': 'Bangumi 630018 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-夏季番/卡琪巴卜之美味大冒险 (2025)/tvshow.nfo': 'Bangumi 630026 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-夏季番/Dodgers x ONE PIECE _ Make some noise! (2025)/tvshow.nfo': 'Bangumi 668737 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-夏季番/仓颉传奇 (2025)/tvshow.nfo': 'Bangumi 696109 has no verified TMDB TV-series mapping in the audited local sources.',
    "path:meta/2025/动漫/2025年-夏季番/LEGO Marvel Spider-Man_ Peter & Miles Lose Their Pizza to NYC's Hungriest Villai (2025)/tvshow.nfo": 'Bangumi 698763 has no verified TMDB TV-series mapping; its available TMDB target is not a TV series target.',
    'path:meta/2025/动漫/2025年-夏季番/WHAT IF… the greatest SUPERPOWER was your IMAGINATION_ (2025)/tvshow.nfo': 'Bangumi 698766 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-夏季番/パペットスンスン (2025)/tvshow.nfo': 'Bangumi 709240 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-夏季番/Cocomelon Lane Season 5 (2025)/tvshow.nfo': 'Bangumi 736289 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-夏季番/SuperKitties_ Su-Purr Wild (2025)/tvshow.nfo': 'Bangumi 738801 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-秋季番/九阳武神 (2025)/tvshow.nfo': 'Bangumi 434812 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-秋季番/新时代·中国礼 (2025)/tvshow.nfo': 'Bangumi 547793 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-秋季番/BLUE GALE XABUNGLE SIDE R (2025)/tvshow.nfo': 'Bangumi 569611 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-秋季番/小泉八云的怪谈世界 (2025)/tvshow.nfo': 'Bangumi 583974 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-秋季番/森林家族 芙蕾雅的奇妙时光 (2025)/tvshow.nfo': 'Bangumi 585457 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-秋季番/启运丹田：开局签到至尊丹田 (2025)/tvshow.nfo': 'Bangumi 586029 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-秋季番/小手指同学，请别乱摸 迷你动画 (2025)/tvshow.nfo': 'Bangumi 592283 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-秋季番/どこでもマキバオー ～ワールドツアー～ (2025)/tvshow.nfo': 'Bangumi 592911 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-秋季番/SO BAD (2025)/tvshow.nfo': 'Bangumi 593405 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-秋季番/数码宝贝物语 时空异客 序章 (2025)/tvshow.nfo': 'Bangumi 594551 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-秋季番/魔法吉伊卡哇 (2025)/tvshow.nfo': 'Bangumi 599527 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-秋季番/SEALOOK (2025)/tvshow.nfo': 'Bangumi 600439 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-秋季番/1分钟动画剧场第三季 (2025)/tvshow.nfo': 'Bangumi 605445 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-秋季番/無敵☆本気だサバイバー (2025)/tvshow.nfo': 'Bangumi 607976 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-秋季番/Path of Progress (2025)/tvshow.nfo': 'Bangumi 610735 has no verified TMDB TV-series mapping; its available TMDB target is not a TV series target.',
    'path:meta/2025/动漫/2025年-秋季番/まだ見ぬ明日 (2025)/tvshow.nfo': 'Bangumi 611042 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-秋季番/そろ谷のけいばっち シーズン3 (2025)/tvshow.nfo': 'Bangumi 613380 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-秋季番/BCA Anime (2025)/tvshow.nfo': 'Bangumi 622559 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-秋季番/文都六尺巷 (2025)/tvshow.nfo': 'Bangumi 633886 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-秋季番/比比和芙芙 (2025)/tvshow.nfo': 'Bangumi 636871 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-秋季番/Mickey+ Shorts_ Mickey+ Spidey (2025)/tvshow.nfo': 'Bangumi 709267 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-秋季番/Mickey+ Shorts_ Mickey + Stitch (2025)/tvshow.nfo': 'Bangumi 709270 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-秋季番/Ariel Season 2 (2025)/tvshow.nfo': 'Bangumi 735161 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-秋季番/A Loud House Christmas Movie_ Naughty or Nice (2025)/tvshow.nfo': 'Bangumi 736260 has no verified TMDB TV-series mapping; its available TMDB target is not a TV series target.',
    'path:meta/2025/动漫/2025年-秋季番/Cocomelon Lane Season 6 (2025)/tvshow.nfo': 'Bangumi 736290 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-秋季番/The Creature Cases Chapter 6 (2025)/tvshow.nfo': 'Bangumi 736299 has no verified TMDB TV-series mapping in the audited local sources.',
    "path:meta/2025/动漫/2025年-秋季番/Gabby's Dollhouse Season 12 (2025)/tvshow.nfo": 'Bangumi 736315 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-秋季番/小屁孩日记：虎爸的最后通牒 (2025)/tvshow.nfo': 'Bangumi 738415 has no verified TMDB TV-series mapping; its available TMDB target is not a TV series target.',
    "path:meta/2025/动漫/2025年-秋季番/Mickey and Minnie's Holiday Songs_ Christmas (2025)/tvshow.nfo": 'Bangumi 738791 has no verified TMDB TV-series mapping in the audited local sources.',
    'path:meta/2025/动漫/2025年-秋季番/我们这一家NEXT 6话〜10话 (2025)/tvshow.nfo': 'Bangumi 741275 has no verified TMDB TV-series mapping in the audited local sources.',
    'Cocomelon Lane': 'Bangumi seasons are present but local cache has no verified shared TMDB TV-series ID.',
    "Gabby's Dollhouse": 'Bangumi seasons are present but local cache has no verified shared TMDB TV-series ID.',
    '1分钟动画剧场': 'Bangumi seasons are present but local cache has no verified shared TMDB TV-series ID.',
    'path:meta/2025/动漫/2025年-冬季番/凡人修仙传 第四季 (2025)/tvshow.nfo': 'Bangumi ID unavailable has no verified shared TMDB TV-series ID in the existing mapping; retain warning pending mapping verification.',
    'path:meta/2025/动漫/2025年-冬季番/地缚少年花子君 第二季 (2025)/tvshow.nfo': 'Bangumi ID unavailable has no verified shared TMDB TV-series ID in the existing mapping; retain warning pending mapping verification.',
    'path:meta/2025/动漫/2025年-冬季番/星 (2025)/tvshow.nfo': 'Bangumi ID unavailable has no verified shared TMDB TV-series ID in the existing mapping; retain warning pending mapping verification.',
    'path:meta/2025/动漫/2025年-冬季番/猫猫的独语 第二季 (2025)/tvshow.nfo': 'Bangumi ID unavailable has no verified shared TMDB TV-series ID in the existing mapping; retain warning pending mapping verification.',
    'path:meta/2025/动漫/2025年-冬季番/金牌得主 (2025) {tmdb-237529}/tvshow.nfo': 'Bangumi ID unavailable has no verified shared TMDB TV-series ID in the existing mapping; retain warning pending mapping verification.',
    'path:meta/2025/动漫/2025年-夏季番/杀手旅店 (2025)/tvshow.nfo': 'Bangumi ID unavailable has no verified shared TMDB TV-series ID in the existing mapping; retain warning pending mapping verification.',
    'path:meta/2025/动漫/2025年-夏季番/野生的大魔王出现了！ (2025)/tvshow.nfo': 'Bangumi ID unavailable has no verified shared TMDB TV-series ID in the existing mapping; retain warning pending mapping verification.',
    'path:meta/2025/动漫/2025年-春季番/sorotani的赛马小剧场 第二季 (2025)/tvshow.nfo': 'Bangumi ID unavailable has no verified shared TMDB TV-series ID in the existing mapping; retain warning pending mapping verification.',
    'path:meta/2025/动漫/2025年-春季番/乡下大叔成为剑圣 (2025)/tvshow.nfo': 'Bangumi ID unavailable has no verified shared TMDB TV-series ID in the existing mapping; retain warning pending mapping verification.',
    'path:meta/2025/动漫/2025年-春季番/最强王者的第二人生 (2025)/tvshow.nfo': 'Bangumi ID unavailable has no verified shared TMDB TV-series ID in the existing mapping; retain warning pending mapping verification.',
    'path:meta/2025/动漫/2025年-春季番/正义使者 -我的英雄学院 ILLEGALS- (2025)/tvshow.nfo': 'Bangumi ID unavailable has no verified shared TMDB TV-series ID in the existing mapping; retain warning pending mapping verification.',
    'path:meta/2025/动漫/2025年-秋季番/湖池屋SDGs剧场 萨斯与蒂娜 第六季 (2025)/tvshow.nfo': 'Bangumi ID unavailable has no verified shared TMDB TV-series ID in the existing mapping; retain warning pending mapping verification.',
    'path:meta/2025/动漫/2025年-冬季番/刹那之花 (2025)/tvshow.nfo': 'Bangumi 491915 maps only to a TMDB specials season (Season 00); no regular TV-season ID is verified.',
    'path:meta/2025/动漫/2025年-冬季番/大叔转生恶役大小姐 迷你动画 (2025)/tvshow.nfo': 'Bangumi 534326 maps only to a TMDB specials season (Season 00); no regular TV-season ID is verified.',
    'path:meta/2025/动漫/2025年-春季番/葬送的芙莉莲 ～●●的魔法～2期 (2025)/tvshow.nfo': 'Bangumi 549563 maps only to a TMDB specials season (Season 00); no regular TV-season ID is verified.',
    'path:meta/2025/动漫/2025年-夏季番/神椿市建设中。 (2025)/tvshow.nfo': 'Bangumi 475032 maps only to a TMDB specials season (Season 00); no regular TV-season ID is verified.',
    'path:meta/2025/动漫/2025年-夏季番/9-nine- 支配者的王冠 (2025)/tvshow.nfo': 'Bangumi 496973 maps only to a TMDB specials season (Season 00); no regular TV-season ID is verified.',
    'path:meta/2025/动漫/2025年-夏季番/Silent Witch 沉默魔女的秘密 (2025)/tvshow.nfo': 'Bangumi 506677 maps only to a TMDB specials season (Season 00); no regular TV-season ID is verified.',
    'path:meta/2025/动漫/2025年-夏季番/永远的黄昏 (2025)/tvshow.nfo': 'Bangumi 566600 maps only to a TMDB specials season (Season 00); no regular TV-season ID is verified.',
    'path:meta/2025/动漫/2025年-夏季番/瑠璃的宝石迷你动画「更多！矿物生活指南！」 (2025)/tvshow.nfo': 'Bangumi 591237 maps only to a TMDB specials season (Season 00); no regular TV-season ID is verified.',
    'path:meta/2025/动漫/2025年-夏季番/为丑女献上花束 迷你动画 (2025)/tvshow.nfo': 'Bangumi 624116 maps only to a TMDB specials season (Season 00); no regular TV-season ID is verified.',
    'path:meta/2025/动漫/2025年-夏季番/桃源暗鬼 迷你动画 (2025)/tvshow.nfo': 'Bangumi 624121 maps only to a TMDB specials season (Season 00); no regular TV-season ID is verified.',
    'path:meta/2025/动漫/2025年-秋季番/不死不幸 冬季篇 (2025)/tvshow.nfo': 'Bangumi 506120 maps only to a TMDB specials season (Season 00); no regular TV-season ID is verified.',
    'path:meta/2025/动漫/2025年-秋季番/『機械じかけのマリー』ミニアニメ (2025)/tvshow.nfo': 'Bangumi 613179 maps only to a TMDB specials season (Season 00); no regular TV-season ID is verified.',
    'path:meta/2025/动漫/2025年-秋季番/恶搞之家 Holiday 2025 (2025)/tvshow.nfo': 'Bangumi 653290 maps only to a TMDB specials season (Season 00); no regular TV-season ID is verified.',
    "path:动漫/2022年-冬季番/永远的831 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 345021 (永远的831); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/永远的831 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 345021 (永远的831); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/双重发夹 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 351270 (双重发夹); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/双重发夹 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 351270 (双重发夹); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/宇宙碎片 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 363045 (宇宙碎片); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/宇宙碎片 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 363045 (宇宙碎片); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/天神 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 363046 (天神); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/天神 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 363046 (天神); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/キラキラきらり☆ (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 363048 (キラキラきらり☆); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/キラキラきらり☆ (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 363048 (キラキラきらり☆); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/龙隐于雪 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 365439 (龙隐于雪); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/龙隐于雪 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 365439 (龙隐于雪); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/印西物语 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 366503 (印西物语); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/印西物语 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 366503 (印西物语); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/Bite the Bullet (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 368679 (Bite the Bullet); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/Bite the Bullet (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 368679 (Bite the Bullet); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/死役所 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 368800 (死役所); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/死役所 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 368800 (死役所); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/ワンダリズム きみを呼ぶ声 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 368809 (ワンダリズム きみを呼ぶ声); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/ワンダリズム きみを呼ぶ声 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 368809 (ワンダリズム きみを呼ぶ声); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/変わるまち, 変われるまち, 石巻. feat.ジュン (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 369220 (変わるまち, 変われるまち, 石巻. feat.ジュン); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/変わるまち, 変われるまち, 石巻. feat.ジュン (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 369220 (変わるまち, 変われるまち, 石巻. feat.ジュン); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/ヘルピポ! (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 374735 (ヘルピポ!); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/ヘルピポ! (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 374735 (ヘルピポ!); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/大槌カイ物語 -Departure 出航- (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 374737 (大槌カイ物語 -Departure 出航-); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/大槌カイ物語 -Departure 出航- (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 374737 (大槌カイ物語 -Departure 出航-); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/暴徒 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 375321 (暴徒); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/暴徒 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 375321 (暴徒); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/虚构推理 迷你动画第二季 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 403046 (虚构推理 迷你动画第二季); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/虚构推理 迷你动画第二季 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 403046 (虚构推理 迷你动画第二季); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/dアニメストアCM「好きに全振ろう」篇 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 403798 (dアニメストアCM「好きに全振ろう」篇); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/dアニメストアCM「好きに全振ろう」篇 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 403798 (dアニメストアCM「好きに全振ろう」篇); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/無限のァ才 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 404736 (無限のァ才); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/無限のァ才 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 404736 (無限のァ才); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/Bidoof's Big Stand (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 408143 (Bidoof's Big Stand); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/Bidoof's Big Stand (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 408143 (Bidoof's Big Stand); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/孔子之道 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 408410 (孔子之道); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/孔子之道 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 408410 (孔子之道); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/尽头的闪光 Episode Zero (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 411824 (尽头的闪光 Episode Zero); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/尽头的闪光 Episode Zero (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 411824 (尽头的闪光 Episode Zero); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/It'll be fine! (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 419840 (It'll be fine!); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/It'll be fine! (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 419840 (It'll be fine!); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/时之波纹 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 421263 (时之波纹); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/时之波纹 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 421263 (时之波纹); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/狐桃桃与老神仙 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 427572 (狐桃桃与老神仙); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/狐桃桃与老神仙 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 427572 (狐桃桃与老神仙); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/动物王国的故事 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 427574 (动物王国的故事); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/动物王国的故事 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 427574 (动物王国的故事); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/迷你小洞 第2季 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 490301 (迷你小洞 第2季); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/迷你小洞 第2季 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 490301 (迷你小洞 第2季); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/塔塔和库玛 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 547526 (塔塔和库玛); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/塔塔和库玛 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 547526 (塔塔和库玛); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/新大头儿子和小头爸爸 智能小当家 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 566067 (新大头儿子和小头爸爸 智能小当家); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/新大头儿子和小头爸爸 智能小当家 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 566067 (新大头儿子和小头爸爸 智能小当家); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/动漫大贺岁 金虎送福 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 566094 (动漫大贺岁 金虎送福); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/动漫大贺岁 金虎送福 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 566094 (动漫大贺岁 金虎送福); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/棉花糖和云朵妈妈 快乐生活 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 566098 (棉花糖和云朵妈妈 快乐生活); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/棉花糖和云朵妈妈 快乐生活 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 566098 (棉花糖和云朵妈妈 快乐生活); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/星星梦 第三季 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 566729 (星星梦 第三季); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/星星梦 第三季 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 566729 (星星梦 第三季); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/艾米咕噜 第三季 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 578277 (艾米咕噜 第三季); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/艾米咕噜 第三季 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 578277 (艾米咕噜 第三季); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/艾米咕噜寻宝记 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 578278 (艾米咕噜寻宝记); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/艾米咕噜寻宝记 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 578278 (艾米咕噜寻宝记); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/乐高复仇者联盟：时间扭曲 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 585247 (乐高复仇者联盟：时间扭曲); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/乐高复仇者联盟：时间扭曲 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 585247 (乐高复仇者联盟：时间扭曲); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/教えて！カワウソ博士～お酒はどうしていけないの？ (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 593059 (教えて！カワウソ博士～お酒はどうしていけないの？); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/教えて！カワウソ博士～お酒はどうしていけないの？ (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 593059 (教えて！カワウソ博士～お酒はどうしていけないの？); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/海虎VS天道 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 653179 (海虎VS天道); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/海虎VS天道 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 653179 (海虎VS天道); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/The Wonderful Winter of Mickey Mouse (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 709334 (The Wonderful Winter of Mickey Mouse); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/The Wonderful Winter of Mickey Mouse (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 709334 (The Wonderful Winter of Mickey Mouse); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/The Wonderful Spring of Mickey Mouse (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 709335 (The Wonderful Spring of Mickey Mouse); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/The Wonderful Spring of Mickey Mouse (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 709335 (The Wonderful Spring of Mickey Mouse); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/Chibi Tiny Tales Season 3 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 715317 (Chibi Tiny Tales Season 3); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/Chibi Tiny Tales Season 3 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 715317 (Chibi Tiny Tales Season 3); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/Gabby's Dollhouse Season 4 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 736307 (Gabby's Dollhouse Season 4); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/Gabby's Dollhouse Season 4 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 736307 (Gabby's Dollhouse Season 4); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/Ridley Jones Season 3 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 736340 (Ridley Jones Season 3); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-冬季番/Ridley Jones Season 3 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 736340 (Ridley Jones Season 3); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-春季番/机动战士高达 铁血的奥尔芬斯 特别篇 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 349443 (机动战士高达 铁血的奥尔芬斯 特别篇); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-春季番/机动战士高达 铁血的奥尔芬斯 特别篇 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 349443 (机动战士高达 铁血的奥尔芬斯 特别篇); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-春季番/名侦探柯南 本厅的刑警恋爱故事～结婚前夜～ (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 380749 (名侦探柯南 本厅的刑警恋爱故事～结婚前夜～); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-春季番/名侦探柯南 本厅的刑警恋爱故事～结婚前夜～ (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 380749 (名侦探柯南 本厅的刑警恋爱故事～结婚前夜～); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-春季番/眠れないオオカミ (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 381381 (眠れないオオカミ); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-春季番/眠れないオオカミ (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 381381 (眠れないオオカミ); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-春季番/Zombie Zoo (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 381385 (Zombie Zoo); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-春季番/Zombie Zoo (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 381385 (Zombie Zoo); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-春季番/ググミちゃん (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 381386 (ググミちゃん); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-春季番/ググミちゃん (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 381386 (ググミちゃん); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-春季番/新兵 第0季 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 399392 (新兵 第0季); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-春季番/新兵 第0季 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 399392 (新兵 第0季); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-春季番/夢之所向 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 399666 (夢之所向); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-春季番/夢之所向 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 399666 (夢之所向); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-春季番/湖池屋SDGs劇場 サスとテナ シーズン2 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 402216 (湖池屋SDGs劇場 サスとテナ シーズン2); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-春季番/湖池屋SDGs劇場 サスとテナ シーズン2 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 402216 (湖池屋SDGs劇場 サスとテナ シーズン2); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-春季番/大运河奇缘2 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 405278 (大运河奇缘2); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-春季番/大运河奇缘2 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 405278 (大运河奇缘2); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-春季番/忍者乱太郎 第30季 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 411969 (忍者乱太郎 第30季); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-春季番/忍者乱太郎 第30季 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 411969 (忍者乱太郎 第30季); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-春季番/花样河童 第13季 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 414746 (花样河童 第13季); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-春季番/花样河童 第13季 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 414746 (花样河童 第13季); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-春季番/反斗小王子 第25季 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 416317 (反斗小王子 第25季); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-春季番/反斗小王子 第25季 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 416317 (反斗小王子 第25季); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-春季番/ネオンテトラ (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 416446 (ネオンテトラ); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-春季番/ネオンテトラ (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 416446 (ネオンテトラ); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-春季番/MOHA (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 416505 (MOHA); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-春季番/MOHA (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 416505 (MOHA); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-春季番/包子和小米粥 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 422191 (包子和小米粥); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-春季番/包子和小米粥 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 422191 (包子和小米粥); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-春季番/艺人动画监督 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 448364 (艺人动画监督); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-春季番/艺人动画监督 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 448364 (艺人动画监督); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-春季番/ファンタスティック・プリズン (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 456199 (ファンタスティック・プリズン); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-春季番/ファンタスティック・プリズン (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 456199 (ファンタスティック・プリズン); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-春季番/这里是峡谷公寓 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 481388 (这里是峡谷公寓); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-春季番/这里是峡谷公寓 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 481388 (这里是峡谷公寓); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-春季番/史努比特辑：将爱献给父母 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 522331 (史努比特辑：将爱献给父母); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-春季番/史努比特辑：将爱献给父母 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 522331 (史努比特辑：将爱献给父母); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-春季番/史努比特辑：好事一小朵，查理·布朗 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 522334 (史努比特辑：好事一小朵，查理·布朗); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-春季番/史努比特辑：好事一小朵，查理·布朗 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 522334 (史努比特辑：好事一小朵，查理·布朗); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-春季番/新大头儿子和小头爸爸 智能小当家2 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 566068 (新大头儿子和小头爸爸 智能小当家2); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-春季番/新大头儿子和小头爸爸 智能小当家2 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 566068 (新大头儿子和小头爸爸 智能小当家2); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-春季番/海底小纵队 第7季 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 640923 (海底小纵队 第7季); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-春季番/海底小纵队 第7季 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 640923 (海底小纵队 第7季); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-春季番/蜜宝游哈密 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 659214 (蜜宝游哈密); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-春季番/蜜宝游哈密 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 659214 (蜜宝游哈密); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-春季番/Aquadonk Side Pieces (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 726922 (Aquadonk Side Pieces); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-春季番/Aquadonk Side Pieces (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 726922 (Aquadonk Side Pieces); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-夏季番/偶像大师 灰姑娘女孩 10周年庆典动画 「ETERNITY MEMORIES」 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 360268 (偶像大师 灰姑娘女孩 10周年庆典动画 「ETERNITY MEMORIES」); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-夏季番/偶像大师 灰姑娘女孩 10周年庆典动画 「ETERNITY MEMORIES」 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 360268 (偶像大师 灰姑娘女孩 10周年庆典动画 「ETERNITY MEMORIES」); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-夏季番/西行纪之穷奇地洞 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 379682 (西行纪之穷奇地洞); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-夏季番/西行纪之穷奇地洞 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 379682 (西行纪之穷奇地洞); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-夏季番/百万吨级武藏 第一季特别篇 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 386549 (百万吨级武藏 第一季特别篇); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-夏季番/百万吨级武藏 第一季特别篇 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 386549 (百万吨级武藏 第一季特别篇); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-夏季番/元气奇事 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 389147 (元气奇事); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-夏季番/元气奇事 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 389147 (元气奇事); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-夏季番/微々っと！デビル (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 389470 (微々っと！デビル); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-夏季番/微々っと！デビル (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 389470 (微々っと！デビル); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-夏季番/2531侦探团的校园日常 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 390776 (2531侦探团的校园日常); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-夏季番/2531侦探团的校园日常 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 390776 (2531侦探团的校园日常); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-夏季番/Play Play 昴宿星团 4 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 390859 (Play Play 昴宿星团 4); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-夏季番/Play Play 昴宿星团 4 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 390859 (Play Play 昴宿星团 4); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-夏季番/赴你于回响之时 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 416907 (赴你于回响之时); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-夏季番/赴你于回响之时 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 416907 (赴你于回响之时); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-夏季番/旅行的卡蒂狗 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 421420 (旅行的卡蒂狗); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-夏季番/旅行的卡蒂狗 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 421420 (旅行的卡蒂狗); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-夏季番/月詠み『月が満ちる』Music Video (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 430117 (月詠み『月が満ちる』Music Video); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-夏季番/月詠み『月が満ちる』Music Video (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 430117 (月詠み『月が満ちる』Music Video); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-夏季番/ちびちびうさまる (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 460952 (ちびちびうさまる); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-夏季番/ちびちびうさまる (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 460952 (ちびちびうさまる); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-夏季番/万界仙踪 第六季 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 466775 (万界仙踪 第六季); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-夏季番/万界仙踪 第六季 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 466775 (万界仙踪 第六季); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-夏季番/教えて！殺せんせー！～日本中世豆知識～ (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 503844 (教えて！殺せんせー！～日本中世豆知識～); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-夏季番/教えて！殺せんせー！～日本中世豆知識～ (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 503844 (教えて！殺せんせー！～日本中世豆知識～); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-夏季番/快递特工队 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 503852 (快递特工队); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-夏季番/快递特工队 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 503852 (快递特工队); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-夏季番/下姜村的共同富裕梦 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 509987 (下姜村的共同富裕梦); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-夏季番/下姜村的共同富裕梦 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 509987 (下姜村的共同富裕梦); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-夏季番/史努比特辑：露西的学校 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 522330 (史努比特辑：露西的学校); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-夏季番/史努比特辑：露西的学校 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 522330 (史努比特辑：露西的学校); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-夏季番/TAMAYA アニメCM 「その先へ」 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 550501 (TAMAYA アニメCM 「その先へ」); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-夏季番/TAMAYA アニメCM 「その先へ」 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 550501 (TAMAYA アニメCM 「その先へ」); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-夏季番/科学家故事：呦呦有蒿 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 564804 (科学家故事：呦呦有蒿); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-夏季番/科学家故事：呦呦有蒿 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 564804 (科学家故事：呦呦有蒿); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-夏季番/熊出没之古宅探宝 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 570679 (熊出没之古宅探宝); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-夏季番/熊出没之古宅探宝 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 570679 (熊出没之古宅探宝); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-夏季番/乐高复仇者联盟：无限宝石之劫 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 585269 (乐高复仇者联盟：无限宝石之劫); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-夏季番/乐高复仇者联盟：无限宝石之劫 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 585269 (乐高复仇者联盟：无限宝石之劫); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-夏季番/无法的爱 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 653525 (无法的爱); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-夏季番/无法的爱 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 653525 (无法的爱); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-夏季番/The Wonderful Summer of Mickey Mouse (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 709337 (The Wonderful Summer of Mickey Mouse); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-夏季番/The Wonderful Summer of Mickey Mouse (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 709337 (The Wonderful Summer of Mickey Mouse); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-夏季番/ZOMBI-Thon with Big City Greens (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 709355 (ZOMBI-Thon with Big City Greens); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-夏季番/ZOMBI-Thon with Big City Greens (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 709355 (ZOMBI-Thon with Big City Greens); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-夏季番/Gabby's Dollhouse Season 5 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 736308 (Gabby's Dollhouse Season 5); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-夏季番/Gabby's Dollhouse Season 5 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 736308 (Gabby's Dollhouse Season 5); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-夏季番/法札星世界 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 736333 (法札星世界); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-夏季番/法札星世界 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 736333 (法札星世界); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-夏季番/Ridley Jones Season 4 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 736341 (Ridley Jones Season 4); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-夏季番/Ridley Jones Season 4 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 736341 (Ridley Jones Season 4); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-秋季番/蓝猫龙骑团之龙骑归来 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 385006 (蓝猫龙骑团之龙骑归来); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-秋季番/蓝猫龙骑团之龙骑归来 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 385006 (蓝猫龙骑团之龙骑归来); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-秋季番/ROLY POLY PEOPLES (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 386563 (ROLY POLY PEOPLES); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-秋季番/ROLY POLY PEOPLES (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 386563 (ROLY POLY PEOPLES); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-秋季番/哥斯拉VS盖刚雷克斯 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 402112 (哥斯拉VS盖刚雷克斯); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-秋季番/哥斯拉VS盖刚雷克斯 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 402112 (哥斯拉VS盖刚雷克斯); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-秋季番/小蓝和他的朋友 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 402198 (小蓝和他的朋友); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-秋季番/小蓝和他的朋友 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 402198 (小蓝和他的朋友); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-秋季番/黄金神威 小剧场 第四季 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 403801 (黄金神威 小剧场 第四季); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-秋季番/黄金神威 小剧场 第四季 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 403801 (黄金神威 小剧场 第四季); retain this unresolved mapping in the allowlist.",
    "path:动漫/2018年-秋季番/黄金神威 小剧场 第二季 (2018)/tvshow.nfo": "Standalone Golden Kamuy short (Bangumi 267437); no verified shared TMDB TV-series ID; retain unresolved mapping in the allowlist.",
    "path:meta/2018/动漫/2018年-秋季番/黄金神威 小剧场 第二季 (2018)/tvshow.nfo": "Standalone Golden Kamuy short (Bangumi 267437); no verified shared TMDB TV-series ID; retain unresolved mapping in the allowlist.",
    "path:动漫/2022年-秋季番/1000万回ハグなんだ (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 404617 (1000万回ハグなんだ); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-秋季番/1000万回ハグなんだ (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 404617 (1000万回ハグなんだ); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-秋季番/赛马娘 PAKA☆AGE↑MIX (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 406283 (赛马娘 PAKA☆AGE↑MIX); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-秋季番/赛马娘 PAKA☆AGE↑MIX (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 406283 (赛马娘 PAKA☆AGE↑MIX); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-秋季番/晄輪大祭「障害物競走」 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 406475 (晄輪大祭「障害物競走」); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-秋季番/晄輪大祭「障害物競走」 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 406475 (晄輪大祭「障害物競走」); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-秋季番/湖池屋SDGs劇場 サスとテナ シーズン3 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 406800 (湖池屋SDGs劇場 サスとテナ シーズン3); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-秋季番/湖池屋SDGs劇場 サスとテナ シーズン3 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 406800 (湖池屋SDGs劇場 サスとテナ シーズン3); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-秋季番/大白日记 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 411160 (大白日记); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-秋季番/大白日记 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 411160 (大白日记); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-秋季番/宝可梦 遥远青空 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 411248 (宝可梦 遥远青空); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-秋季番/宝可梦 遥远青空 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 411248 (宝可梦 遥远青空); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-秋季番/兔爷回家 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 412215 (兔爷回家); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-秋季番/兔爷回家 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 412215 (兔爷回家); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-秋季番/逮捕犯罪警察美少女☆ (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 412443 (逮捕犯罪警察美少女☆); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-秋季番/逮捕犯罪警察美少女☆ (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 412443 (逮捕犯罪警察美少女☆); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-秋季番/再会 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 413821 (再会); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-秋季番/再会 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 413821 (再会); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-秋季番/乌云男孩 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 418507 (乌云男孩); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-秋季番/乌云男孩 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 418507 (乌云男孩); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-秋季番/在这个世界上 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 444864 (在这个世界上); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-秋季番/在这个世界上 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 444864 (在这个世界上); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-秋季番/元祖！那个世界全部都是妖怪！ (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 456205 (元祖！那个世界全部都是妖怪！); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-秋季番/元祖！那个世界全部都是妖怪！ (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 456205 (元祖！那个世界全部都是妖怪！); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-秋季番/你好，辫子姑娘 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 564834 (你好，辫子姑娘); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-秋季番/你好，辫子姑娘 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 564834 (你好，辫子姑娘); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-秋季番/神兽金刚之地球之盾 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 570286 (神兽金刚之地球之盾); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-秋季番/神兽金刚之地球之盾 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 570286 (神兽金刚之地球之盾); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-秋季番/Slow Rainy Season (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 575212 (Slow Rainy Season); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-秋季番/Slow Rainy Season (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 575212 (Slow Rainy Season); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-秋季番/The Wonderful Autumn of Mickey Mouse (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 709338 (The Wonderful Autumn of Mickey Mouse); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-秋季番/The Wonderful Autumn of Mickey Mouse (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 709338 (The Wonderful Autumn of Mickey Mouse); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-秋季番/Mickey Saves Christmas (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 709353 (Mickey Saves Christmas); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-秋季番/Mickey Saves Christmas (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 709353 (Mickey Saves Christmas); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-秋季番/Les Filles de Dad (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 713678 (Les Filles de Dad); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-秋季番/Les Filles de Dad (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 713678 (Les Filles de Dad); retain this unresolved mapping in the allowlist.",
    "path:动漫/2022年-秋季番/Gabby's Dollhouse Season 6 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 736309 (Gabby's Dollhouse Season 6); retain this unresolved mapping in the allowlist.",
    "path:meta/2022/动漫/2022年-秋季番/Gabby's Dollhouse Season 6 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 736309 (Gabby's Dollhouse Season 6); retain this unresolved mapping in the allowlist.",
    "爱说话的玩具屋": "No unique TMDB TV series ID is verified across these Bangumi season records; retain the shared unresolved mapping in the allowlist.",
    "盖比的娃娃屋": "No unique TMDB TV series ID is verified across these Bangumi season records; retain the shared unresolved mapping in the allowlist.",
    "雷德利·琼斯": "No unique TMDB TV series ID is verified across these Bangumi season records; retain the shared unresolved mapping in the allowlist.",
    "百万吨级武藏": "No unique TMDB TV series ID is verified across these Bangumi season records; retain the shared unresolved mapping in the allowlist.",
    "path:动漫/2022年-冬季番/拯救拉米莉丝 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 374961 (拯救拉米莉丝); retained as an unresolved mapping.",
    "path:meta/2022/动漫/2022年-冬季番/拯救拉米莉丝 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 374961 (拯救拉米莉丝); retained as an unresolved mapping.",
    "path:动漫/2022年-夏季番/我的英雄学院 HLB (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 381212 (我的英雄学院 HLB); retained as an unresolved mapping.",
    "path:meta/2022/动漫/2022年-夏季番/我的英雄学院 HLB (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 381212 (我的英雄学院 HLB); retained as an unresolved mapping.",
    "path:动漫/2022年-夏季番/我的英雄学院 笑吧！如同地狱一般 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 386475 (我的英雄学院 笑吧！如同地狱一般); retained as an unresolved mapping.",
    "path:meta/2022/动漫/2022年-夏季番/我的英雄学院 笑吧！如同地狱一般 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 386475 (我的英雄学院 笑吧！如同地狱一般); retained as an unresolved mapping.",
    "path:动漫/2022年-夏季番/机动战士高达 水星的魔女 PROLOGUE (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 391706 (机动战士高达 水星的魔女 PROLOGUE); retained as an unresolved mapping.",
    "path:meta/2022/动漫/2022年-夏季番/机动战士高达 水星的魔女 PROLOGUE (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 391706 (机动战士高达 水星的魔女 PROLOGUE); retained as an unresolved mapping.",
    "path:动漫/2022年-夏季番/租借女友 小剧场 第二季 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 452706 (租借女友 小剧场 第二季); retained as an unresolved mapping.",
    "path:meta/2022/动漫/2022年-夏季番/租借女友 小剧场 第二季 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 452706 (租借女友 小剧场 第二季); retained as an unresolved mapping.",
    "path:动漫/2022年-秋季番/总之就是非常可爱 ～制服～ (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 376708 (总之就是非常可爱 ～制服～); retained as an unresolved mapping.",
    "path:meta/2022/动漫/2022年-秋季番/总之就是非常可爱 ～制服～ (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 376708 (总之就是非常可爱 ～制服～); retained as an unresolved mapping.",
    "path:动漫/2022年-秋季番/武藏总集篇 叛击的咆哮 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 406772 (武藏总集篇 叛击的咆哮); retained as an unresolved mapping.",
    "path:meta/2022/动漫/2022年-秋季番/武藏总集篇 叛击的咆哮 (2022)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 406772 (武藏总集篇 叛击的咆哮); retained as an unresolved mapping.",
    "path:动漫/2023年-冬季番/西行纪之暗影魔城 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 389051 (西行纪之暗影魔城); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-冬季番/西行纪之暗影魔城 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 389051 (西行纪之暗影魔城); retained as an unresolved mapping.",
    "path:动漫/2023年-冬季番/ラスター (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 416461 (ラスター); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-冬季番/ラスター (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 416461 (ラスター); retained as an unresolved mapping.",
    "path:动漫/2023年-冬季番/机动战士高达 雷霆宙域 TV剪辑版 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 417021 (机动战士高达 雷霆宙域 TV剪辑版); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-冬季番/机动战士高达 雷霆宙域 TV剪辑版 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 417021 (机动战士高达 雷霆宙域 TV剪辑版); retained as an unresolved mapping.",
    "path:动漫/2023年-冬季番/机动战士高达NT TV剪辑版 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 417022 (机动战士高达NT TV剪辑版); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-冬季番/机动战士高达NT TV剪辑版 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 417022 (机动战士高达NT TV剪辑版); retained as an unresolved mapping.",
    "path:动漫/2023年-冬季番/ツルネ －いろどりの一射－ (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 417743 (ツルネ －いろどりの一射－); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-冬季番/ツルネ －いろどりの一射－ (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 417743 (ツルネ －いろどりの一射－); retained as an unresolved mapping.",
    "path:动漫/2023年-冬季番/犬与少年 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 418591 (犬与少年); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-冬季番/犬与少年 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 418591 (犬与少年); retained as an unresolved mapping.",
    "path:动漫/2023年-冬季番/哪吒蓉宝奇遇记 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 419286 (哪吒蓉宝奇遇记); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-冬季番/哪吒蓉宝奇遇记 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 419286 (哪吒蓉宝奇遇记); retained as an unresolved mapping.",
    "path:动漫/2023年-冬季番/辣糖甜心 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 419847 (辣糖甜心); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-冬季番/辣糖甜心 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 419847 (辣糖甜心); retained as an unresolved mapping.",
    "path:动漫/2023年-冬季番/不圆之岛的方形宝可梦？！ (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 421798 (不圆之岛的方形宝可梦？！); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-冬季番/不圆之岛的方形宝可梦？！ (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 421798 (不圆之岛的方形宝可梦？！); retained as an unresolved mapping.",
    "path:动漫/2023年-冬季番/甚五郎 样片 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 422506 (甚五郎 样片); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-冬季番/甚五郎 样片 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 422506 (甚五郎 样片); retained as an unresolved mapping.",
    "path:动漫/2023年-冬季番/もしメタ -もし女子高生がメタバースで巫女になったら- (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 423503 (もしメタ -もし女子高生がメタバースで巫女になったら-); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-冬季番/もしメタ -もし女子高生がメタバースで巫女になったら- (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 423503 (もしメタ -もし女子高生がメタバースで巫女になったら-); retained as an unresolved mapping.",
    "path:动漫/2023年-冬季番/鶴が舞う夜に (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 423504 (鶴が舞う夜に); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-冬季番/鶴が舞う夜に (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 423504 (鶴が舞う夜に); retained as an unresolved mapping.",
    "path:动漫/2023年-冬季番/黑与白的边缘 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 424874 (黑与白的边缘); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-冬季番/黑与白的边缘 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 424874 (黑与白的边缘); retained as an unresolved mapping.",
    "path:动漫/2023年-冬季番/手语！ (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 425464 (手语！); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-冬季番/手语！ (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 425464 (手语！); retained as an unresolved mapping.",
    "path:动漫/2023年-冬季番/おしりたんてい コズミックフロント ～コズっとなぞとき！きえたきょうりゅうかせき～ (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 426617 (おしりたんてい コズミックフロント ～コズっとなぞとき！きえたきょうりゅうかせき～); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-冬季番/おしりたんてい コズミックフロント ～コズっとなぞとき！きえたきょうりゅうかせき～ (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 426617 (おしりたんてい コズミックフロント ～コズっとなぞとき！きえたきょうりゅうかせき～); retained as an unresolved mapping.",
    "path:动漫/2023年-冬季番/おしりたんてい コズミックフロント ～コズっとなぞとき！うちゅうのおおどろぼう～ (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 426619 (おしりたんてい コズミックフロント ～コズっとなぞとき！うちゅうのおおどろぼう～); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-冬季番/おしりたんてい コズミックフロント ～コズっとなぞとき！うちゅうのおおどろぼう～ (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 426619 (おしりたんてい コズミックフロント ～コズっとなぞとき！うちゅうのおおどろぼう～); retained as an unresolved mapping.",
    "path:动漫/2023年-冬季番/万界仙踪 第七季 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 466782 (万界仙踪 第七季); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-冬季番/万界仙踪 第七季 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 466782 (万界仙踪 第七季); retained as an unresolved mapping.",
    "path:动漫/2023年-冬季番/瞬足20周年 XDREAMERS篇 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 496087 (瞬足20周年 XDREAMERS篇); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-冬季番/瞬足20周年 XDREAMERS篇 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 496087 (瞬足20周年 XDREAMERS篇); retained as an unresolved mapping.",
    "path:动漫/2023年-冬季番/乐乐熊安全手册 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 499592 (乐乐熊安全手册); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-冬季番/乐乐熊安全手册 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 499592 (乐乐熊安全手册); retained as an unresolved mapping.",
    "path:动漫/2023年-冬季番/寻灵大冒险 第二季 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 501328 (寻灵大冒险 第二季); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-冬季番/寻灵大冒险 第二季 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 501328 (寻灵大冒险 第二季); retained as an unresolved mapping.",
    "path:动漫/2023年-冬季番/疯狂山脉 NAKED PEAK 样片 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 521321 (疯狂山脉 NAKED PEAK 样片); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-冬季番/疯狂山脉 NAKED PEAK 样片 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 521321 (疯狂山脉 NAKED PEAK 样片); retained as an unresolved mapping.",
    "path:动漫/2023年-冬季番/动车侠·未来高铁城 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 526698 (动车侠·未来高铁城); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-冬季番/动车侠·未来高铁城 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 526698 (动车侠·未来高铁城); retained as an unresolved mapping.",
    "path:动漫/2023年-冬季番/TAMAYA アニメCM 「わくわく篇」 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 550506 (TAMAYA アニメCM 「わくわく篇」); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-冬季番/TAMAYA アニメCM 「わくわく篇」 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 550506 (TAMAYA アニメCM 「わくわく篇」); retained as an unresolved mapping.",
    "path:动漫/2023年-冬季番/欢乐森林 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 562002 (欢乐森林); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-冬季番/欢乐森林 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 562002 (欢乐森林); retained as an unresolved mapping.",
    "path:动漫/2023年-冬季番/动漫大贺岁-福兔呈祥 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 566095 (动漫大贺岁-福兔呈祥); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-冬季番/动漫大贺岁-福兔呈祥 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 566095 (动漫大贺岁-福兔呈祥); retained as an unresolved mapping.",
    "path:动漫/2023年-冬季番/时空智多星 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 628625 (时空智多星); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-冬季番/时空智多星 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 628625 (时空智多星); retained as an unresolved mapping.",
    "path:动漫/2023年-冬季番/派乐萌奇 第四季 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 656877 (派乐萌奇 第四季); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-冬季番/派乐萌奇 第四季 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 656877 (派乐萌奇 第四季); retained as an unresolved mapping.",
    "path:动漫/2023年-冬季番/Chibi Tiny Tales Season 4 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 715320 (Chibi Tiny Tales Season 4); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-冬季番/Chibi Tiny Tales Season 4 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 715320 (Chibi Tiny Tales Season 4); retained as an unresolved mapping.",
    "path:动漫/2023年-冬季番/Gabby's Dollhouse Season 7 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 736310 (Gabby's Dollhouse Season 7); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-冬季番/Gabby's Dollhouse Season 7 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 736310 (Gabby's Dollhouse Season 7); retained as an unresolved mapping.",
    "path:动漫/2023年-冬季番/Ridley Jones Season 5 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 736342 (Ridley Jones Season 5); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-冬季番/Ridley Jones Season 5 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 736342 (Ridley Jones Season 5); retained as an unresolved mapping.",
    "path:动漫/2023年-冬季番/SuperKitties (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 738798 (SuperKitties); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-冬季番/SuperKitties (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 738798 (SuperKitties); retained as an unresolved mapping.",
    "path:动漫/2023年-春季番/武林不二周刊 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 358569 (武林不二周刊); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-春季番/武林不二周刊 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 358569 (武林不二周刊); retained as an unresolved mapping.",
    "path:动漫/2023年-春季番/生而为猫 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 405312 (生而为猫); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-春季番/生而为猫 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 405312 (生而为猫); retained as an unresolved mapping.",
    "path:动漫/2023年-春季番/忍者乱太郎 第31季 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 411977 (忍者乱太郎 第31季); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-春季番/忍者乱太郎 第31季 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 411977 (忍者乱太郎 第31季); retained as an unresolved mapping.",
    "path:动漫/2023年-春季番/鬼灭之刃 游郭篇 特別编集版 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 422759 (鬼灭之刃 游郭篇 特別编集版); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-春季番/鬼灭之刃 游郭篇 特別编集版 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 422759 (鬼灭之刃 游郭篇 特別编集版); retained as an unresolved mapping.",
    "path:动漫/2023年-春季番/結城友奈は勇者である 勇者史異聞 芙蓉友奈は語部となる (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 428960 (結城友奈は勇者である 勇者史異聞 芙蓉友奈は語部となる); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-春季番/結城友奈は勇者である 勇者史異聞 芙蓉友奈は語部となる (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 428960 (結城友奈は勇者である 勇者史異聞 芙蓉友奈は語部となる); retained as an unresolved mapping.",
    "path:动漫/2023年-春季番/毛茸茸公主与普通之王 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 433680 (毛茸茸公主与普通之王); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-春季番/毛茸茸公主与普通之王 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 433680 (毛茸茸公主与普通之王); retained as an unresolved mapping.",
    "path:动漫/2023年-春季番/屈原 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 442428 (屈原); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-春季番/屈原 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 442428 (屈原); retained as an unresolved mapping.",
    "path:动漫/2023年-春季番/NEON (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 446172 (NEON); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-春季番/NEON (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 446172 (NEON); retained as an unresolved mapping.",
    "path:动漫/2023年-春季番/攀霞神功 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 446182 (攀霞神功); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-春季番/攀霞神功 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 446182 (攀霞神功); retained as an unresolved mapping.",
    "path:动漫/2023年-春季番/匠匠匠 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 452826 (匠匠匠); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-春季番/匠匠匠 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 452826 (匠匠匠); retained as an unresolved mapping.",
    "path:动漫/2023年-春季番/ジェノムシステム (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 456200 (ジェノムシステム); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-春季番/ジェノムシステム (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 456200 (ジェノムシステム); retained as an unresolved mapping.",
    "path:动漫/2023年-春季番/ちびちびうさまる そらのたび (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 461143 (ちびちびうさまる そらのたび); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-春季番/ちびちびうさまる そらのたび (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 461143 (ちびちびうさまる そらのたび); retained as an unresolved mapping.",
    "path:动漫/2023年-春季番/しろくまのいる生活 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 464282 (しろくまのいる生活); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-春季番/しろくまのいる生活 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 464282 (しろくまのいる生活); retained as an unresolved mapping.",
    "path:动漫/2023年-春季番/寻灵大冒险 第三季 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 501327 (寻灵大冒险 第三季); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-春季番/寻灵大冒险 第三季 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 501327 (寻灵大冒险 第三季); retained as an unresolved mapping.",
    "path:动漫/2023年-春季番/米菲兔新系列 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 527888 (米菲兔新系列); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-春季番/米菲兔新系列 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 527888 (米菲兔新系列); retained as an unresolved mapping.",
    "path:动漫/2023年-春季番/테라리움 어드벤처 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 592522 (테라리움 어드벤처); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-春季番/테라리움 어드벤처 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 592522 (테라리움 어드벤처); retained as an unresolved mapping.",
    "path:动漫/2023年-春季番/あんさんぶるスターズ！！マスターピースMVシリーズ (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 600974 (あんさんぶるスターズ！！マスターピースMVシリーズ); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-春季番/あんさんぶるスターズ！！マスターピースMVシリーズ (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 600974 (あんさんぶるスターズ！！マスターピースMVシリーズ); retained as an unresolved mapping.",
    "path:动漫/2023年-春季番/猴子扳手 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 609113 (猴子扳手); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-春季番/猴子扳手 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 609113 (猴子扳手); retained as an unresolved mapping.",
    "path:动漫/2023年-春季番/おじゃる丸 第26シリーズ (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 636043 (おじゃる丸 第26シリーズ); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-春季番/おじゃる丸 第26シリーズ (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 636043 (おじゃる丸 第26シリーズ); retained as an unresolved mapping.",
    "path:动漫/2023年-春季番/海底小纵队 第8季 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 640924 (海底小纵队 第8季); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-春季番/海底小纵队 第8季 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 640924 (海底小纵队 第8季); retained as an unresolved mapping.",
    "path:动漫/2023年-春季番/动物兄弟 第七季 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 659704 (动物兄弟 第七季); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-春季番/动物兄弟 第七季 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 659704 (动物兄弟 第七季); retained as an unresolved mapping.",
    "path:动漫/2023年-春季番/The Creature Cases Chapter 3 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 736296 (The Creature Cases Chapter 3); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-春季番/The Creature Cases Chapter 3 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 736296 (The Creature Cases Chapter 3); retained as an unresolved mapping.",
    "path:动漫/2023年-夏季番/命运-奇异赝品 黎明低语 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 402128 (命运-奇异赝品 黎明低语); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-夏季番/命运-奇异赝品 黎明低语 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 402128 (命运-奇异赝品 黎明低语); retained as an unresolved mapping.",
    "path:动漫/2023年-夏季番/迷你世界之守护 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 444275 (迷你世界之守护); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-夏季番/迷你世界之守护 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 444275 (迷你世界之守护); retained as an unresolved mapping.",
    "path:动漫/2023年-夏季番/中国畅想曲 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 444771 (中国畅想曲); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-夏季番/中国畅想曲 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 444771 (中国畅想曲); retained as an unresolved mapping.",
    "path:动漫/2023年-夏季番/HYPERSONIC Music Club (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 448528 (HYPERSONIC Music Club); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-夏季番/HYPERSONIC Music Club (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 448528 (HYPERSONIC Music Club); retained as an unresolved mapping.",
    "path:动漫/2023年-夏季番/租借女友 x 妙庙美少女 联动迷你动画 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 451644 (租借女友 x 妙庙美少女 联动迷你动画); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-夏季番/租借女友 x 妙庙美少女 联动迷你动画 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 451644 (租借女友 x 妙庙美少女 联动迷你动画); retained as an unresolved mapping.",
    "path:动漫/2023年-夏季番/しんでゅありてぃ科学講座 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 455209 (しんでゅありてぃ科学講座); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-夏季番/しんでゅありてぃ科学講座 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 455209 (しんでゅありてぃ科学講座); retained as an unresolved mapping.",
    "path:动漫/2023年-夏季番/芒果崽-地球实习生 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 459568 (芒果崽-地球实习生); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-夏季番/芒果崽-地球实习生 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 459568 (芒果崽-地球实习生); retained as an unresolved mapping.",
    "path:动漫/2023年-夏季番/香格里拉边境 迷你动画 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 466331 (香格里拉边境 迷你动画); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-夏季番/香格里拉边境 迷你动画 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 466331 (香格里拉边境 迷你动画); retained as an unresolved mapping.",
    "path:动漫/2023年-夏季番/史努比特辑：独树一帜如玛茜 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 501037 (史努比特辑：独树一帜如玛茜); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-夏季番/史努比特辑：独树一帜如玛茜 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 501037 (史努比特辑：独树一帜如玛茜); retained as an unresolved mapping.",
    "path:动漫/2023年-夏季番/新大头儿子和小头爸爸 欢乐亲子营 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 566069 (新大头儿子和小头爸爸 欢乐亲子营); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-夏季番/新大头儿子和小头爸爸 欢乐亲子营 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 566069 (新大头儿子和小头爸爸 欢乐亲子营); retained as an unresolved mapping.",
    "path:动漫/2023年-夏季番/棉花糖和云朵妈妈 快乐生活2 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 566099 (棉花糖和云朵妈妈 快乐生活2); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-夏季番/棉花糖和云朵妈妈 快乐生活2 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 566099 (棉花糖和云朵妈妈 快乐生活2); retained as an unresolved mapping.",
    "path:动漫/2023年-夏季番/诸葛亮之定军山 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 572158 (诸葛亮之定军山); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-夏季番/诸葛亮之定军山 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 572158 (诸葛亮之定军山); retained as an unresolved mapping.",
    "path:动漫/2023年-夏季番/黑云国历险记 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 578038 (黑云国历险记); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-夏季番/黑云国历险记 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 578038 (黑云国历险记); retained as an unresolved mapping.",
    "path:动漫/2023年-夏季番/Marvel's Meet Spidey and his Amazing Friends Season 3 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 585414 (Marvel's Meet Spidey and his Amazing Friends Season 3); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-夏季番/Marvel's Meet Spidey and his Amazing Friends Season 3 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 585414 (Marvel's Meet Spidey and his Amazing Friends Season 3); retained as an unresolved mapping.",
    "path:动漫/2023年-夏季番/IDOLiSH7 8周年纪念映像 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 601966 (IDOLiSH7 8周年纪念映像); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-夏季番/IDOLiSH7 8周年纪念映像 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 601966 (IDOLiSH7 8周年纪念映像); retained as an unresolved mapping.",
    "path:动漫/2023年-夏季番/집착 시리즈 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 698487 (집착 시리즈); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-夏季番/집착 시리즈 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 698487 (집착 시리즈); retained as an unresolved mapping.",
    "path:动漫/2023年-夏季番/The Wonderful World of Mickey Mouse_ Steamboat Silly (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 709339 (The Wonderful World of Mickey Mouse: Steamboat Silly); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-夏季番/The Wonderful World of Mickey Mouse_ Steamboat Silly (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 709339 (The Wonderful World of Mickey Mouse: Steamboat Silly); retained as an unresolved mapping.",
    "path:动漫/2023年-夏季番/일등이든 이등이든 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 716702 (일등이든 이등이든); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-夏季番/일등이든 이등이든 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 716702 (일등이든 이등이든); retained as an unresolved mapping.",
    "path:动漫/2023年-夏季番/Gabby's Dollhouse Season 8 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 736311 (Gabby's Dollhouse Season 8); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-夏季番/Gabby's Dollhouse Season 8 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 736311 (Gabby's Dollhouse Season 8); retained as an unresolved mapping.",
    "path:动漫/2023年-夏季番/爆丸 (2023) (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 740678 (爆丸 (2023)); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-夏季番/爆丸 (2023) (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 740678 (爆丸 (2023)); retained as an unresolved mapping.",
    "path:动漫/2023年-秋季番/中国惊奇先生 · 极道仙师 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 389052 (中国惊奇先生 · 极道仙师); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-秋季番/中国惊奇先生 · 极道仙师 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 389052 (中国惊奇先生 · 极道仙师); retained as an unresolved mapping.",
    "path:动漫/2023年-秋季番/招柴 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 429538 (招柴); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-秋季番/招柴 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 429538 (招柴); retained as an unresolved mapping.",
    "path:动漫/2023年-秋季番/寻梦泡泡岛 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 452825 (寻梦泡泡岛); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-秋季番/寻梦泡泡岛 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 452825 (寻梦泡泡岛); retained as an unresolved mapping.",
    "path:动漫/2023年-秋季番/漫画奇侠 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 452858 (漫画奇侠); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-秋季番/漫画奇侠 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 452858 (漫画奇侠); retained as an unresolved mapping.",
    "path:动漫/2023年-秋季番/樱桃魔法迷你剧场 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 454449 (樱桃魔法迷你剧场); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-秋季番/樱桃魔法迷你剧场 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 454449 (樱桃魔法迷你剧场); retained as an unresolved mapping.",
    "path:动漫/2023年-秋季番/龙与魔女 #0.8 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 454887 (龙与魔女 #0.8); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-秋季番/龙与魔女 #0.8 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 454887 (龙与魔女 #0.8); retained as an unresolved mapping.",
    "path:动漫/2023年-秋季番/女神 OF THE ドロップス (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 456197 (女神 OF THE ドロップス); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-秋季番/女神 OF THE ドロップス (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 456197 (女神 OF THE ドロップス); retained as an unresolved mapping.",
    "path:动漫/2023年-秋季番/ドラゴン娘になりたくないっ！ (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 459312 (ドラゴン娘になりたくないっ！); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-秋季番/ドラゴン娘になりたくないっ！ (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 459312 (ドラゴン娘になりたくないっ！); retained as an unresolved mapping.",
    "path:动漫/2023年-秋季番/Y姐的动画进修记 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 459600 (Y姐的动画进修记); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-秋季番/Y姐的动画进修记 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 459600 (Y姐的动画进修记); retained as an unresolved mapping.",
    "path:动漫/2023年-秋季番/温泉旅館 うさまる荘 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 460951 (温泉旅館 うさまる荘); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-秋季番/温泉旅館 うさまる荘 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 460951 (温泉旅館 うさまる荘); retained as an unresolved mapping.",
    "path:动漫/2023年-秋季番/名探偵ピカチュウ ～華麗なるモーニングルーティン～ (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 461682 (名探偵ピカチュウ ～華麗なるモーニングルーティン～); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-秋季番/名探偵ピカチュウ ～華麗なるモーニングルーティン～ (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 461682 (名探偵ピカチュウ ～華麗なるモーニングルーティン～); retained as an unresolved mapping.",
    "path:动漫/2023年-秋季番/斗罗大陆 双神战双神 导演剪辑版 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 465891 (斗罗大陆 双神战双神 导演剪辑版); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-秋季番/斗罗大陆 双神战双神 导演剪辑版 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 465891 (斗罗大陆 双神战双神 导演剪辑版); retained as an unresolved mapping.",
    "path:动漫/2023年-秋季番/龙隐于雪 终篇 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 467714 (龙隐于雪 终篇); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-秋季番/龙隐于雪 终篇 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 467714 (龙隐于雪 终篇); retained as an unresolved mapping.",
    "path:动漫/2023年-秋季番/槑好时光·城南忆事 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 469362 (槑好时光·城南忆事); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-秋季番/槑好时光·城南忆事 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 469362 (槑好时光·城南忆事); retained as an unresolved mapping.",
    "path:动漫/2023年-秋季番/魁!!令和の男塾 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 473646 (魁!!令和の男塾); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-秋季番/魁!!令和の男塾 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 473646 (魁!!令和の男塾); retained as an unresolved mapping.",
    "path:动漫/2023年-秋季番/Saber与Berserker的日本列岛美食之旅 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 475745 (Saber与Berserker的日本列岛美食之旅); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-秋季番/Saber与Berserker的日本列岛美食之旅 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 475745 (Saber与Berserker的日本列岛美食之旅); retained as an unresolved mapping.",
    "path:动漫/2023年-秋季番/香境剧场 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 475782 (香境剧场); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-秋季番/香境剧场 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 475782 (香境剧场); retained as an unresolved mapping.",
    "path:动漫/2023年-秋季番/D4DJ网络短篇动画 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 476980 (D4DJ网络短篇动画); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-秋季番/D4DJ网络短篇动画 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 476980 (D4DJ网络短篇动画); retained as an unresolved mapping.",
    "path:动漫/2023年-秋季番/大下巴星球 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 480629 (大下巴星球); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-秋季番/大下巴星球 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 480629 (大下巴星球); retained as an unresolved mapping.",
    "path:动漫/2023年-秋季番/超王者 定格动画系列 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 503461 (超王者 定格动画系列); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-秋季番/超王者 定格动画系列 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 503461 (超王者 定格动画系列); retained as an unresolved mapping.",
    "path:动漫/2023年-秋季番/美杜莎 - 石之国 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 517093 (美杜莎 - 石之国); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-秋季番/美杜莎 - 石之国 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 517093 (美杜莎 - 石之国); retained as an unresolved mapping.",
    "path:动漫/2023年-秋季番/动车侠之城市守卫者 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 526808 (动车侠之城市守卫者); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-秋季番/动车侠之城市守卫者 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 526808 (动车侠之城市守卫者); retained as an unresolved mapping.",
    "path:动漫/2023年-秋季番/怪怪奇小怪 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 530900 (怪怪奇小怪); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-秋季番/怪怪奇小怪 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 530900 (怪怪奇小怪); retained as an unresolved mapping.",
    "path:动漫/2023年-秋季番/丝路 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 537626 (丝路); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-秋季番/丝路 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 537626 (丝路); retained as an unresolved mapping.",
    "path:动漫/2023年-秋季番/怪物丨魔女：watch the top！ (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 557477 (怪物丨魔女：watch the top！); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-秋季番/怪物丨魔女：watch the top！ (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 557477 (怪物丨魔女：watch the top！); retained as an unresolved mapping.",
    "path:动漫/2023年-秋季番/神秘公寓：幽灵球 ZERO 第二个故事 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 615230 (神秘公寓：幽灵球 ZERO 第二个故事); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-秋季番/神秘公寓：幽灵球 ZERO 第二个故事 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 615230 (神秘公寓：幽灵球 ZERO 第二个故事); retained as an unresolved mapping.",
    "path:动漫/2023年-秋季番/小怪兽成长日记 未来预报 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 616229 (小怪兽成长日记 未来预报); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-秋季番/小怪兽成长日记 未来预报 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 616229 (小怪兽成长日记 未来预报); retained as an unresolved mapping.",
    "path:动漫/2023年-秋季番/天眼之父南仁东 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 629649 (天眼之父南仁东); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-秋季番/天眼之父南仁东 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 629649 (天眼之父南仁东); retained as an unresolved mapping.",
    "path:动漫/2023年-秋季番/好伙伴 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 630372 (好伙伴); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-秋季番/好伙伴 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 630372 (好伙伴); retained as an unresolved mapping.",
    "path:动漫/2023年-秋季番/万界仙踪 第八季 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 641469 (万界仙踪 第八季); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-秋季番/万界仙踪 第八季 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 641469 (万界仙踪 第八季); retained as an unresolved mapping.",
    "path:动漫/2023年-秋季番/钟南山的故事 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 661998 (钟南山的故事); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-秋季番/钟南山的故事 (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 661998 (钟南山的故事); retained as an unresolved mapping.",
    "path:动漫/2023年-秋季番/Wakfu_ Oropo, Bataille pour l'Éliacube (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 698314 (Wakfu: Oropo, Bataille pour l'Éliacube); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-秋季番/Wakfu_ Oropo, Bataille pour l'Éliacube (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 698314 (Wakfu: Oropo, Bataille pour l'Éliacube); retained as an unresolved mapping.",
    "path:动漫/2023年-秋季番/Cocomelon Lane (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 736283 (Cocomelon Lane); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-秋季番/Cocomelon Lane (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 736283 (Cocomelon Lane); retained as an unresolved mapping.",
    "path:动漫/2023年-秋季番/风雪山神庙 (2023) (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 736786 (风雪山神庙 (2023)); retained as an unresolved mapping.",
    "path:meta/2023/动漫/2023年-秋季番/风雪山神庙 (2023) (2023)/tvshow.nfo": "No unique TMDB TV series ID is verified for Bangumi 736786 (风雪山神庙 (2023)); retained as an unresolved mapping.",
    "万界仙踪": "No unique TMDB TV series ID is verified across Bangumi seasons 7 and 8; retained as an unresolved mapping.",
    "寻灵大冒险": "No unique TMDB TV series ID is verified across Bangumi seasons 2 and 3; retained as an unresolved mapping.",
    "path:动漫/2024年-冬季番/爆笑虫子之火星冒险 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (爆笑虫子之火星冒险); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-冬季番/爆笑虫子之火星冒险 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (爆笑虫子之火星冒险); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-冬季番/一人之下·锈铁重现 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (一人之下·锈铁重现); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-冬季番/一人之下·锈铁重现 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (一人之下·锈铁重现); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-冬季番/老虎的学徒 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (老虎的学徒); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-冬季番/老虎的学徒 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (老虎的学徒); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-冬季番/我的好朋友黑漆漆 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (我的好朋友黑漆漆); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-冬季番/我的好朋友黑漆漆 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (我的好朋友黑漆漆); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-冬季番/小马宝莉：小马国大小事 第二季 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (小马宝莉：小马国大小事 第二季); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-冬季番/小马宝莉：小马国大小事 第二季 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (小马宝莉：小马国大小事 第二季); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-冬季番/ちょろぴゅあ (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (乔罗皮亚); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-冬季番/ちょろぴゅあ (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (乔罗皮亚); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-冬季番/元气奇事2 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (元气奇事2); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-冬季番/元气奇事2 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (元气奇事2); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-冬季番/火神之天启之子 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (火神之天启之子); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-冬季番/火神之天启之子 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (火神之天启之子); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-冬季番/ちこまる (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (知小丸); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-冬季番/ちこまる (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (知小丸); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-冬季番/良辰有梦 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (良辰有梦); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-冬季番/良辰有梦 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (良辰有梦); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-冬季番/本心 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (本心); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-冬季番/本心 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (本心); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-冬季番/人类未来狂想曲 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (人类未来狂想曲); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-冬季番/人类未来狂想曲 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (人类未来狂想曲); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-冬季番/史努比特辑：欢迎回家，富兰克林 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (史努比特辑：欢迎回家，富兰克林); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-冬季番/史努比特辑：欢迎回家，富兰克林 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (史努比特辑：欢迎回家，富兰克林); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-冬季番/中华棋魂 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (中华棋魂); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-冬季番/中华棋魂 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (中华棋魂); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-冬季番/ど根性ガエルやねん (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (ど根性ガエルやねん); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-冬季番/ど根性ガエルやねん (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (ど根性ガエルやねん); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-冬季番/KICKS AND PUNK (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (踢球和朋克); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-冬季番/KICKS AND PUNK (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (踢球和朋克); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-冬季番/パンダなりきりたいそう (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (我想成为一只熊猫); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-冬季番/パンダなりきりたいそう (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (我想成为一只熊猫); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-冬季番/バイトル × ぼっち・ざ・ろっく！ コラボ動画 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (バイトル × ぼっち・ざ・ろっく！ コラボ動画); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-冬季番/バイトル × ぼっち・ざ・ろっく！ コラボ動画 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (バイトル × ぼっち・ざ・ろっく！ コラボ動画); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-冬季番/POP POP CITY (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (流行城市); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-冬季番/POP POP CITY (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (流行城市); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-冬季番/BRIDGE -My Little Friends- (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (BRIDGE -我的小朋友们-); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-冬季番/BRIDGE -My Little Friends- (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (BRIDGE -我的小朋友们-); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-冬季番/山海精奇 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (山海精奇); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-冬季番/山海精奇 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (山海精奇); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-冬季番/【ぶいすぽっ！】光るなら (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (【ぶいすぽっ！】光るなら); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-冬季番/【ぶいすぽっ！】光るなら (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (【ぶいすぽっ！】光るなら); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-冬季番/内心的蜘蛛：蜘蛛宇宙的故事 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (内心的蜘蛛：蜘蛛宇宙的故事); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-冬季番/内心的蜘蛛：蜘蛛宇宙的故事 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (内心的蜘蛛：蜘蛛宇宙的故事); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-冬季番/デュエル・マスターズ Special Movie「導火」 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (デュエル・マスターズ Special Movie「導火」); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-冬季番/デュエル・マスターズ Special Movie「導火」 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (デュエル・マスターズ Special Movie「導火」); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-冬季番/敦煌的故事 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (敦煌的故事); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-冬季番/敦煌的故事 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (敦煌的故事); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-冬季番/魔幻陀螺6 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (魔幻陀螺6); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-冬季番/魔幻陀螺6 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (魔幻陀螺6); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-冬季番/TAMAYA 「 I♡BRAND 」玉家質店 original animation cm (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (TAMAYA 「 I♡BRAND 」玉家質店 original animation cm); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-冬季番/TAMAYA 「 I♡BRAND 」玉家質店 original animation cm (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (TAMAYA 「 I♡BRAND 」玉家質店 original animation cm); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-冬季番/卢卡与太阳之花 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (卢卡与太阳之花); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-冬季番/卢卡与太阳之花 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (卢卡与太阳之花); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-冬季番/寻梦泡泡岛 第二季 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (寻梦泡泡岛 第二季); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-冬季番/寻梦泡泡岛 第二季 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (寻梦泡泡岛 第二季); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-冬季番/午夜任务 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (午夜任务); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-冬季番/午夜任务 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (午夜任务); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-冬季番/LEGO Marvel Avengers battle in New York (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (乐高漫威复仇者联盟在纽约的战斗); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-冬季番/LEGO Marvel Avengers battle in New York (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (乐高漫威复仇者联盟在纽约的战斗); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-冬季番/Bad Dinosaurs (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (坏恐龙); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-冬季番/Bad Dinosaurs (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (坏恐龙); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-冬季番/The Casagrandes Movie (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (卡萨格兰德斯电影); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-冬季番/The Casagrandes Movie (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (卡萨格兰德斯电影); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-冬季番/Gabby's Dollhouse Season 9 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (爱说话的玩具屋第 9 季); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-冬季番/Gabby's Dollhouse Season 9 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (爱说话的玩具屋第 9 季); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-春季番/奥特曼：崛起 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (奥特曼：崛起); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-春季番/奥特曼：崛起 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (奥特曼：崛起); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-春季番/忍者乱太郎 第32季 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (忍者乱太郎 第32季); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-春季番/忍者乱太郎 第32季 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (忍者乱太郎 第32季); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-春季番/鬼灭之刃 刀匠村篇 特別编集版 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (鬼灭之刃 刀匠村篇 特別编集版); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-春季番/鬼灭之刃 刀匠村篇 特別编集版 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (鬼灭之刃 刀匠村篇 特別编集版); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-春季番/范马刃牙VS拳愿阿修罗 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (范马刃牙VS拳愿阿修罗); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-春季番/范马刃牙VS拳愿阿修罗 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (范马刃牙VS拳愿阿修罗); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-春季番/エネファーマー物語 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (エネファーマー物語); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-春季番/エネファーマー物語 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (エネファーマー物語); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-春季番/一念永恒 合集篇 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (一念永恒 合集篇); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-春季番/一念永恒 合集篇 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (一念永恒 合集篇); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-春季番/圣战士丹拜因SIDE L (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (圣战士丹拜因SIDE L); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-春季番/圣战士丹拜因SIDE L (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (圣战士丹拜因SIDE L); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-春季番/少年禹传奇 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (少年禹传奇); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-春季番/少年禹传奇 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (少年禹传奇); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-春季番/南方公园：肥胖的终结 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (南方公园：肥胖的终结); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-春季番/南方公园：肥胖的终结 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (南方公园：肥胖的终结); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-春季番/「魔法少女ホロウィッチ！」アニメーションPV (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (「魔法少女ホロウィッチ！」アニメーションPV); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-春季番/「魔法少女ホロウィッチ！」アニメーションPV (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (「魔法少女ホロウィッチ！」アニメーションPV); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-春季番/Nulbarich and Sunny - Lucky (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (努尔巴里奇和桑尼 - 幸运); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-春季番/Nulbarich and Sunny - Lucky (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (努尔巴里奇和桑尼 - 幸运); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-春季番/ガールズフィスト!!!! GT (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (少女拳头！！！ GT); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-春季番/ガールズフィスト!!!! GT (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (少女拳头！！！ GT); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-春季番/传奇少年刘伯温 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (传奇少年刘伯温); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-春季番/传奇少年刘伯温 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (传奇少年刘伯温); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-春季番/百工灵 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (百工灵); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-春季番/百工灵 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (百工灵); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-春季番/ラニーちゃんとたんじょうびやさん (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (拉尼酱和坦霍比亚桑); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-春季番/ラニーちゃんとたんじょうびやさん (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (拉尼酱和坦霍比亚桑); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-春季番/花样河童 第15季 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (花样河童 第15季); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-春季番/花样河童 第15季 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (花样河童 第15季); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-春季番/奔奔车比拼 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (奔奔车比拼); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-春季番/奔奔车比拼 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (奔奔车比拼); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-春季番/钢铁之城 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (钢铁之城); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-春季番/钢铁之城 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (钢铁之城); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-春季番/宝可梦动画图鉴 伊布篇 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (宝可梦动画图鉴 伊布篇); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-春季番/宝可梦动画图鉴 伊布篇 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (宝可梦动画图鉴 伊布篇); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-春季番/东倒西歪 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (东倒西歪); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-春季番/东倒西歪 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (东倒西歪); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-春季番/爱丽丝梦游仙境 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (爱丽丝梦游仙境); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-春季番/爱丽丝梦游仙境 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (爱丽丝梦游仙境); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-春季番/OUROBOROS (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (衔尾蛇); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-春季番/OUROBOROS (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (衔尾蛇); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-春季番/Page of Lambda (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (拉姆达页面); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-春季番/Page of Lambda (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (拉姆达页面); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-春季番/外域小屋 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (外域小屋); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-春季番/外域小屋 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (外域小屋); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-春季番/「再见菈菈」样片 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (「再见菈菈」样片); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-春季番/「再见菈菈」样片 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (「再见菈菈」样片); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-春季番/おじゃる丸 第27シリーズ (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (おじゃる丸 第27シリーズ); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-春季番/おじゃる丸 第27シリーズ (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (おじゃる丸 第27シリーズ); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-春季番/海底小纵队第9季 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (海底小纵队第9季); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-春季番/海底小纵队第9季 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (海底小纵队第9季); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-春季番/唐老鸭DIY (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (唐老鸭DIY); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-春季番/唐老鸭DIY (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (唐老鸭DIY); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-春季番/Big City Greens the Movie_ Spacecation (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (大城市绿化电影_太空度假); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-春季番/Big City Greens the Movie_ Spacecation (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (大城市绿化电影_太空度假); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-春季番/Hot Wheels_ Marvel RacerVerse (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (风火轮_ Marvel RacerVerse); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-春季番/Hot Wheels_ Marvel RacerVerse (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (风火轮_ Marvel RacerVerse); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-春季番/Ariel_ Mermaid Tales (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (爱丽儿_美人鱼的故事); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-春季番/Ariel_ Mermaid Tales (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (爱丽儿_美人鱼的故事); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-春季番/Ariel (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (爱丽儿); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-春季番/Ariel (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (爱丽儿); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-春季番/喧闹一家亲 第八季 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (喧闹一家亲 第八季); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-春季番/喧闹一家亲 第八季 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (喧闹一家亲 第八季); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-春季番/No Time to Spy_ A Loud House Movie (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (《无暇间谍》_《喧闹的房子》电影); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-春季番/No Time to Spy_ A Loud House Movie (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (《无暇间谍》_《喧闹的房子》电影); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-春季番/Cocomelon Lane Season 2 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (椰瓜巷 第二季); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-春季番/Cocomelon Lane Season 2 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (椰瓜巷 第二季); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-春季番/SuperKitties_ Su-Purr Charged (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (SuperKitties_ Su-Purr 充电); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-春季番/SuperKitties_ Su-Purr Charged (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (SuperKitties_ Su-Purr 充电); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-夏季番/侠鸣客栈 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (侠鸣客栈); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-夏季番/侠鸣客栈 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (侠鸣客栈); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-夏季番/救我 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (救我); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-夏季番/救我 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (救我); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-夏季番/纪念花园 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (纪念花园); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-夏季番/纪念花园 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (纪念花园); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-夏季番/白日梦动画短片集 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (白日梦动画短片集); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-夏季番/白日梦动画短片集 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (白日梦动画短片集); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-夏季番/珊迪大电影：拯救比奇堡 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (珊迪大电影：拯救比奇堡); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-夏季番/珊迪大电影：拯救比奇堡 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (珊迪大电影：拯救比奇堡); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-夏季番/守望者 第一章 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (守望者 第一章); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-夏季番/守望者 第一章 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (守望者 第一章); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-夏季番/喷气小英雄 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (喷气小英雄); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-夏季番/喷气小英雄 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (喷气小英雄); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-夏季番/UP！共创剧场 十万个冷笑话篇 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (UP！共创剧场 十万个冷笑话篇); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-夏季番/UP！共创剧场 十万个冷笑话篇 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (UP！共创剧场 十万个冷笑话篇); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-夏季番/猪猪侠校园风云1 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (猪猪侠校园风云1); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-夏季番/猪猪侠校园风云1 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (猪猪侠校园风云1); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-夏季番/宝可梦动画图鉴 小憩岛中 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (宝可梦动画图鉴 小憩岛中); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-夏季番/宝可梦动画图鉴 小憩岛中 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (宝可梦动画图鉴 小憩岛中); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-夏季番/Trainer's Pokémon (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (训练家的宝可梦); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-夏季番/Trainer's Pokémon (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (训练家的宝可梦); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-夏季番/午夜吸血鬼 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (午夜吸血鬼); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-夏季番/午夜吸血鬼 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (午夜吸血鬼); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-夏季番/小天使广播（暂定名） (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (小天使广播（暂定名）); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-夏季番/小天使广播（暂定名） (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (小天使广播（暂定名）); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-夏季番/异形：星期一 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (异形：星期一); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-夏季番/异形：星期一 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (异形：星期一); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-夏季番/超ショートアニメ (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (超ショートアニメ); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-夏季番/超ショートアニメ (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (超ショートアニメ); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-夏季番/但愿梦长久 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (但愿梦长久); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-夏季番/但愿梦长久 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (但愿梦长久); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-夏季番/蓝色约束 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (蓝色约束); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-夏季番/蓝色约束 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (蓝色约束); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-夏季番/篮球旋风 第二季 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (篮球旋风 第二季); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-夏季番/篮球旋风 第二季 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (篮球旋风 第二季); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-夏季番/爱丽丝梦游仙境：镜中奇遇记 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (爱丽丝梦游仙境：镜中奇遇记); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-夏季番/爱丽丝梦游仙境：镜中奇遇记 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (爱丽丝梦游仙境：镜中奇遇记); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-夏季番/乐高幻影忍者：神龙崛起：重回怀尔德尼斯 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (乐高幻影忍者：神龙崛起：重回怀尔德尼斯); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-夏季番/乐高幻影忍者：神龙崛起：重回怀尔德尼斯 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (乐高幻影忍者：神龙崛起：重回怀尔德尼斯); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-夏季番/Mucida (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (穆西达); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-夏季番/Mucida (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (穆西达); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-夏季番/重返南霞 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (重返南霞); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-夏季番/重返南霞 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (重返南霞); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-夏季番/カミゴロシ〜プロローグ〜 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (上五郎～序言～); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-夏季番/カミゴロシ〜プロローグ〜 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (上五郎～序言～); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-夏季番/【偶活学园!】动画PV《满开! Eriento》 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (【偶活学园!】动画PV《满开! Eriento》); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-夏季番/【偶活学园!】动画PV《满开! Eriento》 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (【偶活学园!】动画PV《满开! Eriento》); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-夏季番/万域封神 第2季 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (万域封神 第2季); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-夏季番/万域封神 第2季 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (万域封神 第2季); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-夏季番/寻梦泡泡岛 第三季 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (寻梦泡泡岛 第三季); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-夏季番/寻梦泡泡岛 第三季 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (寻梦泡泡岛 第三季); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-夏季番/班尼的生日 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (班尼的生日); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-夏季番/班尼的生日 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (班尼的生日); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-夏季番/游戏不能停 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (游戏不能停); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-夏季番/游戏不能停 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (游戏不能停); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-夏季番/汪汪队立大功 第十一季 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (汪汪队立大功 第十一季); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-夏季番/汪汪队立大功 第十一季 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (汪汪队立大功 第十一季); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-夏季番/Avengers_ Super Heroes Assemble (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (复仇者联盟_超级英雄集结); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-夏季番/Avengers_ Super Heroes Assemble (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (复仇者联盟_超级英雄集结); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-夏季番/Hasbro's Epic Marvel (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (孩之宝的史诗级漫威); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-夏季番/Hasbro's Epic Marvel (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (孩之宝的史诗级漫威); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-夏季番/原宇宙放映节 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (原宇宙放映节); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-夏季番/原宇宙放映节 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (原宇宙放映节); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-夏季番/Gabby's Dollhouse Season 10 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (爱说话的玩具屋第 10 季); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-夏季番/Gabby's Dollhouse Season 10 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (爱说话的玩具屋第 10 季); retained as an explicitly unresolved mapping.",
    "path:动漫/2024年-秋季番/欢乐好声音：战栗 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (欢乐好声音：战栗); retained as an explicitly unresolved mapping.",
    "path:meta/2024/动漫/2024年-秋季番/欢乐好声音：战栗 (2024)/tvshow.nfo": "No unique TMDB TV series ID is verified for this 2024 Bangumi work (欢乐好声音：战栗); retained as an explicitly unresolved mapping.",
    "寻梦泡泡岛": "No unique TMDB TV series ID is verified across the 2024 Bangumi season records; retain these as unresolved mappings.",
    "椰瓜巷": "No unique TMDB TV series ID is verified across the 2023–2024 Bangumi season records; retain these as unresolved mappings.",
    "可可瓜大街": "No unique TMDB TV series ID is verified across the 2024 Bangumi season records; retain these as unresolved mappings.",
    "探险时光：支线任务": "Existing 第二季 (2026) lacks a verified series_id; new 第一季 maps to tmdb:256694; existing work retained untouched as an unresolved mapping.",
    "海绵宝宝": "Existing 第十八季 (2026) lacks a verified series_id; new 第十七季 maps to tmdb:387; existing work retained untouched as an unresolved mapping.",
}

def is_anime_series_path(path: str) -> bool:
    """Only anime-library paths are valid episodes-thumbnail sources for this metadata repo."""
    value = str(path or "").replace("\\", "/")
    if value.startswith("/media/cat") or "/media/cat/" in value:
        return False
    return "/动漫/" in value


def xiaoya_match_errors(doc) -> list[str]:
    """Return validation errors for xiaoya_matches.json non-anime matches."""
    if not isinstance(doc, dict):
        return ["xiaoya_matches.json: expected object"]
    errors = []
    for wid, rec in doc.items():
        if not isinstance(rec, dict):
            errors.append(f"xiaoya_matches.json: {wid} must be an object")
            continue
        if not rec.get("match"):
            continue
        path = str(rec.get("series_path") or "")
        if not is_anime_series_path(path):
            errors.append(
                f"xiaoya_matches.json: {wid} match points to non-anime path: "
                f"{path or '<empty>'}")
    return errors


WESTERN_ZERO_EPISODE_ALLOWLIST = {
    "path:meta/2023/动漫/2023年-夏季番/乐一通 第六季 (2023)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/英雄联盟：双城之战 第二季 (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/假如…？ 第三季 (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/守望者 第二章 (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/机械之声的传奇第三季 (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/珍翠·周与黑社会 (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/星际迷航：下层舰员 第五季 (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/外星也难民：万圣节特别篇 2 (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/恶搞之家 万圣节2024 (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/Over The Garden Wall 10th Anniversary Stop Motion Short (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/坏蛋联盟：偷偷来搞鬼 (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/龙王子 第七季 (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/Hello Neighbor_ Welcome To Raven Brooks Season 2 (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/狗桥 (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/变形金刚_地球火种 第三季 (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/DC Metal Force (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/野兽小子：孤狼 (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/The Simpsons O C’mon All Ye Faithful (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/低危营地生存秀 第四季 (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/低危营地生存秀 汤姆和杰克 (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2025/动漫/2025年-冬季番/Oh My God, Yes! A Series of Extremely Relatable Circumstances (2025)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2025/动漫/2025年-春季番/阿斯特克斯与奥贝里克斯：首领争夺战 (2025)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2025/动漫/2025年-春季番/Lulu is a rhinoceros (2025)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2025/动漫/2025年-夏季番/Krapopolis Season 3 (2025)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2025/动漫/2025年-夏季番/Women Wearing Shoulder Pads (2025)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2025/动漫/2025年-秋季番/变形金刚_地球火种 第四季 (2025)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
}


def season_ordinal(value: str) -> int | None:
    match = SEASON_LABEL_NUMBER.search(value or "")
    if not match:
        return None
    token = match.group(1)
    if token.isdigit():
        return int(token)
    chinese = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
               "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
    if token in chinese:
        return chinese[token]
    if token == "十":
        return 10
    if "十" in token and len(token) <= 3:
        left, _, right = token.partition("十")
        tens = chinese.get(left, 1) if left else 1
        ones = chinese.get(right, 0) if right else 0
        return tens * 10 + ones
    return None


class Checks:
    def __init__(self, root: Path, quality_baseline: dict[str, dict] | None = None,
                 quality_prefix: str = ""):
        self.root = root
        # None means no quality baseline is available (annual repository mode):
        # root-baseline-backed quality checks are root-only and skipped there.
        self.quality_baseline = quality_baseline
        self.quality_prefix = quality_prefix
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self._media_warning_emitted = False
        self._changed_files: set[str] | None = None
        self._changed_only = False

    def media_ready(self) -> bool:
        media = self.root / "media"
        return media.is_dir() and ((media / ".git").exists() or any(media.iterdir()))

    def media_unavailable(self, rel: str) -> None:
        if not self._media_warning_emitted:
            self.warn(f"media submodule 未 checkout，跳过逐文件存在性判断: {rel}")
            self._media_warning_emitted = True

    def error(self, message: str) -> None:
        self.errors.append(message)

    def warn(self, message: str) -> None:
        self.warnings.append(message)

    def _quality_title_baselined(self, rel: str, value: str) -> bool:
        if self.quality_baseline is None:
            return False
        keys = [f"{self.quality_prefix}{rel}::title"]
        match = re.search(r"(?:^|/)(\d{4})年-", rel)
        if match:
            # Annual repositories use year-relative paths (动漫/...) while
            # the root quality baseline keys carry the meta/YYYY/ prefix.
            keys.append(f"meta/{match.group(1)}/{rel}::title")
        digest = hashlib.sha256(value.encode("utf-8")).hexdigest()
        for key in dict.fromkeys(keys):
            entry = self.quality_baseline.get(key)
            if isinstance(entry, dict) and entry.get("sha256") == digest:
                return True
        return False

    def catalog(self):
        p = self.root / "catalog.json.gz"
        if not p.exists():
            return None
        try:
            obj = json.loads(gzip.decompress(p.read_bytes()))
        except Exception as exc:
            self.error(f"{p}: invalid gzip/JSON: {exc}")
            return None
        if not isinstance(obj, dict) or not isinstance(obj.get("works"), list):
            self.error(f"{p}: expected object with works array")
            return None
        ids, paths = set(), set()
        self.catalog_works = []
        for i, work in enumerate(obj["works"]):
            if not isinstance(work, dict):
                self.error(f"{p}: works[{i}] must be an object")
                continue
            for key in ("id", "path", "title", "year"):
                if work.get(key) in (None, ""):
                    self.error(f"{p}: works[{i}] missing {key}")
            if work.get("id") in ids:
                self.error(f"{p}: duplicate work id {work.get('id')}")
            ids.add(work.get("id"))
            rel = str(work.get("path") or "").strip("/")
            if rel in paths:
                self.error(f"{p}: duplicate work path {rel}")
            paths.add(rel)
            imdb = str(work.get("imdb") or "").strip()
            if imdb and not IMDB_ID.fullmatch(imdb):
                self.error(f"{p}: works[{i}] invalid imdb {imdb!r}")
            self.catalog_works.append(work)
            if rel and not (self.root / rel).is_dir():
                self.error(f"{p}: work path does not exist: {rel}")
            for season in work.get("seasons") or []:
                if not isinstance(season, dict):
                    self.error(f"{p}: invalid season in {rel}")
                    continue
                seen = set()
                for ep in season.get("episodes") or []:
                    if not isinstance(ep, dict) or ep.get("ep") is None:
                        self.error(f"{p}: invalid episode entry in {rel}")
                        continue
                    if ep["ep"] in seen:
                        self.error(f"{p}: duplicate episode {ep['ep']} in {rel}")
                    seen.add(ep["ep"])
        self._catalog_paths = paths
        return obj

    def run(self, mode: str, changed_only: bool) -> int:
        self._changed_only = changed_only
        cat = self.catalog() if mode != "media" else None
        series_records = []
        episode_season_checks: list[tuple[Path, str, int, int | None]] = []
        for p in self.root.rglob("*"):
            if not p.is_file() or ".git" in p.parts or "media" in p.relative_to(self.root).parts[:1]:
                continue
            rel = p.relative_to(self.root).as_posix()
            if p.suffix.lower() == ".nfo":
                try:
                    tree = ET.parse(p)
                    fields = {node.tag.lower(): (node.text or "").strip() for node in tree.getroot().iter()}
                except Exception as exc:
                    self.error(f"{rel}: invalid XML: {exc}")
                    continue
                if "title" not in fields:
                    self.warn(f"{rel}: missing <title>")
                elif not fields["title"]:
                    self.error(f"{rel}: empty required <title>")
                if p.name in ("movie.nfo", "tvshow.nfo") and not fields.get("year"):
                    self.error(f"{rel}: missing required <year>")
                if p.name in ("movie.nfo", "tvshow.nfo"):
                    if "plot" not in fields:
                        self.warn(f"{rel}: missing <plot>")
                    elif not fields["plot"]:
                        self.error(f"{rel}: empty required <plot>")
                if p.name in ("movie.nfo", "tvshow.nfo"):
                    nfo_dir = p.parent.relative_to(self.root).as_posix()
                    catalog_work = next((w for w in getattr(self, "catalog_works", [])
                                         if str(w.get("path") or "").strip("/") == nfo_dir), None)
                    if catalog_work and catalog_work.get("tmdb") and not fields.get("tmdbid"):
                        self.error(f"{rel}: catalog has TMDB id but NFO is missing <tmdbid>")
                    imdb_tag = fields.get("imdbid", "")
                    imdb_unique = [(node.text or "").strip()
                                   for node in tree.getroot().iter()
                                   if node.tag.lower() == "uniqueid"
                                   and (node.attrib.get("type") or "").lower() == "imdb"]
                    if imdb_tag and not IMDB_ID.fullmatch(imdb_tag):
                        self.error(f"{rel}: <imdbid> must match tt<digits>")
                    for value in imdb_unique:
                        if value and not IMDB_ID.fullmatch(value):
                            self.error(f"{rel}: <uniqueid type=\"imdb\"> must match tt<digits>")
                    if imdb_unique and not imdb_tag:
                        self.error(f"{rel}: <uniqueid type=\"imdb\"> is present but <imdbid> is missing")
                    elif imdb_tag and imdb_unique and imdb_unique != [imdb_tag]:
                        self.error(f"{rel}: <uniqueid type=\"imdb\"> {imdb_unique!r} does not match <imdbid> {imdb_tag!r}")
                    if catalog_work is not None and imdb_tag:
                        catalog_imdb = str(catalog_work.get("imdb") or "").strip()
                        if catalog_imdb != imdb_tag:
                            self.error(f"{rel}: <imdbid> {imdb_tag!r} does not match catalog value {catalog_imdb!r}")
                    if p.name == "tvshow.nfo" and catalog_work:
                        for key in ("season_number", "season_label"):
                            nfo_value = fields.get(key, "")
                            catalog_value = catalog_work.get(key, "")
                            if nfo_value not in (None, "") and catalog_value not in (None, "") and str(nfo_value) != str(catalog_value):
                                self.error(f"{rel}: <{key}> {nfo_value!r} does not match catalog value {catalog_value!r}")
                if p.name == "tvshow.nfo":
                    get = lambda tag: next(((n.text or "").strip() for n in tree.getroot().iter()
                                             if n.tag.lower() == tag), "")
                    catalog_work = next((w for w in getattr(self, "catalog_works", [])
                                         if str(w.get("path") or "").strip("/") == p.parent.relative_to(self.root).as_posix()), None)
                    series_records.append({"path": rel, "dir": p.parent, "series_id": get("series_id"),
                                           "series_title": get("series_title"),
                                           "season_number": get("season_number"),
                                           "season_label": get("season_label"), "title": get("title"),
                                           "catalog_season": (catalog_work or {}).get("season_number", ""),
                                           "tmdb_id": str((catalog_work or {}).get("tmdb") or ""),
                                           "catalog_episode_dates": [
                                               ep.get("aired")
                                               for season in ((catalog_work or {}).get("seasons") or [])
                                               if isinstance(season, dict)
                                               for ep in (season.get("episodes") or [])
                                               if isinstance(ep, dict) and ep.get("aired")
                                           ]})
                    season_dir = p.parent.name
                    season_match = SEASON_DIR.fullmatch(season_dir)
                    if season_match:
                        sn = get("season_number")
                        if sn and (not sn.isdigit() or int(sn) != int(season_match.group(1))):
                            self.error(f"{rel}: season_number {sn!r} does not match directory {season_dir}")
                else:
                    season_match = SEASON_DIR.fullmatch(p.parent.name)
                    episode_match = EPISODE_SEASON.search(p.name)
                    if season_match and episode_match:
                        nfo_season = fields.get("season", "")
                        episode_season_checks.append((p, rel, int(episode_match.group(1)),
                                                      int(nfo_season) if nfo_season.isdigit() else None))
                if fields.get("tmdbid") and not fields["tmdbid"].isdigit():
                    self.error(f"{rel}: <tmdbid> must be numeric")
                if fields.get("year") and not fields["year"].isdigit():
                    self.error(f"{rel}: <year> must be numeric")
                for node in tree.getroot().iter():
                    if node.tag.lower() not in ("thumb", "poster", "fanart", "thumbnail"):
                        continue
                    ref = (node.text or "").strip()
                    if not ref or ref.startswith(("http://", "https://", "/")):
                        continue
                    candidates = (p.parent / ref, self.root / ref, self.root / "media" / ref)
                    if not any(candidate.exists() for candidate in candidates):
                        if self.media_ready():
                            self.warn(f"媒体引用文件未找到: {rel} -> {ref}")
                        else:
                            self.media_unavailable(rel)
                if changed_only and self._changed(rel):
                    if EPISODE_SEASON.search(p.name) and not fields.get("episode"):
                        self.error(f"{rel}: missing required <episode>")
                    if self.quality_baseline is not None:
                        for key in ("title", "plot"):
                            value = fields.get(key, "")
                            if is_untranslated_title(value):
                                if key == "title" and self._quality_title_baselined(rel, value):
                                    continue
                                message = f"翻译疑似未完成 ({key}): {rel}"
                                if key == "title":
                                    self.error(message)
                                else:
                                    self.warn(message)
            elif p.name.endswith(".sources.json"):
                try:
                    obj = json.loads(p.read_text(encoding="utf-8"))
                    if (not isinstance(obj, dict) or obj.get("schema") != 1
                            or not isinstance(obj.get("sources"), list)
                            or obj.get("default_index") != 0
                            or not isinstance(obj.get("season"), int)
                            or not isinstance(obj.get("episode"), int)):
                        raise ValueError("expected schema=1, season, episode, default_index=0, sources[]")
                    if obj["sources"] and obj["default_index"] >= len(obj["sources"]):
                        raise ValueError("default_index must point to an item in non-empty sources[]")
                    for source in obj["sources"]:
                        if not isinstance(source, dict):
                            raise ValueError("each source must be an object")
                        url = source.get("magnet") or source.get("torrent_url") or ""
                        if url and not str(url).startswith(("magnet:?", "https://", "http://")):
                            raise ValueError("source URL must be HTTP(S) or magnet")
                except Exception as exc:
                    self.error(f"{rel}: invalid sources JSON: {exc}")
            elif p.name.endswith(".anifin-stat"):
                try:
                    obj = json.loads(p.read_text(encoding="utf-8"))
                    if not isinstance(obj, dict) or not isinstance(obj.get("path"), str):
                        raise ValueError("expected object with string path")
                    if (type(obj.get("size")) is not int or obj["size"] < 0
                            or type(obj.get("mtime")) is not int or obj["mtime"] < 0
                            or type(obj.get("mode")) is not int or obj["mode"] not in (420, 493)
                            or not isinstance(obj.get("sha256"), str)
                            or not re.fullmatch(r"[0-9a-f]{64}", obj["sha256"])):
                        raise ValueError("expected valid size/mtime/mode/sha256 fields")
                    target = self.root / obj["path"]
                    media_target = self.root / "media" / obj["path"]
                    target = target if target.is_file() else media_target
                    if target.is_file():
                        actual = target.read_bytes()
                        if len(actual) != obj["size"]:
                            raise ValueError("size does not match media bytes")
                        if int(target.stat().st_mtime) != obj["mtime"]:
                            raise ValueError("mtime does not match media file")
                        if hashlib.sha256(actual).hexdigest() != obj["sha256"]:
                            raise ValueError("sha256 does not match media bytes")
                        if (target.stat().st_mode & 0o777) != obj["mode"]:
                            raise ValueError("mode does not match media file")
                    else:
                        if self.media_ready():
                            self.warn(f"媒体引用文件未找到: {rel} -> {obj['path']}")
                        else:
                            self.media_unavailable(rel)
                except Exception as exc:
                    self.error(f"{rel}: invalid stat JSON: {exc}")
            elif p.suffix.lower() in (".jpg", ".png", ".webp") and p.name.endswith(".sources.json"):
                pass
            elif p.suffix.lower() in (".strm", ".nfo", ".sources.json", ".danmaku.json") and "Season " in rel:
                if not EPISODE.search(p.name):
                    self.warn(f"分集文件名未匹配 <title> - SxxExx.*: {rel}")
                season_match = SEASON_DIR.fullmatch(p.parent.name)
                episode_match = EPISODE_SEASON.search(p.name)
                if season_match and episode_match:
                    episode_season_checks.append((p, rel, int(episode_match.group(1)), None))

        # A work may contain a single local Season 01 directory while its NFO and
        # episode filenames use the series-wide season number (for example S04).
        season_by_work = {rec["dir"]: int(rec["season_number"]) for rec in series_records
                          if rec["season_number"].isdigit() and int(rec["season_number"]) > 0}
        for p, rel, filename_season, nfo_season in episode_season_checks:
            directory_match = SEASON_DIR.fullmatch(p.parent.name)
            directory_season = int(directory_match.group(1)) if directory_match else None
            show_season = None
            for ancestor in p.parents:
                if ancestor in season_by_work:
                    show_season = season_by_work[ancestor]
                    break
            valid_seasons = {s for s in (directory_season, show_season) if s is not None}
            if valid_seasons and filename_season not in valid_seasons:
                expected = " or ".join(f"{s:02d}" for s in sorted(valid_seasons))
                self.error(f"{rel}: filename season S{filename_season:02d} matches neither directory nor tvshow season ({expected})")
            if nfo_season is not None and nfo_season != filename_season:
                self.error(f"{rel}: NFO season {nfo_season:02d} does not match filename season S{filename_season:02d}")
        self._check_series(series_records)
        if mode != "media":
            self._check_tmdb_seasons(series_records)
        if cat:
            self._check_western_anime(cat)

        # Existing media references can be out-of-tree and some media gitlinks are not initialized.
        if cat:
            for w in cat.get("works", []):
                rel = str(w.get("path") or "")
                if not rel:
                    continue
                name = Path(rel).name
                if not re.search(r" \(\d{4}\)(?: \{tmdb-\d+\})?$", name):
                    self.warn(f"作品目录命名不符合 <title> (<year>) {{tmdb-id}}: {rel}")
        for warning in self.warnings:
            print(f"::warning::{warning}")
        for error in self.errors:
            print(f"::error::{error}")
        print(f"CI metadata checks: {len(self.errors)} error(s), {len(self.warnings)} warning(s)")
        return 1 if self.errors else 0

    def _meta_path_keys(self, rel: str) -> list[str]:
        keys = ["path:" + rel]
        match = re.search(r"(?:^|/)(\d{4})年-", rel)
        if match:
            keys.append(f"path:meta/{match.group(1)}/{rel}")
        return keys

    def _check_series(self, records: list[dict]) -> None:
        # Catch records that have no grouping fields at all. These legacy records
        # otherwise disappear before the sibling-series checks below can see them.
        for rec in records:
            title = rec.get("title", "")
            hint = TITLE_SEASON_HINT.search(title)
            if not hint:
                continue
            missing = [tag for tag, key in (("series_id", "series_id"),
                                             ("series_title", "series_title"),
                                             ("season_number", "season_number"))
                       if not rec.get(key)]
            if missing and self._changed_only and not self._changed(rec["path"]):
                missing = []  # historical gap; enforce this rule when that NFO changes
            if missing:
                path_keys = self._meta_path_keys(rec["path"])
                reason = next((SERIES_ID_MISSING_ALLOWLIST[k] for k in path_keys
                               if k in SERIES_ID_MISSING_ALLOWLIST), None)
                if not reason and rec.get("series_title"):
                    reason = SERIES_ID_MISSING_ALLOWLIST.get(rec["series_title"])
                message = f"{rec['path']}: title contains season marker {hint.group(0)!r} but missing <{'>, <'.join(missing)}>"
                if reason:
                    self.warn(message + f"; allowlisted unresolved: {reason}")
                else:
                    self.error(message)
            title_number = season_ordinal(title)
            number = rec.get("season_number", "")
            if title_number and number.isdigit() and int(number) != title_number:
                self.error(f"{rec['path']}: season_number {number} does not match title {title!r}")
        # Group explicitly named series first. The title fallback catches legacy records
        # whose series_id is absent, provided they declare a numbered season.
        groups: dict[str, list[dict]] = {}
        for rec in records:
            sid = rec["series_id"]
            title = rec["series_title"]
            season = rec["season_number"]
            if sid:
                key = "id:" + sid
            elif title and season.isdigit() and int(season) > 0:
                key = "title:" + title
            else:
                continue
            groups.setdefault(key, []).append(rec)
        for key, group in groups.items():
            title_siblings = [r for r in records if r["series_title"] and r["series_title"] == group[0]["series_title"]
                              and r["season_number"].isdigit() and int(r["season_number"]) > 0]
            siblings = title_siblings if len(title_siblings) > 1 else group
            if len(siblings) < 2:
                continue
            ids = {r["series_id"] for r in siblings if r["series_id"]}
            missing = [r["path"] for r in siblings if not r["series_id"]]
            work_ids = [r["path"] for r in siblings if r["series_id"] and WORK_ID.fullmatch(r["series_id"])]
            if missing:
                message = (f"series {group[0]['series_title'] or key}: missing series_id in "
                           f"{', '.join(missing)} (canonical shared ID needs mapping)")
                series_title = group[0]["series_title"] or ""
                if series_title not in SERIES_ID_MISSING_ALLOWLIST:
                    self.error(message)
            if work_ids:
                self.error(f"series {group[0]['series_title'] or key}: series_id looks like work id in {', '.join(work_ids)}")
            if len(ids) > 1:
                details = ", ".join(f"{r['path']}={r['series_id']}" for r in siblings if r["series_id"])
                self.error(f"series {group[0]['series_title'] or key}: inconsistent series_id ({details})")
            missing_seasons = [r["path"] for r in siblings if not r["season_number"].isdigit() or int(r["season_number"]) < 0 or (int(r["season_number"]) == 0 and not PART_OR_SPECIAL.search(str(r.get("title", "")) + " " + str(r.get("season_label", ""))))]
            if missing_seasons:
                self.error(f"series {group[0]['series_title'] or key}: missing/invalid season_number in {', '.join(missing_seasons)}")
            numbered = [(int(r["season_number"]), r) for r in siblings if r["season_number"].isdigit() and int(r["season_number"]) > 0]
            seen: dict[int, tuple[str, str]] = {}
            for number, rec in numbered:
                title_number = season_ordinal(rec.get("title", ""))
                if title_number and title_number != number:
                    self.error(f"{rec['path']}: season_number {number} does not match title {rec.get('title')!r}")
                label = rec["season_label"]
                label_number = season_ordinal(label)
                if label_number and label_number != number:
                    self.error(f"{rec['path']}: season_number {number} does not match season_label {label!r}")
                previous = seen.get(number)
                if previous and not (PART_OR_SPECIAL.search(rec.get("title", "")) or PART_OR_SPECIAL.search(previous[1])):
                    duplicate_paths = (previous[0], rec["path"])
                    if not self._changed_only or any(self._changed(path) for path in duplicate_paths):
                        self.error(f"series {group[0]['series_title'] or key}: duplicate season_number {number}: {previous[0]}, {rec['path']}")
                seen[number] = (rec["path"], rec.get("title", ""))
        for title, reason in SERIES_ID_MISSING_ALLOWLIST.items():
            if title.startswith("path:"):
                continue  # reported with the missing-field annotation above
            if any(rec["series_title"] == title and not rec["series_id"] for rec in records):
                self.warn(f"series {title}: series_id allowlisted as unresolved: {reason}")

        self._check_series_id_groups(records)

    def _check_series_id_groups(self, records: list[dict]) -> None:
        """Validate invariants that must hold across all annual catalogs."""
        # A shared TMDB series ID is the stable grouping key. All records under
        # it must use one display title and each numbered season can occur once.
        by_id: dict[str, list[dict]] = {}
        for rec in records:
            if rec.get("series_id"):
                by_id.setdefault(rec["series_id"], []).append(rec)
        for sid, group in by_id.items():
            titles = {rec.get("series_title", "").strip() for rec in group
                      if rec.get("series_title", "").strip()}
            if len(titles) > 1:
                detail = ", ".join(f"{rec['path']}={rec['series_title']}" for rec in group
                                    if rec.get("series_title", "").strip())
                message = f"series_id {sid}: inconsistent series_title ({detail})"
                if not self._changed_only or not any(self._changed(rec["path"]) for rec in group):
                    self.warn(message)
                else:
                    self.error(message)
            seasons: dict[int, list[dict]] = {}
            for rec in group:
                value = rec.get("season_number", "")
                if str(value).isdigit() and int(value) > 0:
                    seasons.setdefault(int(value), []).append(rec)
            for number, duplicates in seasons.items():
                if len(duplicates) < 2:
                    continue
                if any(PART_OR_SPECIAL.search(rec.get("title", "")) for rec in duplicates):
                    continue
                paths = ", ".join(rec["path"] for rec in duplicates)
                message = f"series_id {sid}: duplicate season_number {number}: {paths}"
                if not self._changed_only or not any(self._changed(rec["path"]) for rec in duplicates):
                    self.warn(message)
                else:
                    self.error(message)

    def _check_tmdb_seasons(self, records: list[dict]) -> None:
        pages: dict[str, dict[int, set[dt.date]]] = {}
        path = self.root / "tmdb_pages.jsonl"
        if path.is_file():
            try:
                for line in path.read_text(encoding="utf-8").splitlines():
                    if not line.strip():
                        continue
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(row, dict):
                        continue
                    tid = str(row.get("tid") or "")
                    sn = row.get("sn")
                    if tid.isdigit() and isinstance(sn, int) and not isinstance(sn, bool):
                        episode_dates = {
                            aired for ep in (row.get("eps") or []) if isinstance(ep, dict)
                            if (aired := _parse_tmdb_date(ep.get("date") or "")) is not None
                        }
                        pages.setdefault(tid, {})[sn] = episode_dates
            except OSError:
                return
        for rec in records:
            tid = str(rec.get("tmdb_id") or "")
            season = str(rec.get("catalog_season") or rec.get("season_number") or "")
            if not tid.isdigit() or not season.isdigit() or int(season) <= 0:
                continue
            season_pages = pages.get(tid)
            if not season_pages:
                continue  # The local TMDB snapshot does not cover this series.
            catalog_dates = {
                aired for value in (rec.get("catalog_episode_dates") or [])
                if (aired := _parse_tmdb_date(value)) is not None
            }
            if len(catalog_dates) >= 2:
                scores = {sn: len(catalog_dates & dates) for sn, dates in season_pages.items()}
                best = max(scores.values(), default=0)
                matches = [sn for sn, score in scores.items() if score == best and score >= 2]
                if len(matches) == 1 and matches[0] != int(season):
                    message = (f"{rec['path']}: season_number {season} conflicts with TMDB season "
                               f"{matches[0]} inferred from episode air dates for series {tid}")
                    if not self._changed_only or not self._changed(rec["path"]):
                        self.warn(message)
                    else:
                        self.error(message)
                    continue
            known = set(season_pages)
            if int(season) not in known:
                # tmdb_pages.jsonl is a partial local snapshot; absence is not
                # proof of a wrong season. Only date-inferred conflicts above
                # are authoritative errors.
                self.warn(f"{rec['path']}: season_number {season} is absent from TMDB seasons "
                          f"{sorted(known)} for series {tid}")

    def _check_western_anime(self, cat: dict) -> None:
        """Detect missing/misnumbered western (欧美) works and episodes."""
        current_year = dt.date.today().year
        for work in cat.get("works") or []:
            if not isinstance(work, dict) or "欧美" not in (work.get("genres") or []):
                continue
            rel = str(work.get("path") or "").strip("/")
            if self._changed_only and not self._changed(rel + "/tvshow.nfo"):
                continue
            year = str(work.get("year") or "").strip()
            match = re.search(r"\((\d{4})\)(?: \{tmdb-\d+\})?$", rel)
            if match and year.isdigit() and match.group(1) != year:
                self.error(f"{rel}: 欧美作品 year {year} 与目录年份 {match.group(1)} 不一致")
            elif not match and year.isdigit():
                self.warn(f"{rel}: 欧美作品目录缺少年份标记，无法核对 year {year}")
            try:
                episodes = int(work.get("episodes") or 0)
            except (TypeError, ValueError):
                episodes = 0
            numbers = []
            for season in work.get("seasons") or []:
                if not isinstance(season, dict):
                    continue
                for ep in season.get("episodes") or []:
                    if isinstance(ep, dict) and str(ep.get("ep", "")).isdigit():
                        numbers.append(int(ep["ep"]))
            max_ep = max(numbers, default=0)
            if episodes > 0 and max_ep > episodes:
                self.error(f"{rel}: 欧美作品分集编号 {max_ep} 超过 episodes={episodes}")
            if episodes > 0 and not numbers:
                self.error(f"{rel}: 欧美作品 episodes={episodes} 但 seasons 中没有分集记录")
            if year.isdigit() and int(year) < current_year and episodes <= 0:
                reason = next((WESTERN_ZERO_EPISODE_ALLOWLIST[k] for k in
                               self._meta_path_keys(rel + "/tvshow.nfo")
                               if k in WESTERN_ZERO_EPISODE_ALLOWLIST), None)
                if work.get("source") == "bangumi" and int(year) >= 2022 and not reason:
                    self.error(f"{rel}: 欧美作品已过播映年份但 episodes=0 且未在 zero-episode allowlist")
                else:
                    self.warn(f"{rel}: 欧美作品已过播映年份但 episodes=0（可能漏集或未回填）")
            if episodes > 0 and numbers and len(numbers) != episodes and max_ep == episodes:
                self.warn(f"{rel}: 欧美作品分集记录 {len(numbers)} 条，与 episodes={episodes} 不一致")

    def _changed(self, rel: str) -> bool:
        if self._changed_files is not None:
            return rel in self._changed_files
        try:
            base = subprocess.run(["git", "rev-parse", "--verify", "HEAD^"], cwd=self.root,
                                  capture_output=True, text=True, check=False)
            if base.returncode != 0:
                # GitHub Actions checks out annual repositories with depth 1.
                # A shallow root commit has no parent locally, so `git show`
                # would report every file as changed; deepen one commit to get
                # the real diff instead of flagging the whole repository.
                shallow = subprocess.run(
                    ["git", "rev-parse", "--is-shallow-repository"], cwd=self.root,
                    capture_output=True, text=True, check=False)
                if shallow.returncode == 0 and shallow.stdout.strip() == "true":
                    try:
                        deepened = subprocess.run(
                            ["git", "fetch", "--deepen=1", "--quiet", "origin"],
                            cwd=self.root, capture_output=True, text=True,
                            check=False, timeout=60)
                    except (OSError, subprocess.TimeoutExpired) as exc:
                        self.warn(f"shallow clone deepen failed ({type(exc).__name__}); "
                                  "changed-only diff may be incomplete")
                        deepened = None
                    if deepened is not None and deepened.returncode != 0:
                        self.warn(f"shallow clone deepen failed (git fetch exit "
                                  f"{deepened.returncode}); changed-only diff may be incomplete")
                    base = subprocess.run(
                        ["git", "rev-parse", "--verify", "HEAD^"], cwd=self.root,
                        capture_output=True, text=True, check=False)
            if base.returncode == 0:
                result = subprocess.run(["git", "-c", "core.quotepath=false", "diff",
                                         "--name-only", "HEAD^", "HEAD"], cwd=self.root,
                                        capture_output=True, text=True, check=False)
            else:
                result = subprocess.run(["git", "-c", "core.quotepath=false", "show",
                                         "--format=", "--name-only", "HEAD"], cwd=self.root,
                                        capture_output=True, text=True, check=False)
            self._changed_files = set(result.stdout.splitlines())
        except (OSError, subprocess.TimeoutExpired) as exc:
            self.warn(f"changed-only git inspection failed ({type(exc).__name__}); "
                      "skipping changed-only checks")
            self._changed_files = set()
        return rel in self._changed_files


TMDB_DATE = re.compile(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")
ISO_DATE = re.compile(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)")
TMDB_SPECIAL_EPISODE = re.compile(
    r"总集篇|総集編|总集|番外|特别篇|特別編|特別篇|recap", re.IGNORECASE)
TMDB_UNTRUSTED_SOURCES = {"search", "search_orig", "tmdb-search", "fail"}
TMDB_LONG_SERIES_EPISODES = 100
TMDB_DEFICIT_TOLERANCE = 1
TMDB_TITLE_PREFIX_MIN = 3


def _parse_tmdb_date(value: str) -> dt.date | None:
    text = str(value or "")
    for pattern in (TMDB_DATE, ISO_DATE):
        match = pattern.search(text)
        if not match:
            continue
        try:
            return dt.date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:
            return None
    return None


def _tmdb_aired_episode_count(episodes, today: dt.date) -> int:
    count = 0
    for episode in episodes or []:
        if not isinstance(episode, dict):
            count += 1
            continue
        if TMDB_SPECIAL_EPISODE.search(str(episode.get("name") or "")):
            continue
        date = _parse_tmdb_date(episode.get("date") or "")
        if date is not None and date > today:
            continue
        count += 1
    return count


def _bangumi_tmdb_rule_counts(root: Path) -> dict[tuple[str, int], int]:
    """Episode totals from bangumi_tmdb rules, used only to fill empty tmdb_pages rows."""
    path = root / "bangumi_tmdb.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    counts: dict[tuple[str, int], int] = {}
    if not isinstance(data, dict):
        return counts
    for row in data.values():
        if not isinstance(row, dict):
            continue
        for rule in row.get("rules") or []:
            if not isinstance(rule, dict):
                continue
            tid = str(rule.get("tmdbId") or "")
            season = rule.get("season")
            end = rule.get("end")
            if (not tid.isdigit() or not isinstance(season, int)
                    or isinstance(end, bool) or not isinstance(end, int) or end <= 0):
                continue
            key = (tid, season)
            counts[key] = max(counts.get(key, 0), end)
    return counts


def _tmdb_page_counts(root: Path, today: dt.date) -> dict[str, dict[int, int]]:
    path = root / "tmdb_pages.jsonl"
    if not path.is_file():
        return {}
    rule_counts = _bangumi_tmdb_rule_counts(root)
    pages: dict[str, dict[int, int]] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    for line in lines:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        key = str(row.get("key") or "")
        tid = str(row.get("tid") or (key.split("|", 1)[0] if "|" in key else ""))
        if not tid.isdigit():
            continue
        season_value = row.get("sn")
        if season_value is None and "|" in key:
            season_value = key.split("|", 1)[1]
        if isinstance(season_value, bool):
            continue
        try:
            season = int(season_value)
        except (TypeError, ValueError):
            continue
        episodes = row.get("eps")
        if not isinstance(episodes, list):
            episodes = []
        count = _tmdb_aired_episode_count(episodes, today)
        if not episodes:
            count = rule_counts.get((tid, season), count)
        pages.setdefault(tid, {})[season] = count
    return pages


def _normalized_title(value: object) -> str:
    return re.sub(r"[\s·・—\-_:：!！?？.。,，()（）\[\]【】「」『』《》~～]+",
                  "", str(value or ""))



def _catalog_works(root: Path) -> list[dict]:
    year_dirs = sorted(p for p in (root / "meta").glob("[0-9][0-9][0-9][0-9]") if p.is_dir())
    if year_dirs:
        sources = [p / "catalog.json.gz" for p in year_dirs]
    else:
        sources = [root / "catalog.json.gz"]
    works: list[dict] = []
    for path in sources:
        if not path.is_file():
            continue
        try:
            data = json.loads(gzip.decompress(path.read_bytes()))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        for work in data.get("works") or []:
            if isinstance(work, dict):
                works.append(work)
    return works


def _series_tmdb_id(work: dict, tmdb_map: dict) -> str:
    series_id = str(work.get("series_id") or "").strip()
    if series_id.lower().startswith("tmdb:"):
        value = series_id.split(":", 1)[1].strip()
        if value.isdigit():
            return value
    tmdb = str(work.get("tmdb") or "").strip()
    if tmdb.isdigit():
        return tmdb
    row = tmdb_map.get(str(work.get("id") or ""))
    if isinstance(row, dict):
        tmdb = str(row.get("tmdb") or "").strip()
        source = str(row.get("source") or "").strip()
        if tmdb.isdigit() and source not in TMDB_UNTRUSTED_SOURCES:
            return tmdb
    return ""


def season_coverage_warnings(root: Path, today: dt.date | None = None) -> list[str]:
    """Warn about series whose catalog coverage is short of TMDB totals.

    Compares series-wide episode totals and unambiguous multi-season pages
    against ``tmdb_pages.jsonl`` and ``tmdb_ids.json``; never errors.
    """
    today = today or dt.date.today()
    pages = _tmdb_page_counts(root, today)
    if not pages:
        return []
    works = _catalog_works(root)
    if not works:
        return []
    try:
        loaded = json.loads((root / "tmdb_ids.json").read_text(encoding="utf-8"))
        tmdb_map = loaded if isinstance(loaded, dict) else {}
    except (OSError, ValueError):
        tmdb_map = {}

    titles: list[str] = []
    series_titles: list[str] = []
    episodes: list[int] = []
    prefix_index: dict[str, set[int]] = {}
    exact_index: dict[str, set[int]] = {}
    for index, work in enumerate(works):
        title = _normalized_title(work.get("title"))
        series_title = _normalized_title(work.get("series_title"))
        titles.append(title)
        series_titles.append(series_title)
        try:
            episode_count = int(work.get("episodes") or 0)
        except (TypeError, ValueError):
            episode_count = 0
        episodes.append(max(episode_count, 0))
        for normalized in (title, series_title):
            if not normalized:
                continue
            exact_index.setdefault(normalized, set()).add(index)
            if len(normalized) >= TMDB_TITLE_PREFIX_MIN:
                prefix_index.setdefault(normalized[:TMDB_TITLE_PREFIX_MIN], set()).add(index)

    series_works: dict[str, list[tuple[int, int, int]]] = {}
    for index, work in enumerate(works):
        tid = _series_tmdb_id(work, tmdb_map)
        if not tid:
            continue
        season_value = work.get("season_number")
        if isinstance(season_value, bool):
            season_value = 1
        if season_value in (None, ""):
            season_value = 1
        try:
            season = int(season_value)
        except (TypeError, ValueError):
            season = 1
        if season <= 0:
            season = 1
        series_works.setdefault(tid, []).append((season, episodes[index], index))

    warnings: list[str] = []
    for tid in sorted(series_works):
        mapped = series_works[tid]
        page_seasons = pages.get(tid) or {}
        nonempty = {season: count for season, count in page_seasons.items() if count > 0}
        tmdb_total = sum(nonempty.values())
        if tmdb_total <= 0 or tmdb_total >= TMDB_LONG_SERIES_EPISODES:
            continue

        mapped_indices = {index for _, _, index in mapped}
        mapped_norms = set()
        for _, _, index in mapped:
            if titles[index]:
                mapped_norms.add(titles[index])
            if series_titles[index]:
                mapped_norms.add(series_titles[index])

        effective_indices = set(mapped_indices)
        for normalized in mapped_norms:
            effective_indices.update(exact_index.get(normalized, ()))
            if len(normalized) >= TMDB_TITLE_PREFIX_MIN:
                effective_indices.update(prefix_index.get(normalized[:TMDB_TITLE_PREFIX_MIN], ()))
        effective_total = sum(episodes[index] for index in effective_indices)
        deficit = tmdb_total - effective_total
        if deficit <= TMDB_DEFICIT_TOLERANCE:
            continue

        season_counts: dict[int, int] = {}
        for season, count, _ in mapped:
            season_counts[season] = season_counts.get(season, 0) + count
        detail: list[tuple[int, int, int]] = []
        missing: list[tuple[int, int]] = []
        # A single TMDB season page (usually Season 1) is often the series-wide
        # cumulative total, so only compare per-season numbers when TMDB has an
        # unambiguous multi-season breakdown.
        if len(nonempty) >= 2:
            for season, count in sorted(nonempty.items()):
                ours = season_counts.get(season, 0)
                if ours == 0 and count > 1:
                    missing.append((season, count))
                elif ours > 0 and ours < count - TMDB_DEFICIT_TOLERANCE:
                    detail.append((season, ours, count))

        names = [works[index].get("series_title") for _, _, index in mapped
                 if works[index].get("series_title")]
        if names:
            name = max(set(names), key=lambda item: (names.count(item), -names.index(item)))
        else:
            name = str(works[mapped[0][2]].get("title") or tid)

        parts = [f"Season {season} 只有 {ours} 集，TMDB {count} 集"
                 for season, ours, count in detail]
        parts.extend(f"缺少 Season {season}（TMDB {count} 集）"
                     for season, count in missing)
        if parts:
            message = (f"series {name} (tmdb {tid}): {'；'.join(parts)}；"
                       f"总集数 {effective_total} vs TMDB {tmdb_total}；疑似缺作品或集数不完整")
        else:
            message = (f"series {name} (tmdb {tid}): 总集数 {effective_total}，"
                       f"TMDB {tmdb_total}（少 {deficit} 集）；疑似缺集")
        warnings.append(message)
    return warnings


def western_year_gap_warnings(root: Path) -> list[str]:
    """Warn about modern years whose catalog lost all western works."""
    counts = {}
    for year in sorted(p for p in (root / "meta").glob("[0-9][0-9][0-9][0-9]") if p.is_dir()):
        catalog = year / "catalog.json.gz"
        if not catalog.is_file():
            continue
        try:
            data = json.loads(gzip.decompress(catalog.read_bytes()))
        except (OSError, ValueError):
            continue
        works = [w for w in data.get("works") or [] if isinstance(w, dict)]
        counts[year.name] = (len(works),
                             sum("欧美" in (w.get("genres") or []) for w in works))
    warnings = []
    keys = sorted(counts)
    for index, year in enumerate(keys):
        total, western = counts[year]
        if total < 50 or western:
            continue
        neighbors = []
        for pos in (index - 1, index + 1):
            if 0 <= pos < len(keys) and counts[keys[pos]][1] > 0:
                neighbors.append(f"{keys[pos]}={counts[keys[pos]][1]}")
        if neighbors:
            warnings.append(
                f"meta/{year}: catalog 有 {total} 部作品但 genre=欧美 为 0"
                f"（相邻年份有 欧美: {', '.join(neighbors)}），疑似历史同步漏批次")
    return warnings


HEALTH_AIRING_WINDOW_DAYS = 45
HEALTH_BASELINE_REL = "provenance/metadata-health-baseline.json"
HEALTH_ALLOWLIST_REL = "provenance/metadata-health-allowlist.json"
QUALITY_BASELINE_REL = "provenance/metadata-quality-baseline.json"
HEALTH_MOVIE_SOURCES = "movie_sources"
HEALTH_MOVIE_THUMB = "movie_thumb"
HEALTH_TV_SEASON = "tv_season_sources"
HEALTH_TV_EPISODE = "tv_episode_sources"
HEALTH_TV_OUTLIER = "tv_episode_low_sources"
HEALTH_OUTLIER_MIN_EPISODES = 4
HEALTH_OUTLIER_MIN_MEDIAN = 5
HEALTH_OUTLIER_MEDIAN_RATIO = 0.2
HEALTH_TOP_FINDINGS = 20
EPISODE_LABEL = re.compile(r"^S(\d{2,3})E(\d{2,3})$")


def _health_load_json(path: Path) -> dict:
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return obj if isinstance(obj, dict) else {}


def _health_airing_keys(root: Path) -> set[str]:
    """Work keys (``<year>/<path>`` and ``id:<work id>``) currently airing/upcoming."""
    doc = _health_load_json(root / "airing.json")
    keys: set[str] = set()
    for work in doc.get("works") or []:
        if not isinstance(work, dict):
            continue
        year = str(work.get("year") or "").strip()
        path = str(work.get("path") or "").strip("/")
        if path:
            keys.add(f"{year}/{path}")
        work_id = str(work.get("id") or "").strip()
        if work_id:
            keys.add(f"id:{work_id}")
    return keys


def _health_parse_aired(value) -> dt.date | None:
    text = str(value or "")
    for pattern in (TMDB_DATE, ISO_DATE):
        match = pattern.search(text)
        if not match:
            continue
        try:
            return dt.date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:
            continue
    return None


def _health_recently_aired(work: dict, today: dt.date) -> bool:
    """True when any episode/movie release date is within the airing window or future."""
    cutoff = today - dt.timedelta(days=HEALTH_AIRING_WINDOW_DAYS)
    for season in work.get("seasons") or []:
        if not isinstance(season, dict):
            continue
        for episode in season.get("episodes") or []:
            if not isinstance(episode, dict):
                continue
            aired = _health_parse_aired(episode.get("aired"))
            if aired is not None and aired >= cutoff:
                return True
    return False


def _health_source_count(path: Path) -> int:
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    if not isinstance(obj, dict) or not isinstance(obj.get("sources"), list):
        return 0
    return len(obj["sources"])


def _health_sources_nonempty(path: Path) -> bool:
    return _health_source_count(path) > 0


def _health_episode_label(name: str) -> str:
    match = EPISODE_SEASON.search(name)
    if not match:
        return ""
    return f"S{int(match.group(1)):02d}E{int(match.group(2)):02d}"


def metadata_quality_findings(root: Path) -> list[dict]:
    """Find likely untranslated NFO text and episode NFOs missing <episode>."""
    findings: list[dict] = []
    for path in sorted(root.glob("meta/[0-9][0-9][0-9][0-9]/**/*.nfo")):
        rel = path.relative_to(root).as_posix()
        try:
            fields = {node.tag.lower(): (node.text or "").strip()
                      for node in ET.parse(path).getroot().iter()}
        except (OSError, ET.ParseError):
            continue  # XML errors are reported by the structural checker.
        value = fields.get("title", "")
        if is_untranslated_title(value):
            findings.append({
                "key": f"{rel}::title",
                "path": rel,
                "kind": "untranslated_title",
                "value": value,
                "classification": title_script(value),
            })
        if EPISODE_SEASON.search(path.name) and not fields.get("episode"):
            findings.append({
                "key": f"{rel}::episode",
                "path": rel,
                "kind": "missing_episode",
                "value": "missing",
            })
    return findings


def load_metadata_quality_baseline(root: Path) -> dict[str, dict]:
    doc = _health_load_json(root / QUALITY_BASELINE_REL)
    findings = doc.get("findings")
    if not isinstance(findings, dict):
        return {}
    return {str(key): value for key, value in findings.items() if isinstance(value, dict)}


def metadata_quality_checks(root: Path, baseline: dict[str, dict] | None = None) -> dict:
    """Report new or changed quality findings while suppressing exact legacy entries."""
    if baseline is None:
        baseline = load_metadata_quality_baseline(root)
    findings = metadata_quality_findings(root)
    errors: list[str] = []
    known: collections.Counter = collections.Counter()
    known_by_year: collections.Counter = collections.Counter()
    for finding in findings:
        prior = baseline.get(finding["key"])
        digest = hashlib.sha256(finding["value"].encode("utf-8")).hexdigest()
        if isinstance(prior, dict) and prior.get("sha256") == digest:
            known[finding["kind"]] += 1
            year = finding["path"].split("/", 2)[1]
            known_by_year[(year, finding["kind"])] += 1
            continue
        reason = "baseline entry changed" if prior else "not registered in metadata-quality-baseline"
        errors.append(f"{finding['path']}: {finding['kind']} ({reason})")
    return {"errors": errors, "findings": findings, "known": known,
            "known_by_year": known_by_year}


def build_metadata_quality_baseline(root: Path, today: dt.date | None = None) -> dict:
    findings = metadata_quality_findings(root)
    entries = {}
    for finding in findings:
        entry = {"sha256": hashlib.sha256(finding["value"].encode("utf-8")).hexdigest()}
        if finding["kind"].startswith("untranslated_"):
            entry["classification"] = finding["classification"]
        entries[finding["key"]] = entry
    return {"schema": 1, "generated": (today or dt.date.today()).isoformat(),
            "default_disposition": "legacy_unreviewed",
            "classification_note": ("English/Japanese use script heuristics; intended original titles "
                                    "remain legacy_unreviewed until reviewed."),
            "findings": dict(sorted(entries.items()))}


def dump_metadata_quality_baseline(doc: dict) -> str:
    findings = doc.get("findings") if isinstance(doc.get("findings"), dict) else {}
    lines = ["{", '  "schema": 1,',
             f"  \"generated\": {json.dumps(doc.get('generated') or '')},",
             f"  \"default_disposition\": {json.dumps(doc.get('default_disposition') or 'legacy_unreviewed')},",
             f"  \"classification_note\": {json.dumps(doc.get('classification_note') or '')},",
             '  "findings": {']
    items = sorted(findings.items())
    for index, (key, value) in enumerate(items):
        comma = "," if index < len(items) - 1 else ""
        encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        lines.append(f"    {json.dumps(key, ensure_ascii=False)}: {encoded}{comma}")
    lines.extend(["  }", "}"])
    return "\n".join(lines) + "\n"


def _health_tv_seasons(work: dict, work_dir: Path) -> dict[str, dict]:
    """Expected episodes per season (catalog + files), missing labels, and source counts."""
    expected: dict[str, set[str]] = {}
    sourced: dict[tuple[str, str], int] = {}
    catalog_episode_total = 0
    first_season_number = 1
    for season in work.get("seasons") or []:
        if not isinstance(season, dict):
            continue
        try:
            season_number = int(season.get("season")
                                if season.get("season") is not None else 1)
        except (TypeError, ValueError):
            season_number = 1
        if season_number < 0:
            season_number = 1
        first_season_number = season_number
        season_name = f"Season {season_number:02d}"
        bucket = expected.setdefault(season_name, set())
        for episode in season.get("episodes") or []:
            if not isinstance(episode, dict):
                continue
            try:
                episode_number = int(episode.get("ep"))
            except (TypeError, ValueError):
                continue
            bucket.add(f"S{season_number:02d}E{episode_number:02d}")
            catalog_episode_total += 1
    if catalog_episode_total == 0:
        try:
            episode_count = int(work.get("episodes") or 0)
        except (TypeError, ValueError):
            episode_count = 0
        if episode_count > 0:
            season_name = f"Season {first_season_number:02d}"
            bucket = expected.setdefault(season_name, set())
            for episode_number in range(1, episode_count + 1):
                bucket.add(f"S{first_season_number:02d}E{episode_number:02d}")
    for path in sorted(work_dir.rglob("*")):
        if not path.is_file() or ".git" in path.parts:
            continue
        name = path.name
        if name in ("tvshow.nfo", "movie.nfo"):
            continue
        if name.endswith(".sources.json"):
            base = name[:-len(".sources.json")]
            sidecar = path
        elif name.endswith(".strm") or name.endswith(".nfo"):
            base = path.stem
            sidecar = path.with_name(base + ".sources.json")
        else:
            continue
        in_season_dir = bool(SEASON_DIR.fullmatch(path.parent.name))
        match = EPISODE_SEASON.search(name)
        label = _health_episode_label(name)
        if not label:
            if not in_season_dir:
                continue
            label = base
        if in_season_dir:
            season_name = path.parent.name
        elif match:
            season_name = f"Season {int(match.group(1)):02d}"
        else:
            season_name = "Season 01"
        expected.setdefault(season_name, set()).add(label)
        count = _health_source_count(sidecar)
        if count > 0:
            sourced[(season_name, label)] = count
    result: dict[str, dict] = {}
    for season_name, labels in expected.items():
        sourced_counts = {
            label: count for (season, label), count in sourced.items()
            if season == season_name
        }
        missing = sorted(labels - set(sourced_counts))
        result[season_name] = {
            "total": len(labels),
            "missing": missing,
            "sources": {
                label: sourced_counts[label]
                for label in labels if label in sourced_counts
            },
        }
    return result


def _health_format_number(value: float) -> str:
    number = float(value)
    return str(int(number)) if number.is_integer() else str(number)


def _health_outlier_finding(season: str, counts: dict[str, int]) -> dict | None:
    """Return a low-source outlier summary for one season, if any."""
    standard = {
        label: count for label, count in counts.items()
        if EPISODE_LABEL.fullmatch(label) and count > 0
    }
    if len(standard) < HEALTH_OUTLIER_MIN_EPISODES:
        return None
    median = statistics.median(standard.values())
    if median < HEALTH_OUTLIER_MIN_MEDIAN:
        return None
    threshold = max(1, int(median * HEALTH_OUTLIER_MEDIAN_RATIO))
    low = sorted(
        ((label, count) for label, count in standard.items() if count <= threshold),
        key=lambda item: tuple(int(part) for part in EPISODE_LABEL.fullmatch(item[0]).groups()),
    )
    if not low:
        return None
    median_text = _health_format_number(median)
    ratio_text = f"{int(HEALTH_OUTLIER_MEDIAN_RATIO * 100)}%"
    basis = (f"同季 {len(standard)} 集有来源，中位数 {median_text}，"
             f"阈值 <= {threshold}（中位数 × {ratio_text}，至少 1）")
    low_text = ", ".join(f"{label}({count})" for label, count in low)
    detail = (f"来源明显偏少 {season}: {low_text}"
              f"（{len(low)}/{len(standard)} 集）；{basis}")
    return {
        "season": season,
        "detail": detail,
        "outlier_episodes": [label for label, _ in low],
        "episode_sources": {label: count for label, count in low},
        "median_sources": int(median) if float(median).is_integer() else median,
        "source_threshold": threshold,
        "threshold_basis": basis,
    }


def _health_work_findings(year: str, rel: str, title: str, work: dict,
                          work_dir: Path, airing: bool) -> list[dict]:
    key = f"{year}/{rel}"
    findings: list[dict] = []
    is_movie = work.get("library") == "电影" or rel.startswith("电影/")
    if is_movie:
        entries = list(work_dir.iterdir())
        sources = [p for p in entries if p.name.endswith(".sources.json")]
        if not any(_health_sources_nonempty(p) for p in sources):
            findings.append({
                "key": key, "year": year, "path": rel, "title": title,
                "kind": HEALTH_MOVIE_SOURCES, "season": "", "airing": airing,
                "missing_episodes": [],
                "detail": "缺视频来源（无 .sources.json 或 sources 为空）",
            })
        if not any("-thumb." in p.name for p in entries):
            findings.append({
                "key": key, "year": year, "path": rel, "title": title,
                "kind": HEALTH_MOVIE_THUMB, "season": "", "airing": airing,
                "missing_episodes": [],
                "detail": "缺分集封面（无 -thumb.*）",
            })
        return findings

    for season, record in sorted(_health_tv_seasons(work, work_dir).items()):
        missing = record["missing"]
        total = record["total"]
        if missing:
            whole = total > 0 and len(missing) == total
            if whole:
                kind = HEALTH_TV_SEASON
                detail = (f"整季无来源 {season}（{len(missing)}/{total} 集无 .sources.json "
                          f"或 sources 为空）")
            else:
                kind = HEALTH_TV_EPISODE
                detail = (f"缺来源 {season}: {', '.join(missing)}"
                          f"（{len(missing)}/{total} 集）")
            findings.append({
                "key": key, "year": year, "path": rel, "title": title,
                "kind": kind, "season": season, "airing": airing,
                "missing_episodes": missing,
                "detail": detail,
            })
        outlier = _health_outlier_finding(season, record["sources"])
        if outlier:
            findings.append({
                "key": key, "year": year, "path": rel, "title": title,
                "kind": HEALTH_TV_OUTLIER, "season": season, "airing": airing,
                "missing_episodes": [],
                **outlier,
            })
    return findings


def metadata_health_findings(root: Path, today: dt.date | None = None) -> list[dict]:
    """Return every current movie/TV metadata health gap (year/work/missing)."""
    today = today or dt.date.today()
    airing_keys = _health_airing_keys(root)
    findings: list[dict] = []
    for year_dir in sorted(p for p in (root / "meta").glob("[0-9][0-9][0-9][0-9]")
                           if p.is_dir()):
        catalog = year_dir / "catalog.json.gz"
        if not catalog.is_file():
            continue
        try:
            data = json.loads(gzip.decompress(catalog.read_bytes()))
        except (OSError, ValueError):
            continue
        for work in data.get("works") or []:
            if not isinstance(work, dict):
                continue
            rel = str(work.get("path") or "").strip("/")
            if not rel:
                continue
            work_dir = year_dir / rel
            if not work_dir.is_dir():
                continue
            year = year_dir.name
            key = f"{year}/{rel}"
            work_id = str(work.get("id") or "").strip()
            airing = (key in airing_keys
                      or (work_id and f"id:{work_id}" in airing_keys)
                      or _health_recently_aired(work, today))
            findings.extend(_health_work_findings(
                year, rel, str(work.get("title") or ""), work, work_dir, bool(airing)))
    return findings


def _health_load_baseline(root: Path) -> dict:
    works = _health_load_json(root / HEALTH_BASELINE_REL).get("works")
    return works if isinstance(works, dict) else {}


def _health_load_allowlist(root: Path) -> dict[str, str]:
    works = _health_load_json(root / HEALTH_ALLOWLIST_REL).get("works")
    if not isinstance(works, dict):
        return {}
    return {str(k): str(v) for k, v in works.items() if isinstance(v, str) and v.strip()}


def _health_season_known(baseline_missing, current_missing: list[str]) -> bool:
    if not isinstance(baseline_missing, list):
        return False
    baseline_set = {str(item) for item in baseline_missing}
    current_set = {str(item) for item in current_missing}
    return current_set <= baseline_set


def _health_outlier_baseline_known(
    season_baseline, current_counts: dict[str, int],
) -> tuple[bool, dict[str, dict[str, int]]]:
    """Compare current low-source counts with baseline counts.

    Returns ``(known, worsened)``. A known season may only converge: every
    current low-source episode must be registered and its source count must not
    drop below the baseline count. Legacy label-list entries still suppress
    subsets but cannot detect count regressions.
    """
    if isinstance(season_baseline, dict):
        baseline_counts: dict[str, int] = {}
        for label, value in season_baseline.items():
            if isinstance(value, bool):
                continue
            try:
                baseline_counts[str(label)] = int(value)
            except (TypeError, ValueError):
                continue
        current = {str(label): int(count) for label, count in current_counts.items()}
        if not current or not set(current) <= set(baseline_counts):
            return False, {}
        worsened = {
            label: {"baseline": baseline_counts[label], "current": count}
            for label, count in current.items()
            if count < baseline_counts[label]
        }
        if worsened:
            return False, worsened
        return True, {}
    if isinstance(season_baseline, list):
        baseline_set = {str(item) for item in season_baseline}
        return set(current_counts) <= baseline_set, {}
    return False, {}


def _health_message(finding: dict) -> str:
    return f"meta/{finding['year']}/{finding['path']}: {finding['detail']}"


HEALTH_KIND_ORDER = (
    HEALTH_TV_SEASON, HEALTH_TV_EPISODE, HEALTH_TV_OUTLIER,
    HEALTH_MOVIE_SOURCES, HEALTH_MOVIE_THUMB,
)


def _health_finding_priority(finding: dict) -> tuple:
    kind = str(finding.get("kind") or "")
    rank = HEALTH_KIND_ORDER.index(kind) if kind in HEALTH_KIND_ORDER else len(
        HEALTH_KIND_ORDER)
    year = str(finding.get("year") or "")
    year_num = int(year) if year.isdigit() else 0
    return (rank, -year_num, str(finding.get("path") or ""),
            str(finding.get("season") or ""))


def metadata_health_backlog(findings: list[dict], top: int = 20) -> dict:
    """Summarise legacy gaps by category with whole-season gaps first."""
    counts = collections.Counter()
    works: set[str] = set()
    whole: list[dict] = []
    for finding in findings:
        kind = str(finding.get("kind") or "")
        counts[kind] += 1
        works.add(str(finding.get("key") or ""))
        if kind == HEALTH_TV_SEASON:
            whole.append(finding)
    whole.sort(key=lambda f: (
        -(int(f["year"]) if str(f.get("year") or "").isdigit() else 0),
        -len(f.get("missing_episodes") or []),
        str(f.get("path") or ""),
        str(f.get("season") or ""),
    ))
    by_year = collections.Counter(str(f.get("year") or "") for f in whole)
    return {
        "total": len(findings),
        "works": len(works),
        "counts": dict(counts),
        "whole_season_by_year": dict(sorted(by_year.items())),
        "top_whole_season": whole[:max(0, int(top))],
    }


def metadata_health_checks(root: Path, today: dt.date | None = None,
                           baseline: dict | None = None,
                           allowlist: dict[str, str] | None = None) -> dict:
    """Grade metadata health gaps against the checked-in baseline/allowlist.

    Unbaselined gaps are errors unless the work is still airing/upcoming or is
    explicitly allowlisted with a reason (then warnings). Baselined legacy gaps
    are suppressed from annotations and returned as known counts.
    """
    today = today or dt.date.today()
    if baseline is None:
        baseline = _health_load_baseline(root)
    if allowlist is None:
        allowlist = _health_load_allowlist(root)
    findings = metadata_health_findings(root, today)
    errors: list[str] = []
    warnings: list[str] = []
    known: collections.Counter = collections.Counter()
    known_by_year: collections.Counter = collections.Counter()
    for finding in findings:
        key = finding["key"]
        entry = baseline.get(key)
        if not isinstance(entry, dict):
            entry = {}
        if finding["kind"] in (HEALTH_MOVIE_SOURCES, HEALTH_MOVIE_THUMB):
            base_value = entry.get(finding["kind"])
            if base_value == "airing":
                is_known = bool(finding["airing"])
            else:
                is_known = base_value is True
        elif finding["kind"] == HEALTH_TV_OUTLIER:
            seasons = entry.get("low_source_seasons")
            season_baseline = seasons.get(finding["season"]) if isinstance(seasons, dict) else None
            is_known, worsened = _health_outlier_baseline_known(
                season_baseline, finding["episode_sources"])
            if worsened:
                finding["status"] = "error"
                finding["worsened_episodes"] = worsened
                detail = ", ".join(
                    f"{label}({worsened[label]['baseline']}->{worsened[label]['current']})"
                    for label in finding["outlier_episodes"] if label in worsened
                )
                errors.append(f"{_health_message(finding)}; 已知分集来源数下降: {detail}")
                continue
            airing_seasons = entry.get("low_source_airing_seasons")
            if is_known and isinstance(airing_seasons, list) and finding["season"] in airing_seasons:
                is_known = bool(finding["airing"])
        else:
            seasons = entry.get("seasons")
            season_baseline = seasons.get(finding["season"]) if isinstance(seasons, dict) else None
            is_known = _health_season_known(season_baseline, finding["missing_episodes"])
            airing_seasons = entry.get("airing_seasons")
            if is_known and isinstance(airing_seasons, list) and finding["season"] in airing_seasons:
                is_known = bool(finding["airing"])
        if is_known:
            finding["status"] = "known"
            known[finding["kind"]] += 1
            known_by_year[(finding["year"], finding["kind"])] += 1
            continue
        message = _health_message(finding)
        reason = allowlist.get(key) or allowlist.get("path:" + key)
        if reason:
            finding["status"] = "warning"
            warnings.append(f"{message}; allowlisted: {reason}")
        elif finding["airing"]:
            finding["status"] = "warning"
            warnings.append(f"{message}; 在播/未完结，暂不计为 error")
        else:
            finding["status"] = "error"
            errors.append(message)
    return {
        "errors": errors,
        "warnings": warnings,
        "findings": findings,
        "known": known,
        "known_by_year": known_by_year,
    }


def build_metadata_health_baseline(root: Path, today: dt.date | None = None,
                                   allowlist: dict[str, str] | None = None) -> dict:
    today = today or dt.date.today()
    if allowlist is None:
        allowlist = _health_load_allowlist(root)
    works: dict[str, dict] = {}
    for finding in metadata_health_findings(root, today):
        key = finding["key"]
        if allowlist.get(key) or allowlist.get("path:" + key):
            continue
        entry = works.setdefault(key, {})
        if finding["kind"] in (HEALTH_MOVIE_SOURCES, HEALTH_MOVIE_THUMB):
            entry[finding["kind"]] = "airing" if finding["airing"] else True
        elif finding["kind"] == HEALTH_TV_OUTLIER:
            entry.setdefault("low_source_seasons", {})[finding["season"]] = {
                label: finding["episode_sources"][label]
                for label in finding["outlier_episodes"]
            }
            if finding["airing"]:
                airing_seasons = entry.setdefault("low_source_airing_seasons", [])
                if finding["season"] not in airing_seasons:
                    airing_seasons.append(finding["season"])
                    airing_seasons.sort()
        else:
            entry.setdefault("seasons", {})[finding["season"]] = list(finding["missing_episodes"])
            if finding["airing"]:
                airing_seasons = entry.setdefault("airing_seasons", [])
                if finding["season"] not in airing_seasons:
                    airing_seasons.append(finding["season"])
                    airing_seasons.sort()
    return {"schema": 1, "generated": today.isoformat(), "works": dict(sorted(works.items()))}


def _health_issue_record(finding: dict) -> dict:
    record = {
        "status": finding.get("status") or "",
        "kind": finding["kind"],
        "year": finding["year"],
        "path": finding["path"],
        "title": finding["title"],
        "season": finding["season"],
        "airing": finding["airing"],
        "detail": finding["detail"],
    }
    if finding["kind"] == HEALTH_TV_OUTLIER:
        record["episodes"] = [
            {"episode": label, "sources": finding["episode_sources"][label]}
            for label in finding["outlier_episodes"]
        ]
        record["median_sources"] = finding["median_sources"]
        record["threshold"] = finding["source_threshold"]
        record["threshold_basis"] = finding["threshold_basis"]
        if finding.get("worsened_episodes"):
            record["worsened_episodes"] = finding["worsened_episodes"]
    else:
        record["missing_episodes"] = finding["missing_episodes"]
    return record


def _health_top_sort_key(finding: dict):
    status = finding.get("status")
    if status == "error":
        rank = 0
    elif status == "warning":
        rank = 1
    elif finding["kind"] == HEALTH_TV_OUTLIER:
        rank = 2
    else:
        rank = 3
    return (rank, finding["year"], finding["path"], finding["season"])


def dump_metadata_health_baseline(doc: dict) -> str:
    works = doc.get("works") if isinstance(doc.get("works"), dict) else {}
    items = sorted(works.items())
    lines = ["{", "  \"schema\": 1,",
             f"  \"generated\": {json.dumps(doc.get('generated') or '')},",
             "  \"works\": {"]
    for index, (key, value) in enumerate(items):
        comma = "," if index < len(items) - 1 else ""
        encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        lines.append(f"    {json.dumps(key, ensure_ascii=False)}: {encoded}{comma}")
    lines.extend(["  }", "}"])
    return "\n".join(lines) + "\n"


def _root_series_records(root: Path) -> tuple[list[dict], set[str]]:
    """Collect series records across annual submodules and their changed paths."""
    records: list[dict] = []
    changed_paths: set[str] = set()
    unresolved_changed_years: set[str] = set()
    changed_years = set()
    root_diff_outputs = []
    parent = subprocess.run(["git", "-C", str(root), "rev-parse", "--verify", "HEAD^"],
                            capture_output=True, text=True, check=False)
    commit_args = (("diff", "--name-only", "HEAD^", "HEAD", "--", "meta")
                   if parent.returncode == 0
                   else ("show", "--format=", "--name-only", "HEAD", "--", "meta"))
    for args in (commit_args, ("diff", "--name-only", "HEAD", "--", "meta")):
        result = subprocess.run(["git", "-C", str(root), *args],
                                capture_output=True, text=True, check=False)
        if result.returncode == 0:
            root_diff_outputs.extend(result.stdout.splitlines())
    for value in root_diff_outputs:
        parts = value.split("/")
        if len(parts) >= 2 and parts[0] == "meta" and re.fullmatch(r"\d{4}", parts[1]):
            changed_years.add(parts[1])
    for year_dir in sorted((root / "meta").glob("[0-9][0-9][0-9][0-9]")):
        catalog: dict[str, dict] = {}
        try:
            obj = json.loads(gzip.decompress((year_dir / "catalog.json.gz").read_bytes()))
            catalog = {str(w.get("path") or "").strip("/"): w
                       for w in obj.get("works", []) if isinstance(w, dict)}
        except (OSError, ValueError, AttributeError):
            pass
        year_name = year_dir.name
        for nfo in year_dir.rglob("tvshow.nfo"):
            try:
                tree = ET.parse(nfo)
            except (OSError, ET.ParseError):
                continue
            get = lambda tag: next(((n.text or "").strip() for n in tree.getroot().iter()
                                     if n.tag.lower() == tag), "")
            work_rel = nfo.parent.relative_to(year_dir).as_posix()
            work = catalog.get(work_rel, {})
            rel = nfo.relative_to(root).as_posix()
            records.append({
                "path": rel,
                "dir": nfo.parent,
                "series_id": get("series_id"),
                "series_title": get("series_title"),
                "season_number": get("season_number"),
                "season_label": get("season_label"),
                "title": get("title"),
                "catalog_season": work.get("season_number", ""),
                "tmdb_id": str(work.get("tmdb") or ""),
                "catalog_episode_dates": [
                    ep.get("aired")
                    for season in (work.get("seasons") or []) if isinstance(season, dict)
                    for ep in (season.get("episodes") or [])
                    if isinstance(ep, dict) and ep.get("aired")
                ],
            })

        # A parent checkout records a changed annual submodule as a gitlink.
        # Within a working tree, prefer individual modified/untracked files.
        if year_name not in changed_years:
            continue
        status = subprocess.run(
            ["git", "-C", str(year_dir), "-c", "core.quotepath=false", "status",
             "--porcelain", "-z", "--untracked-files=all"],
            capture_output=True, text=True, check=False)
        if status.returncode == 0:
            for line in status.stdout.split("\0"):
                if len(line) > 3:
                    changed_paths.add(f"meta/{year_name}/{line[3:]}")
        base = subprocess.run(
            ["git", "-C", str(root), "rev-parse", f"HEAD^:meta/{year_name}"],
            capture_output=True, text=True, check=False)
        current = subprocess.run(
            ["git", "-C", str(year_dir), "rev-parse", "HEAD"],
            capture_output=True, text=True, check=False)
        if base.returncode == 0 and current.returncode == 0:
            delta = subprocess.run(
                ["git", "-C", str(year_dir), "-c", "core.quotepath=false", "diff",
                 "--name-only", "-z",
                 base.stdout.strip(), current.stdout.strip()],
                capture_output=True, text=True, check=False)
            if delta.returncode == 0:
                changed_paths.update(f"meta/{year_name}/{path}"
                                     for path in delta.stdout.split("\0") if path)
            else:
                unresolved_changed_years.add(year_name)
        elif not changed_paths or not any(path.startswith(f"meta/{year_name}/") for path in changed_paths):
            # In shallow CI checkouts the old gitlink may be unavailable. Try
            # the submodule's own HEAD commit, then fail closed for that year.
            head_delta = subprocess.run(
                ["git", "-C", str(year_dir), "-c", "core.quotepath=false", "show",
                 "--format=", "--name-only", "-z", "HEAD"],
                capture_output=True, text=True, check=False)
            if head_delta.returncode == 0 and any(head_delta.stdout.split("\0")):
                changed_paths.update(f"meta/{year_name}/{path}"
                                     for path in head_delta.stdout.split("\0") if path)
            else:
                unresolved_changed_years.add(year_name)
    if unresolved_changed_years:
        changed_paths.update(rec["path"] for rec in records
                             if any(rec["path"].startswith(f"meta/{year}/")
                                    for year in unresolved_changed_years))
    return records, changed_paths


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("root", "meta", "media"), nargs="?", default="root")
    parser.add_argument("--changed-only", action="store_true")
    parser.add_argument("--health-report", action="store_true",
                        help="打印完整元数据健康度清单（含基线已知项与机器可读 issue 行）")
    parser.add_argument("--write-health-baseline", action="store_true",
                        help="按当前状态重写 provenance/metadata-health-baseline.json")
    parser.add_argument("--write-metadata-quality-baseline", action="store_true",
                        help="按当前状态登记标题和分集字段存量")
    args = parser.parse_args()
    root = Path.cwd()
    if args.mode == "root":
        candidates = [p for p in (root / "meta").glob("[0-9][0-9][0-9][0-9]") if p.is_dir()]
        failed = False
        legacy_errors = legacy_root_layout_errors(root)
        for error in legacy_errors:
            print(f"::error::{error}")
        failed |= bool(legacy_errors)
        quality_baseline = load_metadata_quality_baseline(root)
        for year in candidates:
            failed |= bool(Checks(year, quality_baseline, f"meta/{year.name}/")
                           .run("meta", args.changed_only))
        root_series = Checks(root, quality_baseline)
        root_series._changed_only = args.changed_only
        all_series_records, changed_series_paths = _root_series_records(root)
        root_series._changed_files = changed_series_paths
        root_series._check_series_id_groups(all_series_records)
        root_series._check_tmdb_seasons(all_series_records)
        for warning in root_series.warnings:
            print(f"::warning::{warning}")
        for error in root_series.errors:
            print(f"::error::{error}")
        failed |= bool(root_series.errors)
        for warning in western_year_gap_warnings(root):
            print(f"::warning::{warning}")
        for warning in season_coverage_warnings(root):
            print(f"::warning::{warning}")
        health_baseline = None
        if args.write_health_baseline:
            doc = build_metadata_health_baseline(root)
            target = root / HEALTH_BASELINE_REL
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(dump_metadata_health_baseline(doc), encoding="utf-8")
            health_baseline = doc["works"]
            print(f"metadata health: wrote {HEALTH_BASELINE_REL} ({len(doc['works'])} works)")
        if args.write_metadata_quality_baseline:
            doc = build_metadata_quality_baseline(root)
            target = root / QUALITY_BASELINE_REL
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(dump_metadata_quality_baseline(doc), encoding="utf-8")
            print(f"metadata quality: wrote {QUALITY_BASELINE_REL} ({len(doc['findings'])} findings)")
        if not args.write_metadata_quality_baseline:
            quality = metadata_quality_checks(root)
            for error in quality["errors"]:
                print(f"::error::{error}")
            failed |= bool(quality["errors"])
            known_total = sum(quality["known"].values())
            print(f"metadata quality: {len(quality['errors'])} error(s), "
                  f"{known_total} 项已知基线缺口，{len(quality['findings'])} 项当前缺口")
            for (year, kind), count in sorted(quality["known_by_year"].items()):
                print(f"metadata quality: meta/{year} 已知基线 {kind}: {count}")
        health = metadata_health_checks(root, baseline=health_baseline)
        for warning in health["warnings"]:
            print(f"::warning::{warning}")
        for error in health["errors"]:
            print(f"::error::{error}")
        failed |= bool(health["errors"])
        known_total = sum(health["known"].values())
        print(f"metadata health: {len(health['errors'])} error(s), "
              f"{len(health['warnings'])} warning(s), {known_total} 项已知基线缺口，"
              f"{len(health['findings'])} 项当前缺口")
        for (year, kind), count in sorted(health["known_by_year"].items()):
            print(f"metadata health: meta/{year} 已知基线 {kind}: {count}")
        top_findings = sorted(health["findings"], key=_health_top_sort_key)[:HEALTH_TOP_FINDINGS]
        for finding in top_findings:
            print(f"metadata health top: [{finding.get('status', '')}] "
                  f"{_health_message(finding)}")
        backlog = metadata_health_backlog(health["findings"])
        counts = backlog["counts"]
        print(f"metadata health: backlog total={backlog['total']} "
              f"works={backlog['works']} "
              f"whole_season_no_source={counts.get(HEALTH_TV_SEASON, 0)} "
              f"episode_gaps={counts.get(HEALTH_TV_EPISODE, 0)} "
              f"low_source_outliers={counts.get(HEALTH_TV_OUTLIER, 0)} "
              f"movie_no_source={counts.get(HEALTH_MOVIE_SOURCES, 0)} "
              f"movie_no_thumb={counts.get(HEALTH_MOVIE_THUMB, 0)}")
        print("metadata health: backlog whole-season by year: "
              + (", ".join(f"{year}={count}" for year, count in
                           backlog["whole_season_by_year"].items()) or "-"))
        for finding in backlog["top_whole_season"]:
            print(f"metadata health: backlog top whole-season: "
                  f"{_health_message(finding)}")
        if args.health_report:
            for finding in sorted(health["findings"], key=_health_finding_priority):
                print(f"metadata health finding: {_health_message(finding)}")
                print("metadata health issue: " + json.dumps(
                    _health_issue_record(finding), ensure_ascii=False, sort_keys=True))
        xiaoya = root / "xiaoya_matches.json"
        if xiaoya.exists():
            try:
                xiaoya_doc = json.loads(xiaoya.read_text(encoding="utf-8"))
            except Exception as exc:
                print(f"::error::xiaoya_matches.json: invalid JSON: {exc}")
                failed = True
            else:
                for error in xiaoya_match_errors(xiaoya_doc):
                    print(f"::error::{error}")
                    failed = True
        return int(failed)
    quality_baseline = None
    baseline_path = root / QUALITY_BASELINE_REL
    if baseline_path.is_file():
        quality_baseline = load_metadata_quality_baseline(root)
    return Checks(root, quality_baseline).run(args.mode, args.changed_only)


if __name__ == "__main__":
    sys.exit(main())
