#!/usr/bin/env bash
# Pack and push the generated Soong/Kati graph (out/) to GHCR so slice and
# resume jobs skip regenerating the Ninja graph.
set -euo pipefail

: "${CACHE_KEY:?CACHE_KEY is required}"
: "${CACHE_REPO:?CACHE_REPO is required}"
: "${GITHUB_WORKSPACE:?GITHUB_WORKSPACE is required}"

GRAPH_TAG="graph-${CACHE_KEY}"
TMP_DIR="${RUNNER_TEMP:-/tmp}/padgo-cache"
mkdir -p "$TMP_DIR"
archive="$TMP_DIR/${GRAPH_TAG}.tar.zst"

test -d out/soong
du -sh out || true
df -h . "$TMP_DIR"
echo "Packing out/ graph state into ${GRAPH_TAG}..."
tar \
  --format=posix \
  --exclude='*.lock' \
  --exclude='*.tmp' \
  --exclude='out/soong_ui.log*' \
  --exclude='out/verbose.log*' \
  --exclude='out/build.trace*' \
  -cf - out | zstd -T0 -1 -o "$archive"
ls -lh "$archive"

CACHE_PUSH=1 python3 "$GITHUB_WORKSPACE/scripts/ghcr_cache.py" push "$GRAPH_TAG" "$archive" \
  --annotation "io.padgo.kind=graph" \
  --annotation "io.padgo.key=${CACHE_KEY}"
rm -f "$archive"
