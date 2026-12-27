#!/usr/bin/env bash
# Time-budgeted Android build step with incremental GHCR checkpointing,
# modeled on projectsolstice/mercury's bst-build action.
#
# Usage:
#   CACHE_KEY=<key> TARGET=emu_img_zip BUDGET_MINUTES=240 JOBS=4 \
#     bash emulator/build_checkpoint.sh
#
# Outputs (when GITHUB_OUTPUT is set):
#   timed_out=true|false
#   checkpoint_tag=<tag>  (only when a checkpoint was pushed)
set -euo pipefail

: "${CACHE_KEY:?CACHE_KEY is required}"
: "${CACHE_REPO:?CACHE_REPO is required}"
: "${GITHUB_WORKSPACE:?GITHUB_WORKSPACE is required}"

TARGET="${TARGET:-emu_img_zip}"
BUDGET_MINUTES="${BUDGET_MINUTES:-240}"
JOBS="${JOBS:-4}"
CACHE_PUSH="${CACHE_PUSH:-0}"
SLICE_NAME="${SLICE_NAME:-full}"
INDEX_TAG="index-${CACHE_KEY}"
GRAPH_TAG="graph-${CACHE_KEY}"
TMP_DIR="${RUNNER_TEMP:-/tmp}/padgo-cache"
mkdir -p "$TMP_DIR"

cache_cli() {
  python3 "$GITHUB_WORKSPACE/scripts/ghcr_cache.py" "$@"
}

# Restores a cached zstd tarball by streaming verified layers straight into tar
# (<=1 GiB peak temp disk vs. holding the full 16+ GiB archive). Exact archived
# mtimes are preserved (NO -m!) because synced sources are clamped to 2020-01-01
# beforehand so Ninja's .ninja_deps/.ninja_log timestamps stay valid.
restore_pack() {
  local tag="$1"
  echo "::group::Restore cache pack ${tag}"
  cache_cli pull-stream "$tag" | tar --use-compress-program="zstd -d -q" -xf -
  df -h . "$TMP_DIR"
  echo "::endgroup::"
}

patch_product_config() {
  local pc_json="out/soong/.intermediates/build/soong/product_config/product_config.json"
  if [[ -f "$pc_json" ]]; then
    python3 - "$pc_json" <<'PY'
import json, os, sys
from pathlib import Path
p = Path(sys.argv[1])
st = p.stat()
data = json.loads(p.read_text())
removed = []

def strip(obj, path=""):
    if isinstance(obj, dict):
        return {k: strip(v, f"{path}.{k}" if path else k) for k, v in obj.items()}
    if isinstance(obj, list):
        out = []
        for item in obj:
            if isinstance(item, str) and item.startswith("ro.custom.device="):
                removed.append((path, item))
                continue
            out.append(strip(item, path))
        return out
    return obj

cleaned = strip(data)
if removed:
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cleaned))
    os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
    tmp.replace(p)
    for path, item in removed:
        print(f"Removed {item!r} from {p}:{path} (mtime preserved).")
else:
    print(f"No ro.custom.device= entries found in {p}.")
PY
  fi
}

GBP_BIN="out/host/linux-x86/bin/gen_build_prop"

restore_gen_build_prop() {
  if [[ -f "${GBP_BIN}.real" ]]; then
    mv -f "${GBP_BIN}.real" "$GBP_BIN"
    echo "Restored original ${GBP_BIN}."
  fi
}

wrap_gen_build_prop() {
  if [[ -f "$GBP_BIN" && ! -f "${GBP_BIN}.real" ]]; then
    mv "$GBP_BIN" "${GBP_BIN}.real"
    cat > "$GBP_BIN" <<'WRAP'
#!/usr/bin/env bash
set -euo pipefail
"$(dirname "$0")/gen_build_prop.real" "$@"
out=""
prev=""
for arg in "$@"; do
  if [[ "$prev" == "--out" ]]; then
    out="$arg"
    prev=""
    continue
  fi
  case "$arg" in
    --out=*) out="${arg#--out=}" ;;
    --out) prev="--out" ;;
  esac
done
if [[ "$out" == *product-build.prop* && -f "$out" ]]; then
  if grep -q '^ro\.custom\.device=padgo_x86_64$' "$out"; then
    sed -i '/^ro\.custom\.device=padgo_x86_64$/d' "$out"
    echo "[gen_build_prop wrapper] dropped ro.custom.device=padgo_x86_64 from ${out}" >&2
  fi
fi
if [[ "$out" == *system_ext-build.prop* && -f "$out" ]]; then
  if grep -q '^ro\.adb\.secure=0$' "$out" && grep -q '^ro\.adb\.secure=1$' "$out"; then
    sed -i '/^ro\.adb\.secure=0$/d' "$out"
    echo "[gen_build_prop wrapper] dropped ro.adb.secure=0 (kept ro.adb.secure=1) in ${out}" >&2
  fi
fi
if [[ "$out" == *build.prop* && -f "$out" ]]; then
  python3 - "$out" <<'PY' >&2 || true
import sys
from pathlib import Path
p = Path(sys.argv[1])
seen = {}
for line in p.read_text(errors="replace").splitlines():
    if not line or line.startswith("#") or "=" not in line:
        continue
    k, v = line.split("=", 1)
    seen.setdefault(k, set()).add(v)
dups = {k: sorted(vs) for k, vs in seen.items() if len(vs) > 1}
if dups:
    print(f"[gen_build_prop wrapper] WARNING: conflicting duplicate sysprops remain in {p}: {dups}")
PY
fi
WRAP
    chmod +x "$GBP_BIN"
    touch -r "${GBP_BIN}.real" "$GBP_BIN"
    echo "Wrapped ${GBP_BIN} for PixelOS/Goldfish build.prop dedupe (mtime preserved)."
  fi
}

if [[ "${RESTORE_CACHE:-1}" == "1" ]]; then
  echo "::group::Clamp source timestamps to 2020-01-01 UTC"
  python3 "$GITHUB_WORKSPACE/emulator/sync_ninja_mtime.py" clamp-sources .
  if [[ "${DEBUG_EXPLAIN:-0}" == "1" || "${DIAG_ONLY:-0}" == "1" ]] && [[ -d prebuilts/clang ]]; then
    echo "Checking prebuilts/clang for any unclamped timestamps (> 2020-01-02):"
    find prebuilts/clang -newermt "2020-01-02" -ls 2>/dev/null | head -n 20 || true
  fi
  echo "::endgroup::"
  index_json="$TMP_DIR/${INDEX_TAG}.json"
  if [[ -n "${DROP_PACK:-}" && "$CACHE_PUSH" == "1" ]]; then
    echo "Removing pack ${DROP_PACK} from ${INDEX_TAG}..."
    cache_cli remove-index "$INDEX_TAG" "$DROP_PACK"
  fi
  cache_cli get-index "$INDEX_TAG" "$index_json"
  skip_graph=$(python3 - "$index_json" <<'PY'
import json, sys
from pathlib import Path
data = json.loads(Path(sys.argv[1]).read_text())
print("1" if data.get("skip_graph") else "0")
PY
)
  if [[ "$skip_graph" == "1" ]]; then
    echo "Index sets skip_graph=true; skipping ${GRAPH_TAG} restore."
  else
    restore_pack "$GRAPH_TAG"
  fi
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
    if [[ -n "${DROP_PACK:-}" && "$pack" == "$DROP_PACK" ]]; then
      echo "Skipping dropped pack ${pack}."
      continue
    fi
    restore_pack "$pack"
  done
  echo "Restored $([[ "$skip_graph" == "1" ]] && echo "compacted" || echo "graph") + ${#packs[@]} checkpoint pack(s)."
  if [[ "${DEBUG_EXPLAIN:-0}" == "1" || "${DIAG_ONLY:-0}" == "1" ]]; then
    du -sh out || true
  fi
  if [[ "${SYNC_DEPS:-0}" == "1" && -f out/.ninja_deps ]]; then
    python3 "$GITHUB_WORKSPACE/emulator/sync_ninja_mtime.py" sync-deps . out/.ninja_deps || true
  fi
  restore_gen_build_prop
fi

if [[ "${COMPACT_CACHE:-0}" == "1" ]]; then
  if [[ "$CACHE_PUSH" != "1" ]]; then
    echo "::error::COMPACT_CACHE=1 requires CACHE_PUSH=1"
    exit 1
  fi
  compact_tag="ckpt-${CACHE_KEY}-compact-${GITHUB_RUN_ID:-local}-${GITHUB_RUN_ATTEMPT:-1}"
  manifest_json="$TMP_DIR/${compact_tag}.manifest.json"
  new_index_json="$TMP_DIR/${INDEX_TAG}.compact.json"
  echo "::group::Compact cache into ${compact_tag} (streaming, replaces graph + index)"
  df -h . "$TMP_DIR"
  if ! (
    set -o pipefail
    tar \
      --format=posix \
      --exclude='*.lock' \
      --exclude='*.tmp' \
      --exclude='out/soong_ui.log*' \
      --exclude='out/verbose.log*' \
      --exclude='out/build.trace*' \
      -cf - out \
    | zstd -T0 -3 \
    | cache_cli push-stream "$compact_tag" \
        --manifest-out "$manifest_json" \
        --annotation "io.padgo.kind=compact" \
        --annotation "io.padgo.replaces_graph=true"
  ); then
    echo "::error::Cache compaction stream failed; existing index left untouched."
    rm -f "$manifest_json"
    exit 1
  fi
  cache_cli put-manifest "$compact_tag" "$manifest_json"
  rm -f "$manifest_json"
  python3 - "$new_index_json" "$compact_tag" <<'PY'
import json, sys
from pathlib import Path
Path(sys.argv[1]).write_text(
    json.dumps({"packs": [sys.argv[2]], "skip_graph": True}, sort_keys=True, indent=2) + "\n"
)
PY
  cache_cli put-index "$INDEX_TAG" "$new_index_json"
  rm -f "$new_index_json"
  echo "Compacted ${INDEX_TAG} -> [${compact_tag}] (skip_graph=true)."
  echo "::endgroup::"
  if [[ -n "${GITHUB_OUTPUT:-}" ]]; then
    echo "timed_out=false" >> "$GITHUB_OUTPUT"
    echo "checkpoint_tag=${compact_tag}" >> "$GITHUB_OUTPUT"
  fi
  exit 0
fi

marker="${RUNNER_TEMP:-/tmp}/padgo-compile.marker"
touch "$marker"

save_checkpoint() {
  if [[ "$CACHE_PUSH" != "1" ]]; then
    echo "CACHE_PUSH!=1; skipping checkpoint upload."
    return 0
  fi

  local raw_list="$TMP_DIR/new-files-raw.nul"
  local list_file="$TMP_DIR/new-files.nul"
  # Capture only files and symlinks built during this run plus Ninja/Siso logs.
  find out \( -type f -o -type l \) -newer "$marker" \
    ! -name '*.lock' \
    ! -name '*.tmp' \
    ! -name 'soong_ui.log*' \
    ! -name 'verbose.log*' \
    ! -name 'build.trace*' \
    -print0 > "$raw_list"

  for meta in out/.ninja_log out/.ninja_deps out/soong/.ninja_log out/soong/.ninja_deps; do
    if [[ -f "$meta" ]]; then
      printf '%s\0' "$meta" >> "$raw_list"
    fi
  done
  sort -zu "$raw_list" > "$list_file"
  rm -f "$raw_list"

  local file_count
  file_count=$(tr -cd '\0' < "$list_file" | wc -c)
  if [[ "$file_count" -eq 0 ]]; then
    echo "No new output files produced; nothing to checkpoint."
    return 0
  fi

  local ckpt_tag="ckpt-${CACHE_KEY}-${SLICE_NAME}-${GITHUB_RUN_ID:-local}-${GITHUB_RUN_ATTEMPT:-1}"
  local manifest_json="$TMP_DIR/${ckpt_tag}.manifest.json"
  echo "Streaming ${file_count} new/updated output file(s) into ${ckpt_tag}..."
  df -h . "$TMP_DIR"
  # Use POSIX pax format to preserve full nanosecond mtimes for Ninja .ninja_deps.
  # Check pipeline status explicitly because callers using `save_checkpoint || ...`
  # disable `set -e` inside the function body. Deferring put-manifest until after
  # pipefail succeeds prevents publishing a tag from a truncated tar/zstd stream.
  if ! (
    set -o pipefail
    tar --format=posix --null --files-from="$list_file" -cf - \
      | zstd -T0 -3 \
      | cache_cli push-stream "$ckpt_tag" \
          --manifest-out "$manifest_json" \
          --annotation "io.padgo.kind=checkpoint" \
          --annotation "io.padgo.slice=${SLICE_NAME}" \
          --annotation "io.padgo.files=${file_count}"
  ); then
    echo "::error::Failed to stream ${ckpt_tag}; discarding staged manifest and skipping commit."
    rm -f "$manifest_json" "$list_file"
    return 1
  fi
  rm -f "$list_file"
  cache_cli put-manifest "$ckpt_tag" "$manifest_json" || { rm -f "$manifest_json"; return 1; }
  rm -f "$manifest_json"
  cache_cli append-index "$INDEX_TAG" "$ckpt_tag" || return 1
  if [[ -n "${GITHUB_OUTPUT:-}" ]]; then
    echo "checkpoint_tag=${ckpt_tag}" >> "$GITHUB_OUTPUT"
  fi
}

start_ts=$(date +%s)
status=0
set +e
(
  # shellcheck disable=SC1091
  source build/envsetup.sh
  lunch custom_padgo_x86_64 cp4a userdebug
  unset ANDROID_JAVA_HOME JAVA_HOME JDK_HOME JRE_HOME
  ninja_bin="prebuilts/build-tools/linux-x86/bin/ninja"
  combined="out/combined-custom_padgo_x86_64.ninja"
  kati_env="out/env-custom_padgo_x86_64.sh"
  if [[ "${SKIP_SOONG_REGEN:-1}" == "1" && -x "$ninja_bin" && -f "$combined" ]]; then
    echo "Running ninja directly on ${combined} (skipping ckati/soong mtime regen)."
    if [[ -f "$kati_env" ]]; then
      # shellcheck disable=SC1090
      source "$kati_env"
    fi
    unset ANDROID_JAVA_HOME JAVA_HOME JDK_HOME JRE_HOME
    # Soong/Kati commands reference $OUT_DIR literally (e.g. header-abi-dumper).
    export OUT_DIR="${OUT_DIR:-out}"
    echo "OUT_DIR=${OUT_DIR} ANDROID_BUILD_TOP=${ANDROID_BUILD_TOP:-} TARGET_PRODUCT=${TARGET_PRODUCT:-}"
    pc_json="out/soong/.intermediates/build/soong/product_config/product_config.json"
    prod_prop="out/soong/.intermediates/build/soong/product-build.prop/android_common/build.prop"
    sysext_prop="out/soong/.intermediates/build/soong/system_ext-build.prop/android_common/build.prop"
    if [[ "${DEBUG_EXPLAIN:-0}" == "1" || "${DIAG_ONLY:-0}" == "1" ]]; then
      echo "::group::Explain why previously-built targets are dirty"
      for t in \
        out/host/linux-x86/lib64/libicuuc-host.so \
        out/host/linux-x86/bin/merge_json \
        out/host/linux-x86/bin/gen_build_prop \
        "$pc_json" \
        out/target/product/emu64x/system/bin/tune2fs \
        out/target/product/emu64x/system/lib64/libzstd.so; do
        echo "--- $t ---"
        stat -c '%n mtime=%y size=%s' "$t" 2>&1 || true
      done
      "$ninja_bin" -f "$combined" -n -d explain -o usesphonyoutputs=yes \
        out/host/linux-x86/lib64/libicuuc-host.so \
        out/host/linux-x86/bin/merge_json \
        out/target/product/emu64x/system/bin/tune2fs \
        out/target/product/emu64x/system/lib64/libzstd.so 2>&1 | head -n 160 || true
      echo "::endgroup::"
    fi
    if [[ "${PREFLIGHT_BUILD_PROP:-0}" == "1" || "${DIAG_ONLY:-0}" == "1" || ! -f "$pc_json" || ! -f "$GBP_BIN" ]]; then
      echo "::group::Pre-build product_config.json and gen_build_prop"
      "$ninja_bin" -f "$combined" \
        -d keepdepfile -d keeprsp \
        -o usesphonyoutputs=yes \
        -w dupbuild=err -w missingdepfile=err \
        -j"$JOBS" \
        "$pc_json" \
        "$GBP_BIN"
      echo "::endgroup::"
    fi
    patch_product_config
    wrap_gen_build_prop
    if [[ "${PREFLIGHT_BUILD_PROP:-0}" == "1" || "${DIAG_ONLY:-0}" == "1" || ! -f "$prod_prop" || ! -f "$sysext_prop" ]]; then
      echo "::group::Pre-flight build.prop validation"
      "$ninja_bin" -f "$combined" \
        -d keepdepfile -d keeprsp \
        -o usesphonyoutputs=yes \
        -w dupbuild=err -w missingdepfile=err \
        -j"$JOBS" \
        "$prod_prop" \
        "$sysext_prop"
      if [[ "${DIAG_ONLY:-0}" == "1" ]]; then
        if "$ninja_bin" -f "$combined" -n -o usesphonyoutputs=yes \
          out/soong/.intermediates/build/soong/system-build.prop/android_common/build.prop >/dev/null 2>&1; then
          "$ninja_bin" -f "$combined" \
            -d keepdepfile -d keeprsp \
            -o usesphonyoutputs=yes \
            -w dupbuild=err -w missingdepfile=err \
            -j"$JOBS" \
            out/soong/.intermediates/build/soong/system-build.prop/android_common/build.prop
        fi
      fi
      echo "::endgroup::"
    fi
    if [[ "${DIAG_ONLY:-0}" == "1" ]]; then
      echo "DIAG_ONLY=1; exiting after explain diagnostics and build.prop validation."
      exit 0
    fi
    if [[ "${DEBUG_EXPLAIN:-0}" == "1" ]]; then
      echo "::group::Ninja dry-run explain sample"
      timeout 60s "$ninja_bin" -f "$combined" -n -d explain -o usesphonyoutputs=yes "$TARGET" 2>&1 | head -n 60 || true
      echo "::endgroup::"
    fi
    timeout --kill-after=2m "${BUDGET_MINUTES}m" \
      "$ninja_bin" -f "$combined" \
        -d keepdepfile -d keeprsp -d stats \
        -o usesphonyoutputs=yes \
        -w dupbuild=err -w missingdepfile=err \
        -j"$JOBS" "$TARGET"
  else
    timeout --kill-after=2m "${BUDGET_MINUTES}m" \
      build/soong/soong_ui.bash --make-mode -j"$JOBS" "$TARGET"
  fi
)
status=$?
set -e
restore_gen_build_prop
elapsed=$(( $(date +%s) - start_ts ))

if [[ "$status" -eq 0 ]]; then
  echo "Build succeeded in ${elapsed}s."
  if [[ -n "${GITHUB_OUTPUT:-}" ]]; then
    echo "timed_out=false" >> "$GITHUB_OUTPUT"
  fi
  exit 0
fi

if [[ "$status" -eq 124 || ( "$status" -eq 137 && "$elapsed" -ge $(( BUDGET_MINUTES * 60 )) ) ]]; then
  echo "::warning::Build hit ${BUDGET_MINUTES}m budget after ${elapsed}s; banking incremental checkpoint."
  if [[ -n "${GITHUB_OUTPUT:-}" ]]; then
    echo "timed_out=true" >> "$GITHUB_OUTPUT"
  fi
  save_checkpoint
  exit 0
fi

echo "::error::Build failed with exit code ${status} after ${elapsed}s."
if [[ "$elapsed" -ge 1800 ]]; then
  echo "::warning::Banking completed progress from failed run (${elapsed}s elapsed) so the next fix resumes quickly."
  save_checkpoint || echo "::warning::Failed to bank partial checkpoint after error."
fi
exit "$status"
