#!/usr/bin/env bash
# Buat build/icon.icns dari build/icon.png (dibutuhkan electron-builder untuk macOS).
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
src="$root/build/icon.png"
tmp="$(mktemp -d "${TMPDIR:-/tmp}/klipku-icon.XXXXXX")"
iconset="$tmp/Klipku.iconset"
mkdir -p "$iconset"
trap 'rm -rf "$tmp"' EXIT

# nama file iconset : ukuran piksel
entries=(
  "icon_16x16.png:16"
  "icon_16x16@2x.png:32"
  "icon_32x32.png:32"
  "icon_32x32@2x.png:64"
  "icon_128x128.png:128"
  "icon_128x128@2x.png:256"
  "icon_256x256.png:256"
  "icon_256x256@2x.png:512"
  "icon_512x512.png:512"
  "icon_512x512@2x.png:1024"
)

for entry in "${entries[@]}"; do
  name="${entry%%:*}"
  px="${entry##*:}"
  sips -z "$px" "$px" "$src" --out "$iconset/$name" >/dev/null
done

iconutil -c icns "$iconset" -o "$root/build/icon.icns"
echo "icon.icns siap: $root/build/icon.icns"
