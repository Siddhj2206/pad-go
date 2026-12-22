#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p local
if [[ ! -f local/android17.jar ]]; then
  curl -fsSL --retry 3 https://dl.google.com/android/repository/platform-37.2_r02.zip -o local/sdk17.zip
  echo "17af98ec1427a1fed9ea278184aba71e53b87eca103655602f9fc64ef11ea4d3  local/sdk17.zip" | sha256sum -c -
  unzip -p local/sdk17.zip '*/android.jar' >local/android17.jar
fi
echo "2507cf762abe2171a8cb3c289837fc71f2e66e598f396f1cc10bb7dc10020329  local/android17.jar" | sha256sum -c -
