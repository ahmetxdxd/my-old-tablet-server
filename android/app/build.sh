#!/bin/bash
# Rebuilds android/MyTabletServer.apk, the one APK of the project (committed, so users
# never need the SDK).
# Needs the Android SDK build-tools and a platform jar, plus a JDK. Signs with a local key that
# is kept outside the repo; a new key means Android asks to uninstall the old build first.
set -e
cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
SDK="${ANDROID_HOME:-$HOME/Android/Sdk}"
TOOLS="$(ls -d "$SDK"/build-tools/* | sort -V | tail -n1)"
JAR="$SDK/platforms/android-34/android.jar"
KEY="$HOME/.config/my-tablet-server/panel-apk.keystore"
OUT="$(mktemp -d)"
trap 'rm -rf "$OUT"' EXIT

[ -f res/mipmap/ic_launcher.png ] || python3 make_icon.py res/mipmap/ic_launcher.png

"$TOOLS/aapt2" compile --dir res -o "$OUT/res.zip"
"$TOOLS/aapt2" link -o "$OUT/base.apk" -I "$JAR" --manifest AndroidManifest.xml \
    --java "$OUT/gen" "$OUT/res.zip"
mkdir "$OUT/classes"
javac --release 8 -nowarn -Xlint:-options -cp "$JAR" -d "$OUT/classes" \
    "$OUT"/gen/com/mytabletserver/panel/R.java src/com/mytabletserver/panel/*.java
"$TOOLS/d8" --min-api 16 --lib "$JAR" --output "$OUT" "$OUT"/classes/com/mytabletserver/panel/*.class
(cd "$OUT" && zip -qj base.apk classes.dex)
"$TOOLS/zipalign" -f 4 "$OUT/base.apk" "$OUT/aligned.apk"

if [ ! -f "$KEY" ]; then
    mkdir -p "$(dirname "$KEY")"
    keytool -genkeypair -keystore "$KEY" -storepass panelkey -keypass panelkey -alias panel -keyalg RSA \
        -keysize 2048 -validity 10000 -dname "CN=My Tablet Server" >/dev/null 2>&1
fi
"$TOOLS/apksigner" sign --ks "$KEY" --ks-pass pass:panelkey --key-pass pass:panelkey --min-sdk-version 16 \
    --out ../MyTabletServer.apk "$OUT/aligned.apk"
rm -f ../MyTabletServer.apk.idsig
ls -la ../MyTabletServer.apk
