#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
out=$PWD/out/resources
rev=$(python3 -c 'import json; print(json.load(open("upstream.json"))["vendor_custom"]["commit"])')
for set in common tablet; do
  dir="$out/$set/res"
  mkdir -p "$dir/values"
  curl -fsSL --retry 3 "https://raw.githubusercontent.com/PixelOS-AOSP/android_vendor_custom/$rev/overlay/$set/frameworks/base/core/res/res/values/config.xml" -o "$dir/values/config.xml"
done
(cd "$out" && sha256sum -c <<'SUMS'
084170418e3f7c62b12d3d121bae0a33d11a85c967c19877211b35ccc1c55546  common/res/values/config.xml
e24ec426590b1b1c77fc350a362863eafd27d7c9d70450f01309d43503de2c61  tablet/res/values/config.xml
SUMS
)
for set in common tablet; do
  local/resource-aapt2 compile --dir "$out/$set/res" -o "$out/$set.zip"
done
local/resource-aapt2 link --manifest local/resource-source/core/res/AndroidManifest.xml \
  --min-sdk-version 37 --target-sdk-version 37 --no-auto-version --auto-add-overlay \
  --enable-sparse-encoding --private-symbols com.android.internal \
  --feature-flags "$(paste -sd, compat/resource-flags.txt)" -o "$out/tablet.apk" \
  "@$out/core.rsp" "$out/extra.zip" -R "$out/common.zip" -R "$out/tablet.zip" -R "$out/overlay.zip"
unzip -tq "$out/tablet.apk"
local/resource-aapt2 dump resources "$out/tablet.apk" | awk '$1=="resource" {print $3, $2}' >"$out/tablet.ids"
(cd "$out" && sha256sum tablet.apk tablet.ids | tee tablet.sha256)
