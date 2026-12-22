"""Button platform for MiVia Run 350."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import MiViaCoordinator


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    """Set up the MiVia diagnostic button."""
    coordinator: MiViaCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([MiViaE00aTestButton(coordinator, entry)])


class MiViaE00aTestButton(CoordinatorEntity[MiViaCoordinator], ButtonEntity):
    """Send the E00A diagnostic request once and record sanitized metadata."""

    _attr_has_entity_name = True
    _attr_name = "Test E00A"
    _attr_icon = "mdi:test-tube"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: MiViaCoordinator, entry) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_e00a_test"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, entry.data["address"])},
            "name": "MiVia Run 350",
            "manufacturer": "Mio-Magellan",
            "model": "Run 350",
        }

    async def async_press(self) -> None:
        """Queue the one-shot test for the next normal coordinator update."""
        self.coordinator.request_e00a_test()
