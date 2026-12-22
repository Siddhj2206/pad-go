#!/usr/bin/env bash
set -euo pipefail
export LC_ALL=C
cd "$(dirname "$0")/.."
mkdir -p local out/resources
commit=$(python3 -c 'import json; print(json.load(open("upstream.json"))["frameworks_base"]["commit"])')
sdk() {
  if [[ ! -s local/build37.zip ]]; then
    curl -fsSL --retry 3 https://dl.google.com/android/repository/build-tools_r37_linux.zip -o local/build37.zip
  fi
  echo "01af179347cbcd9c208b7f8171f7b21f6dd1d2f85bcd15e88caa51d5d7b86060  local/build37.zip" | sha256sum -c -
  unzip -p local/build37.zip android-37.0/aapt2 >local/resource-aapt2
  chmod +x local/resource-aapt2
}
bash scripts/monet.sh &
monet_pid=$!
sdk &
pid=$!
root=$PWD
mkdir -p local/resource-source
cd local/resource-source
if [[ ! -d .git ]]; then
  git init -q
  git remote add origin https://github.com/PixelOS-AOSP/android_frameworks_base.git
  git config remote.origin.promisor true
  git config remote.origin.partialclonefilter blob:none
fi
paths=(core/res/AndroidManifest.xml core/res/res packages/SystemUI/res core/res/remote_color_resources_res core/res/RemoteThemeColorsAndroidManifest.xml)
if ! git --no-lazy-fetch cat-file -e "$commit^{commit}" 2>/dev/null; then
  git fetch --depth=1 --no-tags --filter=blob:none origin "$commit"
fi
# Request all missing resource blobs in one batch, avoiding one round trip per file.
git ls-tree -r "$commit" -- "${paths[@]}" | awk '{print $3}' | sort -u |
  git --no-lazy-fetch cat-file --batch-check | awk '$2=="missing" {print $1}' >.git/resource-wants
if [[ -s .git/resource-wants ]]; then
  git fetch --no-tags --no-write-fetch-head --filter=blob:none --stdin origin <.git/resource-wants
fi
git --no-lazy-fetch checkout "$commit" -- "${paths[@]}"
wait "$pid"
tool=$root/local/resource-aapt2
out=$root/out/resources
"$tool" version
"$tool" compile --dir core/res/remote_color_resources_res -o "$out/remote.zip"
"$tool" link --manifest core/res/RemoteThemeColorsAndroidManifest.xml -o "$out/remote.apk" "$out/remote.zip"
unzip -p "$out/remote.apk" resources.arsc > "$out/remote_views_color_resources.arsc"
test -s "$out/remote_views_color_resources.arsc"
# Snapshot of the AOSP cp4a resource flags used by these two source trees.
flags=$(paste -sd, "$root/compat/resource-flags.txt")
for tree in core/res/res packages/SystemUI/res; do
  dest=$(mktemp -d "$out/flat.XXXXXXXX")
  find "$tree" -type f -print0 | sort -z | xargs -0 -P "${JOBS:-$(nproc)}" -n 64 "$tool" compile --feature-flags "$flags" --no-crunch -o "$dest"
  count=$(find "$dest" -name '*.flat' -type f -size +0c | wc -l)
  expected=$(git ls-tree -r "$commit" -- "$tree" | wc -l)
  echo "$tree compiled $count of $expected inputs"
  [[ "$count" == "$expected" && "$count" -gt 0 ]]
  du -sh "$dest"
  if [[ $tree == core/res/res ]]; then find "$dest" -name "*.flat" | sort >"$out/core.rsp"; fi
done
du -sh .git core packages
wait "$monet_pid"
mkdir -p "$out/generated/raw"
cp "$out/remote_views_color_resources.arsc" "$out/generated/raw/"
cp core/res/remote_color_resources_res/symbols.xml "$out/generated/values/"
"$tool" compile --dir "$out/generated" -o "$out/extra.zip"
"$tool" link --manifest core/res/AndroidManifest.xml --min-sdk-version 37 --target-sdk-version 37 \
  --no-auto-version --auto-add-overlay --enable-sparse-encoding --private-symbols com.android.internal \
  --feature-flags "$flags" -o "$out/framework-res.apk" "@$out/core.rsp" "$out/extra.zip"
cd "$root"
"$tool" compile --dir overlay/res -o "$out/overlay.zip"
"$tool" link --manifest overlay/AndroidManifest.xml -I "$out/framework-res.apk" -o "$out/display.apk" "$out/overlay.zip"
cd "$out"
for apk in framework-res.apk display.apk; do
  unzip -tq "$apk"
  "$tool" dump resources "$apk" | awk '$1=="resource" {print $3}' | sort -u >"$apk.names"
done
test "$(wc -l <display.apk.names)" -eq 5
comm -23 display.apk.names framework-res.apk.names >missing.txt
test ! -s missing.txt
sha256sum framework-res.apk display.apk | tee SHA256SUMS
du -h framework-res.apk
