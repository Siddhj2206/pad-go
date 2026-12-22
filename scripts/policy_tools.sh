#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../local/host/selinux"
export CFLAGS="-O2 -fno-strict-aliasing"
export CPPFLAGS="-I$PWD/libsepol/include -I$PWD/libsepol/cil/include"
ln -sfn ../../cil/include/cil libsepol/include/sepol/cil
jobs=${JOBS:-$(nproc)}
make -s -j"$jobs" -C libsepol/src libsepol.a
make -s -j"$jobs" -C checkpolicy LIBSEPOLA="$PWD/libsepol/src/libsepol.a" checkpolicy
make -s -j"$jobs" -C secilc LDFLAGS="-L$PWD/libsepol/src" secilc
