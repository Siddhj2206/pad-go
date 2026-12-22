#!/usr/bin/env bash
# Standalone arm64 user platform probe, following system/sepolicy/build/soong/policy.go.
set -euo pipefail
export LC_ALL=C
cd "$(dirname "$0")/../local/host/policy"
out=../../../out/policy
mkdir -p "$out"
args=(-Dmls_num_sens=1 -Dmls_num_cats=1024 -Dtarget_arch=arm64
      -Dtarget_build_variant=user -Dis_cts=false -Dtarget_board_api_level=202604)
for flag in full_treble compatible_property treble_sysprop_neverallow enforce_sysprop_owner \
            with_dexpreopt enforce_debugfs_restriction restricts_ashmem_usage; do
  args+=("-Dtarget_$flag=true")
done
for flag in with_asan with_native_coverage exclude_build_test recovery \
            requires_insecure_execmem_for_swiftshader; do
  args+=("-Dtarget_$flag=false")
done
# AOSP build/release cp4a defaults (1dd4bb079b8d31788dded6bb16758b868944e225).
while read -r flag; do
  case "$flag" in
    RELEASE_AVF_ENABLE_MICROFUCHSIA|RELEASE_UNLOCKED_STORAGE_API|\
    RELEASE_BLUETOOTH_SOCKET_SERVICE|RELEASE_SEPOLICY_RESTRICT_KERNEL_KEYRING_SEARCH)
      value=false ;;
    *) value=true ;;
  esac
  args+=("-Dtarget_flag_$flag=$value")
done < <(grep -oE 'RELEASE_[A-Z_]+' flagging/Android.bp)
files=(flagging/flagging_macros private/{security_classes,initial_sids,access_vectors}
       public/{global_macros,neverallow_macros} private/{mls_macros,mls_decl,mls,policy_capabilities}
       public/te_macros private/te_macros public/{ioctl_defines,ioctl_macros,nlmsg_defines,nlmsg_macros}
       public/attributes public/*.te private/attributes private/*.te
       private/roles_decl public/roles private/{users,initial_sid_contexts,fs_use,genfs_contexts,port_contexts})
printf '\n' > "$out/newline"
inputs=()
for file in "${files[@]}"; do inputs+=("$file" "$out/newline"); done
m4 --fatal-warnings -s "${args[@]}" "${inputs[@]}" > "$out/policy.conf"
../selinux/checkpolicy/checkpolicy -C -M -L -c 30 -o "$out/base.cil" "$out/policy.conf"
cat "$out/base.cil" private/technical_debt.cil > "$out/plat_sepolicy.cil"
top=private/compat/202604/202604.cil
for version in 202504 202404 34.0 33.0 32.0 31.0; do
  python3 tests/combine_maps.py -t "$top" -b "private/compat/$version/$version.cil" -o "$out/$version.cil"
  top="$out/$version.cil"
done
cp private/compat/31.0/31.0.compat.cil "$out/"
cd "$out"
compiler=../../local/host/selinux/secilc/secilc
"$compiler" -m -M true -G -c 30 -o platform.policy -f /dev/null plat_sepolicy.cil
sha256sum plat_sepolicy.cil 31.0{,.compat}.cil platform.policy | tee SHA256SUMS
