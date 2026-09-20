#!/usr/bin/env bash
# Build our own xiaozhi-esp32 image for the Waveshare board. Run ON THE VM.
#
# Why not a release binary: all 180 published assets are Chinese, because the
# interface language is compile-time. Building also lets us bake in the
# gateway's address, so a wiped NVS no longer sends the board to the vendor's
# cloud asking to be activated.
set -euo pipefail

IDF_PATH="${IDF_PATH:-$HOME/esp/esp-idf}"
XIAOZHI_DIR="${XIAOZHI_DIR:-$HOME/esp/xiaozhi-esp32}"
OTA_URL="${OTA_URL:-http://192.168.1.10:8003/xiaozhi/ota/}"
OUT_DIR="${OUT_DIR:-$HOME/TARS/firmware/build}"

[[ -d "$IDF_PATH" ]] || { echo "No ESP-IDF at $IDF_PATH; run setup-idf.sh" >&2; exit 1; }
[[ -d "$XIAOZHI_DIR" ]] || { echo "No sources at $XIAOZHI_DIR" >&2; exit 1; }

cd "$XIAOZHI_DIR"

# Layered on top of the project's own defaults rather than editing them, so a
# git pull upstream does not collide with our settings.
cat > sdkconfig.defaults.tars <<EOF
CONFIG_BOARD_TYPE_WAVESHARE_ESP32_S3_TOUCH_LCD_1_54=y
CONFIG_LANGUAGE_EN_US=y
CONFIG_OTA_URL="$OTA_URL"
CONFIG_USE_DEVICE_AEC=y
CONFIG_USE_WECHAT_MESSAGE_STYLE=y
EOF

echo "==> console font"
bash "$(dirname "$0")/build-font.sh"

echo "==> applying display patches"
python3 "$(dirname "$0")/../firmware/patches/apply.py" "$XIAOZHI_DIR"

echo "==> configuration"
sed 's/^/    /' sdkconfig.defaults.tars

# shellcheck disable=SC1091
source "$IDF_PATH/export.sh" >/dev/null

export SDKCONFIG_DEFAULTS="sdkconfig.defaults;sdkconfig.defaults.esp32s3;sdkconfig.defaults.tars"

echo "==> set-target esp32s3"
rm -f sdkconfig
idf.py set-target esp32s3

echo "==> verifying our settings survived"
for expected in \
  'CONFIG_BOARD_TYPE_WAVESHARE_ESP32_S3_TOUCH_LCD_1_54=y' \
  'CONFIG_LANGUAGE_EN_US=y' \
  "CONFIG_OTA_URL=\"$OTA_URL\""   'CONFIG_USE_WECHAT_MESSAGE_STYLE=y'
do
  if grep -qxF "$expected" sdkconfig; then
    echo "    ok   $expected"
  else
    echo "    MISSING  $expected" >&2
    grep -n "${expected%%=*}=" sdkconfig >&2 || true
    exit 1
  fi
done

echo "==> building (this takes a while on first run)"
# Run below the gateway's priority: a build should never make TARS stutter
# mid-conversation on the same box.
nice -n 15 idf.py build

mkdir -p "$OUT_DIR"
idf.py merge-bin -o "$OUT_DIR/tars-merged.bin"

cat <<EOF

Built: $OUT_DIR/tars-merged.bin

Flash it from the workstation that has the board on USB:
  python -m esptool --port COM15 --baud 921600 write-flash 0x0 tars-merged.bin
EOF
