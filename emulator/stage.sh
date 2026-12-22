#!/usr/bin/env bash
# Run only inside a disposable Goldfish source checkout.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
goldfish=device/generic/goldfish
tasks=$goldfish/build/tasks.workaround/emu_img_zip.mk
board=$goldfish/board/emu64x/BoardConfig.mk
grep -Fq 'filter sdk_% gcar_%,' "$tasks"
test -f "$board"
mkdir -p device/padgo
mkdir device/padgo/padgo_x86_64
cp "$root"/emulator/product/*.mk device/padgo/padgo_x86_64/
cp -r "$root/overlay" device/padgo/padgo_x86_64/overlay
# PixelOS sets CUSTOM_BUILD only for custom_* products. Keep Goldfish packaging.
sed -i 's/filter sdk_% gcar_%,/filter sdk_% gcar_% custom_padgo_x86_64,/' "$tasks"
# The emulator product already provides the prebuilt Ranchu kernel and modules.
cat >>"$board" <<'BOARD'

ifeq ($(TARGET_PRODUCT),custom_padgo_x86_64)
TARGET_NO_KERNEL_OVERRIDE := true
endif
BOARD
