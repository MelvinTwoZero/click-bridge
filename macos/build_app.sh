#!/bin/bash
# Build "Click Bridge.app" (a thin launcher around this checkout) into /Applications.
# The app runs the code in this folder with .venv, so code edits need no rebuild;
# rebuild only after moving the folder or recreating the venv.
set -euo pipefail
cd "$(dirname "$0")/.."
PROJECT="$(pwd)"
DEST="${1:-/Applications}"
APP="$DEST/Click Bridge.app"
PY_BASE="$(.venv/bin/python -c 'import sys; print(sys.base_prefix)')"
PY_VER="$(.venv/bin/python -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")')"
BUILD="$(mktemp -d)"

clang -O2 -o "$BUILD/ClickBridge" macos/launcher.c \
  -DPROJECT_DIR="\"$PROJECT\"" \
  -I"$PY_BASE/include/python$PY_VER" -L"$PY_BASE/lib" -lpython"$PY_VER" \
  -Wl,-rpath,"$PY_BASE/lib"

# icon: SVG -> PNG (Quick Look) -> iconset -> icns
qlmanage -t -s 1024 -o "$BUILD" macos/icon.svg >/dev/null 2>&1
ICONSET="$BUILD/ClickBridge.iconset"; mkdir "$ICONSET"
for s in 16 32 128 256 512; do
  sips -z $s $s "$BUILD/icon.svg.png" --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
  sips -z $((s*2)) $((s*2)) "$BUILD/icon.svg.png" --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET" -o "$BUILD/ClickBridge.icns"

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp "$BUILD/ClickBridge" "$APP/Contents/MacOS/ClickBridge"
cp "$BUILD/ClickBridge.icns" "$APP/Contents/Resources/ClickBridge.icns"
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>Click Bridge</string>
  <key>CFBundleDisplayName</key><string>Click Bridge</string>
  <key>CFBundleIdentifier</key><string>local.clickbridge</string>
  <key>CFBundleExecutable</key><string>ClickBridge</string>
  <key>CFBundleIconFile</key><string>ClickBridge</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>0.1</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSMinimumSystemVersion</key><string>12.0</string>
  <key>LSApplicationCategoryType</key><string>public.app-category.healthcare-fitness</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSBluetoothAlwaysUsageDescription</key><string>Click Bridge connects to your Zwift Click controllers.</string>
  <key>NSLocalNetworkUsageDescription</key><string>Click Bridge lets MyWhoosh on your network find and use the Click controllers.</string>
  <key>NSBonjourServices</key><array><string>_openbikecontrol._tcp</string></array>
</dict></plist>
PLIST
codesign --force -s - "$APP"
rm -rf "$BUILD"
echo "built $APP"
