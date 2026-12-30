#!/bin/bash
# Build "Flipper Bridge.app".  Usage: build.sh <Flipper name> [output folder]
# The app is signed ad hoc: macOS ties its permissions to this exact build, so
# after a rebuild it asks again, and a modified copy does not inherit them.
set -euo pipefail
cd "$(dirname "$0")"
NAME="${1:?Usage: build.sh <Flipper name, e.g. Pixelo> [output folder]}"
[[ "$NAME" =~ ^[A-Za-z0-9_-]{1,16}$ ]] || { echo "Not a valid Flipper name: $NAME" >&2; exit 1; }
OUT="${2:-build}"
APP="$OUT/Flipper Bridge.app"
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
echo "let flipperName = \"$NAME\"" > "$TMP/Name.swift"
FLAGS=(-O -swift-version 5 -target "$(uname -m)-apple-macosx13.0")
if [ "${TESTING:-}" = 1 ]; then  # simulated Flipper, logs keys instead of typing
    mkdir -p "$OUT"
    exec swiftc "${FLAGS[@]}" -D TESTING Sources/*.swift "$TMP/Name.swift" -o "$OUT/helper-test"
fi
mkdir -p "$TMP/app/Contents/MacOS"
swiftc "${FLAGS[@]}" Sources/*.swift "$TMP/Name.swift" -o "$TMP/app/Contents/MacOS/FlipperBridge"
cp Info.plist "$TMP/app/Contents/Info.plist"
codesign --force --options runtime --sign - "$TMP/app"
mkdir -p "$OUT"; rm -rf "$APP"; mv "$TMP/app" "$APP"
echo "Built $APP"
