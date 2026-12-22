#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p out local
if [[ ! -x local/aapt2 ]]; then
  curl -fsSL https://dl.google.com/dl/android/maven2/com/android/tools/build/aapt2/8.7.3-12006047/aapt2-8.7.3-12006047-linux.jar -o local/aapt.jar
  echo "028916a040b58f34c9c89984e1bc48f8da6581662014f2b66391860def8b9c36  local/aapt.jar" | sha256sum -c -
  unzip -op local/aapt.jar aapt2 >local/aapt2
  chmod +x local/aapt2
fi
local/aapt2 compile --dir overlay/res -o out/resources.zip
local/aapt2 link --manifest overlay/AndroidManifest.xml -I "${1:-local/android17.jar}" -o out/PadGoDisplayOverlay.apk out/resources.zip
local/aapt2 dump resources out/PadGoDisplayOverlay.apk >out/resources.txt
unzip -tq out/PadGoDisplayOverlay.apk
