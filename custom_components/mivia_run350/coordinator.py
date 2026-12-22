"""BLE coordinator for MiVia Run 350."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from bleak import BleakClient
from bleak_retry_connector import establish_connection

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    CONF_ADDRESS,
    CONTROL_POINT_CHARACTERISTIC_UUID,
    DOMAIN,
    DEVICE_INFO_CHARACTERISTICS,
    DEVICE_INFO_SERVICE_UUID,
    DIAGNOSTIC_CHANNELS,
    E00A_CHARACTERISTIC_UUID,
    E00A_TEST_COMMAND,
    E00A_TEST_REPLY_TIMEOUT,
    EVENT_INSTANTANEOUS_DATA,
    OPCODE_INSTANTANEOUS_DATA,
)

_LOGGER = logging.getLogger(__name__)


def _mask_address(address: str) -> str:
    """Mask the last three octets of a Bluetooth address for log output."""
    parts = address.split(":")
    if len(parts) == 6:
        return ":".join((*parts[:3], "**", "**", "**"))
    return "<redacted>"

# Mercury uses Garmin FIT field numbers as packet type codes:
# 0xFD = event packet, 0xFE = response packet.
MERCURY_EVENT_PACKET = 0xFD
MERCURY_RESPONSE_PACKET = 0xFE
MERCURY_RESPONSE_SUCCESS = 0x01

# InstantaneousDataVersion0 reads 16 bytes after skipping one payload byte:
# distance:u32 BE, steps:u32 BE, active_time:u32 BE,
# total_calories:u16 BE, active_calories:u16 BE.
INSTANTANEOUS_V0_LENGTH = 16
NOTIFICATION_TIMEOUT = 10


def parse_instantaneous_response(data: bytes) -> int | None:
    """Decode the Mercury response and return its data-structure version."""
    if (
        len(data) < 3
        or data[0] != MERCURY_RESPONSE_PACKET
        or data[1] != OPCODE_INSTANTANEOUS_DATA
    ):
        return None

    response_code = data[2]
    if response_code != MERCURY_RESPONSE_SUCCESS:
        _LOGGER.warning(
            "MiVia instantaneous request failed with response code 0x%02X",
            response_code,
        )
        return None

    if len(data) < 4:
        _LOGGER.warning(
            "Short MiVia instantaneous response: %s", data.hex(" ")
        )
        return None

    return data[3]


def parse_notification(data: bytes, struct_version: int | None) -> dict | None:
    """Decode a Mercury instantaneous-data event."""
    if (
        len(data) < 3
        or data[0] != MERCURY_EVENT_PACKET
        or data[1] != EVENT_INSTANTANEOUS_DATA
    ):
        return None

    if struct_version is None:
        _LOGGER.debug(
            "MiVia instantaneous event arrived before a successful version response: %s",
            data.hex(" "),
        )
        return None

    if struct_version != 0:
        _LOGGER.warning(
            "Unsupported MiVia instantaneous data version: %s", struct_version
        )
        return None

    # InstantaneousAssistant.processPacket() skips this first payload byte.
    payload = data[3:]
    if len(payload) < INSTANTANEOUS_V0_LENGTH:
        _LOGGER.debug(
            "Short MiVia instantaneous packet (%s bytes): %s",
            len(data),
            data.hex(" "),
        )
        return None

    return {
        "distance_raw": int.from_bytes(payload[0:4], "big"),
        "steps": int.from_bytes(payload[4:8], "big"),
        "active_time_raw": int.from_bytes(payload[8:12], "big"),
        "calories": int.from_bytes(payload[12:14], "big"),
        "active_calories": int.from_bytes(payload[14:16], "big"),
    }


class MiViaCoordinator(DataUpdateCoordinator[dict]):
    """Fetch instantaneous activity data from the watch over BLE."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.address = entry.data[CONF_ADDRESS]
        self._last_data: dict = {}
        self._e00a_test_requested = False
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(minutes=1),
        )

    def request_e00a_test(self) -> None:
        """Run the E00A test during the next successful update.

        No refresh is forced: it could overlap a scheduled one and open a
        second connection to the watch.
        """
        self._e00a_test_requested = True

    async def _async_update_data(self) -> dict:
        """Connect, subscribe to notifications and request watch data."""
        started_at = datetime.now(timezone.utc)
        packet_data: dict = {}

        def increment_counter(key: str) -> None:
            packet_data[key] = packet_data.get(key, self._last_data.get(key, 0)) + 1

        def set_stage(stage: str) -> None:
            packet_data["last_stage"] = stage
            _LOGGER.debug("MiVia stage: %s", stage)

        def record_tx(channel: str, raw: bytes) -> None:
            increment_counter("tx_count")
            packet_data["tx_last_channel"] = channel
            packet_data["tx_last_packet"] = raw.hex(" ")
            packet_data["tx_last_seen"] = datetime.now(timezone.utc)
            _LOGGER.debug("MiVia TX channel=%s payload=%s", channel, raw.hex(" "))

        set_stage("bluetooth_discovery")
        device = bluetooth.async_ble_device_from_address(
            self.hass, self.address, connectable=True
        )
        if device is None:
            increment_counter("ble_error_count")
            packet_data["connection_state"] = "not_found"
            packet_data["last_error"] = "Device not found by the Home Assistant Bluetooth scanner"
            packet_data["connection_duration"] = (datetime.now(timezone.utc) - started_at).total_seconds()
            self._last_data.update(packet_data)
            raise UpdateFailed(
                f"MiVia {_mask_address(self.address)} not found by the Home Assistant Bluetooth scanner"
            )

        debug_enabled = _LOGGER.isEnabledFor(logging.DEBUG)
        # BLEDevice has no RSSI; it comes with the last advertisement.
        service_info = bluetooth.async_last_service_info(
            self.hass, self.address, connectable=True
        )
        rssi = service_info.rssi if service_info else None
        if rssi is not None:
            self._last_data["rssi"] = rssi
        if debug_enabled:
            _LOGGER.debug(
                "MiVia BLE device selected: address=%s name=%s rssi=%s",
                _mask_address(getattr(device, "address", self.address)),
                getattr(device, "name", None),
                rssi,
            )

        instantaneous_received = asyncio.Event()
        instantaneous_struct_version: int | None = None
        diagnostic_notify_started: list[str] = []
        e00a_packets: list[str] = []
        e00a_received = asyncio.Event()

        def record_diagnostic_packet(channel: str, raw: bytes) -> None:
            """Store packet count, payload and timestamp for a GATT channel."""
            prefix = f"diag_{channel}"
            count_key = f"{prefix}_count"
            packet_data[count_key] = packet_data.get(
                count_key, self._last_data.get(count_key, 0)
            ) + 1
            packet_data[f"{prefix}_last_packet"] = raw.hex(" ")
            packet_data[f"{prefix}_last_seen"] = datetime.now(timezone.utc)
            increment_counter("rx_count")

        def instantaneous_handler(_sender, payload: bytearray) -> None:
            nonlocal instantaneous_struct_version

            raw = bytes(payload)
            record_diagnostic_packet("1011", raw)
            _LOGGER.debug("MiVia RX instantaneous %s: %s", _sender, raw.hex(" "))

            response_version = parse_instantaneous_response(raw)
            if response_version is not None:
                instantaneous_struct_version = response_version
                _LOGGER.debug(
                    "MiVia instantaneous response accepted: struct_version=%s",
                    response_version,
                )
                return

            parsed = parse_notification(raw, instantaneous_struct_version)
            if parsed is not None:
                packet_data.update(parsed)
                instantaneous_received.set()

        def make_diagnostic_handler(channel: str):
            """Create a handler that records raw packets from one GATT channel."""
            def handler(_sender, payload: bytearray) -> None:
                raw = bytes(payload)
                if channel == "e00a":
                    # A 0F 02 reply ends with the serial number. Do not keep it.
                    if raw[:2] == E00A_TEST_COMMAND:
                        raw = raw[:4]
                    e00a_packets.append(raw.hex(" "))
                    e00a_received.set()
                record_diagnostic_packet(channel, raw)
                _LOGGER.debug(
                    "MiVia RX diagnostic channel=%s sender=%s payload=%s",
                    channel,
                    _sender,
                    raw.hex(" "),
                )
            return handler

        client = None
        try:
            set_stage("connecting")
            client = await establish_connection(
                BleakClient,
                device,
                "MiVia Run 350",
                max_attempts=10,
                pair=True,
                timeout=60,
            )

            packet_data["connection_state"] = "connected"
            packet_data["ble_mtu"] = getattr(client, "mtu_size", None)
            set_stage("gatt_discovery")
            if debug_enabled:
                _LOGGER.debug(
                    "MiVia BLE connected: address=%s mtu=%s",
                    _mask_address(self.address),
                    getattr(client, "mtu_size", None),
                )
                # Dump the complete GATT database discovered by Bleak.
                for service in client.services:
                    _LOGGER.debug(
                        "MiVia GATT service: uuid=%s handle=%s",
                        service.uuid,
                        service.handle,
                    )
                    for characteristic in service.characteristics:
                        _LOGGER.debug(
                            "MiVia GATT characteristic: service=%s uuid=%s "
                            "handle=%s properties=%s",
                            service.uuid,
                            characteristic.uuid,
                            characteristic.handle,
                            characteristic.properties,
                        )
                        for descriptor in characteristic.descriptors:
                            _LOGGER.debug(
                                "MiVia GATT descriptor: characteristic=%s "
                                "uuid=%s handle=%s",
                                characteristic.uuid,
                                descriptor.uuid,
                                descriptor.handle,
                            )

            # Store the complete discovered GATT database as passive diagnostics.
            gatt_inventory = []
            for service in client.services:
                service_info = {
                    "uuid": service.uuid,
                    "handle": service.handle,
                    "characteristics": [],
                }
                for characteristic in service.characteristics:
                    service_info["characteristics"].append({
                        "uuid": characteristic.uuid,
                        "handle": characteristic.handle,
                        "properties": list(characteristic.properties),
                        "descriptors": [
                            {"uuid": descriptor.uuid, "handle": descriptor.handle}
                            for descriptor in characteristic.descriptors
                        ],
                    })
                gatt_inventory.append(service_info)
            packet_data["gatt_inventory"] = gatt_inventory
            packet_data["gatt_service_count"] = len(gatt_inventory)

            # Read only standard Device Information characteristics when exposed.
            device_info_service = next(
                (service for service in client.services
                 if service.uuid.lower() == DEVICE_INFO_SERVICE_UUID.lower()),
                None,
            )
            packet_data["device_info_service_found"] = device_info_service is not None
            if "device_info_read_status" not in self._last_data:
                device_info_status = {}
                if device_info_service is not None:
                    for key, char_uuid in DEVICE_INFO_CHARACTERISTICS.items():
                        characteristic = next(
                            (
                                char
                                for char in device_info_service.characteristics
                                if char.uuid.lower() == char_uuid.lower()
                            ),
                            None,
                        )
                        if characteristic is None:
                            device_info_status[key] = "not_present"
                            continue
                        if "read" not in {
                            prop.lower() for prop in characteristic.properties
                        }:
                            device_info_status[key] = "not_readable"
                            continue
                        try:
                            raw_value = bytes(await client.read_gatt_char(char_uuid))
                            value = (
                                raw_value.decode("utf-8", errors="replace")
                                .replace(chr(0), "")
                                .strip()
                            )
                            packet_data[key] = value or raw_value.hex(" ")
                            device_info_status[key] = "read"
                        except Exception as err:  # noqa: BLE001
                            device_info_status[key] = (
                                f"read_failed: {type(err).__name__}"
                            )
                            _LOGGER.debug(
                                "MiVia Device Information read failed for %s",
                                char_uuid,
                                exc_info=True,
                            )
                packet_data["device_info_read_status"] = device_info_status

            # Proprietary MiWell characteristics are observed passively only.
            # No battery command is sent until its protocol is verified.
            set_stage("subscribe_mercury")
            await client.start_notify(
                CONTROL_POINT_CHARACTERISTIC_UUID, instantaneous_handler
            )

            # Subscribe to every additional notify/indicate characteristic.
            # This is passive diagnostics: no undocumented writes are sent.
            known_characteristics = {
                CONTROL_POINT_CHARACTERISTIC_UUID.lower(),
            }
            channel_by_uuid = {
                uuid.lower(): channel for channel, uuid in DIAGNOSTIC_CHANNELS.items()
            }
            for service in client.services:
                for characteristic in service.characteristics:
                    uuid = characteristic.uuid.lower()
                    properties = {
                        prop.lower() for prop in characteristic.properties
                    }
                    if (
                        uuid in known_characteristics
                        or not properties.intersection({"notify", "indicate"})
                    ):
                        continue
                    channel = channel_by_uuid.get(uuid, uuid.replace("-", "")[-4:])
                    try:
                        await client.start_notify(
                            characteristic.uuid, make_diagnostic_handler(channel)
                        )
                        diagnostic_notify_started.append(characteristic.uuid)
                        _LOGGER.debug(
                            "MiVia diagnostic subscription started: channel=%s uuid=%s",
                            channel,
                            characteristic.uuid,
                        )
                    except Exception:  # noqa: BLE001
                        _LOGGER.debug(
                            "MiVia diagnostic subscription failed: %s",
                            characteristic.uuid,
                            exc_info=True,
                        )

            # Mercury.setInstantaneousAvailability(true, ...) sends exactly 40 01.
            set_stage("request_instantaneous")
            activity_command = bytes((OPCODE_INSTANTANEOUS_DATA, 0x01))
            record_tx("1011", activity_command)
            _LOGGER.debug(
                "MiVia TX instantaneous characteristic=%s response=True payload=%s",
                CONTROL_POINT_CHARACTERISTIC_UUID,
                activity_command.hex(" "),
            )
            await client.write_gatt_char(
                CONTROL_POINT_CHARACTERISTIC_UUID,
                activity_command,
                response=True,
            )

            set_stage("wait_instantaneous")
            await asyncio.wait_for(
                instantaneous_received.wait(), timeout=NOTIFICATION_TIMEOUT
            )

            # Proprietary wearable channels stay passive unless the user pressed
            # the test button. Battery polling stays disabled.
            if self._e00a_test_requested:
                self._e00a_test_requested = False
                set_stage("e00a_test")
                e00a_packets.clear()
                e00a_received.clear()
                if E00A_CHARACTERISTIC_UUID not in diagnostic_notify_started:
                    result = "not run: e00a notifications not enabled"
                else:
                    try:
                        record_tx("e00a", E00A_TEST_COMMAND)
                        await client.write_gatt_char(
                            E00A_CHARACTERISTIC_UUID,
                            E00A_TEST_COMMAND,
                            response=False,
                        )
                        try:
                            await asyncio.wait_for(
                                e00a_received.wait(), timeout=E00A_TEST_REPLY_TIMEOUT
                            )
                        except asyncio.TimeoutError:
                            pass
                        result = "reply" if e00a_packets else "no reply"
                    except Exception as err:  # noqa: BLE001
                        # A failed test must not discard the activity data.
                        _LOGGER.warning("MiVia E00A test failed", exc_info=True)
                        result = f"failed: {type(err).__name__}"
                packet_data["e00a_test_result"] = result
                packet_data["e00a_test_replies"] = list(e00a_packets)
                packet_data["e00a_test_time"] = datetime.now(timezone.utc)

            packet_data["connection_state"] = "idle"
            packet_data["last_stage"] = "complete"
            packet_data["last_success"] = datetime.now(timezone.utc)
            packet_data["connection_duration"] = (
                datetime.now(timezone.utc) - started_at
            ).total_seconds()
            self._last_data.update(packet_data)
            return dict(self._last_data)

        except asyncio.TimeoutError as err:
            increment_counter("timeout_count")
            failed_stage = packet_data.get("last_stage", "unknown")
            packet_data["connection_state"] = "timeout"
            packet_data["last_error"] = f"Timeout during {failed_stage}"
            packet_data["connection_duration"] = (
                datetime.now(timezone.utc) - started_at
            ).total_seconds()
            self._last_data.update(packet_data)
            if "steps" in self._last_data:
                _LOGGER.warning(
                    "MiVia did not send fresh instantaneous data; keeping last values"
                )
                return dict(self._last_data)
            raise UpdateFailed(
                "Connected to MiVia, but no instantaneous-data notification arrived "
                "within 10 seconds. Check the BLE connection and enable debug logging."
            ) from err
        except Exception as err:
            increment_counter("ble_error_count")
            packet_data["connection_state"] = "error"
            packet_data["last_stage"] = packet_data.get("last_stage", "unknown")
            packet_data["last_error"] = str(err).replace(
                self.address, _mask_address(self.address)
            )[:255]
            packet_data["connection_duration"] = (
                datetime.now(timezone.utc) - started_at
            ).total_seconds()
            self._last_data.update(packet_data)
            _LOGGER.exception(
                "MiVia BLE communication failed at stage %s", packet_data["last_stage"]
            )
            safe_error = str(err).replace(self.address, _mask_address(self.address))
            raise UpdateFailed(f"MiVia BLE communication failed: {safe_error}") from err
        finally:
            if client is not None and client.is_connected:
                for characteristic in (
                    CONTROL_POINT_CHARACTERISTIC_UUID,
                    *diagnostic_notify_started,
                ):
                    try:
                        await client.stop_notify(characteristic)
                    except Exception:  # noqa: BLE001
                        _LOGGER.debug(
                            "Could not stop MiVia notifications for %s",
                            characteristic,
                            exc_info=True,
                        )
                await client.disconnect()
                if debug_enabled:
                    _LOGGER.debug(
                        "MiVia BLE disconnected: address=%s", _mask_address(self.address)
                    )
