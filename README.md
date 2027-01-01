# anifin-meta

Anifin（追番盒）内置媒体元数据仓库，与代码仓库 `zccrs/anifin` 分开存放。

> 默认分支 `master` 是拆分后的总入口仓库。旧的完整元数据仓库保留在 `legacy-full` 分支，供当前应用子模块兼容使用；拆分后的元数据在 `anifin-meta-YYYY` / `anifin-media-YYYY`。旧的自动同步工作流也留在 `legacy-full`，待按年度仓库适配后再迁回。

代码仓库以 git submodule 引用本仓库到 `builtin_meta/`：

```bash
git clone --recurse-submodules https://github.com/zccrs/anifin.git
# 或已克隆代码仓库后：
git -C anifin submodule update --init --depth 1 builtin_meta
```

旧 `legacy-full` 分支保留完整旧布局：`catalog.json.gz`、`动漫/` 等 NFO、海报 WebP、分集剧照。拆分后的默认分支由年份 meta 子模块及其 media 子模块组成，不再维护 `manifest.json`；根目录只保留公共索引、`automation/`、`tools/` 与 `meta/<year>` 子模块，不再保留顶层 `动漫/`、`电影/`、`电视剧/` 目录（否则会让人误以为元数据为空，实际数据在各年度仓库）。

## 元数据镜像打包

元数据镜像在本仓库构建，`anifin` 仓库只放应用代码和应用镜像：

```bash
git submodule update --init --recursive
python3 tools/prepare_meta_layers.py --src . --out build_meta
docker build -t ghcr.io/zccrs/anifin-meta:latest .
```

- `build_meta/base/`：全局索引、合并后的 `catalog.json.gz`、common 的 `.anifin-stat`
- `build_meta/<year>/static/`：该年文本元数据 + `.anifin-stat`
- `build_meta/<year>/sources/`：`*.sources.json`
- `build_meta/<year>/danmaku/`：`*.danmaku.json`
- 每年 3 层，Dockerfile 只按后缀过滤，不读取 `.anifin-stat` 内容
- 镜像不包含图片二进制，图片由 `anifin-media-<year>` 按需提供

## 仓库结构（拆分后）

- `zccrs/anifin-meta`：元数据总入口、打包脚本、年度 meta 仓库 submodule 引用
- `zccrs/anifin-meta-YYYY`：按年份存放文本元数据（NFO、catalog、sources、danmaku、`.anifin-stat`）
- `zccrs/anifin-media-YYYY`：按年份存放图片文件
- `zccrs/anifin-meta-common` / `zccrs/anifin-media-common`：公共声优头像等不按年份拆分的数据

每个图片文件在年度元数据仓库中有同名侧车文件：

```text
动漫/.../poster.webp.anifin-stat
```

内容是 JSON，记录真实图片的 `size`、`mtime`、`mode`、`sha256`、`content_type` 和相对于图片仓库根目录的 `path`。
不写入仓库 owner、仓库名或 commit，FUSE 运行时根据根仓库及年度 meta 仓库的 submodule gitlink 与同步状态动态拼 raw URL。
构建元数据镜像时只按 `.anifin-stat` 后缀过滤，不解析文件内容。

## 自动元数据同步

定时任务每两小时从 Bangumi 增量同步季度作品和分集。配置 AI 翻译及手动运行方法见 [Metadata collaboration](automation/README.md)。

CI 检查范围、fail/warning 规则和新年份仓库 bootstrap 流程见 [Metadata CI and annual repository bootstrap](docs/ci-and-year-bootstrap.md)。

## 许可

本仓库采用 REUSE 规范按文件/文件组声明许可，详见 `REUSE.toml`、`LICENSES/` 和 `NOTICE.md`：

- 原创整理/结构/翻译：CC-BY-NC-SA-4.0
- Bangumi 用户贡献内容：CC-BY-SA-3.0（https://bgm.tv/about/copyright）
- TMDB：TMDB API Terms of Use（非官方，不获 TMDB 背书；需展示归属声明）
- AniList：AniList API Terms of Use（非商业；不得批量存储/囤积）
- Bilibili：哔哩哔哩用户使用协议（非商业；知识产权归 Bilibili/权利方）
- 小雅 Emby / 本地媒体库及其他第三方图片/文本：未发布开源许可，所有权利归原权利方（personal use only）

第三方内容**不会**因为本仓库的 CC 声明而被再许可；具体以 `NOTICE.md` 与 `LICENSES/LicenseRef-*.txt` 为准。
