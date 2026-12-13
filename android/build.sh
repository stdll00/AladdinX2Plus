#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

sdk=${ANDROID_SDK_ROOT:-${ANDROID_HOME:-}}
: "${sdk:?ANDROID_SDK_ROOT または ANDROID_HOME を設定してください}"
platform=${ANDROID_PLATFORM:-android-32}
tools=${ANDROID_BUILD_TOOLS:-"$sdk/build-tools/35.0.0"}
android_jar="$sdk/platforms/$platform/android.jar"
build="$PWD/build"
for tool in aapt2 d8 zipalign apksigner; do
    if [[ ! -x "$tools/$tool" ]]; then
        printf 'Build Tools に %s がありません: %s\n' "$tool" "$tools" >&2
        exit 1
    fi
done
if [[ ! -f "$android_jar" ]]; then
    printf 'SDK Platform がありません: %s\n' "$android_jar" >&2
    exit 1
fi

mkdir -p "$build"
staging=$(mktemp -d "$build/staging.XXXXXX")
trap 'rm -rf -- "$staging"' EXIT
mkdir "$staging/classes" "$staging/dex"
javac -encoding UTF-8 --release 8 -classpath "$android_jar" -d "$staging/classes" ./*.java
jar cf "$staging/classes.jar" -C "$staging/classes" .
"$tools/d8" --min-api 26 --lib "$android_jar" --output "$staging/dex" "$staging/classes.jar"
"$tools/aapt2" compile --dir res -o "$staging/resources.zip"
"$tools/aapt2" link --manifest AndroidManifest.xml -I "$android_jar" \
    -o "$staging/unsigned.apk" "$staging/resources.zip"
(cd "$staging/dex" && zip -q ../unsigned.apk classes.dex)
"$tools/zipalign" -f 4 "$staging/unsigned.apk" "$staging/aligned.apk"
key="$build/split-installer.keystore"
if [[ ! -f "$key" ]]; then
    (umask 077
     keytool -genkeypair -keystore "$key" -storepass android -alias aladdin-split \
        -keyalg RSA -keysize 2048 -validity 10000 -dname 'CN=Aladdin X2 Plus Split Installer Local Build')
fi
"$tools/apksigner" sign --ks "$key" --ks-pass pass:android --ks-key-alias aladdin-split \
    --out "$staging/split-installer.apk" "$staging/aligned.apk"
"$tools/apksigner" verify --min-sdk-version 26 "$staging/split-installer.apk"
mv "$staging/split-installer.apk" "$build/split-installer.apk"
printf '%s\n' "$build/split-installer.apk"
