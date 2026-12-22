#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
dir=${1:-out/resources}
(cd "$dir" && sha256sum -c tablet.sha256)
serial=${2:-emulator-5554}
[[ $serial =~ ^emulator-[0-9]+$ ]]
target=(adb -s "$serial")
[[ $("${target[@]}" emu avd name | head -1 | tr -d '\r') == Pad_Go_API_37 ]]
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
unzip -p local/build37.zip '*/lib/d8.jar' >"$work/d8.jar"
javac --release 17 -cp local/android17.jar -d "$work" emulator/TabletTest.java
java -cp "$work/d8.jar" com.android.tools.r8.D8 --lib local/android17.jar --min-api 36 --output "$work/test.jar" "$work/TabletTest.class"
remote=$("${target[@]}" shell mktemp -d /data/local/tmp/padgo.XXXXXX | tr -d '\r')
[[ $remote =~ ^/data/local/tmp/padgo\.[a-zA-Z0-9]{6}$ ]]
cleanup() {
  rm -rf -- "$work"
  "${target[@]}" shell "cd $remote && rm -f test.jar tablet.apk tablet.ids && rmdir $remote"
}
trap cleanup EXIT
"${target[@]}" push "$work/test.jar" "$dir/tablet.apk" "$dir/tablet.ids" "$remote/"
"${target[@]}" shell "cd $remote && chmod 444 test.jar && CLASSPATH=$remote/test.jar app_process / TabletTest $remote/tablet.apk $remote/tablet.ids"
