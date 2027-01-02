# Anifin metadata image.
#
# Build context: this repository with all year metadata submodules checked out.
#   git submodule update --init --recursive
#   python3 tools/prepare_meta_layers.py --src . --out build_meta
#   docker build -t ghcr.io/<owner>/anifin-meta:latest .
#
# Metadata is assembled into the same /app/builtin_meta layout the app already
# reads. Keep the final image to a single metadata layer: sysbox-runc (used by
# the LPK jellyfin service) fails to start containers whose overlay has too many
# layers (the previous one-COPY-per-year layout exceeded 64 layers).
ARG BASE_IMAGE=ghcr.io/anifin/anifin:code
FROM ${BASE_IMAGE} AS meta_layers

COPY build_meta/ /tmp/build_meta/
RUN set -eu; \
    mkdir -p /app/builtin_meta; \
    if [ -d /tmp/build_meta/base ]; then cp -a /tmp/build_meta/base/. /app/builtin_meta/; fi; \
    for y in /tmp/build_meta/[0-9]*; do \
      [ -d "$y" ] || continue; \
      for k in static sources danmaku; do \
        if [ -d "$y/$k" ]; then cp -a "$y/$k/." /app/builtin_meta/; fi; \
      done; \
    done; \
    rm -rf /tmp/build_meta

FROM ${BASE_IMAGE}
COPY --from=meta_layers /app/builtin_meta/ /app/builtin_meta/
