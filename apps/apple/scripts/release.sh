#!/bin/zsh
# Builds the versions you give to people. docs/runbooks/apple_apps.md says what to set up first.
#
#   apps/apple/scripts/release.sh check        compiles both releases without signing, with made-up addresses
#   apps/apple/scripts/release.sh iphone       a signed iPhone and iPad app for App Store Connect
#   apps/apple/scripts/release.sh mac          a signed Mac app for App Store Connect
#   apps/apple/scripts/release.sh mac-direct   a notarized disk image to offer on your own site
#
# Nothing goes to App Store Connect unless you add --upload to iphone or mac. mac-direct always sends its disk image to
# Apple's notary service, because that is what notarizing is.
#
# Addresses, team and bundle id come from Config/Local-Release.xcconfig. Signing uses the Apple account in Xcode, or an App
# Store Connect key named by these variables. The key file stays outside the repository.
#   GLUONS_ASC_KEY_PATH, GLUONS_ASC_KEY_ID, GLUONS_ASC_ISSUER_ID
# GLUONS_BUILD sets the build number. App Store Connect refuses one it has seen, so the default is the time in UTC.
set -eu
script=${0:A} apple=${0:A:h:h} build=${0:A:h:h}/build
usage() { sed -n '4,10p' $script | cut -c3- >&2; exit 2; }
stop() { echo "$1" >&2; exit 1; }
kind=${1:-} upload=
case $kind in check|iphone|mac|mac-direct) ;; *) usage ;; esac
if (( $# > 1 )); then
  [[ $# == 2 && $2 == --upload && ( $kind == iphone || $kind == mac ) ]] || usage
  upload=1
fi
mkdir -p $build

number=${GLUONS_BUILD:-$(date -u +%Y%m%d%H%M)}
[[ $number == <-> ]] || stop "GLUONS_BUILD must be a whole number."

xcode() {
  local log=$1; shift
  xcodebuild $@ > $log 2>&1 && return
  grep -E 'error: |\*\* |requires|No (profile|signing|account)' $log | sort -u | tail -20 >&2
  if grep -q 'is not installed. Please download and install the platform' $log; then echo "Xcode on this Mac has no iOS platform. Add it in Xcode, Settings, Components." >&2; fi
  stop "The whole log is $log"
}

# App Store Connect refuses text over these lengths, and only after everything else is uploaded.
$apple/scripts/check_store_text.py

if [[ $kind == check ]]; then
  made_up=(GLUONS_API_URL=https://api.example.com GLUONS_WEB_URL=https://app.example.com GLUONS_WEB_HOST=app.example.com
    GLUONS_PRIVACY_URL=https://example.com/privacy GLUONS_HELP_URL=https://example.com/help
    GLUONS_BUNDLE_ID=net.example-check.gluons GLUONS_TEAM_ID=ABCDE12345 GLUONS_SIGNING=Team CODE_SIGNING_ALLOWED=NO)
  for platform in macOS iOS; do
    rm -rf $build/check-$platform.xcarchive
    xcode $build/check-$platform.log archive -project $apple/Gluons.xcodeproj -scheme Gluons -destination "generic/platform=$platform" \
      -archivePath $build/check-$platform.xcarchive -derivedDataPath $build/derived-release $made_up CURRENT_PROJECT_VERSION=$number
    app=$build/check-$platform.xcarchive/Products/Applications/Gluons.app
    inside=$app; [[ $platform == macOS ]] && inside=$app/Contents
    binary=$app/Gluons; [[ $platform == macOS ]] && binary=$app/Contents/MacOS/Gluons
    # The tests can choose a server through this variable. A release must not know it.
    if strings $binary | grep -q GLUONS_TEST; then stop "The $platform release still contains test code."; fi
    [[ -f $inside/PrivacyInfo.xcprivacy || -f $inside/Resources/PrivacyInfo.xcprivacy ]] || stop "The $platform release has no privacy manifest."
    echo "$platform release compiles: $(lipo -archs $binary), $(du -sh $app | cut -f1 | tr -d ' ')"
  done
  exit
fi

local_key=()
if [[ -n ${GLUONS_ASC_KEY_PATH:-} ]]; then
  [[ -f $GLUONS_ASC_KEY_PATH ]] || stop "GLUONS_ASC_KEY_PATH names a file that isn't there."
  [[ ${GLUONS_ASC_KEY_PATH:A} != ${apple:h:h}/* ]] || stop "Keep the App Store Connect key outside the repository."
  local_key=(-authenticationKeyPath ${GLUONS_ASC_KEY_PATH:A} -authenticationKeyID ${GLUONS_ASC_KEY_ID:?} -authenticationKeyIssuerID ${GLUONS_ASC_ISSUER_ID:?})
fi

platform=macOS; [[ $kind == iphone ]] && platform=iOS
settings=$(xcodebuild -project $apple/Gluons.xcodeproj -target Gluons -configuration Release -showBuildSettings 2>/dev/null)
setting() { print -r -- $settings | sed -n "s/^ *$1 = //p" | head -1; }
team=$(setting GLUONS_TEAM_ID) version=$(setting MARKETING_VERSION)
[[ -n $team ]] || stop "Set GLUONS_TEAM_ID in Config/Local-Release.xcconfig. Copy Config/Local.xcconfig.example to start."
if [[ $kind == mac-direct && -z ${GLUONS_ASC_KEY_PATH:-} && -z ${GLUONS_NOTARY_PROFILE:-} ]]; then
  stop "Notarizing needs an App Store Connect key (GLUONS_ASC_*), or GLUONS_NOTARY_PROFILE from \"xcrun notarytool store-credentials\"."
fi

out=$build/$kind-$version-$number
mkdir -p $out
archive=$out/Gluons.xcarchive
echo "Archiving Gluons $version ($number) for $platform"
xcode $out/archive.log archive -project $apple/Gluons.xcodeproj -scheme Gluons -destination "generic/platform=$platform" -archivePath $archive \
  -derivedDataPath $build/derived-release -allowProvisioningUpdates $local_key CURRENT_PROJECT_VERSION=$number

method=app-store-connect; [[ $kind == mac-direct ]] && method=developer-id
options=$out/ExportOptions.plist
rm -f $options
plutil -create xml1 $options
plutil -insert method -string $method $options
plutil -insert teamID -string $team $options
plutil -insert signingStyle -string automatic $options
plutil -insert destination -string ${${upload:+upload}:-export} $options
if [[ $method == app-store-connect ]]; then
  plutil -insert uploadSymbols -bool true $options
  # The number above is the one people report, so Apple must not change it.
  plutil -insert manageAppVersionAndBuildNumber -bool false $options
fi
xcode $out/export.log -exportArchive -archivePath $archive -exportPath $out -exportOptionsPlist $options -allowProvisioningUpdates $local_key

if [[ -n $upload ]]; then
  echo "Uploaded build $number. App Store Connect emails you when it is ready to test. Nothing is released until you submit it there."
  exit
fi
if [[ $kind != mac-direct ]]; then
  echo "Signed, not uploaded: $out"
  exit
fi

app=$out/Gluons.app image=$out/Gluons-$version.dmg
codesign --verify --deep --strict $app
stage=$(mktemp -d)
trap 'rm -rf $stage' EXIT
ditto $app $stage/Gluons.app
ln -s /Applications $stage/Applications
hdiutil create -quiet -volname Gluons -srcfolder $stage -format UDZO -ov $image
codesign --sign "$(codesign -dvv $app 2>&1 | sed -n 's/^Authority=\(Developer ID Application.*\)/\1/p' | head -1)" --timestamp $image
if [[ -n ${GLUONS_NOTARY_PROFILE:-} ]]; then
  notary=(--keychain-profile $GLUONS_NOTARY_PROFILE)
else
  notary=(--key ${GLUONS_ASC_KEY_PATH:A} --key-id $GLUONS_ASC_KEY_ID --issuer $GLUONS_ASC_ISSUER_ID)
fi
echo "Asking Apple to notarize it. This usually takes a few minutes."
xcrun notarytool submit $image $notary --wait --output-format json > $out/notary.json || true
if [[ $(plutil -extract status raw -o - $out/notary.json 2>/dev/null) != Accepted ]]; then
  id=$(plutil -extract id raw -o - $out/notary.json 2>/dev/null) && xcrun notarytool log $id $notary >&2
  stop "Apple did not notarize it. The answer is $out/notary.json"
fi
xcrun stapler staple -q $image
xcrun stapler validate -q $image
# What a Mac asks before it opens a download.
spctl --assess --type open --context context:primary-signature $image
echo "Notarized and ready to offer: $image"
