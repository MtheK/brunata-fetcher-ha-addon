"""Pure validation and monthly statistic construction; no HA or network imports."""
from __future__ import annotations

import calendar
from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
import re
from zoneinfo import ZoneInfo

ENERGY_TYPES = {"Heizung": "heizung", "Warmwasser": "warmwasser"}
MAX_PAYLOAD = 64_000


def validate_snapshot(payload: dict, now: date | None = None) -> dict:
    if not isinstance(payload, dict) or type(payload.get("schema_version")) is not int or payload["schema_version"] != 1:
        raise ValueError("Unsupported monthly snapshot")
    if payload.get("energy_type") not in ENERGY_TYPES:
        raise ValueError("Unsupported energy type")
    if payload.get("unit") != "kWh" or payload.get("timezone") != "Europe/Berlin":
        raise ValueError("Expected kWh and Europe/Berlin")
    as_of = date.fromisoformat(payload["as_of"])
    today = now or datetime.now(UTC).date()
    if not 2000 <= as_of.year <= today.year or as_of > today:
        raise ValueError("Invalid portal cutoff")
    rows = payload.get("months")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 12:
        raise ValueError("Expected one to twelve monthly records")
    result = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Invalid monthly record")
        month = row.get("month", "")
        if not isinstance(month, str) or not re.fullmatch(r"\d{4}-\d{2}", month):
            raise ValueError("Invalid month")
        year, mon = map(int, month.split("-"))
        end = date(year, mon, calendar.monthrange(year, mon)[1])
        if end > as_of or end >= today or year != as_of.year:
            raise ValueError("Incomplete month or mixed years")
        raw = row.get("value")
        if type(raw) not in (str, int, float):
            raise ValueError("Invalid monthly value")
        try:
            value = Decimal(str(raw))
        except InvalidOperation as exc:
            raise ValueError("Invalid monthly number") from exc
        if not value.is_finite() or not 0 <= value <= 1_000_000_000:
            raise ValueError("Monthly value out of range")
        quality = row.get("quality", "")
        if not isinstance(quality, str) or len(quality) > 16:
            raise ValueError("Invalid quality marker")
        item = {"month": month, "value": float(value), "quality": quality}
        if month in result:
            raise ValueError("Duplicate month")
        result[month] = item
    return {
        "schema_version": 1, "energy_type": payload["energy_type"], "unit": "kWh",
        "timezone": "Europe/Berlin", "as_of": as_of.isoformat(),
        "months": [result[key] for key in sorted(result)],
    }


def merge_snapshot(state: dict, snapshot: dict) -> dict:
    """Keep years, refuse stale/incomplete replacement, allow corrected values."""
    candidate = deepcopy(state)
    energy = snapshot["energy_type"]
    year = snapshot["as_of"][:4]
    years = candidate.setdefault(energy, {})
    old = years.get(year)
    if old:
        if old["as_of"] > snapshot["as_of"]:
            return candidate
        old_months = {row["month"] for row in old["months"]}
        if not old_months.issubset({row["month"] for row in snapshot["months"]}):
            raise ValueError("Snapshot would lose already imported months")
    if year not in years and len(years) >= 50:
        raise ValueError("History limit reached")
    years[year] = snapshot
    return candidate


def statistic_rows(state: dict, energy: str) -> list[dict]:
    """Represent each reported month by an opening and closing cumulative value.

    HA accepts hourly statistics. The month's entire change is assigned to its
    final local hour; this is a monthly accounting convention, not a measured
    hourly profile. No points are created for months absent from the source.
    """
    months = {}
    for snapshot in state.get(energy, {}).values():
        for row in snapshot["months"]:
            months[row["month"]] = row
    berlin = ZoneInfo("Europe/Berlin")
    total = Decimal(0)
    rows = []
    for month in sorted(months):
        year, mon = map(int, month.split("-"))
        start = datetime(year, mon, 1, tzinfo=berlin)
        following = datetime(year + (mon == 12), mon % 12 + 1, 1, tzinfo=berlin)
        close = following - timedelta(hours=1)
        rows.append({"start": start.astimezone(UTC), "sum": float(total), "state": float(total)})
        total += Decimal(str(months[month]["value"]))
        rows.append({"start": close.astimezone(UTC), "sum": float(total), "state": float(total)})
    return rows
