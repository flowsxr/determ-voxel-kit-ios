#!/bin/sh
# Archive Determ Scan and upload it to App Store Connect (TestFlight).   From app/:
#   npm run testflight -- <build-number>          archive, export and upload
#   npm run testflight -- <build-number> --dry    archive and export only (nothing leaves the Mac)
#
# Needs an App Store Connect app record for com.flowsxr.determ (Apple has no API to create one: do it once on
# appstoreconnect.apple.com) and an API key for team FLOWXR (3U4384584Z). The key is looked for in
# ~/.appstoreconnect/private_keys; set ASC_ISSUER_ID (App Store Connect -> Users and Access -> Integrations),
# and ASC_KEY_ID or ASC_KEY_PATH to use another key. Without ASC_ISSUER_ID the account signed in to Xcode is used.
# The build number must be higher than every build already uploaded for this version.
set -e
cd "$(dirname "$0")/.."
BUILD="${1:?usage: npm run testflight -- <build-number> [--dry]}"
DEST=upload; [ "${2:-}" = "--dry" ] && DEST=export
TEAM="${TEAM:-3U4384584Z}"
KEY_ID="${ASC_KEY_ID:-F26W9MD3G9}"
KEY="${ASC_KEY_PATH:-$HOME/.appstoreconnect/private_keys/AuthKey_$KEY_ID.p8}"
set -- -allowProvisioningUpdates
[ -n "${ASC_ISSUER_ID:-}" ] && set -- "$@" -authenticationKeyPath "$KEY" -authenticationKeyID "$KEY_ID" -authenticationKeyIssuerID "$ASC_ISSUER_ID"

npm test
npm run build
npx cap sync ios

OUT=ios/build/release
rm -rf "$OUT"
xcodebuild archive -workspace ios/App/App.xcworkspace -scheme App -configuration Release \
  -destination 'generic/platform=iOS' -archivePath "$OUT/DetermScan.xcarchive" -derivedDataPath ios/build \
  DEVELOPMENT_TEAM="$TEAM" CODE_SIGN_STYLE=Automatic CURRENT_PROJECT_VERSION="$BUILD" "$@" \
  | grep -E "error:|\*\* ARCHIVE" || true
[ -d "$OUT/DetermScan.xcarchive" ] || { echo "Archive failed. Run the xcodebuild line by hand to see why."; exit 1; }

cat > "$OUT/ExportOptions.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>method</key><string>app-store-connect</string>
<key>teamID</key><string>$TEAM</string>
<key>signingStyle</key><string>automatic</string>
<key>destination</key><string>$DEST</string>
<key>manageAppVersionAndBuildNumber</key><false/>
</dict></plist>
PLIST

xcodebuild -exportArchive -archivePath "$OUT/DetermScan.xcarchive" -exportPath "$OUT/export" \
  -exportOptionsPlist "$OUT/ExportOptions.plist" "$@" > "$OUT/export.log" 2>&1 || true
grep -E "error|\*\* EXPORT|Upload" "$OUT/export.log" | sort -u || true
grep -q "EXPORT SUCCEEDED" "$OUT/export.log" || { echo "Export failed. Signing for the App Store needs ASC_ISSUER_ID set, or the FLOWXR account signed in to Xcode."; exit 1; }
echo "Done: build $BUILD ($DEST). Output in app/$OUT."
