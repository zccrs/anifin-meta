# Anifin metadata image.
#
# Build context: this repository with all year metadata submodules checked out.
#   git submodule update --init --recursive
#   python3 tools/prepare_meta_layers.py --src . --out build_meta
#   docker build -t ghcr.io/<owner>/anifin:meta-latest .
#
# Each year has three layers (static / sources / danmaku). Image binaries are not
# included; only text metadata and *.anifin-stat sidecars are copied.
ARG BASE_IMAGE=ghcr.io/anifin/anifin:code
FROM ${BASE_IMAGE}

# Layered metadata is assembled into the same /app/builtin_meta layout the app
# already reads.
COPY build_meta/base/ /app/builtin_meta/
COPY build_meta/2010/static/ /app/builtin_meta/
COPY build_meta/2010/sources/ /app/builtin_meta/
COPY build_meta/2010/danmaku/ /app/builtin_meta/
COPY build_meta/2011/static/ /app/builtin_meta/
COPY build_meta/2011/sources/ /app/builtin_meta/
COPY build_meta/2011/danmaku/ /app/builtin_meta/
COPY build_meta/2012/static/ /app/builtin_meta/
COPY build_meta/2012/sources/ /app/builtin_meta/
COPY build_meta/2012/danmaku/ /app/builtin_meta/
COPY build_meta/2013/static/ /app/builtin_meta/
COPY build_meta/2013/sources/ /app/builtin_meta/
COPY build_meta/2013/danmaku/ /app/builtin_meta/
COPY build_meta/2014/static/ /app/builtin_meta/
COPY build_meta/2014/sources/ /app/builtin_meta/
COPY build_meta/2014/danmaku/ /app/builtin_meta/
COPY build_meta/2015/static/ /app/builtin_meta/
COPY build_meta/2015/sources/ /app/builtin_meta/
COPY build_meta/2015/danmaku/ /app/builtin_meta/
COPY build_meta/2016/static/ /app/builtin_meta/
COPY build_meta/2016/sources/ /app/builtin_meta/
COPY build_meta/2016/danmaku/ /app/builtin_meta/
COPY build_meta/2017/static/ /app/builtin_meta/
COPY build_meta/2017/sources/ /app/builtin_meta/
COPY build_meta/2017/danmaku/ /app/builtin_meta/
COPY build_meta/2018/static/ /app/builtin_meta/
COPY build_meta/2018/sources/ /app/builtin_meta/
COPY build_meta/2018/danmaku/ /app/builtin_meta/
COPY build_meta/2019/static/ /app/builtin_meta/
COPY build_meta/2019/sources/ /app/builtin_meta/
COPY build_meta/2019/danmaku/ /app/builtin_meta/
COPY build_meta/2020/static/ /app/builtin_meta/
COPY build_meta/2020/sources/ /app/builtin_meta/
COPY build_meta/2020/danmaku/ /app/builtin_meta/
COPY build_meta/2021/static/ /app/builtin_meta/
COPY build_meta/2021/sources/ /app/builtin_meta/
COPY build_meta/2021/danmaku/ /app/builtin_meta/
COPY build_meta/2022/static/ /app/builtin_meta/
COPY build_meta/2022/sources/ /app/builtin_meta/
COPY build_meta/2022/danmaku/ /app/builtin_meta/
COPY build_meta/2023/static/ /app/builtin_meta/
COPY build_meta/2023/sources/ /app/builtin_meta/
COPY build_meta/2023/danmaku/ /app/builtin_meta/
COPY build_meta/2024/static/ /app/builtin_meta/
COPY build_meta/2024/sources/ /app/builtin_meta/
COPY build_meta/2024/danmaku/ /app/builtin_meta/
COPY build_meta/2025/static/ /app/builtin_meta/
COPY build_meta/2025/sources/ /app/builtin_meta/
COPY build_meta/2025/danmaku/ /app/builtin_meta/
COPY build_meta/2026/static/ /app/builtin_meta/
COPY build_meta/2026/sources/ /app/builtin_meta/
COPY build_meta/2026/danmaku/ /app/builtin_meta/
COPY build_meta/2027/static/ /app/builtin_meta/
COPY build_meta/2027/sources/ /app/builtin_meta/
COPY build_meta/2027/danmaku/ /app/builtin_meta/
