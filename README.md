# MiVia Run 350 for Home Assistant

Experimental custom integration for reading data from the **MiVia Run 350** over BLE.

> **Status: proof of concept.** The integration has been tested on one MiVia Run 350 device. BLE packet decoding is based on protocol behavior observed while studying the watch and its companion app; no app code, APK, firmware, or vendor library is included here.

## Current scope

- Connect to the watch using its Bluetooth address.
- Attempt BLE pairing/bonding before connecting. If the watch requires a passkey, the Bluetooth host must be able to handle the pairing prompt; this integration does not guess or hardcode a PIN.
- Subscribe to the Mercury control-point notification characteristic.
- Send the instantaneous-data enable command `40 01`.
- Decode version-0 instantaneous packets.
- Expose steps, total calories, active calories, raw distance, and raw active time.
- Expose RSSI and raw advertisement metadata from Home Assistant's Bluetooth scanner. Advertisement lookup uses `connectable=False` to include non-connectable scanner observations; the GATT connection itself still uses a connectable device.
- Expose experimental BLE diagnostics for notification traffic and connection state.
- Expose proprietary E00A service, characteristic, GATT properties, and CCCD discovery metadata as separate diagnostic sensors; these describe the vendor-specific channel, not a standard battery service.
- Read the standard Bluetooth Device Information Service when available (firmware, software, hardware, model, and manufacturer revisions).
- Expose the discovered GATT service/characteristic/descriptor inventory and standard battery-service capability diagnostics.
- Provide a one-shot **Test E00A** button that sends `0F 02` only when explicitly pressed; the result distinguishes a notification with the `0F 02` prefix, another notification, or no notification.

The version-0 Mercury payload is decoded as big-endian fields: distance (u32), steps (u32), active time (u32), total calories (u16), active calories (u16). Distance and active-time fields are exposed as raw values because their units/scaling have not yet been independently verified.

Battery polling is currently disabled. In the decompiled legacy API, `0F 17` is `getBatteryLevel()` and is written to the proprietary `e00a` characteristic; its parser expects a response with the charging flag in byte 2 (`0` means charging) and battery percentage in byte 3. However, the Run/Mercury app flow has no call site for the legacy `requestBatteryLevel()` API, and the tested Run 350 returned no notification to this command. Its existence in the shared library therefore does not prove that this firmware supports it. If the standard Battery Service (`180F`) is exposed, the integration reads Battery Level (`2A19`) and, when available, Battery Power State (`2A1A`) or legacy Battery Level State (`2A1B`, raw only) and Battery Level Status (`2BED`). The tested watch did not expose `180F`. Proprietary wearable characteristics are monitored passively during normal updates; the `0F 02` device-UUID diagnostic write occurs only after an explicit button press. E00A payloads are redacted to avoid retaining a possible device UUID.

## Install manually

1. Copy `custom_components/mivia_run350` into `/config/custom_components/mivia_run350`.
2. Restart Home Assistant.
3. Open **Settings → Devices & services → Add integration**.
4. Search for **MiVia Run 350** and enter the watch's Bluetooth address.
5. Keep the watch close to a Home Assistant Bluetooth adapter or Bluetooth proxy.
6. On first connection, allow up to 60 seconds for BLE pairing. If the watch asks for a passkey, enter the code requested by the watch/operating system. No default PIN is assumed.

The watch must be available to Home Assistant's Bluetooth scanner. Close the vendor phone app while testing because it may hold the BLE connection.

## Known limitations

- The integration opens a BLE connection for each refresh and requests instantaneous activity data. Proprietary wearable channels are monitored passively; battery polling is not implemented because its command has not been verified.
- A fresh instantaneous notification is expected within 10 seconds. If the watch is unavailable during startup, the integration remains loaded and retries on its normal coordinator interval; sensor values remain unavailable until the first successful read.
- Only Mercury protocol structure version 0 is decoded.
- Heart-rate events and historical activity/sleep data are not implemented yet.
- The watch's advertised address may be private/randomized on some firmware; if it changes, reconfigure the integration.
- No claim is made that this prototype is stable or compatible with every Home Assistant release.

## Tested watch firmware

The following versions were reported for the test device:

| Component | Version |
| --- | --- |
| Software | `0.0.2.4` |
| BLE | `00.03.03.10` |
| OHR | `7804` |
| GPS | `3` |

## Current BLE connection issue

The watch is advertised to Home Assistant as `FF:03:A6:F1:53:FA`. A Bluetooth proxy may appear as the advertisement `source`; that source address is the receiving Bluetooth adapter/proxy, not the watch address.

The prototype attempts BLE pairing (`pair=True`) and allows up to 60 seconds for the connection attempt. BlueZ previously reported `org.bluez.Error.ConnectionAttemptFailed: Page Timeout`, and ESPHome Bluetooth Proxy reported GATT connection errors. These indicate connection-layer problems, not proof of an incorrect passkey or a packet-decoding problem.

## Diagnostics and debug logging

The integration exposes diagnostic entities for the last known connection state and communication stage, last error, BLE error and timeout counters, TX/RX packet counters, last transmitted packet/channel/time, last successful update, connection duration, and per-characteristic notification counts/last payload/last-seen timestamps. These values are retained between refreshes where possible. Raw payloads are available in the diagnostic entities and DEBUG logs. Unknown notification payloads are recorded without sending undocumented commands.

Bluetooth addresses are masked in integration log messages. Raw packet payloads can still contain device-specific or personal information; review logs before sharing them publicly.

Add to `configuration.yaml`:

```yaml
logger:
  default: warning
  logs:
    custom_components.mivia_run350: debug
    bleak: debug
```

Restart Home Assistant and inspect the logs if setup fails. Raw notifications from proprietary wearable channels are exposed as passive BLE diagnostics, with E00A payloads redacted. Normal refreshes send only the confirmed Mercury `40 01` command; `0F 02` is sent only after pressing the diagnostic button.

## License

The original integration code in this repository is licensed under the MIT License. This does not grant rights to MiVia/Mio-Magellan trademarks, firmware, companion-app code, or other third-party materials.
