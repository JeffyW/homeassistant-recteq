"""Binary sensors — error flags (DP 115–120)."""
from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, PRODUCT_DP_MAPS, dps_for_entry
from .coordinator import RecTeqCoordinator
from .entity import RecTeqEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, add_entities: AddEntitiesCallback
) -> None:
    coord: RecTeqCoordinator = hass.data[DOMAIN][entry.entry_id]
    dps = dps_for_entry(entry)
    entities: list[BinarySensorEntity] = [
        RecTeqBinarySensor(coord, entry, dp, slug, friendly, extras)
        for dp, plat, slug, friendly, extras in dps
        if plat == "binary_sensor"
    ]
    entities.append(RecTeqConnection(coord, entry))
    add_entities(entities)


class RecTeqBinarySensor(RecTeqEntity, BinarySensorEntity):
    def __init__(self, coord, entry, dp, slug, friendly, extras: dict[str, Any]) -> None:
        super().__init__(coord, entry, dp, slug, friendly)
        if extras.get("device_class") == "problem":
            self._attr_device_class = BinarySensorDeviceClass.PROBLEM

    @property
    def is_on(self) -> bool | None:
        if self.coordinator.unplugged:
            return False
        v = self._dp_value
        return None if v is None else bool(v)


class RecTeqConnection(RecTeqEntity, BinarySensorEntity):
    """Whether the grill answers on the LAN (Connected / Disconnected)."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    def __init__(self, coord, entry) -> None:
        super().__init__(coord, entry, 0, "connection", "Connection")
        self._attr_unique_id = f"{entry.data['device_id']}_connection"

    @property
    def available(self) -> bool:
        return True

    @property
    def is_on(self) -> bool | None:
        return self.coordinator.connected
