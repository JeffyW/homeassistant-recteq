"""Single-device polling coordinator using tinytuya in an executor.

tinytuya is a sync library, so each poll runs in HA's executor pool. With
DEFAULT_SCAN_INTERVAL=1s this is well under what one thread can sustain — we
deliberately keep one connection open and reuse it (`device.set_socketPersistent`)
so we don't pay TCP+handshake every second.

If the device's localKey rotates (rare but happens), the local connection
fails authentication. The coordinator catches that, runs the OEM API path
once to fetch the new key, and reconnects.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Any

from aiohttp import ClientError
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    CONF_DEVICE_ID,
    CONF_EMAIL,
    CONF_HOST,
    CONF_LOCAL_KEY,
    CONF_PASSWORD,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    PROTOCOL_VERSION,
    dps_for_entry,
)
from .oem_api import OemApiClient, OemApiError, discover_lan_ip

_LOGGER = logging.getLogger(__name__)


class RecTeqCoordinator(DataUpdateCoordinator[dict[int, Any]]):
    """Coordinator for one RecTeq grill — owns one tinytuya socket."""

    # On a failed poll, back off from DEFAULT_SCAN_INTERVAL to this interval
    # (gives the grill room to recover, e.g. when the phone app connects) and
    # keep last-good data. Only mark entities unavailable after
    # _UNAVAILABLE_AFTER of continuous failures. Re-scan the LAN for a changed
    # IP once failures have lasted _RESCAN_AFTER.
    _BACKOFF_INTERVAL = timedelta(seconds=5)
    _RESCAN_AFTER = timedelta(seconds=15)
    _UNAVAILABLE_AFTER = timedelta(seconds=60)

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"recteq[{entry.data[CONF_DEVICE_ID]}]",
            update_interval=timedelta(seconds=DEFAULT_SCAN_INTERVAL),
        )
        self._entry = entry
        self._device = None  # tinytuya.OutletDevice — created lazily on first poll
        self._lock = asyncio.Lock()  # serialize set_dp + status calls
        self._key_refreshed_once = False  # avoid infinite refresh loops
        self._fail_since: datetime | None = None
        self._rescanned = False
        self._power_dps = [dp for dp, plat, *_ in dps_for_entry(entry) if plat == "switch"]
        # Whether the grill answers: True after a good poll, False once polls
        # have failed for _UNAVAILABLE_AFTER, None until the first result.
        self.connected: bool | None = None
        # The grill stopped answering while it was off (normally: unplugged
        # after a cook). Entities stay available and report "off" with blank
        # readings instead of going unavailable. If it stops answering while
        # on, that's a real dropout and entities go unavailable as before.
        self.unplugged = False

    @property
    def host(self) -> str:
        return self._entry.data[CONF_HOST]

    @property
    def device_id(self) -> str:
        return self._entry.data[CONF_DEVICE_ID]

    @property
    def local_key(self) -> str:
        return self._entry.data[CONF_LOCAL_KEY]

    # ── Polling ────────────────────────────────────────────────────────

    async def _async_update_data(self) -> dict[int, Any]:
        async with self._lock:
            try:
                data = await self.hass.async_add_executor_job(self._poll_once)
                self._key_refreshed_once = False
                self._on_success()
                return data
            except _AuthFailed:
                if self._key_refreshed_once:
                    raise UpdateFailed("local key rejected after refresh")
                self._key_refreshed_once = True
                _LOGGER.info("local key rejected — refreshing via OEM API")
                await self._refresh_local_key()
                self._device = None  # force reconnect with new key
                return await self.hass.async_add_executor_job(self._poll_once)
            except _Transient as exc:
                return await self._on_transient(exc)

    def _on_success(self) -> None:
        if self._fail_since is not None:
            _LOGGER.debug(
                "poll recovered after %.0fs", (dt_util.utcnow() - self._fail_since).total_seconds()
            )
        if self.unplugged:
            _LOGGER.info("grill is reachable again")
        self._fail_since = None
        self._rescanned = False
        self.connected = True
        self.unplugged = False
        self.update_interval = timedelta(seconds=DEFAULT_SCAN_INTERVAL)

    async def _on_transient(self, exc: Exception) -> dict[int, Any]:
        now = dt_util.utcnow()
        if self._fail_since is None:
            self._fail_since = now
        failing_for = now - self._fail_since
        self.update_interval = self._BACKOFF_INTERVAL
        _LOGGER.debug("poll failed (failing for %.0fs): %s", failing_for.total_seconds(), exc)

        if failing_for >= self._RESCAN_AFTER and not self._rescanned:
            self._rescanned = True
            _LOGGER.info("device quiet for %.0fs; re-scanning LAN", failing_for.total_seconds())
            new_ip = await discover_lan_ip(self.device_id, timeout=4.0)
            if new_ip and new_ip != self.host:
                _LOGGER.info("device moved %s -> %s", self.host, new_ip)
                self.hass.config_entries.async_update_entry(
                    self._entry,
                    data={**self._entry.data, CONF_HOST: new_ip},
                )
                self._device = None
                try:
                    data = await self.hass.async_add_executor_job(self._poll_once)
                except _Transient:
                    pass
                else:
                    self._on_success()
                    return data

        if failing_for < self._UNAVAILABLE_AFTER:
            return self.data or {}
        self.connected = False
        was_on = any(bool((self.data or {}).get(dp)) for dp in self._power_dps)
        if self.unplugged or not was_on:
            if not self.unplugged:
                _LOGGER.info("grill was off and stopped answering; treating it as unplugged")
            self.unplugged = True
            return {dp: False for dp in self._power_dps}
        raise UpdateFailed(f"device unreachable at {self.host} for {failing_for.total_seconds():.0f}s: {exc}")

    def _poll_once(self) -> dict[int, Any]:
        """Sync — runs in executor. Returns {dp_id: value}."""
        import tinytuya

        if self._device is None:
            self._device = tinytuya.OutletDevice(
                self.device_id, self.host, self.local_key, version=PROTOCOL_VERSION
            )
            # NON-persistent socket: each status() call opens a fresh TCP
            # connection + handshake (~150ms overhead), then closes. Trades a
            # bit of latency for guaranteed fresh state. Persistent sockets
            # were occasionally returning stale switch states when the phone
            # app evicted our session — a half-dead socket would keep merging
            # cached values, making HA report OFF while the grill was actually
            # ON. With short-lived connections each poll re-establishes from
            # scratch and can't get stuck.
            self._device.set_socketPersistent(False)
            self._device.set_socketTimeout(3)

        try:
            data = self._device.status()
        except Exception as exc:  # tinytuya raises bare Exception; map by message
            msg = str(exc).lower()
            if "key" in msg or "login" in msg or "auth" in msg:
                raise _AuthFailed(str(exc)) from exc
            raise _Transient(str(exc)) from exc

        # tinytuya often returns {Err, Error} dicts on transient hiccups
        # (collisions with the phone app, brief disconnects). Treat as
        # transient — coordinator caches last-good data through these.
        if not data or "Err" in data or "Error" in data or "dps" not in data:
            raise _Transient(f"status returned no dps: {data}")
        # tinytuya keys DPs as strings — normalize to ints for downstream lookup.
        new_dps = {int(k): v for k, v in data["dps"].items()}
        # MERGE into prior state instead of replacing. Tuya devices commonly
        # respond with just the DPs that changed (delta semantics), not the
        # full 20-DP state. Replacing would zero out every other entity each
        # poll → entity._dp_value is None → "unavailable" flicker on the UI.
        merged = dict(self.data or {})
        merged.update(new_dps)
        return merged

    # ── Commands ───────────────────────────────────────────────────────

    async def async_set_dp(self, dp: int, value: Any) -> None:
        """Send a write to one DP, then trigger an immediate refresh."""
        async with self._lock:
            await self.hass.async_add_executor_job(self._set_dp_sync, dp, value)
        await self.async_request_refresh()

    def _set_dp_sync(self, dp: int, value: Any) -> None:
        if self._device is None:
            # Trigger lazy connect via a status call before the write.
            self._poll_once()
        self._device.set_value(dp, value, nowait=False)

    # ── Local key refresh ──────────────────────────────────────────────

    async def _refresh_local_key(self) -> None:
        """Re-auth against OEM API and pull the current localKey."""
        session = async_get_clientsession(self.hass)
        client = OemApiClient(session)
        try:
            await client.login(
                self._entry.data[CONF_EMAIL], self._entry.data[CONF_PASSWORD]
            )
            dev = await client.get_device(self.device_id)
        except (OemApiError, ClientError) as exc:
            raise UpdateFailed(f"key refresh failed: {exc}") from exc

        if dev.local_key and dev.local_key != self.local_key:
            self.hass.config_entries.async_update_entry(
                self._entry,
                data={**self._entry.data, CONF_LOCAL_KEY: dev.local_key},
            )
        # Reset the latch — we just successfully refreshed.
        self._key_refreshed_once = False


class _AuthFailed(Exception):
    pass


class _Transient(Exception):
    """Brief failure tolerated by the coordinator's consecutive-fails latch."""
