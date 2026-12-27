#!/usr/bin/env bash
# build-dmg.sh
# Packs dist/Telltale Analysis.app (made by `pyinstaller packaging/telltale.spec`
# on a Mac) into dist/Telltale-Analysis-<version>-macOS-<arch>.dmg: a disk
# image with the app and a shortcut to Applications to drag it onto.
#
#   bash packaging/macos/build-dmg.sh AppleSilicon     (or Intel)
#
# The app isn't signed with an Apple Developer ID, so it gets an "ad-hoc"
# signature (Apple silicon Macs won't run unsigned code at all). The first
# time it's opened, macOS asks the user to allow it: see the README.
set -euo pipefail

ARCH="${1:-$(uname -m)}"
APP="dist/Telltale Analysis.app"
VERSION="$(python -c "from importlib.metadata import version; print(version('telltale-analysis'))")"
DMG="dist/Telltale-Analysis-${VERSION}-macOS-${ARCH}.dmg"

[ -d "$APP" ] || { echo "No $APP: run pyinstaller packaging/telltale.spec first" >&2; exit 1; }

# The FFmpeg program comes in as a data file: make sure it can run.
find "$APP" -path "*imageio_ffmpeg/binaries/*" -type f -exec chmod +x {} +

# Sign everything ad hoc, from the inside out (--deep), so macOS accepts the bundle.
codesign --force --deep --sign - "$APP"
codesign --verify --deep --strict "$APP"

STAGE="$(mktemp -d)"
cp -R "$APP" "$STAGE/"
ln -s /Applications "$STAGE/Applications"
rm -f "$DMG"
hdiutil create -volname "Telltale Analysis ${VERSION}" -srcfolder "$STAGE" \
    -fs HFS+ -format UDZO -ov "$DMG"
rm -rf "$STAGE"
echo "==> $DMG"
