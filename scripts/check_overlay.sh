#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
make overlay
cp out/PadGoDisplayOverlay.apk out/first.apk
rm out/resources.zip out/PadGoDisplayOverlay.apk
make overlay
cmp out/first.apk out/PadGoDisplayOverlay.apk
local/aapt2 dump badging out/PadGoDisplayOverlay.apk > out/badging.txt
grep -F "targetSdkVersion:'37'" out/badging.txt
grep -F "overlay: targetPackage='android' priority='10' isStatic='true'" out/badging.txt
python3 - <<'PY'
from scripts.audit import OUT, resources
from xml.etree import ElementTree as ET
from zipfile import ZipFile
apk=OUT/'PadGoDisplayOverlay.apk'
with ZipFile(apk) as z:
    if sorted(z.namelist())!=['AndroidManifest.xml','resources.arsc']:
        raise SystemExit('Expected a resource-only overlay')
expected={n.tag+'/'+n.attrib['name']:n.text or '""' for n in ET.parse('overlay/res/values/config.xml').getroot()}
if resources(apk)!=expected:
    raise SystemExit('Compiled overlay differs from XML')
PY
(cd out && sha256sum PadGoDisplayOverlay.apk > SHA256SUMS && cat SHA256SUMS)
