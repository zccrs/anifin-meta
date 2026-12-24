# NOTICE / 来源与授权说明

本仓库（`zccrs/anifin-meta`）是 Anifin 应用的**内置元数据**仓库，与代码仓库
`zccrs/anifin` 分开管理。仓库采用 REUSE 方式按文件/文件组声明许可（见
`REUSE.toml` 与 `LICENSES/`）。

## 本仓库原创部分

- `catalog.json.gz` 的目录结构、清洗整理与原创中文翻译；
- `translation_cache.json` 等整理/缓存脚本产物；
- 本说明与 README 等文档。

这些原创贡献按 **CC BY-NC-SA 4.0**（署名—非商业性使用—相同方式共享）提供，
除非具体文件另有标注。注意：本仓库不因此对任何第三方素材授予额外许可。

## 第三方来源及其授权（已核对公开条款）

| 来源 | 用途 | 授权/条款要点 |
|---|---|---|
| **TMDB / TMDb**（The Movie Database） | `*-tmdb.webp`、`tmdb_ids.json`、`tmdb_pages.jsonl`、`catalog.json.gz` 中的 TMDB 字段/图片与整部评分（评分来源见 `provenance/tmdb_ratings.json`） | 适用 TMDB API Terms of Use（https://www.themoviedb.org/terms-of-use）。必须展示「This product uses the TMDB API but is not endorsed or certified by TMDB.」商业用途需 TMDB 书面协议；内容/图片版权归 TMDB 及其许可方，**不由本仓库再许可**。详见 `LICENSES/LicenseRef-TMDB-API-Terms.txt`。 |
| **Bangumi 番组计划** | `catalog.json.gz` 中部分条目/评分/简介（用户贡献内容） | 条目信息（含封面、内容介绍、章节信息等）由用户提供，遵循 **CC BY-SA 3.0**（https://bgm.tv/about/copyright）；已有版权作品按 fair use 标注。开发商使用还须遵守 Bangumi 开发者平台协议；图片/第三方作品不当然属于 CC 内容。 |
| **Bangumi 番组计划（角色/声优）** | `cast/*.webp`、各作品 `cast.json`（角色与声优对应、声优头像） | 角色/声优关联数据由用户贡献，遵循 **CC BY-SA 3.0**（https://bgm.tv/about/copyright）；声优头像等图片版权归 Bangumi 及原权利方，不由本仓库再许可。图片仅作个人非商业媒体库展示缓存。`source=tmdb` 的 `cast.json` 与 `cast/*-tmdb.webp` 来自 TMDB aggregate_credits，适用上方 **TMDB API Terms of Use**；`source=anilist` 的 `cast.json` 与 `cast/*-anilist.webp` 来自 AniList `characters.voiceActors`（配音演员与头像），适用上方 **AniList API Terms of Use**，来源见 `provenance/anilist_cast.json`。 |
| **AniList / TMDB 横幅与背景图** | `**/fanart.jpg`（AniList `images.banner` 与 TMDB `backdrop_path` 原始图） | 分别适用上方 **AniList API Terms of Use** 与 **TMDB API Terms of Use**；来源分布见 `provenance/tmdb_fanart.json`（TMDB）与 `provenance/media_index_fanart.json`（按已绑定 Bangumi subject 经 media-index id-map 映射的 AniList 横幅），其余为 AniList 横幅。图片版权归各权利方所有，不由本仓库再许可。 |
| **TMDB 分集剧照** | 部分 `**/*-thumb.webp`（TMDB 分集 `still_path`，w1280 转 WebP） | 适用上方 **TMDB API Terms of Use**；来源见 `provenance/tmdb_episode_thumbs.json`（其余分集剧照为本地媒体库/小雅等来源）。图片版权归 TMDB 及各权利方所有，不由本仓库再许可。 |
| **AniList** | `catalog.json.gz` 中部分条目/评分/简介 | 适用 AniList API Terms of Use（https://docs.anilist.co/guide/terms-of-use）：非商业免费（商业月收入超 150 美元需授权）；禁止把 API 当备份/数据存储或批量囤积数据；使用 AniList/AniChart 名称需标 UNOFFICIAL。**不再许可**。详见 `LICENSES/LicenseRef-AniList-API-Terms.txt`。 |
| **哔哩哔哩 Bilibili** | `*-bili.webp`、`bili_matches.json` 中的封面/标题数据 | 哔哩哔哩弹幕网用户使用协议（https://www.bilibili.com/protocal/licence.html）：服务/内容仅供非商业性使用，商业用途需书面同意；内容及知识产权归哔哩哔哩及/或权利方所有；未经许可不得抓取/复制/传播。详见 `LICENSES/LicenseRef-Bilibili-User-Agreement.txt`。 |
| **小雅 Emby / 本地媒体库** | `*-xy.webp`、其他本地来源海报/剧照/NFO | 截至 2026-12-19 未找到公开发布的开源授权；内容来自第三方媒体元数据，版权归原权利方。仅作个人非商业媒体库缓存，不授予再分发/商业使用权。详见 `LICENSES/LicenseRef-Xiaoya-Emby-Content.txt`。 |
| **open-ani/bangumi-tmdb** | `bangumi_tmdb.json`（TMDB→Bangumi 条目/分集映射索引，按 `tools/import_bangumi_tmdb.py` 投影）| 数据按 **CC BY 4.0**（https://creativecommons.org/licenses/by/4.0/，见 `LICENSES/CC-BY-4.0.txt`），来源 https://github.com/open-ani/bangumi-tmdb （其中 Bangumi 标识/标题来自 Bangumi Archive，CC BY-SA）；仅保留 ID/季集映射事实，署名见 REUSE 与本节。 |
| **其他第三方素材** | 其他未标明来源的海报、剧照、NFO 文本 | 版权归各自权利方所有，**All rights reserved**；本仓库不授予开源许可，仅用于个人非商业媒体库展示。详见 `LICENSES/LicenseRef-ThirdParty-Content-AllRightsReserved.txt`。 |

## 重要说明

- 本仓库**没有**把第三方图片/简介/元数据 relicensed 成 CC0、MIT 或 CC BY-NC-SA；
  REUSE 标注中对混合文件使用 SPDX `AND` 表达（例如
  `CC-BY-NC-SA-4.0 AND LicenseRef-TMDB-API-Terms`），表示这些条款/限制同时适用。
- 若你是权利人或认为某文件侵犯了你的权利，请通过仓库 issue/联系作者，我们会移除相关文件。
- 本说明不是法律意见；使用前请以各来源最新官方条款为准。
- 本仓库为个人、非商业的媒体库工具数据缓存，与 TMDB、Bangumi、AniList、Bilibili、Xiaoya Emby 无隶属或背书关系。
