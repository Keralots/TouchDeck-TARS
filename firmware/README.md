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

## Why we will build our own image

All 180 prebuilt assets in release v2.5.0 are Chinese — language is a
compile-time setting, one variant per board. Building ourselves gives English,
`CONFIG_OTA_URL` baked in so the NVS dance is unnecessary, and the starting
point for the TARS-specific UI and servo control.

`deploy/setup-idf.sh` provisions ESP-IDF 6.1 on the VM; Linux builds are
markedly faster than Windows ones.

## Recovery

`firmware/backup/waveshare-factory-16MB.bin` is a full dump of the original
Waveshare firmware taken before the first flash
(sha256 `76d4795f2af0a1809d01111a6eefa167a5990f7febcbbb8f7cdb3cde0d311c16`).
It is gitignored for size. Restore with:

```bash
python -m esptool --port COM15 --baud 921600 write-flash 0x0 waveshare-factory-16MB.bin
```
