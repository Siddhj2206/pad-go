#!/usr/bin/env bash
# Local diagnostic only. Keep stock CIL and compiler diagnostics off public CI.
set -euo pipefail
cd "$(dirname "$0")/.."
vendor=local/tree/vendor/etc/selinux
[[ $(cat "$vendor/plat_sepolicy_vers.txt") == 31.0 ]]
(cd out/policy && sha256sum -c SHA256SUMS)
local/host/selinux/secilc/secilc -vv -m -M true -G -c 30 -o /dev/null -f /dev/null \
  out/policy/{plat_sepolicy,31.0,31.0.compat}.cil \
  "$vendor"/{plat_pub_versioned,vendor_sepolicy}.cil
