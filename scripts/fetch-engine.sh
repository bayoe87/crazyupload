#!/usr/bin/env bash
# Klipku - siapkan folder engine/ untuk dibundel ke aplikasi macOS.
# Dijalankan di mesin build, BUKAN di laptop user.
# Hasil: engine/python, engine/backend, engine/bin, engine/models, engine/fonts
set -euo pipefail

PY_VER='3.11.18'
PY_BUILD='20261124'
FF_VER='b6.1.1'
DENO_VER='v2.9.8'
FF_BASE="https://github.com/eugeneware/ffmpeg-static/releases/download/$FF_VER"

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
engine="$root/engine"
dl="$root/.download"

# arch: arm64 (Apple Silicon) atau x64 (Intel), bisa dioverride via KLIPKU_ARCH.
arch="${KLIPKU_ARCH:-$(uname -m)}"
case "$arch" in
  arm64|aarch64)
    arch='arm64'
    py_arch='aarch64-apple-darwin'
    ff_suffix='arm64'
    deno_arch='aarch64-apple-darwin'
    ;;
  x86_64|x64|amd64)
    arch='x64'
    py_arch='x86_64-apple-darwin'
    ff_suffix='x64'
    deno_arch='x86_64-apple-darwin'
    ;;
  *) echo "Arsitektur tidak didukung: $arch" >&2; exit 1 ;;
esac

py_asset="cpython-$PY_VER%2B$PY_BUILD-$py_arch-install_only.tar.gz"
py_url="https://github.com/astral-sh/python-build-standalone/releases/download/$PY_BUILD/$py_asset"

echo "Menyiapkan engine macOS ($arch)..."
rm -rf "$engine"
mkdir -p "$engine/bin" "$engine/models" "$engine/fonts" "$engine/backend" "$dl"

fetch() {
  local url="$1" out="$2"
  if [[ ! -s "$out" ]]; then
    echo "download $url"
    # File sementara dipakai supaya download yang terputus tidak dianggap valid.
    rm -f "$out.part"
    curl -fL --retry 3 --retry-delay 2 -o "$out.part" "$url"
    mv "$out.part" "$out"
  fi
}

# 1. Python standalone (python-build-standalone, relokatable).
py_tar="$dl/$py_asset"
fetch "$py_url" "$py_tar"
rm -rf "$dl/python-$arch"
mkdir -p "$dl/python-$arch"
tar -xzf "$py_tar" -C "$dl/python-$arch"
cp -R "$dl/python-$arch/python" "$engine/python"

py="$engine/python/bin/python3"
[[ -x "$py" ]] || { echo "python3 tidak ditemukan di bundle" >&2; exit 1; }

# backend/ ada di luar python/ agar bisa di-update tanpa mengganti interpreter.
py_ver_dir="$("$py" -c 'import sys; print(f"python{sys.version_info.major}.{sys.version_info.minor}")')"
site="$engine/python/lib/$py_ver_dir/site-packages"
mkdir -p "$site"
echo '../../../../backend' > "$site/klipku_backend.pth"

# 2. pip + paket (wheel resmi PyPI).
"$py" -m ensurepip --upgrade
"$py" -m pip install --no-warn-script-location --only-binary=:all: -r "$root/backend/requirements.txt"

# 3. ffmpeg + ffprobe statis dengan filter libass (ass) & vstack.
ffmpeg_url="$FF_BASE/ffmpeg-darwin-$ff_suffix"
ffprobe_url="$FF_BASE/ffprobe-darwin-$ff_suffix"
fetch "$ffmpeg_url" "$dl/ffmpeg-darwin-$ff_suffix"
fetch "$ffprobe_url" "$dl/ffprobe-darwin-$ff_suffix"
cp "$dl/ffmpeg-darwin-$ff_suffix" "$engine/bin/ffmpeg"
cp "$dl/ffprobe-darwin-$ff_suffix" "$engine/bin/ffprobe"
chmod +x "$engine/bin/ffmpeg" "$engine/bin/ffprobe"
xattr -dr com.apple.quarantine "$engine/bin/ffmpeg" "$engine/bin/ffprobe" 2>/dev/null || true
filters="$("$engine/bin/ffmpeg" -hide_banner -filters 2>&1)"
[[ "$filters" == *' ass '* && "$filters" == *' vstack '* ]] || { echo "ffmpeg tidak punya filter ass/vstack" >&2; exit 1; }

# 4. deno (runtime JS untuk yt-dlp / YouTube).
deno_url="https://github.com/denoland/deno/releases/download/$DENO_VER/deno-$deno_arch.zip"
deno_zip="$dl/deno-$deno_arch.zip"
fetch "$deno_url" "$deno_zip"
rm -rf "$dl/deno-$arch"
mkdir -p "$dl/deno-$arch"
unzip -oq "$deno_zip" -d "$dl/deno-$arch"
cp "$dl/deno-$arch/deno" "$engine/bin/deno"
chmod +x "$engine/bin/deno"
xattr -dr com.apple.quarantine "$engine/bin/deno" 2>/dev/null || true

# 5. model deteksi wajah YuNet (OpenCV Zoo, Apache-2.0).
yunet="$engine/models/face_detection_yunet_2023mar.onnx"
fetch 'https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx' "$yunet"
[[ $(stat -f%z "$yunet") -gt 100000 ]] || { echo "model YuNet tidak valid (file pointer LFS?)" >&2; exit 1; }

# 6. font caption (Google Fonts, SIL Open Font License).
fonts=(
  'Poppins-ExtraBold.ttf:ofl/poppins/Poppins-ExtraBold.ttf'
  'Poppins-SemiBold.ttf:ofl/poppins/Poppins-SemiBold.ttf'
  'Anton-Regular.ttf:ofl/anton/Anton-Regular.ttf'
  'BebasNeue-Regular.ttf:ofl/bebasneue/BebasNeue-Regular.ttf'
  'ArchivoBlack-Regular.ttf:ofl/archivoblack/ArchivoBlack-Regular.ttf'
  'Poppins-Black.ttf:ofl/poppins/Poppins-Black.ttf'
)
for entry in "${fonts[@]}"; do
  name="${entry%%:*}"
  path="${entry#*:}"
  out="$dl/$name"
  fetch "https://raw.githubusercontent.com/google/fonts/main/$path" "$out"
  [[ $(stat -f%z "$out") -gt 20000 ]] || { echo "font tidak valid: $name" >&2; exit 1; }
  cp "$out" "$engine/fonts/$name"
done
fetch 'https://raw.githubusercontent.com/google/fonts/main/ofl/poppins/OFL.txt' "$engine/fonts/OFL-Poppins.txt"

# Font tebal gaya viral (SIL OFL 1.1) — static instance via fontsource CDN.
fontsource=(
  'TikTokSans-Black.ttf:tiktok-sans'
  'Montserrat-Black.ttf:montserrat'
)
for entry in "${fontsource[@]}"; do
  name="${entry%%:*}"
  pkg="${entry#*:}"
  out="$dl/$name"
  fetch "https://cdn.jsdelivr.net/fontsource/fonts/$pkg@6.0.0/latin-900-normal.ttf" "$out"
  [[ $(stat -f%z "$out") -gt 20000 ]] || { echo "font tidak valid: $name" >&2; exit 1; }
  cp "$out" "$engine/fonts/$name"
done
fetch 'https://raw.githubusercontent.com/google/fonts/main/ofl/tiktoksans/OFL.txt' "$engine/fonts/OFL-TikTokSans.txt"
fetch 'https://raw.githubusercontent.com/google/fonts/main/ofl/montserrat/OFL.txt' "$engine/fonts/OFL-Montserrat.txt"

# 7. kode backend.
cp "$root"/backend/*.py "$root"/backend/*.sql "$engine/backend/"

# 8. uji import dengan interpreter yang akan dibundel.
"$py" -c "import fastapi, uvicorn, yt_dlp, cv2, keyring, numpy, faster_whisper, ctranslate2, google_auth_oauthlib.flow; print('imports ok', cv2.__version__, yt_dlp.version.__version__)"

size="$(du -sh "$engine" | cut -f1)"
echo "engine siap ($arch): $size"
