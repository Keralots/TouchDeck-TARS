#!/usr/bin/env bash
# Provision the gateway on a fresh Ubuntu 24.04 VM. Run ON THE VM as the tars user.
#
#   curl -fsSL <this file> | bash      # or just scp the repo over and run it
set -euo pipefail

REPO_DIR="${REPO_DIR:-$HOME/TARS}"

echo "==> system packages"
sudo apt-get update -qq
sudo apt-get install -y -qq \
  python3-venv python3-pip \
  libopus0 \
  ffmpeg \
  git \
  qemu-guest-agent

sudo systemctl enable --now qemu-guest-agent

if [[ ! -d "$REPO_DIR" ]]; then
  echo "==> expected the repo at $REPO_DIR" >&2
  echo "    copy it over first:  rsync -a ./ tars@<vm-ip>:~/TARS/" >&2
  exit 1
fi

echo "==> python environment"
cd "$REPO_DIR/gateway"
python3 -m venv .venv
./.venv/bin/pip install --quiet --upgrade pip
./.venv/bin/pip install --quiet -e ".[dev,tts-local]"

# systemd sets up the mount namespace before the process runs, so ReadWritePaths
# targets must already exist or the unit dies with status 226/NAMESPACE.
mkdir -p data "$HOME/.cache" "$HOME/piper-voices"

if [[ ! -f config.yaml ]]; then
  cp config.example.yaml config.yaml
  echo "==> wrote config.yaml from the example -- fill in the provider settings"
fi

echo "==> checking libopus binding"
./.venv/bin/python - <<'PY'
from tars.opus import Encoder, Decoder
encoder, decoder = Encoder(16000), Decoder(16000)
frame = b"\x00\x00" * 960          # one 60 ms frame at 16 kHz
packet = encoder.encode(frame)
assert len(decoder.decode(packet)) == len(frame)
print(f"    opus round-trip OK ({len(packet)} byte packet)")
PY

echo "==> checking ffmpeg"
ffmpeg -hide_banner -version | head -1

echo "==> installing the service"
sudo cp "$REPO_DIR/deploy/tars-gateway.service" /etc/systemd/system/
sudo sed -i "s|__REPO_DIR__|$REPO_DIR|g; s|__USER__|$USER|g; s|__HOME__|$HOME|g" \
  /etc/systemd/system/tars-gateway.service
sudo systemctl daemon-reload

cat <<EOF

Done. Next:

  1. Edit $REPO_DIR/gateway/config.yaml
  2. Put secrets in /etc/tars-gateway.env:
       GROQ_API_KEY=...
       TARS_AUTH_TOKEN=...   # empty disables auth
       HA_TOKEN=...          # only with home_assistant enabled
     then:  sudo chmod 600 /etc/tars-gateway.env
  3. sudo systemctl enable --now tars-gateway
  4. journalctl -u tars-gateway -f
EOF
