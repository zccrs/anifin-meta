# 下载来源汇总格式（`download_sources.json`）

`builtin_meta/download_sources.json` 把所有内置作品的来源种子/磁力链接汇总到一个 JSON 文件中。
应用会优先从这里读取默认下载源，不再每次追番都去实时搜索来源。

## 顶层结构

```json
{
  "schema": 1,
  "generated_at": "2026-12-20T09:00:00+0800",
  "quality_policy": {
    "preference": [
      "clean_4k_restoration",
      "anime_10bit",
      "chinese_subtitles",
      "trusted_group",
      "resolution",
      "bitrate"
    ],
    "reject": ["CAM/TS/枪版/广告/水印", "VOSTFR-only"],
    "notes": "4K 修复/重制优先且需干净；动漫优先 10bit；中文字幕优先；可信字幕组优先；再按分辨率、码率/大小排序。"
  },
  "works": {
    "<work_id>": {
      "title": "和山田谈场Lv999的恋爱",
      "year": "2023",
      "tmdb": "208067",
      "path": "动漫/2023年-春季番/和山田谈场Lv999的恋爱 (2023) {tmdb-208067}",
      "seasons": {
        "1": {
          "episodes": {
            "1": {
              "default_index": 0,
              "sources": [
                {
                  "source": "mikan_cn",
                  "season": 1,
                  "release_title": "[喵萌奶茶屋] 和山田谈场Lv999的恋爱 - 01 [1080p][简日双语]",
                  "magnet": "magnet:?xt=urn:btih:...",
                  "torrent_url": "",
                  "torrent_b64": "",
                  "infohash": "40位十六进制或空",
                  "size": 123456789,
                  "pub": "2023-04-01T22:00:00",
                  "score": 660,
                  "quality": {
                    "resolution": "1080p",
                    "bit_depth": 10,
                    "video_codec": "HEVC",
                    "media": "WEB-DL",
                    "subtitles": "中文",
                    "group": "喵萌奶茶屋"
                  }
                }
              ]
            }
          }
        }
      },
      "batches": [
        {
          "source": "mikan_cn",
          "season": 1,
          "release_title": "[字幕组] 作品名 [01-12][BDRip 1080p]",
          "magnet": "",
          "torrent_url": "https://mikanime.tv/Download/...torrent",
          "torrent_b64": "",
          "infohash": "",
          "size": 0,
          "pub": "2023-06-30T00:00:00",
          "score": 750,
          "quality": {},
          "batch": true,
          "episode_range": [1, 12]
        }
      ]
    }
  }
}
```

## 字段说明

- `works.<work_id>.seasons.<season>.episodes.<ep>`：某一集的所有候选来源。
  - `sources`：按质量分从高到低排序，最多保留 3 个不同来源/发布标题的候选。
  - `default_index`：默认下载在 `sources` 中的下标（当前固定为 `0`，即质量最高者）。
- `works.<work_id>.batches`：合集/整季发布候选，最多 5 个；标记 `batch: true` 和 `episode_range`，不用于单集默认下载。
- 候选来源字段：
  - `source`：`mikan_cn` / `dmhy` / `acg_rip` / `nyaa` 等来源 id。
  - `release_title`：发布组原始标题。
  - `magnet`：磁力链接；能直接获得磁力时填写。
  - `torrent_url`：种子下载地址；Mikan/ACG 等只给种子链接时填写。
  - `torrent_b64`：可选，`.torrent` 文件内容的 Base64；应用解析时也可直接用它计算 infohash（Mikan 等无磁力源可预先把种子内联到此字段）。
  - `infohash`：已知的 40 位十六进制 infohash。
  - `size`：发布大小（字节），未知为 0。
  - `score`：按 `quality_policy` 计算的综合质量分。
  - `quality`：解析出的分辨率/位深/编码/介质/字幕/字幕组等标签。
- 若作品没有任何可用单集来源，则 `seasons` 为空对象，应用会自动回退到实时搜索来源。

## 默认下载规则

`tools/collect_download_sources.py` 按如下顺序计算质量分并选择默认来源：

1. 排除 CAM/TS/枪版/广告/水印、仅有 VOSTFR 的发布。
2. 4K/2160p 优先，4K 修复/重制额外加分；动漫 10bit 优先。
3. 中文字幕、双语优先；可信字幕组优先。
4. 其次 BDRip 高于 WEB-DL/WebRip，HEVC/x265 优先。
5. 同分时按发布大小（码率/体量）及来源顺序选择。

应用在追番检查时，若该作品存在本文件的默认来源，会直接使用 `sources[default_index]`；
如果该来源只有 `torrent_url`，会自动下载 `.torrent` 计算 infohash 后交给离线下载器。
