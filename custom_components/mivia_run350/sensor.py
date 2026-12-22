"""Sensor platform for MiVia Run 350."""

from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import EntityCategory, PERCENTAGE
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import MiViaCoordinator

E00A_SERVICE_UUID = "0a0aee03-0a00-1000-8000-00805f9b34fb"
E00A_CHARACTERISTIC_UUID = "0a0ae00a-0a00-1000-8000-00805f9b34fb"
CCCD_UUID = "00002902-0000-1000-8000-00805f9b34fb"

E00A_GATT_METRICS = (
    ("service_found", "E00A service found"),
    ("characteristic_found", "E00A characteristic found"),
    ("characteristic_handle", "E00A characteristic handle"),
    ("gatt_properties", "E00A GATT properties"),
    ("cccd_found", "E00A CCCD found"),
    ("cccd_handle", "E00A CCCD handle"),
)


def _get_e00a_gatt_info(coordinator: MiViaCoordinator) -> dict:
    """Return E00A GATT metadata from the latest discovered inventory."""
    result = {
        "service_found": False,
        "characteristic_found": False,
        "characteristic_handle": None,
        "gatt_properties": None,
        "cccd_found": False,
        "cccd_handle": None,
    }
    for service in coordinator.data.get("gatt_inventory", []):
        if str(service.get("uuid", "")).lower() == E00A_SERVICE_UUID:
            result["service_found"] = True
        for characteristic in service.get("characteristics", []):
            if str(characteristic.get("uuid", "")).lower() != E00A_CHARACTERISTIC_UUID:
                continue
            result["characteristic_found"] = True
            result["characteristic_handle"] = characteristic.get("handle")
            properties = characteristic.get("properties", [])
            result["gatt_properties"] = ", ".join(
                sorted(str(item) for item in properties)
            )
            for descriptor in characteristic.get("descriptors", []):
                if str(descriptor.get("uuid", "")).lower() == CCCD_UUID:
                    result["cccd_found"] = True
                    result["cccd_handle"] = descriptor.get("handle")
            return result
    return result


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    """Set up MiVia sensors."""
    coordinator: MiViaCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [
            MiViaStepsSensor(coordinator, entry),
            MiViaBatterySensor(coordinator, entry),
            MiViaCaloriesSensor(coordinator, entry),
            MiViaActiveCaloriesSensor(coordinator, entry),
            MiViaDistanceRawSensor(coordinator, entry),
            MiViaActiveTimeRawSensor(coordinator, entry),
            MiViaRssiSensor(coordinator, entry),
            MiViaGattInventorySensor(coordinator, entry),
            *[
                MiViaE00aGattSensor(coordinator, entry, metric)
                for metric in E00A_GATT_METRICS
            ],
            MiViaE00aTestSensor(coordinator, entry),
            *[
                MiViaSystemDiagnosticSensor(coordinator, entry, key, name, icon)
                for key, name, icon in (
                    ("firmware_revision", "Firmware revision", "mdi:chip"),
                    ("software_revision", "Software revision", "mdi:code-tags"),
                    ("hardware_revision", "Hardware revision", "mdi:memory"),
                    ("model_number", "BLE model number", "mdi:watch"),
                    ("manufacturer_name", "BLE manufacturer", "mdi:factory"),
                )
            ],
            *[
                MiViaDiagnosticSensor(coordinator, entry, channel, metric)
                for channel in ("e00a", "1011", "e00f", "e010", "e011", "1012")
                for metric in ("count", "last_packet", "last_seen")
            ],
            *[
                MiViaSystemDiagnosticSensor(coordinator, entry, key, name, icon)
                for key, name, icon in (
                    ("ble_mtu", "BLE MTU", "mdi:arrow-left-right"),
                    ("device_info_service_found", "Device Information service found", "mdi:bluetooth-settings"),
                    ("standard_battery_service_found", "Standard Battery Service found", "mdi:battery"),
                    ("battery_level_characteristic_found", "Battery Level characteristic found", "mdi:battery-outline"),
                    ("battery_power_state_characteristic_found", "Battery Power State characteristic found", "mdi:battery-charging-outline"),
                    ("battery_level_state_characteristic_found", "Legacy Battery Level State characteristic found", "mdi:battery-heart-outline"),
                    ("battery_level_status_characteristic_found", "Battery Level Status characteristic found", "mdi:battery-heart-outline"),
                    ("connection_state", "Connection state", "mdi:bluetooth-connect"),
                    ("last_stage", "Last communication stage", "mdi:timeline-text-outline"),
                    ("last_error", "Last BLE error", "mdi:alert-circle-outline"),
                    ("ble_error_count", "BLE errors", "mdi:alert-counter"),
                    ("timeout_count", "Timeouts", "mdi:timer-alert-outline"),
                    ("tx_count", "Sent packets", "mdi:upload-network-outline"),
                    ("rx_count", "Received packets", "mdi:download-network-outline"),
                    ("tx_last_channel", "Last TX channel", "mdi:bluetooth-transfer"),
                    ("tx_last_packet", "Last TX packet", "mdi:code-braces"),
                    ("tx_last_seen", "Last TX time", "mdi:clock-outline"),
                    ("last_success", "Last successful update", "mdi:check-circle-outline"),
                    ("connection_duration", "Last connection duration", "mdi:timer-outline"),
                )
            ],
        ]
    )


class MiViaBaseSensor(CoordinatorEntity[MiViaCoordinator], SensorEntity):
    """Base entity for MiVia measurements."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: MiViaCoordinator,
        entry,
        key: str,
        name: str,
        icon: str,
        unit: str | None = None,
    ) -> None:
        super().__init__(coordinator)
        self._key = key
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_name = name
        self._attr_icon = icon
        if unit is not None:
            self._attr_native_unit_of_measurement = unit
        self._attr_device_info = {
            "identifiers": {(DOMAIN, entry.data["address"])},
            "name": "MiVia Run 350",
            "manufacturer": "Mio-Magellan",
            "model": "Run 350",
        }

    @property
    def native_value(self):
        """Return the latest value for this measurement."""
        return self.coordinator.data.get(self._key)


class MiViaBatterySensor(MiViaBaseSensor):
    """Battery percentage, when the watch exposes the standard GATT value."""

    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = "measurement"

    def __init__(self, coordinator: MiViaCoordinator, entry) -> None:
        super().__init__(
            coordinator, entry, "battery_level", "Battery", "mdi:battery"
        )


class MiViaStepsSensor(MiViaBaseSensor):
    """Total step count reported by the watch."""

    _attr_native_unit_of_measurement = "steps"
    _attr_state_class = "total_increasing"

    def __init__(self, coordinator: MiViaCoordinator, entry) -> None:
        super().__init__(
            coordinator, entry, "steps", "Steps", "mdi:shoe-print", "steps"
        )


class MiViaCaloriesSensor(MiViaBaseSensor):
    """Total calories reported by the watch."""

    _attr_state_class = "measurement"

    def __init__(self, coordinator: MiViaCoordinator, entry) -> None:
        super().__init__(
            coordinator, entry, "calories", "Calories", "mdi:fire", "kcal"
        )


class MiViaActiveCaloriesSensor(MiViaBaseSensor):
    """Active calories reported by the watch."""

    _attr_state_class = "measurement"

    def __init__(self, coordinator: MiViaCoordinator, entry) -> None:
        super().__init__(
            coordinator,
            entry,
            "active_calories",
            "Active calories",
            "mdi:fire",
            "kcal",
        )


class MiViaDistanceRawSensor(MiViaBaseSensor):
    """Raw distance field; unit conversion is not confirmed yet."""

    _attr_state_class = "measurement"

    def __init__(self, coordinator: MiViaCoordinator, entry) -> None:
        super().__init__(
            coordinator, entry, "distance_raw", "Distance (raw)", "mdi:map-marker-distance"
        )


class MiViaActiveTimeRawSensor(MiViaBaseSensor):
    """Raw active-time field; unit conversion is not confirmed yet."""

    _attr_state_class = "measurement"

    def __init__(self, coordinator: MiViaCoordinator, entry) -> None:
        super().__init__(
            coordinator, entry, "active_time_raw", "Active time (raw)", "mdi:timer-outline"
        )


class MiViaRssiSensor(MiViaBaseSensor):
    """RSSI from the latest Bluetooth advertisement received by Home Assistant."""

    _attr_device_class = SensorDeviceClass.SIGNAL_STRENGTH
    _attr_native_unit_of_measurement = "dBm"
    _attr_state_class = "measurement"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: MiViaCoordinator, entry) -> None:
        super().__init__(coordinator, entry, "rssi", "Bluetooth signal", "mdi:bluetooth")

    @property
    def extra_state_attributes(self):
        """Expose advertisement metadata for protocol investigation."""
        return {
            "local_name": self.coordinator.data.get("advertisement_local_name"),
            "connectable": self.coordinator.data.get("advertisement_connectable"),
            "service_uuids": self.coordinator.data.get("advertisement_service_uuids", []),
            "manufacturer_data": self.coordinator.data.get("advertisement_manufacturer_data", {}),
            "service_data": self.coordinator.data.get("advertisement_service_data", {}),
        }


class MiViaGattInventorySensor(MiViaBaseSensor):
    """Summary of the discovered GATT database, with full inventory as attributes."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: MiViaCoordinator, entry) -> None:
        super().__init__(coordinator, entry, "gatt_service_count", "GATT inventory", "mdi:bluetooth-settings")

    @property
    def extra_state_attributes(self):
        """Expose service, characteristic, property and descriptor metadata."""
        return {
            "services": self.coordinator.data.get("gatt_inventory", []),
            "device_info_read_status": self.coordinator.data.get("device_info_read_status", {}),
            "battery_read_status": self.coordinator.data.get("battery_read_status", {}),
            "battery_level_state_characteristic_found": self.coordinator.data.get("battery_level_state_characteristic_found"),
            "battery_power_state_raw": self.coordinator.data.get("battery_power_state_raw"),
            "battery_level_state_raw": self.coordinator.data.get("battery_level_state_raw"),
            "battery_level_status_raw": self.coordinator.data.get("battery_level_status_raw"),
        }


class MiViaE00aTestSensor(MiViaBaseSensor):
    """Result of the manual E00A probe, with sanitized notification metadata."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: MiViaCoordinator, entry) -> None:
        super().__init__(
            coordinator, entry, "e00a_test_result", "E00A test result", "mdi:test-tube"
        )

    @property
    def extra_state_attributes(self):
        """Expose the packets received after the request."""
        return {
            "replies": self.coordinator.data.get("e00a_test_replies", []),
            "tested_at": self.coordinator.data.get("e00a_test_time"),
        }


class MiViaE00aGattSensor(MiViaBaseSensor):
    """Expose proprietary E00A characteristic and CCCD discovery metadata."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: MiViaCoordinator, entry, metric: str) -> None:
        labels = dict(E00A_GATT_METRICS)
        super().__init__(
            coordinator,
            entry,
            f"e00a_{metric}",
            labels[metric],
            "mdi:bluetooth-settings",
        )
        self._metric = metric

    @property
    def native_value(self):
        """Return metadata derived from the latest GATT inventory."""
        return _get_e00a_gatt_info(self.coordinator).get(self._metric)


class MiViaDiagnosticSensor(MiViaBaseSensor):
    """Raw diagnostics for an additional GATT notification channel."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self, coordinator: MiViaCoordinator, entry, channel: str, metric: str
    ) -> None:
        names = {
            "count": "packets",
            "last_packet": "last packet",
            "last_seen": "last seen",
        }
        icons = {
            "count": "mdi:counter",
            "last_packet": "mdi:code-braces",
            "last_seen": "mdi:clock-outline",
        }
        key = f"diag_{channel}_{metric}"
        super().__init__(
            coordinator,
            entry,
            key,
            f"BLE {channel.upper()} {names[metric]}",
            icons[metric],
        )
        if metric == "count":
            self._attr_state_class = "total_increasing"
        elif metric == "last_seen":
            self._attr_device_class = SensorDeviceClass.TIMESTAMP


class MiViaSystemDiagnosticSensor(MiViaBaseSensor):
    """Connection and protocol diagnostics."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        coordinator: MiViaCoordinator,
        entry,
        key: str,
        name: str,
        icon: str,
    ) -> None:
        super().__init__(coordinator, entry, key, name, icon)
        if key in {"ble_error_count", "timeout_count", "tx_count", "rx_count"}:
            self._attr_state_class = "total_increasing"
        elif key in {"tx_last_seen", "last_success"}:
            self._attr_device_class = SensorDeviceClass.TIMESTAMP
        elif key == "connection_duration":
            self._attr_native_unit_of_measurement = "s"
            self._attr_suggested_display_precision = 2
