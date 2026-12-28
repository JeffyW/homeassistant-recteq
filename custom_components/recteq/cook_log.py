"""Cook log: record each cook (grill power on -> off) to CSV, plus a JSON summary.

Files go to ``<config>/recteq/cooks/<YYYY-MM-DD_HHMM>.csv`` (and ``.json`` when
the cook ends). While the grill is on, one row is appended every
``cook_log_interval`` seconds and flushed to disk, so a crash loses at most one
interval. Columns: the time, every numeric data point of the grill (e.g.
setpoint, pit temp, probes), then any extra entities chosen in the options.

The cook in progress is remembered in Home Assistant's storage. After a restart
the same cook continues when the grill is still on, or is closed at its last
row when the grill is now off. If more than ``MAX_GAP`` passed since the last
row, the old cook is closed and a new one starts. Communication loss is not
"off": only the grill reporting power off ends a cook. Cooks shorter than
``MIN_COOK`` are discarded.

Extension hooks:
- Options ``cook_log_columns``: extra entities recorded in every row.
- Options ``cook_log_summary_entities``: entities recorded in the summary
  when the cook ends (e.g. meat type and weight helpers).
- Events ``recteq_cook_started`` and ``recteq_cook_finished`` with the file
  paths, so automations can add their own processing.
"""
from __future__ import annotations

import csv
import json
import logging
import os
from datetime import datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    CONF_COOK_LOG_COLUMNS,
    CONF_COOK_LOG_INTERVAL,
    CONF_COOK_LOG_SUMMARY,
    DEFAULT_COOK_LOG_INTERVAL,
    DOMAIN,
    dps_for_entry,
)

_LOGGER = logging.getLogger(__name__)

MIN_COOK = timedelta(minutes=10)
MAX_GAP = timedelta(hours=2)
EVENT_COOK_STARTED = f"{DOMAIN}_cook_started"
EVENT_COOK_FINISHED = f"{DOMAIN}_cook_finished"
STORAGE_VERSION = 1


class CookLog:
    """Writes one CSV per cook for a single grill (config entry)."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, coordinator) -> None:
        self.hass = hass
        self.entry = entry
        self.coordinator = coordinator
        dps = dps_for_entry(entry)
        self._power_dps = [dp for dp, plat, _s, _f, _e in dps if plat == "switch"]
        # (column name, dp, extras) for every numeric data point
        self._columns = [(slug, dp, extras) for dp, plat, slug, _f, extras in dps
                         if plat in ("sensor", "number")]
        opts = entry.options
        self._interval = int(opts.get(CONF_COOK_LOG_INTERVAL, DEFAULT_COOK_LOG_INTERVAL))
        self._extra = list(opts.get(CONF_COOK_LOG_COLUMNS, []))
        self._summary_entities = list(opts.get(CONF_COOK_LOG_SUMMARY, []))
        self._dir = hass.config.path(DOMAIN, "cooks")
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.cook_log.{entry.entry_id}"
        )
        self._active: dict[str, Any] | None = None
        self._last_row: datetime | None = None
        self._unsub = None

    # -- lifecycle -----------------------------------------------------------

    async def async_start(self) -> None:
        self._active = await self._store.async_load()
        if self._active:
            _LOGGER.info("cook log: resuming cook %s", self._active.get("name"))
        self._unsub = async_track_time_interval(
            self.hass, self._async_tick, timedelta(seconds=self._interval)
        )

    async def async_stop(self) -> None:
        if self._unsub:
            self._unsub()
            self._unsub = None

    # -- main loop -----------------------------------------------------------

    async def _async_tick(self, _now: datetime) -> None:
        data = self.coordinator.data
        if not self.coordinator.last_update_success or not data:
            return  # no contact with the grill: decide nothing
        known = [data[dp] for dp in self._power_dps if dp in data]
        if not known:
            return
        on = any(bool(v) for v in known)
        now = dt_util.now()
        if self._active:
            if self._last_row is None:
                self._last_row = await self.hass.async_add_executor_job(self._last_row_time)
            last = self._last_row
            if not on:
                await self._async_finish(last)
                return
            if last is not None and now - last > MAX_GAP:
                _LOGGER.info("cook log: %s idle since %s, closing it", self._active["name"], last)
                await self._async_finish(last)
                await self._async_begin(now)
                return
            await self.hass.async_add_executor_job(self._append, now)
        elif on:
            await self._async_begin(now)

    # -- cook start / rows / finish -------------------------------------------

    def _path(self, name: str, ext: str) -> str:
        return os.path.join(self._dir, f"{name}.{ext}")

    async def _async_begin(self, now: datetime) -> None:
        name = now.strftime("%Y-%m-%d_%H%M")
        n = 2
        while os.path.exists(self._path(name, "csv")):
            name = f"{now.strftime('%Y-%m-%d_%H%M')}_{n}"
            n += 1
        self._active = {"name": name, "start": now.isoformat(), "extra": self._extra}
        header = ["time"] + [c[0] for c in self._columns] + self._extra
        await self.hass.async_add_executor_job(self._write_header, name, header)
        await self._store.async_save(self._active)
        await self.hass.async_add_executor_job(self._append, now)
        _LOGGER.info("cook log: started %s", name)
        self.hass.bus.async_fire(EVENT_COOK_STARTED, {
            "entry_id": self.entry.entry_id, "start": self._active["start"],
            "csv": self._path(name, "csv")})

    def _write_header(self, name: str, header: list[str]) -> None:
        os.makedirs(self._dir, exist_ok=True)
        with open(self._path(name, "csv"), "w", newline="", encoding="utf-8") as fh:
            csv.writer(fh).writerow(header)

    def _value(self, dp: int, extras: dict[str, Any]) -> Any:
        v = (self.coordinator.data or {}).get(dp)
        if v is None or isinstance(v, bool):
            return None
        if extras.get("zero_is_none") and v in (0, 999):
            return None
        scale = extras.get("scale", 1)
        return v / scale if scale != 1 else v

    def _extra_value(self, entity_id: str) -> str:
        st = self.hass.states.get(entity_id)
        if st is None or st.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            return ""
        return st.state

    def _append(self, now: datetime) -> None:
        row = [now.isoformat(timespec="seconds")]
        row += [self._value(dp, ex) for _n, dp, ex in self._columns]
        row += [self._extra_value(e) for e in self._active.get("extra", [])]
        with open(self._path(self._active["name"], "csv"), "a", newline="", encoding="utf-8") as fh:
            csv.writer(fh).writerow(row)
            fh.flush()
            os.fsync(fh.fileno())
        self._last_row = now

    def _read_rows(self) -> tuple[list[str], list[list[str]]]:
        path = self._path(self._active["name"], "csv")
        if not os.path.exists(path):
            return [], []
        with open(path, newline="", encoding="utf-8") as fh:
            rows = list(csv.reader(fh))
        return (rows[0], rows[1:]) if rows else ([], [])

    def _last_row_time(self) -> datetime | None:
        _h, rows = self._read_rows()
        return datetime.fromisoformat(rows[-1][0]) if rows else None

    async def _async_finish(self, end: datetime | None) -> None:
        active = self._active
        summary_states = {e: self._summary_state(e) for e in self._summary_entities}
        result = await self.hass.async_add_executor_job(self._write_summary, end, summary_states)
        self._active = None
        self._last_row = None
        await self._store.async_remove()
        if result is None:
            _LOGGER.info("cook log: %s shorter than %s, discarded", active["name"], MIN_COOK)
            return
        _LOGGER.info("cook log: finished %s", active["name"])
        self.hass.bus.async_fire(EVENT_COOK_FINISHED, {"entry_id": self.entry.entry_id, **result})

    def _summary_state(self, entity_id: str) -> dict[str, Any]:
        st = self.hass.states.get(entity_id)
        if st is None:
            return {"state": None}
        return {"state": st.state, "name": st.attributes.get("friendly_name"),
                "unit": st.attributes.get("unit_of_measurement")}

    def _write_summary(self, end: datetime | None, summary_states: dict[str, Any]) -> dict[str, Any] | None:
        name = self._active["name"]
        start = datetime.fromisoformat(self._active["start"])
        header, rows = self._read_rows()
        if rows:
            end = datetime.fromisoformat(rows[-1][0])
        end = end or start
        csv_path, json_path = self._path(name, "csv"), self._path(name, "json")
        if end - start < MIN_COOK:
            if os.path.exists(csv_path):
                os.remove(csv_path)
            return None
        numeric = [c[0] for c in self._columns]
        peaks: dict[str, float | None] = {c: None for c in numeric}
        changes, last_sp = [], None
        sp_idx = header.index("setpoint") if "setpoint" in header else None
        for row in rows:
            for c in numeric:
                if c not in header:
                    continue
                try:
                    v = float(row[header.index(c)])
                except (ValueError, IndexError):
                    continue
                if peaks[c] is None or v > peaks[c]:
                    peaks[c] = v
            if sp_idx is not None and row[sp_idx]:
                sp = float(row[sp_idx])
                if last_sp is not None and sp != last_sp:
                    changes.append({"time": row[0], "from": last_sp, "to": sp})
                last_sp = sp
        summary = {
            "start": start.isoformat(timespec="seconds"),
            "end": end.isoformat(timespec="seconds"),
            "duration_min": round((end - start).total_seconds() / 60),
            "grill": self.entry.title,
            "setpoint_changes": changes,
            "peaks": peaks,
            "entities": summary_states,
        }
        with open(json_path, "w", encoding="utf-8") as fh:
            json.dump(summary, fh, indent=1)
        return {"start": summary["start"], "end": summary["end"], "csv": csv_path, "json": json_path}
