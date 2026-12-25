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

# Actions saves the pinned manifest before discarding Git objects. Reuse it
# for Lineage's installed manifest, preserving the upstream exclusion filter.
if [[ ${GITHUB_ACTIONS:-} == true ]]; then
    manifest_task=vendor/lineage/build/tasks/build-manifest_xml.mk
    grep -Fq 'REPO_TRACE=0 python3 .repo/repo/repo manifest -o - -r | grep -Ev' "$manifest_task"
    test -s "$RUNNER_TEMP/revisions.xml"
    cp "$RUNNER_TEMP/revisions.xml" device/padgo/padgo_x86_64/revisions.xml
    sed -i 's|REPO_TRACE=0 python3 \.repo/repo/repo manifest -o - -r|cat device/padgo/padgo_x86_64/revisions.xml|' "$manifest_task"
fi

# Face unlock is off in this product, but Kati checks every enabled app.
# ParanoidSense ships its four native dependencies for ARM64 only.
sense=packages/apps/ParanoidSense/Android.bp
grep -Fq 'name: "ParanoidSense",' "$sense"
sed -i '/^    name: "ParanoidSense",$/a\    enabled: false,' "$sense"
grep -A1 'name: "ParanoidSense",' "$sense" | grep -Fq 'enabled: false,'

# PixelOS gen_build_prop.py emits ro.custom.device from PRODUCT_DEVICE (emu64x),
# while vendor/custom/config/version.mk emits it from CUSTOM_BUILD (padgo_x86_64).
# Remove the duplicate property assignment when the two names differ.
version_mk=vendor/custom/config/version.mk
if [[ -f "$version_mk" ]] && grep -Fq 'ro.custom.device=$(CUSTOM_BUILD)' "$version_mk"; then
    sed -i '/ro\.custom\.device=\$(CUSTOM_BUILD)/d' "$version_mk"
fi

# Goldfish still requests four standalone packages absent from this manifest.
# Keep vulkan.ranchu and the GLES stack. Remove only exact package lines.
sed -i -E '/^[[:space:]]+(WallpaperPicker|LargeScreenSettingsProviderOverlay)[[:space:]]+\\$/d' \
    "$goldfish/product/tablet.mk"
sed -i -E '/^[[:space:]]+(libGoldfishProfiler|libvulkan_enc)[[:space:]]+\\$/d' \
    "$goldfish/product/generic.mk"

# TurboAdapter_NoBatt links to an ARM64-only power statistics provider.
# Drop the pair together without advertising Google Battery hardware.
gms=vendor/pixel/gms/products/gms.mk
grep -Fq '    libpowerstatshaldataprovider' "$gms"
sed -i '/^# Include TurboAdapter without Google Battery support$/,/^endif$/d' "$gms"
# The default adapter would otherwise return when NoBatt stops overriding it.
common=vendor/pixel/gms/common/common-vendor.mk
sed -i '/^    StorageManagerGoogle \\$/ { N; s/ \\\n    TurboAdapter$//; }' "$common"
if grep -Eq '^[[:space:]]+(TurboAdapter(_NoBatt)?|libpowerstatshaldataprovider)([[:space:]]|$)' "$gms" "$common"; then
    exit 1
fi
