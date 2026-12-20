#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
swift build -c release
bundle=AirScrobble.app/Contents
mkdir -p "$bundle/MacOS"
cp "$(swift build -c release --show-bin-path)/AirScrobble" "$bundle/MacOS/"
cat > "$bundle/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict>
<key>NSAppleEventsUsageDescription</key><string>Read the current song in Music when you select Apple Music.</string>
<key>CFBundleName</key><string>AirScrobble</string>
<key>CFBundleExecutable</key><string>AirScrobble</string>
<key>CFBundleIdentifier</key><string>com.kashcotton.AirScrobble</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleShortVersionString</key><string>1.0</string>
<key>CFBundleVersion</key><string>1</string>
<key>LSMinimumSystemVersion</key><string>14.0</string>
<key>CFBundleURLTypes</key><array><dict>
<key>CFBundleURLSchemes</key><array><string>airscrobble-spotify</string></array>
</dict></array>
</dict></plist>
PLIST
codesign --force --sign - AirScrobble.app
