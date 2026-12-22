#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p local/host/archives
cd local/host
# Gitiles archive timestamps vary. Check the extracted regular files on every run.
fetch() {
  local name=$1 url=$2 strip=$3 digest=$4 archive="archives/$1.tar.gz"
  if [[ ! -s "$archive" ]]; then
    curl -fsSL --retry 3 "$url" -o "$archive.tmp"
    mv "$archive.tmp" "$archive"
  fi
  mkdir "$name"
  (
    cd "$name"
    tar -xzf "../$archive" --strip-components="$strip"
    find . -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum -c <(echo "$digest  -")
  )
}
# external/selinux from android-17.0.0_r2
fetch selinux https://android.googlesource.com/platform/external/selinux/+archive/f43d51bda8d1d2e81b20af3d7cf0feb768d57d9f.tar.gz 0 \
  3d5bb1bb2b7740a7a3c9f6b3365f87853395d419e28ce5c3e42698e5cdab48ea &
pid=$!
commit=$(python3 -c 'import json; print(json.load(open("../../upstream.json"))["system_sepolicy"]["commit"])')
fetch policy "https://codeload.github.com/PixelOS-AOSP/android_system_sepolicy/tar.gz/$commit" 1 \
  fc260d22983c7644eaa77755321c2773946671488594e8460b26cfeeafa1e61e
wait "$pid"
