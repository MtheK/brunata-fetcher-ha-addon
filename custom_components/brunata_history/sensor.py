"""Latest monthly value for inspection; historical charts use external statistics."""
from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.core import callback
from homeassistant.helpers.entity import DeviceInfo
from .const import DOMAIN
from .data import ENERGY_TYPES


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([MonthlySensor(entry.runtime_data, energy) for energy in ENERGY_TYPES])


class MonthlySensor(SensorEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = "kWh"
    # Deliberately no state_class: monthly snapshots are not live meter readings.

    def __init__(self, importer, energy):
        self.importer = importer
        self.energy = energy
        self._attr_unique_id = f"{DOMAIN}_{ENERGY_TYPES[energy]}"
        self._attr_name = f"{energy} letzter Monatsverbrauch"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, "monthly")}, name="BRUdirekt Monatsverlauf",
            manufacturer="BRUNATA-METRONA", model="Monatsstatistik-Import",
        )

    def records(self):
        return sorted(
            [row for snapshot in self.importer.state.get(self.energy, {}).values() for row in snapshot["months"]],
            key=lambda row: row["month"],
        )

    @property
    def available(self):
        return bool(self.records())

    @property
    def native_value(self):
        records = self.records()
        return records[-1]["value"] if records else None

    @property
    def extra_state_attributes(self):
        records = self.records()
        return {
            "letzter_monat": records[-1]["month"] if records else None,
            "monatssummen": {row["month"]: row["value"] for row in records},
            "qualitaetskennzeichen": {row["month"]: row["quality"] for row in records if row["quality"]},
            "statistic_id": f"{DOMAIN}:{ENERGY_TYPES[self.energy]}",
            "aufloesung": "Monat; keine gemessenen Tages- oder Stundenwerte",
        }

    async def async_added_to_hass(self):
        @callback
        def refresh():
            self.async_write_ha_state()
        self.importer.listeners.add(refresh)
        self.async_on_remove(lambda: self.importer.listeners.discard(refresh))
