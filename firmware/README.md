# Firmware

The board runs `78/xiaozhi-esp32` (MIT). We do not write firmware from scratch —
it already solves ES7210 echo cancellation, ESP-SR wake word, Opus streaming,
the LCD emotion UI, and device-side MCP for servo/GPIO control.

Board: **Waveshare ESP32-S3-Touch-LCD-1.54**
Chip: ESP32-S3 rev 0.2, 8 MB PSRAM, 16 MB flash
MAC / Device-Id: `aa:bb:cc:dd:ee:01` (softAP is `…:61`)
Serial: native USB CDC, VID `303A` PID `1001`

## Buttons

Derived from `main/boards/waveshare/esp32-s3-touch-lcd-1.54/`. Worth knowing
before poking at it: the obvious-looking PLUS button is volume, not talk, and a
long press on PWR turns the board off.

| Button | GPIO | Action |
|---|---|---|
| PWR | 5 | **single click — start/stop a conversation** (`ToggleChatState`) |
| PWR | 5 | long press — power off |
| PWR | 5 | double click — toggle backlight |
| PWR | 5 | triple click — re-enter Wi-Fi config mode |
| PLUS / VOL+ | 4 | volume up (long press: max) |
| BOOT / VOL− | 0 | volume down (long press: mute) |

A click starts listening; the board closes the turn on its own VAD. It is not
push-to-talk, so holding it does nothing useful.

## Partition layout

| Name | Offset | Size |
|---|---|---|
| nvs | `0x9000` | `0x4000` |
| otadata | `0xd000` | `0x2000` |
| ota_0 | `0x20000` | `0x3f0000` |
| ota_1 | `0x410000` | `0x3f0000` |
| assets | `0x800000` | `0x800000` |

## Pointing the board at our gateway

`Ota::GetCheckVersionUrl()` reads NVS namespace `wifi`, key `ota_url`, and
falls back to the compile-time `CONFIG_OTA_URL` (`api.tenclass.net`) when it is
empty. The gateway's reply then supplies `websocket.url`, which the firmware
stores in NVS namespace `websocket`.

**The Wi-Fi credentials and `ota_url` share one NVS namespace.** Saving Wi-Fi
from the config portal without re-entering the OTA URL wipes it, and the board
silently goes back to the official Chinese server and demands activation. Set
both in one write.

The reliable way is to build the NVS image directly rather than using the
portal:

```
key,type,encoding,value
wifi,namespace,,
ssid,data,string,<ssid>
password,data,string,<password>
channel,data,u8,<channel>
ota_url,data,string,http://192.168.1.10:8003/xiaozhi/ota/
```

```bash
python -m esp_idf_nvs_partition_gen generate wifi.csv nvs.bin 0x4000
python -m esptool --port COM15 --baud 921600 write-flash 0x9000 nvs.bin
```

Keys are `ssid`, `ssid1` … `ssid9` (no suffix for the first entry) per
`78/esp-wifi-connect/ssid_manager.cc`. Delete the CSV afterwards — it holds the
Wi-Fi password in clear text.

To reset the board to a clean config: `esptool erase-region 0x9000 0x4000`.

## Building our own image

All 180 prebuilt assets in release v2.5.0 are Chinese — language is a
compile-time setting, one variant per board. `deploy/setup-idf.sh` provisions
ESP-IDF 6.1 on the VM (Linux builds are markedly faster than Windows ones) and
`deploy/build-firmware.sh` builds it.

Our settings live in `sdkconfig.defaults.tars`, layered on top of the project's
own defaults so an upstream `git pull` does not collide with them:

| Option | Why |
|---|---|
| `BOARD_TYPE_WAVESHARE_ESP32_S3_TOUCH_LCD_1_54` | this board |
| `LANGUAGE_EN_US` | the published builds are Chinese only |
| `OTA_URL` | points at the gateway, so a wiped NVS no longer sends the board to the vendor's cloud for activation |
| `USE_DEVICE_AEC` | echo cancellation on the ES7210 — **see the warning below** |
| `USE_WECHAT_MESSAGE_STYLE` | scrolling chat log instead of a large emoji face |

The build script verifies each of these survived `set-target` and aborts if one
did not, rather than quietly producing a Chinese image twenty minutes later.

### USE_DEVICE_AEC changes the conversation protocol

Enabling it does more than clean up echo: the board switches to **realtime**
mode, streams audio continuously, and **never sends `listen stop`**. A server
written for the turn-based `auto`/`manual` modes will capture exactly one
utterance and then go deaf, because nothing ever reopens the capture window.
`tars/session.py` handles this by segmenting turns itself and reopening capture
after each reply. Worth the trouble: the result is conversation with no button
presses between turns.

Whisper also hands back invented punctuation for the silence that realtime mode
delivers constantly, which the gateway filters — see `is_speech()`.

### The display

`CONFIG_USE_WECHAT_MESSAGE_STYLE` selects an entirely different `SetupUI()` in
`main/display/lcd_display.cc`: a scrolling message log in `content_` instead of
the emoji box, keeping the status bar with Wi-Fi, battery and clock. It already
prunes history at `MAX_MESSAGES` — 40 with PSRAM, 20 without — so a long
conversation does not grow without bound.

Dark mode does not need a firmware change: `self.screen.set_theme` is an MCP
tool, and the gateway asserts theme, volume and brightness on every connection
(`device:` in `config.yaml`). The board persists them, so a stray long-press on
the volume button no longer leaves it silently muted.

## Recovery

`firmware/backup/waveshare-factory-16MB.bin` is a full dump of the original
Waveshare firmware taken before the first flash
(sha256 `76d4795f2af0a1809d01111a6eefa167a5990f7febcbbb8f7cdb3cde0d311c16`).
It is gitignored for size. Restore with:

```bash
python -m esptool --port COM15 --baud 921600 write-flash 0x0 waveshare-factory-16MB.bin
```
