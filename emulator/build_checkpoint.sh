#!/usr/bin/env bash
# Time-budgeted Android build step with incremental GHCR checkpointing and
# optional Mercury-style parallel slice support.
#
# Usage:
#   # Sequential checkpoint mode (default):
#   CACHE_KEY=<key> TARGET=emu_img_zip BUDGET_MINUTES=285 JOBS=4 \
#     bash emulator/build_checkpoint.sh
#
#   # Parallel slice mode (race-free per-slice GHCR tag, never touches index):
#   CACHE_KEY=<key> SLICE_MODE=1 SLICE_NAME=apexes BUDGET_MINUTES=240 JOBS=4 \
#     bash emulator/build_checkpoint.sh
#
#   # Final assembly restoring any completed parallel slices:
#   CACHE_KEY=<key> RESTORE_SLICES=1 TARGET=emu_img_zip \
#     bash emulator/build_checkpoint.sh
#
# Outputs (when GITHUB_OUTPUT is set):
#   timed_out=true|false
#   checkpoint_tag=<tag>  (only when a pack was pushed)
set -euo pipefail

: "${CACHE_KEY:?CACHE_KEY is required}"
: "${CACHE_REPO:?CACHE_REPO is required}"
: "${GITHUB_WORKSPACE:?GITHUB_WORKSPACE is required}"

TARGET="${TARGET:-}"
BUDGET_MINUTES="${BUDGET_MINUTES:-285}"
JOBS="${JOBS:-4}"
CACHE_PUSH="${CACHE_PUSH:-0}"
SLICE_NAME="${SLICE_NAME:-full}"
SLICE_MODE="${SLICE_MODE:-0}"
RESTORE_SLICES="${RESTORE_SLICES:-0}"
SLICE_NAMES="${SLICE_NAMES:-apexes native framework apps}"
INDEX_TAG="index-${CACHE_KEY}"
GRAPH_TAG="graph-${CACHE_KEY}"
TMP_DIR="${RUNNER_TEMP:-/tmp}/padgo-cache"
mkdir -p "$TMP_DIR"

if [[ -z "$TARGET" && "$SLICE_MODE" != "1" ]]; then
  TARGET="emu_img_zip"
fi

cache_cli() {
  python3 "$GITHUB_WORKSPACE/scripts/ghcr_cache.py" "$@"
}

# Restores a cached zstd tarball into the current workspace, touching extracted
# files (-m) so Ninja/Siso treats cached outputs as strictly newer than the
# freshly synced source checkout.
restore_pack() {
  local tag="$1"
  local archive="$TMP_DIR/${tag}.tar.zst"
  echo "::group::Restore cache pack ${tag}"
  cache_cli pull "$tag" "$archive"
  tar -m --use-compress-program="zstd -d -T0" -xf "$archive"
  rm -f "$archive"
  echo "::endgroup::"
}

push_delta_pack() {
  local tag="$1"
  local kind="$2"
  local update_index="$3"
  local raw_list="$TMP_DIR/new-files-raw.nul"
  local list_file="$TMP_DIR/new-files.nul"

  # Capture only files and symlinks built during this run.
  find out \( -type f -o -type l \) -newer "$marker" \
    ! -name '*.lock' \
    ! -name '*.tmp' \
    ! -name 'soong_ui.log*' \
    ! -name 'verbose.log*' \
    ! -name 'build.trace*' \
    ! -path 'out/.ninja_log' \
    ! -path 'out/.ninja_deps' \
    ! -path 'out/.ninja_log.slice-*' \
    ! -path 'out/soong/.ninja_log' \
    ! -path 'out/soong/.ninja_deps' \
    -print0 > "$raw_list"

  local output_count
  output_count=$(tr -cd '\0' < "$raw_list" | wc -c)
  if [[ "$output_count" -eq 0 ]]; then
    echo "No new output files produced; nothing to push."
    rm -f "$raw_list"
    return 0
  fi

  local slice_log=""
  if [[ "$kind" == "slice" ]]; then
    # Never overwrite base/other slices' .ninja_log or .ninja_deps on extract.
    if [[ -f out/.ninja_log ]]; then
      slice_log="out/.ninja_log.slice-${SLICE_NAME}"
      cp out/.ninja_log "$slice_log"
      printf '%s\0' "$slice_log" >> "$raw_list"
    fi
  else
    for meta in out/.ninja_log out/.ninja_deps out/soong/.ninja_log out/soong/.ninja_deps; do
      if [[ -f "$meta" ]]; then
        printf '%s\0' "$meta" >> "$raw_list"
      fi
    done
  fi
  sort -zu "$raw_list" > "$list_file"
  rm -f "$raw_list"

  local file_count
  file_count=$(tr -cd '\0' < "$list_file" | wc -c)

  local archive="$TMP_DIR/${tag}.tar.zst"
  echo "Packing ${file_count} new/updated output file(s) into ${tag}..."
  df -h . "$TMP_DIR"
  tar --null --files-from="$list_file" -cf - | zstd -T0 -1 -o "$archive"
  ls -lh "$archive"
  cache_cli push "$tag" "$archive" \
    --annotation "io.padgo.kind=${kind}" \
    --annotation "io.padgo.slice=${SLICE_NAME}" \
    --annotation "io.padgo.files=${file_count}"
  rm -f "$archive" "$list_file" ${slice_log:+"$slice_log"}
  if [[ "$update_index" == "1" ]]; then
    cache_cli append-index "$INDEX_TAG" "$tag"
  fi
  if [[ -n "${GITHUB_OUTPUT:-}" ]]; then
    echo "checkpoint_tag=${tag}" >> "$GITHUB_OUTPUT"
  fi
}

if [[ "${RESTORE_CACHE:-1}" == "1" ]]; then
  restore_pack "$GRAPH_TAG"
  index_json="$TMP_DIR/${INDEX_TAG}.json"
  cache_cli get-index "$INDEX_TAG" "$index_json"
  mapfile -t packs < <(python3 - "$index_json" <<'PY'
import json, sys
from pathlib import Path
data = json.loads(Path(sys.argv[1]).read_text())
for tag in data.get("packs", []):
    print(tag)
PY
)
  for pack in "${packs[@]}"; do
    [[ -n "$pack" ]] || continue
    restore_pack "$pack"
  done
  restored_slices=0
  if [[ "$RESTORE_SLICES" == "1" ]]; then
    read -ra slice_list <<< "$SLICE_NAMES"
    for sname in "${slice_list[@]}"; do
      stag="slice-${CACHE_KEY}-${sname}"
      if cache_cli exists "$stag"; then
        restore_pack "$stag"
        restored_slices=$((restored_slices + 1))
      fi
    done
    shopt -s nullglob
    slice_logs=(out/.ninja_log.slice-*)
    shopt -u nullglob
    if [[ ${#slice_logs[@]} -gt 0 ]]; then
      python3 "$GITHUB_WORKSPACE/emulator/plan_slices.py" \
        --merge-ninja-logs out/.ninja_log "${slice_logs[@]}"
      rm -f "${slice_logs[@]}"
    fi
  fi
  echo "Restored graph + ${#packs[@]} checkpoint pack(s) + ${restored_slices} slice pack(s)."
fi

ninja_bin="prebuilts/build-tools/linux-x86/bin/ninja"
combined="out/combined-custom_padgo_x86_64.ninja"
kati_env="out/env-custom_padgo_x86_64.sh"

# In parallel slice mode, derive real existing targets directly from the graph.
if [[ "$SLICE_MODE" == "1" && -z "$TARGET" ]]; then
  test -x "$ninja_bin" && test -f "$combined"
  targets_list="$TMP_DIR/ninja-targets.txt"
  "$ninja_bin" -f "$combined" -t targets > "$targets_list"
  TARGET=$(python3 "$GITHUB_WORKSPACE/emulator/plan_slices.py" "$targets_list" --slice "$SLICE_NAME")
  rm -f "$targets_list"
  if [[ -z "$TARGET" ]]; then
    echo "No matching graph targets for slice '${SLICE_NAME}'; skipping."
    if [[ -n "${GITHUB_OUTPUT:-}" ]]; then
      echo "timed_out=false" >> "$GITHUB_OUTPUT"
    fi
    exit 0
  fi
  echo "Resolved targets for slice '${SLICE_NAME}': ${TARGET}"
fi

read -ra target_args <<< "$TARGET"
marker="${RUNNER_TEMP:-/tmp}/padgo-compile.marker"
touch "$marker"

start_ts=$(date +%s)
status=0
set +e
(
  # shellcheck disable=SC1091
  source build/envsetup.sh
  lunch custom_padgo_x86_64 cp4a userdebug
  unset ANDROID_JAVA_HOME
  if [[ "${SKIP_SOONG_REGEN:-1}" == "1" && -x "$ninja_bin" && -f "$combined" ]]; then
    echo "Running ninja directly on ${combined} (skipping ckati/soong mtime regen)."
    if [[ -f "$kati_env" ]]; then
      # shellcheck disable=SC1090
      source "$kati_env"
    fi
    # Soong/Kati commands reference $OUT_DIR literally (e.g. header-abi-dumper).
    export OUT_DIR="${OUT_DIR:-out}"
    echo "OUT_DIR=${OUT_DIR} ANDROID_BUILD_TOP=${ANDROID_BUILD_TOP:-} TARGET_PRODUCT=${TARGET_PRODUCT:-}"
    timeout --kill-after=2m "${BUDGET_MINUTES}m" \
      "$ninja_bin" -f "$combined" \
        -d keepdepfile -d keeprsp -d stats \
        -o usesphonyoutputs=yes \
        -w dupbuild=err -w missingdepfile=err \
        -j"$JOBS" "${target_args[@]}"
  else
    timeout --kill-after=2m "${BUDGET_MINUTES}m" \
      build/soong/soong_ui.bash --make-mode -j"$JOBS" "${target_args[@]}"
  fi
)
status=$?
set -e
elapsed=$(( $(date +%s) - start_ts ))

if [[ "$status" -eq 0 ]]; then
  echo "Build succeeded in ${elapsed}s."
  if [[ -n "${GITHUB_OUTPUT:-}" ]]; then
    echo "timed_out=false" >> "$GITHUB_OUTPUT"
  fi
  if [[ "$SLICE_MODE" == "1" && "$CACHE_PUSH" == "1" ]]; then
    push_delta_pack "slice-${CACHE_KEY}-${SLICE_NAME}" "slice" "0"
  fi
  exit 0
fi

if [[ "$status" -eq 124 || ( "$status" -eq 137 && "$elapsed" -ge $(( BUDGET_MINUTES * 60 )) ) ]]; then
  echo "::warning::Build hit ${BUDGET_MINUTES}m budget after ${elapsed}s; banking incremental pack."
  if [[ -n "${GITHUB_OUTPUT:-}" ]]; then
    echo "timed_out=true" >> "$GITHUB_OUTPUT"
  fi
  if [[ "$CACHE_PUSH" != "1" ]]; then
    echo "CACHE_PUSH!=1; skipping checkpoint upload."
    exit 0
  fi
  if [[ "$SLICE_MODE" == "1" ]]; then
    push_delta_pack "slice-${CACHE_KEY}-${SLICE_NAME}" "slice" "0"
  else
    ckpt_tag="ckpt-${CACHE_KEY}-${SLICE_NAME}-${GITHUB_RUN_ID:-local}-${GITHUB_RUN_ATTEMPT:-1}"
    push_delta_pack "$ckpt_tag" "checkpoint" "1"
  fi
  exit 0
fi

echo "::error::Build failed with exit code ${status} after ${elapsed}s."
exit "$status"
