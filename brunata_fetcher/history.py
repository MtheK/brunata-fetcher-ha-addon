"""Read monthly OData responses in the existing authenticated browser session.

Only normalized month/value/quality data leave this module. Portal IDs, cookies,
request bodies and CSRF tokens stay in memory and are never logged or published.
"""
from __future__ import annotations

import asyncio
import calendar
from collections import Counter
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from email import policy
from email.parser import BytesParser
import json
import logging
import re
from urllib.parse import parse_qs, urlencode, urlsplit

_LOGGER = logging.getLogger("brunata_fetcher.history")
SERVICE_PATH = "/sap/opu/odata/bme/NP_UVI_SRV/"
CODES = {"Heizung": "HZ01", "Warmwasser": "WW01"}
MAX_BODY_BYTES = 2_000_000


def odata_date(raw: str) -> date:
    """SAP dates are calendar labels encoded as UTC, not local instants."""
    match = re.fullmatch(r"/Date\((-?\d+)(?:[+-]\d{4})?\)/", raw)
    if not match:
        raise ValueError("Invalid OData date")
    try:
        return datetime.fromtimestamp(int(match[1]) / 1000, UTC).date()
    except (OverflowError, OSError) as exc:
        raise ValueError("Invalid OData timestamp") from exc


def json_documents(body: bytes, content_type: str) -> list[dict]:
    """Decode JSON or successful JSON parts from SAP OData multipart batches."""
    if len(body) > MAX_BODY_BYTES:
        raise ValueError("OData response too large")
    if "multipart/" not in content_type.lower():
        data = json.loads(body)
        return [data] if isinstance(data, dict) else []
    header = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode()
    message = BytesParser(policy=policy.default).parsebytes(header + body)
    documents = []
    for part in message.walk():
        if part.get_content_type() != "application/http":
            continue
        payload = part.get_payload(decode=True)
        if not isinstance(payload, bytes):
            continue
        sections = re.split(rb"\r?\n\r?\n", payload, maxsplit=1)
        if len(sections) != 2 or not re.match(rb"HTTP/\d(?:\.\d)? 200\b", sections[0]):
            continue
        if b"application/json" not in sections[0].lower():
            continue
        data = json.loads(sections[1])
        if isinstance(data, dict):
            documents.append(data)
    return documents


def normalize_months(rows: list[dict], energy_type: str, as_of: date) -> dict:
    """Validate API numbers (decimal point), units and completed calendar months."""
    code = CODES[energy_type]
    months = {}
    for row in rows:
        if row.get("Kotyp") != code or row.get("InKwh") is not True:
            continue
        if row.get("IsWeatherAdjusted") is not False:
            continue
        raw = str(row.get("Verbrauch", "")).strip()
        if not raw:
            continue  # unavailable is different from zero
        if row.get("Massread") != "KWH" or row.get("MassreadTxt") != "kWh":
            raise ValueError("Monthly energy unit is not kWh")
        day = odata_date(row["Datum"])
        if day > as_of or day >= datetime.now(UTC).date():
            continue
        if day.day != calendar.monthrange(day.year, day.month)[1]:
            raise ValueError("Monthly value is not a completed month")
        if day.year != as_of.year:
            raise ValueError("Response mixes reporting years")
        try:
            number = Decimal(raw)
        except InvalidOperation as exc:
            raise ValueError("Invalid API number") from exc
        if not number.is_finite() or not 0 <= number <= 1_000_000_000:
            raise ValueError("Monthly value out of range")
        month = day.strftime("%Y-%m")
        item = {"month": month, "value": float(number), "quality": str(row.get("Vbkz", "")).strip()}
        if month in months and months[month] != item:
            raise ValueError("Conflicting duplicate month")
        months[month] = item
    if not months:
        raise ValueError("No completed monthly energy values found")
    return {
        "schema_version": 1,
        "energy_type": energy_type,
        "unit": "kWh",
        "timezone": "Europe/Berlin",
        "as_of": as_of.isoformat(),
        "months": [months[key] for key in sorted(months)],
    }


class HistoryContextError(ValueError):
    """An explicitly safe reason code; never contains portal identifiers."""


class HistoryCapture:
    """Observe portal traffic; optionally repeat a read-only query with session cookies."""

    def __init__(self, context, login_url: str):
        origin = urlsplit(login_url)
        self.origin = f"{origin.scheme}://{origin.netloc}"
        self.service_url = self.origin + SERVICE_PATH
        self.context = context
        self.records: list[dict] = []
        self.headers: dict[str, str] = {}
        self.sap_client = "201"
        self.paginated = False
        self.counts = Counter()
        self.observed_units: set[str] = set()
        self.tasks: set[asyncio.Task] = set()

    def on_response(self, response) -> None:
        self.counts["observed"] += 1
        url = urlsplit(response.url)
        origin = urlsplit(self.origin)
        if (url.scheme.lower(), url.netloc.lower()) != (origin.scheme.lower(), origin.netloc.lower()):
            return
        if not url.path.lower().startswith("/sap/opu/odata/"):
            return
        self.counts["odata"] += 1
        if response.status != 200:
            self.counts["http_errors"] += 1
            return
        task = asyncio.create_task(self._read(response))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def _remember_context(self, request) -> None:
        """Collect only numeric context values from trusted same-origin traffic."""
        for name, value in request.headers.items():
            if name.lower() in ("contactperson", "userunitid") and re.fullmatch(r"\d{1,20}", value):
                self.headers[name] = value
                if name.lower() == "userunitid":
                    self.observed_units.add(value)
        post = request.post_data or ""
        for name in ("ContactPerson", "UserUnitID"):
            for match in re.finditer(rf"(?im)^{name}:[ \t]*(\d{{1,20}})[ \t]*\r?$", post):
                self.headers[name] = match[1]
                if name == "UserUnitID":
                    self.observed_units.add(match[1])

    async def _read(self, response) -> None:
        # Request context is useful even if the body is not a JSON collection.
        try:
            self._remember_context(response.request)
        except Exception:
            self.counts["context_errors"] += 1
        try:
            query = parse_qs(urlsplit(response.url).query)
            client = query.get("sap-client", [self.sap_client])[0]
            if re.fullmatch(r"\d{3}", client):
                self.sap_client = client
            header = response.headers.get("content-type", "")
            if not any(item in header.lower() for item in ("json", "multipart/")):
                self.counts["non_json"] += 1
                return
            documents = json_documents(await response.body(), header)
            self.counts["decoded"] += len(documents)
            for document in documents:
                entity = document.get("d")
                if not isinstance(entity, dict):
                    continue
                if entity.get("__next"):
                    self.paginated = True
                if isinstance(entity.get("results"), list):
                    rows = entity["results"]
                else:
                    # OData single-entity reads use d={...}, not d.results=[...].
                    rows = [entity]
                    self.counts["singletons"] += 1
                self.records.extend(row for row in rows if isinstance(row, dict))
            if len(self.records) > 4000:
                del self.records[:-4000]
        except Exception as exc:
            self.counts["decode_errors"] += 1
            _LOGGER.debug("OData decoding failed (%s); body omitted", type(exc).__name__)

    def log_diagnostics(self, matching_rows: int = 0, units: int = 0) -> None:
        """Numbers only: no URL, body, unit IDs, header values or credentials."""
        _LOGGER.info(
            "Monthly history diagnostics: observed=%d odata=%d decoded=%d "
            "rows=%d singletons=%d matching_date=%d units=%d header_units=%d "
            "http_errors=%d decode_errors=%d context_errors=%d non_json=%d",
            self.counts["observed"], self.counts["odata"], self.counts["decoded"],
            len(self.records), self.counts["singletons"], matching_rows, units,
            len(self.observed_units), self.counts["http_errors"],
            self.counts["decode_errors"], self.counts["context_errors"], self.counts["non_json"],
        )

    async def drain(self) -> None:
        if self.tasks:
            await asyncio.wait_for(asyncio.gather(*list(self.tasks)), timeout=20)

    async def close(self) -> None:
        for task in list(self.tasks):
            task.cancel()
        if self.tasks:
            await asyncio.gather(*list(self.tasks), return_exceptions=True)

    async def collect(self, energy_types: list[str], update_text: str) -> tuple[dict, list[str]]:
        await self.drain()
        try:
            as_of = datetime.strptime(update_text.strip(), "%d.%m.%Y").date()
        except (ValueError, AttributeError) as exc:
            raise HistoryContextError("update_date_unavailable") from exc
        candidates = []
        for row in self.records:
            try:
                if row.get("Nutzein") and odata_date(row.get("Bis", "")) == as_of:
                    candidates.append(row)
            except (ValueError, TypeError):
                continue
        units = {str(row["Nutzein"]) for row in candidates}
        self.log_diagnostics(len(candidates), len(units))
        if not units and len(self.observed_units) == 1:
            # Current totals may be read as singleton entities or via another
            # service. The UI supplies the date; authenticated request headers
            # supply the unit. Never hard-code a household identifier.
            units = set(self.observed_units)
        if len(units) != 1:
            raise HistoryContextError("unit_missing" if not units else "unit_ambiguous")
        unit = units.pop()
        if self.observed_units and self.observed_units != {unit}:
            raise HistoryContextError("unit_context_conflict")
        if not re.fullmatch(r"\d{1,20}", unit):
            raise ValueError("Invalid unit context")
        payloads, errors = {}, []
        for energy_type in energy_types:
            if energy_type not in CODES:
                continue
            code = CODES[energy_type]
            rows = [row for row in candidates if "CumuConsumptionMon" in row.get("__metadata", {}).get("type", "") and row.get("Kotyp") == code]
            try:
                if self.paginated:
                    rows = []
                if not rows:
                    expression = (
                        f"Nutzein eq '{unit}' and Bis eq datetime'{as_of.isoformat()}T00:00:00' "
                        f"and Kotyp eq '{code}' and InKwh eq true and IsWeatherAdjusted eq false"
                    )
                    query = urlencode({"sap-client": self.sap_client, "$filter": expression, "$format": "json"})
                    headers = {key: value for key, value in self.headers.items() if key.lower() == "contactperson"}
                    headers.update({
                        "UserUnitID": unit, "Accept": "application/json",
                        "X-Requested-With": "XMLHttpRequest", "Accept-Language": "de",
                        "DataServiceVersion": "2.0", "MaxDataServiceVersion": "2.0",
                    })
                    # No credentials are sent to another host; redirects are not followed.
                    result = await self.context.request.get(
                        self.service_url + "CumuConsumptionMonSet?" + query,
                        headers=headers, timeout=20000, max_redirects=0,
                    )
                    try:
                        if result.status != 200:
                            _LOGGER.warning("Monthly history HTTP status: %s %d", energy_type, result.status)
                            raise HistoryContextError("monthly_http_error")
                        data = await result.json()
                        if data.get("d", {}).get("__next"):
                            raise ValueError("Paginated monthly data is not supported")
                        rows = data.get("d", {}).get("results", [])
                        if not isinstance(rows, list):
                            raise ValueError("Invalid monthly response")
                        if any(str(row.get("Nutzein")) != unit or odata_date(row.get("Bis", "")) != as_of for row in rows):
                            raise ValueError("Monthly response context mismatch")
                    finally:
                        await result.dispose()
                payloads[energy_type] = normalize_months(rows, energy_type, as_of)
            except Exception as exc:
                errors.append(energy_type)
                _LOGGER.warning("Monthly history unavailable for %s (%s; response/context details omitted)", energy_type, type(exc).__name__)
        return payloads, errors
