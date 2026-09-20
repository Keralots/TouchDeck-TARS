#!/usr/bin/env bash
# Build environment for the ESP32-S3 firmware. Run ON THE VM.
#
# We build our own image rather than flashing a release binary: the published
# builds are Chinese-only (language is compile-time, one variant per board),
# and building lets us bake in the gateway's OTA URL so the board never has to
# be told where home is.
#
# Linux builds are markedly faster than Windows ones, and the VM has the cores.
set -euo pipefail

IDF_VERSION="${IDF_VERSION:-v6.1}"
IDF_PATH="${IDF_PATH:-$HOME/esp/esp-idf}"
XIAOZHI_DIR="${XIAOZHI_DIR:-$HOME/esp/xiaozhi-esp32}"
TARGET="${TARGET:-esp32s3}"

echo "==> build dependencies"
sudo apt-get update -qq
sudo apt-get install -y -qq \
  git wget flex bison gperf python3 python3-pip python3-venv \
  cmake ninja-build ccache libffi-dev libssl-dev dfu-util libusb-1.0-0

mkdir -p "$(dirname "$IDF_PATH")"

if [[ ! -d "$IDF_PATH/.git" ]]; then
  echo "==> cloning ESP-IDF $IDF_VERSION (this is a few GB)"
  git clone --depth 1 -b "$IDF_VERSION" --recursive \
    https://github.com/espressif/esp-idf.git "$IDF_PATH"
else
  echo "==> ESP-IDF already present at $IDF_PATH"
fi

echo "==> installing toolchain for $TARGET"
"$IDF_PATH/install.sh" "$TARGET"

if [[ ! -d "$XIAOZHI_DIR/.git" ]]; then
  echo "==> cloning xiaozhi-esp32"
  git clone --depth 1 https://github.com/78/xiaozhi-esp32.git "$XIAOZHI_DIR"
else
  echo "==> xiaozhi-esp32 already present at $XIAOZHI_DIR"
fi

echo
echo "Done. To build:"
echo "  source $IDF_PATH/export.sh"
echo "  cd $XIAOZHI_DIR && idf.py set-target $TARGET && idf.py build"
