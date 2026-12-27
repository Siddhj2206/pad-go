#!/usr/bin/env bash
# Only run on the disposable Linux Actions VM. Leave the Actions agent outside
# the build cgroup so memory pressure cannot take its diagnostic logs with it.
set -eo pipefail
test "$GITHUB_ACTIONS" = true
group="/sys/fs/cgroup/padgo-$GITHUB_RUN_ID"
sudo mkdir -p "$group"
# Keep GOMEMLIMIT (9GiB in workflow env) below memory.high (11GiB) so Go's GC
# reclaims heap proactively instead of triggering hundreds of thousands of
# kernel memory.high throttle stalls (565k observed in run 51476532632).
echo $((13*1024*1024*1024)) | sudo tee "$group/memory.max"
echo $((11*1024*1024*1024)) | sudo tee "$group/memory.high"
sudo sysctl -w vm.swappiness=160 vm.page-cluster=0
echo 1 | sudo tee "$group/memory.oom.group"
report() {
  for stat in memory.peak memory.swap.peak memory.events; do
    if [[ -r "$group/$stat" ]]; then echo "$stat"; cat "$group/$stat"; fi
  done
  zramctl || true
  free -h
  df -h .
}
(while sleep 90; do report; done) &
monitor=$!
trap 'kill "$monitor" 2>/dev/null || true; report' EXIT
(
  build_pid=$BASHPID
  echo "$build_pid" | sudo tee "$group/cgroup.procs" >/dev/null
  grep -qx "$build_pid" "$group/cgroup.procs"
  # shellcheck disable=SC1091
  source build/envsetup.sh
  lunch custom_padgo_x86_64 cp4a userdebug
  unset ANDROID_JAVA_HOME JAVA_HOME JDK_HOME JRE_HOME
  m -j2 nothing
)
