#!/usr/bin/env bash
# Build our own xiaozhi-esp32 image for the Waveshare board. Run ON THE VM.
#
# Why not a release binary: all 180 published assets are Chinese, because the
# interface language is compile-time. Building also lets us bake in the
# gateway's address, so a wiped NVS no longer sends the board to the vendor's
# cloud asking to be activated.
set -euo pipefail

# Resolved before the cd below; a relative $0 means nothing from there.
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

IDF_PATH="${IDF_PATH:-$HOME/esp/esp-idf}"
XIAOZHI_DIR="${XIAOZHI_DIR:-$HOME/esp/xiaozhi-esp32}"
OTA_URL="${OTA_URL:?set OTA_URL, e.g. http://<vm-ip>:8003/xiaozhi/ota/}"
OUT_DIR="${OUT_DIR:-$HOME/TARS/firmware/build}"
# A WakeNet model name (wn9_computer_tts) picks one of Espressif's trained
# detectors. Anything else is a phrase for MultiNet7, the English command
# recogniser, which takes plain words -- the only way to get "hey tars"
# without Espressif training a model. Less robust than a trained WakeNet, so
# keep a WakeNet image to fall back on.
WAKE_WORD="${WAKE_WORD:-hey tars}"
# MultiNet only, in percent; lower is more sensitive. Upstream's 20 missed
# about half the time: every "hey tars" it did catch scored 0.21-0.29, so the
# misses were sitting just under the line.
WAKE_THRESHOLD="${WAKE_THRESHOLD:-12}"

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

# sdkconfig.defaults.esp32s3 switches the Chinese model on; a later defaults
# file can only turn it off by saying so.
case "$WAKE_WORD" in
  wn*)
    wake_symbol="CONFIG_SR_WN_${WAKE_WORD^^}"
    wake_expected=("$wake_symbol=y" 'CONFIG_USE_AFE_WAKE_WORD=y')
    if [[ "$wake_symbol" != CONFIG_SR_WN_WN9_NIHAOXIAOZHI_TTS ]]; then
      echo '# CONFIG_SR_WN_WN9_NIHAOXIAOZHI_TTS is not set' >> sdkconfig.defaults.tars
    fi
    printf '%s\n' "${wake_expected[@]}" >> sdkconfig.defaults.tars
    image_tag="${WAKE_WORD#wn9_}"
    ;;
  *)
    wake_expected=(
      'CONFIG_USE_CUSTOM_WAKE_WORD=y'
      "CONFIG_CUSTOM_WAKE_WORD=\"$WAKE_WORD\""
      'CONFIG_SR_MN_EN_MULTINET7_QUANT=y'
    )
    cat >> sdkconfig.defaults.tars <<EOF
# CONFIG_SR_WN_WN9_NIHAOXIAOZHI_TTS is not set
CONFIG_USE_CUSTOM_WAKE_WORD=y
CONFIG_CUSTOM_WAKE_WORD="$WAKE_WORD"
CONFIG_CUSTOM_WAKE_WORD_DISPLAY="$WAKE_WORD"
CONFIG_CUSTOM_WAKE_WORD_THRESHOLD=$WAKE_THRESHOLD
CONFIG_SR_MN_CN_NONE=y
CONFIG_SR_MN_EN_MULTINET7_QUANT=y
EOF
    image_tag="${WAKE_WORD// /-}"
    ;;
esac

echo "==> console font"
bash "$SCRIPT_DIR/build-font.sh"

echo "==> applying display patches"
python3 "$SCRIPT_DIR/../firmware/patches/apply.py" "$XIAOZHI_DIR"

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
  "CONFIG_OTA_URL=\"$OTA_URL\""   'CONFIG_USE_WECHAT_MESSAGE_STYLE=y' \
  "${wake_expected[@]}"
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

# One file per partition plus esptool's own flash_args, never a merged image.
# A merged image starts at 0x0 and pads every gap with 0xFF, which includes
# NVS at 0x9000: flashing one wiped the Wi-Fi credentials and dropped the board
# into its pairing hotspot. flash_args names only the partitions we built.
image="$OUT_DIR/tars-$image_tag"
rm -rf "$image"
mkdir -p "$image"
cp build/flash_args "$image/"
sed -n 's/^0x[0-9a-fA-F]* //p' build/flash_args | while read -r part; do
  mkdir -p "$image/$(dirname "$part")"
  cp "build/$part" "$image/$part"
done
if grep -q '^0x9000 ' "$image/flash_args"; then
  echo "flash_args writes NVS at 0x9000; refusing to package it" >&2
  exit 1
fi

cat <<EOF

Built: $image/  (wake word: $WAKE_WORD)

Copy the directory to the workstation with the board on USB. Check it is
TARS first -- other ESP32 projects share the desk and the COM port moves:
  python -m esptool --port COMx read-mac      # must be ${BOARD_MAC:-the MAC of your board}
then, from inside the directory:
  python -m esptool --port COMx --baud 921600 write-flash @flash_args
EOF
