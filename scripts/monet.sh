#!/usr/bin/env bash
# Generate the same core light and dark inputs as frameworks/base/core/res/Android.bp.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p local/monet-cache out/resources
cache=$PWD/local/monet-cache
work=$(mktemp -d "$PWD/out/resources/monet.XXXXXXXX")
cd "$work"
fetch() {
  local file="$cache/$1"
  if [[ ! -s "$file" ]]; then
    curl -fsSL --retry 3 "$2" -o "$file"
  fi
  echo "$3  $file" | sha256sum -c -
}
source_tree() {
  mkdir "$1"
  curl -fsSL --retry 3 "https://android.googlesource.com/platform/$2.tar.gz" -o "$1.tgz"
  (
    cd "$1"
    tar xzf "../$1.tgz"
    find . -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum -c <(echo "$3  -")
  )
}
source_tree monet external/libmonet/+archive/baeb1776bf55eafc217c7623b46b175f9a8238ec \
  db38f1776415830e2428cd26db254e903e44a531ca9dc902bf7c1abbb565adbe
source_tree sysui frameworks/libs/systemui/+archive/0299634ef3abacd2110085a93bbd5ae8752c3950/monet \
  c5e0914283767187d38757ce9407f7111f14809e839e558aa80ccad33f476785
fetch annotations.jar https://dl.google.com/dl/android/maven2/androidx/annotation/annotation/1.5.0/annotation-1.5.0.jar \
  261fb7c0210858500bab66d34354972a75166ab4182add283780b05513d6ec4a
fetch error.jar https://repo.maven.apache.org/maven2/com/google/errorprone/error_prone_annotations/2.36.0/error_prone_annotations-2.36.0.jar \
  77440e270b0bc9a249903c5a076c36a722c4886ca4f42675f2903a1c53ed61a5
fetch kotlin.zip https://github.com/JetBrains/kotlin/releases/download/v2.3.20/kotlin-compiler-2.3.20.zip \
  222ba516cdc4052ce0be9d2ec6adf3c5c64fc53156d7dd91d1f5317809431b98
unzip -q "$cache/kotlin.zip"
mkdir -p classes ../generated/{values,values-night}
find monet sysui/host/src -name '*.java' >java.list
javac --release 17 -cp "$cache/annotations.jar:$cache/error.jar" -d classes @java.list
find sysui/generator/src/main -name '*.kt' >kotlin.list
kotlinc/bin/kotlinc -cp classes -d gen.jar @kotlin.list
for theme in light dark; do
  dest=values
  if [[ $theme == dark ]]; then dest=values-night; fi
  java -cp 'classes:gen.jar:kotlinc/lib/kotlin-stdlib.jar' \
    com.android.systemui.monet.generator.MonetColorsGenerator core "$theme" >"../generated/$dest/colors_dynamic.xml"
done
