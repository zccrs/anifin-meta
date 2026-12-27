# 每集下载来源文件格式（`<剧集基名>.sources.json`）

下载来源不再放在单个全局汇总文件里，而是**每个剧集/每集一个 JSON 文件**，放在该作品的元数据目录中，
与 `.strm` / `.nfo` 同级（`Season NN/` 下）。

例如：

```text
动漫/2023年-春季番/和山田谈场Lv999的恋爱 (2023) {tmdb-208067}/Season 01/
├── 和山田谈场Lv999的恋爱 S01E12.nfo
├── 和山田谈场Lv999的恋爱 S01E12.strm
├── 和山田谈场Lv999的恋爱 S01E12-thumb.webp
└── 和山田谈场Lv999的恋爱 S01E12.sources.json
```

访问某集对应的 `.sources.json` 就能拿到该集的候选种子/磁力和默认下载来源。

## 单集文件结构

```json
{
  "schema": 1,
  "work_id": "8490d5b388e6",
  "title": "和山田谈场Lv999的恋爱",
  "year": "2023",
  "tmdb": "208067",
  "path": "动漫/2023年-春季番/和山田谈场Lv999的恋爱 (2023) {tmdb-208067}",
  "season": 1,
  "episode": 12,
  "default_index": 0,
  "sources": [
    {
      "source": "mikan_cn",
      "season": 1,
      "release_title": "[喵萌奶茶屋&LoliHouse] 与山田谈一场Lv999的恋爱 - 12 [WebRip 1080p HEVC-10bit AAC][简繁日内封字幕]",
      "magnet": "",
      "torrent_url": "https://mikanime.tv/Download/20230623/1e58f34547628f754b508d420e7a8feb11a19f44.torrent",
      "torrent_b64": "",
      "infohash": "",
      "size": 370440928,
      "pub": "2023-06-23T08:23:21.027",
      "score": 875,
      "quality": {
        "resolution": "1080p",
        "bit_depth": 10,
        "video_codec": "HEVC",
        "media": "WEB-DL",
        "subtitles": "中文",
        "group": "喵萌奶茶屋&LoliHouse"
      },
      "episode": 12
    }
  ]
}
```

## 字段说明

- `default_index`：默认下载在 `sources` 中的下标；`sources` 已按质量分从高到低排序，当前默认固定为 `0`。
- `sources`：每集最多保留 3 条不同来源/发布标题的高分候选。
- `source`：`mikan_cn` / `dmhy` / `acg_rip` / `nyaa` 等来源 id。
- `release_title`：发布组原始标题。
- `magnet`：磁力链接；能直接拿到磁力时填写。
- `torrent_url`：种子下载地址；Mikan/ACG 等只提供种子链接时填写。
- `torrent_b64`：可选，`.torrent` 文件内容的 Base64；应用解析时可直接用它计算 infohash。
  当前批量采集以磁力/种子 URL 为主，避免每个 JSON 文件嵌入种子后体积过大。
- `infohash`：已知的 40 位十六进制 infohash。
- `size`：发布大小（字节），未知为 0。
- `score`：按质量规则计算的综合分。
- `quality`：分辨率/位深/编码/介质/字幕/字幕组标签。

## 合集候选

作品目录根部可选有一个 `download_sources.batches.json`，保存整季/合集来源（不用于单集默认下载）：

```json
{
  "schema": 1,
  "work_id": "...",
  "title": "...",
  "path": "...",
  "batches": [
    {
      "source": "mikan_cn",
      "season": 1,
      "release_title": "[字幕组] 作品名 [01-12][BDRip 1080p]",
      "magnet": "",
      "torrent_url": "https://...",
      "torrent_b64": "",
      "infohash": "",
      "score": 750,
      "batch": true,
      "episode_range": [1, 12]
    }
  ]
}
```

## 默认下载规则

`tools/collect_download_sources.py` 按如下顺序计算质量分并选择默认来源：

1. 排除 CAM/TS/枪版/广告/水印、仅有 VOSTFR 的发布。
2. 4K/2160p 优先，4K 修复/重制额外加分；动漫 10bit 优先。
3. 中文字幕、双语优先；可信字幕组优先。
4. 其次 BDRip 高于 WEB-DL/WebRip，HEVC/x265 优先。
5. 同分时按发布大小（码率/体量）及来源顺序选择。

应用在追番检查时，会先在作品元数据目录里读取每集 `.sources.json` 的默认来源；
如果该来源只有 `torrent_url`，会自动下载 `.torrent` 计算 infohash 后交给离线下载器。
没有对应 `.sources.json` 时才回退到实时搜索来源站点。
