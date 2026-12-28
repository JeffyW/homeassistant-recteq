"""Thermostat-style entity: pit temp (current), setpoint (target), power (Heat/Off)."""
from __future__ import annotations

from typing import Any

from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, PRECISION_WHOLE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, climate_for_entry
from .coordinator import RecTeqCoordinator
from .entity import RecTeqEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, add_entities: AddEntitiesCallback
) -> None:
    cmap = climate_for_entry(entry)
    if not cmap:
        return
    coord: RecTeqCoordinator = hass.data[DOMAIN][entry.entry_id]
    add_entities([RecTeqClimate(coord, entry, cmap)])


class RecTeqClimate(RecTeqEntity, ClimateEntity):
    _attr_hvac_modes = [HVACMode.OFF, HVACMode.HEAT]
    _attr_native_temperature_unit = UnitOfTemperature.FAHRENHEIT
    _attr_precision = PRECISION_WHOLE
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )
    _attr_icon = "mdi:grill"

    def __init__(self, coord: RecTeqCoordinator, entry: ConfigEntry, cmap: dict[str, Any]) -> None:
        super().__init__(coord, entry, cmap["current"], "grill", "Grill")
        self._map = cmap
        self._attr_name = None  # entity takes the device name
        self._attr_unique_id = f"{entry.data['device_id']}_climate"
        self._attr_min_temp = cmap["min"]
        self._attr_max_temp = cmap["max"]
        self._attr_target_temperature_step = cmap["step"]

    def _get(self, key: str) -> Any:
        return (self.coordinator.data or {}).get(self._map[key])

    @property
    def native_current_temperature(self) -> float | None:
        v = self._get("current")
        return None if v is None else float(v)

    @property
    def native_target_temperature(self) -> float | None:
        v = self._get("setpoint")
        return None if v is None else float(v)

    @property
    def hvac_mode(self) -> HVACMode | None:
        v = self._get("power")
        return None if v is None else (HVACMode.HEAT if v else HVACMode.OFF)

    @property
    def hvac_action(self) -> HVACAction | None:
        if self.hvac_mode != HVACMode.HEAT:
            return HVACAction.OFF
        cur, tgt = self.native_current_temperature, self.native_target_temperature
        if cur is not None and tgt is not None and cur < tgt:
            return HVACAction.HEATING
        return HVACAction.IDLE

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if (mode := kwargs.get(ATTR_HVAC_MODE)) is not None:
            await self.async_set_hvac_mode(mode)
        if (temp := kwargs.get(ATTR_TEMPERATURE)) is not None:
            await self.coordinator.async_set_dp(self._map["setpoint"], int(round(temp)))

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        await self.coordinator.async_set_dp(self._map["power"], hvac_mode == HVACMode.HEAT)

    async def async_turn_on(self) -> None:
        await self.async_set_hvac_mode(HVACMode.HEAT)

    async def async_turn_off(self) -> None:
        await self.async_set_hvac_mode(HVACMode.OFF)
