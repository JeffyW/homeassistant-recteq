"""RecTeq integration entry points.

HA imports are deferred into the function bodies so importing the package
at module level (e.g. `from recteq import oem_api` in a test harness) doesn't
require Home Assistant to be installed.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from .const import DOMAIN, PLATFORMS

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant


async def async_setup_entry(hass: "HomeAssistant", entry: "ConfigEntry") -> bool:
    from .coordinator import RecTeqCoordinator

    coordinator = RecTeqCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    from .const import CONF_COOK_LOG
    if entry.options.get(CONF_COOK_LOG, True):
        from .cook_log import CookLog

        cook_log = CookLog(hass, entry, coordinator)
        await cook_log.async_start()
        entry.async_on_unload(cook_log.async_stop)

    # Options changes (e.g. cook log settings) reload the entry
    entry.async_on_unload(entry.add_update_listener(async_reload_entry))
    return True


async def async_unload_entry(hass: "HomeAssistant", entry: "ConfigEntry") -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        hass.data[DOMAIN].pop(entry.entry_id, None)
    return unloaded


async def async_reload_entry(hass: "HomeAssistant", entry: "ConfigEntry") -> None:
    await hass.config_entries.async_reload(entry.entry_id)
