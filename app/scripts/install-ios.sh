#!/bin/sh
# Build the app and install it on the connected iPhone.   npm run ios   (from app/)
# DEVICE can be a device name or identifier from `xcrun devicectl list devices`; default is the first paired iPhone.
set -e
cd "$(dirname "$0")/.."
TEAM="${TEAM:-3U4384584Z}"
DEVICE="${DEVICE:-$(xcrun devicectl list devices 2>/dev/null | awk '/iPhone/ && /physical/ && /available|connected/ {for (i=1;i<=NF;i++) if ($i ~ /^[0-9A-F]{8}-[0-9A-F]{16}$/) {print $i; exit}}')}"
[ -n "$DEVICE" ] || { echo "No iPhone found. Connect and unlock it, then run again."; exit 1; }
npm run build
npx cap sync ios
xcodebuild -workspace ios/App/App.xcworkspace -scheme App -configuration Debug -destination "id=$DEVICE" \
  -derivedDataPath ios/build DEVELOPMENT_TEAM="$TEAM" CODE_SIGN_STYLE=Automatic -allowProvisioningUpdates build \
  | grep -E "error:|warning: .*provision|BUILD (SUCCEEDED|FAILED)|No profiles|requires a development team" || true
APP="ios/build/Build/Products/Debug-iphoneos/App.app"
[ -d "$APP" ] || { echo "Build did not produce the app. Run the xcodebuild line by hand to see why."; exit 1; }
xcrun devicectl device install app --device "$DEVICE" "$APP" | tail -3
echo "App installed. Open Determ Scan on the phone."
