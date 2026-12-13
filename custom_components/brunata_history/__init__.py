"""Import dated monthly snapshots into dedicated external HA statistics.

No portal credentials, extra broker, direct SQL or changes to existing sensor
statistics. Snapshots are saved before queueing and replayed on startup so a
restart between saving and recording does not lose history.
"""
from __future__ import annotations

import asyncio
import json
import logging

from homeassistant.components import mqtt
from homeassistant.components.recorder.models import StatisticMeanType
from homeassistant.components.recorder.statistics import async_add_external_statistics
from homeassistant.const import Platform
from homeassistant.helpers.storage import Store

from .const import DOMAIN, TOPICS
from .data import ENERGY_TYPES, MAX_PAYLOAD, merge_snapshot, statistic_rows, validate_snapshot

_LOGGER = logging.getLogger(__name__)


class HistoryImporter:
    def __init__(self, hass):
        self.hass = hass
        self.store = Store(hass, 1, DOMAIN)
        self.state = {}
        self.lock = asyncio.Lock()
        self.queued = {}
        self.listeners = set()
        self.active = True

    def queue_statistics(self, energy):
        rows = statistic_rows(self.state, energy)
        if not rows:
            return
        metadata = {
            "statistic_id": f"{DOMAIN}:{ENERGY_TYPES[energy]}",
            "source": DOMAIN,
            "name": f"BRUdirekt {energy} Monatsverlauf",
            "unit_of_measurement": "kWh",
            "unit_class": "energy",
            "has_sum": True,
            "mean_type": StatisticMeanType.NONE,
        }
        async_add_external_statistics(self.hass, metadata, rows)
        self.queued[energy] = json.dumps(self.state[energy], sort_keys=True)
        _LOGGER.info("Queued %d monthly statistic points for %s", len(rows), energy)

    async def load(self):
        stored = await self.store.async_load() or {}
        if not isinstance(stored, dict):
            raise ValueError("Invalid stored monthly history")
        validated = {}
        for energy, years in stored.items():
            if energy not in ENERGY_TYPES or not isinstance(years, dict):
                raise ValueError("Invalid stored history series")
            for year, payload in years.items():
                snapshot = validate_snapshot(payload)
                if snapshot["energy_type"] != energy or snapshot["as_of"][:4] != year:
                    raise ValueError("Stored history key mismatch")
                validated = merge_snapshot(validated, snapshot)
        self.state = validated
        for energy in ENERGY_TYPES:
            self.queue_statistics(energy)

    async def receive(self, message):
        if not self.active or not message.payload:
            return
        if len(message.payload) > MAX_PAYLOAD:
            _LOGGER.warning("Rejected oversized monthly snapshot")
            return
        try:
            snapshot = validate_snapshot(json.loads(message.payload))
            if TOPICS.get(message.topic) != snapshot["energy_type"]:
                raise ValueError("Monthly topic/type mismatch")
            async with self.lock:
                if not self.active:
                    return
                candidate = merge_snapshot(self.state, snapshot)
                if candidate != self.state:
                    await self.store.async_save(candidate)
                    self.state = candidate
                energy = snapshot["energy_type"]
                fingerprint = json.dumps(self.state[energy], sort_keys=True)
                if self.queued.get(energy) != fingerprint:
                    self.queue_statistics(energy)
                    for listener in list(self.listeners):
                        listener()
        except Exception as exc:
            # Never include the raw payload or portal credentials in a log.
            _LOGGER.error("Monthly snapshot not imported (%s); existing statistics preserved", type(exc).__name__)


async def async_setup_entry(hass, entry):
    importer = HistoryImporter(hass)
    await importer.load()
    entry.runtime_data = importer
    for topic in TOPICS:
        entry.async_on_unload(await mqtt.async_subscribe(hass, topic, importer.receive, qos=1))
    await hass.config_entries.async_forward_entry_setups(entry, [Platform.SENSOR])
    return True


async def async_unload_entry(hass, entry):
    if await hass.config_entries.async_unload_platforms(entry, [Platform.SENSOR]):
        entry.runtime_data.active = False
        return True
    return False
