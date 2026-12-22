#!/usr/bin/env bash
# Run from a clean checkout with the previously verified stock directory in local/stock.
set -euo pipefail
cd "$(dirname "$0")/.."
(cd local/stock && sha256sum -c SHA256SUMS)
mkdir -p local/tree
for p in vendor odm my_product system system_ext product; do
  local/stock/tools/usr/bin/fsck.erofs --extract="local/tree/$p" "local/stock/images/$p.img"
done
for p in vendor_dlkm odm_dlkm; do
  mkdir "local/tree/$p"
  debugfs -R "rdump / local/tree/$p" "local/stock/images/$p.img" 2>"local/$p.log"
  # Non-root extraction cannot preserve ownership. File hashes are checked separately.
done
