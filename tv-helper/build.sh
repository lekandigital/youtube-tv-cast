#!/bin/bash
# Builds mediactl.dex on the box (JDK 17 + Android build-tools there) and
# pushes it to the TV. Run from the Mac: ./build.sh
# BOX: ssh target (default "box"). TV serial: TV_ADB_SERIAL, else the first of
# TV_ADB_SERIALS in ../box/bridge.env, else the only device adb sees.
set -euo pipefail
cd "$(dirname "$0")"
BOX="${BOX:-box}"
SERIAL="${TV_ADB_SERIAL:-}"
if [ -z "$SERIAL" ] && [ -f ../box/bridge.env ]; then
  SERIAL="$(sed -n 's/^TV_ADB_SERIALS=//p' ../box/bridge.env | cut -d, -f1 | tr -d '"')"
fi
ssh "$BOX" 'mkdir -p ~/youtube-tv-bridge/tv-helper'
scp -q MediaCtl.java "$BOX":youtube-tv-bridge/tv-helper/
ssh "$BOX" "set -e; cd ~/youtube-tv-bridge/tv-helper
mkdir -p classes
/usr/lib/jvm/java-17-openjdk-amd64/bin/javac --release 8 -nowarn -cp ~/Android/Sdk/platforms/android-34/android.jar -d classes MediaCtl.java 2>&1 | grep -v '^warning\|^Note\|^1 warning' || true
JAVA_HOME=/usr/lib/jvm/java-17-openjdk-amd64 ~/Android/Sdk/build-tools/34.0.0/d8 --min-api 26 --lib ~/Android/Sdk/platforms/android-34/android.jar --output . classes/MediaCtl.class
mv classes.dex mediactl.dex
adb ${SERIAL:+-s $SERIAL} push mediactl.dex /data/local/tmp/mediactl.dex >/dev/null
echo \"built and pushed \$(stat -c %s mediactl.dex) bytes\""
