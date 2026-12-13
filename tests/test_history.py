"""Offline tests; HA adapter tests use explicit stubs, not a running HA instance."""
from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import UTC, date, datetime
import importlib.util
import json
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "brunata_fetcher"))
import history


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


data = load_module("history_data", ROOT / "custom_components/brunata_history/data.py")


def snapshot(energy="Heizung"):
    return json.loads((ROOT / f"examples/{energy.lower()}-2026.json").read_text(encoding="utf-8"))


def api_rows(energy="Heizung"):
    payload = snapshot(energy)
    rows = []
    for item in payload["months"]:
        year, mon = map(int, item["month"].split("-"))
        day = __import__("calendar").monthrange(year, mon)[1]
        stamp = int(datetime(year, mon, day, tzinfo=UTC).timestamp() * 1000)
        rows.append({
            "__metadata": {"type": "BME.NP_UVI_SRV.CumuConsumptionMon"},
            "Nutzein": "123456", "Bis": "/Date(1795996800000)/",
            "Kotyp": history.CODES[energy], "Datum": f"/Date({stamp})/",
            "Verbrauch": str(item["value"]), "Massread": "KWH", "MassreadTxt": "kWh",
            "InKwh": True, "IsWeatherAdjusted": False, "Vbkz": item["quality"],
        })
    rows.append({**rows[-1], "Datum": "/Date(1798675200000)/", "Verbrauch": "", "Massread": "", "MassreadTxt": ""})
    return rows


def batch(rows):
    body = json.dumps({"d": {"results": rows}})
    return ("--test\r\nContent-Type: application/http\r\nContent-Transfer-Encoding: binary\r\n\r\n"
            "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n" + body + "\r\n--test--\r\n").encode()


class ParseTests(unittest.TestCase):
    def test_batch_and_example_totals(self):
        for energy, expected in (("Heizung", 479), ("Warmwasser", 114)):
            documents = history.json_documents(batch(api_rows(energy)), "multipart/mixed; boundary=test")
            normalized = history.normalize_months(documents[0]["d"]["results"], energy, date(2026, 11, 30))
            self.assertEqual(normalized, snapshot(energy))
            self.assertEqual(sum(row["value"] for row in normalized["months"]), expected)
            self.assertNotIn("2026-01", [row["month"] for row in normalized["months"]])
            self.assertNotIn("2026-12", [row["month"] for row in normalized["months"]])

    def test_zero_and_quality_preserved(self):
        payload = history.normalize_months(api_rows(), "Heizung", date(2026, 11, 30))
        self.assertEqual(payload["months"][6]["value"], 0)
        self.assertEqual(payload["months"][0]["quality"], "E")

    def test_api_decimal_point_is_not_thousands_separator(self):
        rows = api_rows()
        rows[0]["Verbrauch"] = "12.75"
        self.assertEqual(history.normalize_months(rows, "Heizung", date(2026, 11, 30))["months"][0]["value"], 12.75)

    def test_wrong_units_and_bad_values_rejected(self):
        for field, value in (("MassreadTxt", "kWh/m²"), ("Verbrauch", "NaN"), ("Verbrauch", "-1")):
            rows = api_rows()
            rows[0][field] = value
            with self.assertRaises(ValueError):
                history.normalize_months(rows, "Heizung", date(2026, 11, 30))

    def test_weather_adjusted_and_room_rows_not_used(self):
        rows = api_rows()
        rows[0]["IsWeatherAdjusted"] = True
        normalized = history.normalize_months(rows, "Heizung", date(2026, 11, 30))
        self.assertEqual(len(normalized["months"]), 9)
        room = {**rows[1], "InKwh": False, "Massread": "VBW", "MassreadTxt": "Einh."}
        with self.assertRaises(ValueError):
            history.normalize_months([room], "Heizung", date(2026, 11, 30))

    def test_conflicting_duplicates_rejected(self):
        rows = api_rows()
        rows.append({**rows[0], "Verbrauch": "900"})
        with self.assertRaises(ValueError):
            history.normalize_months(rows, "Heizung", date(2026, 11, 30))

    def test_failed_http_part_not_treated_as_data(self):
        body = batch(api_rows()).replace(b"HTTP/1.1 200 OK", b"HTTP/1.1 403 Forbidden")
        self.assertEqual(history.json_documents(body, "multipart/mixed; boundary=test"), [])


class StatisticsTests(unittest.TestCase):
    def test_monthly_changes_match_source_and_dst(self):
        state = data.merge_snapshot({}, data.validate_snapshot(snapshot()))
        rows = data.statistic_rows(state, "Heizung")
        self.assertEqual(len(rows), 20)
        self.assertEqual(rows[-1]["sum"], 479)
        self.assertEqual(rows[0]["start"].isoformat(), "2026-01-31T23:00:00+00:00")
        self.assertEqual(rows[3]["start"].isoformat(), "2026-03-31T21:00:00+00:00")
        self.assertEqual(rows[4]["start"].isoformat(), "2026-03-31T22:00:00+00:00")
        self.assertEqual(rows[17]["start"].isoformat(), "2026-10-31T22:00:00+00:00")
        self.assertTrue(all(row["start"].minute == row["start"].second == 0 for row in rows))
        for index, item in enumerate(snapshot()["months"]):
            self.assertAlmostEqual(rows[index * 2 + 1]["sum"] - rows[index * 2]["sum"], item["value"])

    def test_repeat_is_idempotent_and_correction_recomputes_later_totals(self):
        original = data.validate_snapshot(snapshot())
        state = data.merge_snapshot({}, original)
        self.assertEqual(state, data.merge_snapshot(state, original))
        changed = deepcopy(original)
        changed["months"][0]["value"] += 2
        updated = data.merge_snapshot(state, changed)
        self.assertEqual(data.statistic_rows(updated, "Heizung")[-1]["sum"], 481)
        self.assertEqual(data.statistic_rows(state, "Heizung")[-1]["sum"], 479)

    def test_stale_snapshot_does_not_remove_later_months(self):
        original = data.validate_snapshot(snapshot())
        state = data.merge_snapshot({}, original)
        old = deepcopy(original)
        old["as_of"] = "2026-10-31"
        old["months"] = old["months"][:-1]
        self.assertEqual(data.merge_snapshot(state, old), state)
        incomplete = deepcopy(original)
        incomplete["months"].pop(0)
        with self.assertRaises(ValueError):
            data.merge_snapshot(state, incomplete)

    def test_year_rollover_does_not_reset_import_sum(self):
        state = data.merge_snapshot({}, data.validate_snapshot(snapshot()))
        future = {**snapshot(), "as_of": "2027-01-31", "months": [{"month": "2027-01", "value": 100, "quality": ""}]}
        future = data.validate_snapshot(future, now=date(2027, 2, 1))
        state = data.merge_snapshot(state, future)
        self.assertEqual(data.statistic_rows(state, "Heizung")[-1]["sum"], 579)

    def test_validation_rejects_bad_snapshots(self):
        mutations = [
            {"unit": "m³"}, {"timezone": "UTC"}, {"as_of": "2099-12-31"},
            {"schema_version": True}, {"months": []},
            {"months": [{"month": "2026-12", "value": 0}]},
            {"months": [{"month": "2026-02", "value": float("inf")}]},
            {"months": [{"month": "2026-02", "value": True}]},
        ]
        for mutation in mutations:
            with self.subTest(mutation=mutation), self.assertRaises((ValueError, KeyError)):
                data.validate_snapshot({**snapshot(), **mutation})


class CaptureTests(unittest.IsolatedAsyncioTestCase):
    async def test_observed_batch_uses_existing_session_without_extra_get(self):
        context = types.SimpleNamespace(request=types.SimpleNamespace(get=AsyncMock()))
        capture = history.HistoryCapture(context, "https://example.test/login")
        response = types.SimpleNamespace(
            url=capture.service_url + "$batch?sap-client=201", status=200,
            headers={"content-type": "multipart/mixed; boundary=test"},
            request=types.SimpleNamespace(headers={}, post_data="ContactPerson: 999\r\n"),
            body=AsyncMock(return_value=batch(api_rows())),
        )
        capture.on_response(response)
        result, errors = await capture.collect(["Heizung"], "30.11.2026")
        self.assertEqual(result["Heizung"], snapshot())
        self.assertEqual(errors, [])
        context.request.get.assert_not_awaited()
        self.assertNotIn("999", json.dumps(result))
        await capture.close()

    async def test_fallback_read_is_same_origin_and_uses_dynamic_context(self):
        result = types.SimpleNamespace(status=200, json=AsyncMock(return_value={"d": {"results": api_rows("Warmwasser")}}), dispose=AsyncMock())
        get = AsyncMock(return_value=result)
        capture = history.HistoryCapture(types.SimpleNamespace(request=types.SimpleNamespace(get=get)), "https://example.test/login")
        capture.records = api_rows()
        capture.headers = {"ContactPerson": "999", "Cookie": "must-not-copy"}
        payloads, errors = await capture.collect(["Warmwasser"], "30.11.2026")
        self.assertEqual(payloads["Warmwasser"], snapshot("Warmwasser"))
        self.assertFalse(errors)
        args, kwargs = get.await_args
        self.assertTrue(args[0].startswith("https://example.test/"))
        self.assertIn("WW01", args[0])
        self.assertEqual(kwargs["max_redirects"], 0)
        self.assertNotIn("Cookie", kwargs["headers"])
        self.assertEqual(kwargs["headers"]["UserUnitID"], "123456")
        result.dispose.assert_awaited_once()

    async def test_two_units_are_rejected(self):
        capture = history.HistoryCapture(None, "https://example.test/login")
        capture.records = api_rows() + [{**api_rows()[0], "Nutzein": "987654"}]
        with self.assertRaises(ValueError):
            await capture.collect(["Heizung"], "30.11.2026")

    async def test_failed_fetch_does_not_claim_history_success(self):
        get = AsyncMock(side_effect=RuntimeError("not logged"))
        capture = history.HistoryCapture(types.SimpleNamespace(request=types.SimpleNamespace(get=get)), "https://example.test/login")
        capture.records = api_rows()
        payloads, errors = await capture.collect(["Warmwasser"], "30.11.2026")
        self.assertEqual(payloads, {})
        self.assertEqual(errors, ["Warmwasser"])


class ContextRegressionTests(unittest.IsolatedAsyncioTestCase):
    def make_capture(self):
        result = types.SimpleNamespace(status=200, json=AsyncMock(return_value={"d": {"results": api_rows()}}), dispose=AsyncMock())
        get = AsyncMock(return_value=result)
        capture = history.HistoryCapture(types.SimpleNamespace(request=types.SimpleNamespace(get=get)), "https://example.test/login")
        return capture, get

    def response(self, capture, entity, headers=None, service=None):
        return types.SimpleNamespace(
            url=service or capture.service_url + "CurrentTotal",
            status=200, headers={"content-type": "application/json"},
            request=types.SimpleNamespace(headers=headers or {}, post_data=None),
            body=AsyncMock(return_value=json.dumps({"d": entity}).encode()),
        )

    async def test_singleton_entity_supplies_dynamic_context(self):
        capture, get = self.make_capture()
        capture.on_response(self.response(capture, {"Nutzein": "123456", "Bis": "/Date(1795996800000)/"}))
        payloads, errors = await capture.collect(["Heizung"], "30.11.2026")
        self.assertEqual(payloads["Heizung"], snapshot())
        self.assertFalse(errors)
        self.assertEqual(capture.counts["singletons"], 1)
        get.assert_awaited_once()

    async def test_header_context_from_other_same_origin_odata_service(self):
        capture, get = self.make_capture()
        response = self.response(capture, {"results": []}, headers={"userunitid": "123456", "contactperson": "999"}, service=capture.origin + "/sap/opu/odata/bme/NP_OTHER_SRV/$batch")
        capture.on_response(response)
        with self.assertLogs("brunata_fetcher.history", level="INFO") as logs:
            payloads, errors = await capture.collect(["Heizung"], "30.11.2026")
        self.assertEqual(payloads["Heizung"], snapshot())
        self.assertFalse(errors)
        self.assertNotIn("123456", " ".join(logs.output))
        self.assertNotIn("999", " ".join(logs.output))
        self.assertEqual(get.await_args.kwargs["headers"]["UserUnitID"], "123456")

    async def test_context_read_failure_does_not_discard_body(self):
        capture, get = self.make_capture()
        response = self.response(capture, {"Nutzein": "123456", "Bis": "/Date(1795996800000)/"})
        response.request.headers = None
        capture.on_response(response)
        payloads, errors = await capture.collect(["Heizung"], "30.11.2026")
        self.assertEqual(payloads["Heizung"], snapshot())
        self.assertEqual(capture.counts["context_errors"], 1)

    async def test_foreign_origin_never_supplies_unit_context(self):
        capture, get = self.make_capture()
        response = self.response(capture, {"Nutzein": "123456", "Bis": "/Date(1795996800000)/"}, headers={"UserUnitID": "123456"}, service="https://foreign.test/sap/opu/odata/bme/NP_UVI_SRV/CurrentTotal")
        capture.on_response(response)
        with self.assertRaisesRegex(history.HistoryContextError, "unit_missing"):
            await capture.collect(["Heizung"], "30.11.2026")
        get.assert_not_awaited()
        self.assertEqual(capture.counts["odata"], 0)

    async def test_header_and_response_conflict_is_rejected(self):
        capture, get = self.make_capture()
        capture.records = api_rows()
        capture.observed_units = {"987654"}
        with self.assertRaisesRegex(history.HistoryContextError, "unit_context_conflict"):
            await capture.collect(["Heizung"], "30.11.2026")
        get.assert_not_awaited()


class ScraperRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def run_fake_portal(self, fail_history=False):
        import _brunata_scraper as scraper
        page = types.SimpleNamespace(
            goto=AsyncMock(), wait_for_selector=AsyncMock(), wait_for_timeout=AsyncMock(),
            fill=AsyncMock(), click=AsyncMock(), wait_for_load_state=AsyncMock(),
            text_content=AsyncMock(side_effect=lambda selector: {"body": "Portal", "date": "30.11.2026", "value": "479 kWh"}[selector]),
            set_default_timeout=MagicMock(), close=AsyncMock(),
        )
        context = types.SimpleNamespace(new_page=AsyncMock(return_value=page), on=MagicMock(), remove_listener=MagicMock(), close=AsyncMock())
        browser = types.SimpleNamespace(new_context=AsyncMock(return_value=context), close=AsyncMock())
        pw = types.SimpleNamespace(chromium=types.SimpleNamespace(launch=AsyncMock(return_value=browser)))
        manager = MagicMock()
        manager.__aenter__ = AsyncMock(return_value=pw)
        manager.__aexit__ = AsyncMock(return_value=False)
        module = types.ModuleType("playwright.async_api")
        module.async_playwright = MagicMock(return_value=manager)
        capture = MagicMock()
        capture.collect = AsyncMock(return_value=({"Heizung": snapshot()}, []))
        capture.close = AsyncMock()
        if fail_history:
            capture.collect.side_effect = ValueError("context unavailable")
        config = {
            "email": "test@example.invalid", "password": "test-only",
            "energy_types": ["Heizung"], "login_url": "https://example.test/",
            "selector_email": "email", "selector_password": "password",
            "selector_login_button": "button", "selector_date": "date", "selector_value": "value",
        }
        with patch.dict(sys.modules, {"playwright.async_api": module}), patch.object(scraper, "HistoryCapture", return_value=capture), patch("pathlib.Path.exists", return_value=False):
            result = await scraper.scrape(config)
        browser.close.assert_awaited_once()
        capture.close.assert_awaited_once()
        return result

    async def test_current_reading_and_history_complete_together(self):
        result = await self.run_fake_portal()
        self.assertEqual(result["Heizung"], 479)
        self.assertEqual(result["monthly_history"]["Heizung"], snapshot())

    async def test_history_failure_preserves_working_current_reading(self):
        result = await self.run_fake_portal(fail_history=True)
        self.assertEqual(result["Heizung"], 479)
        self.assertEqual(result["last_update_date"], "30.11.2026")
        self.assertEqual(result["monthly_history"], {})
        self.assertEqual(result["history_errors"], ["Heizung"])


class AdapterTests(unittest.IsolatedAsyncioTestCase):
    """Use stubs only: verifies adapter calls, not HA loading or DB commits."""

    def setUp(self):
        self.saved = {}
        self.store = MagicMock()
        self.store.async_load = AsyncMock(return_value={})
        self.store.async_save = AsyncMock()
        self.add = MagicMock()
        names = ["homeassistant", "homeassistant.components", "homeassistant.components.mqtt",
                 "homeassistant.components.recorder", "homeassistant.components.recorder.models",
                 "homeassistant.components.recorder.statistics", "homeassistant.const",
                 "homeassistant.helpers", "homeassistant.helpers.storage"]
        modules = {name: types.ModuleType(name) for name in names}
        modules["homeassistant.components.recorder.models"].StatisticMeanType = types.SimpleNamespace(NONE=0)
        modules["homeassistant.components.recorder.statistics"].async_add_external_statistics = self.add
        modules["homeassistant.const"].Platform = types.SimpleNamespace(SENSOR="sensor")
        modules["homeassistant.helpers.storage"].Store = MagicMock(return_value=self.store)
        self.patcher = patch.dict(sys.modules, modules)
        self.patcher.start()
        self.package = load_module("brunata_history_test", ROOT / "custom_components/brunata_history/__init__.py")
        self.importer = self.package.HistoryImporter(None)

    def tearDown(self):
        self.patcher.stop()
        for name in list(sys.modules):
            if name.startswith("brunata_history_test"):
                del sys.modules[name]

    def message(self, payload=None, topic="brunata_fetcher/history/heizung"):
        return types.SimpleNamespace(topic=topic, payload=json.dumps(payload or snapshot()))

    async def test_repeat_delivery_and_restart_do_not_add_usage_twice(self):
        await self.importer.receive(self.message())
        await self.importer.receive(self.message())
        self.add.assert_called_once()
        self.store.async_save.assert_awaited_once()
        args = self.add.call_args.args
        self.assertEqual(args[1]["statistic_id"], "brunata_history:heizung")
        self.assertEqual(args[1]["mean_type"], 0)
        self.assertEqual(args[1]["unit_class"], "energy")
        self.assertEqual(args[2][-1]["sum"], 479)
        self.store.async_load.return_value = deepcopy(self.importer.state)
        restarted = self.package.HistoryImporter(None)
        await restarted.load()
        self.assertEqual(self.add.call_count, 2)
        self.assertEqual(self.add.call_args.args[2][-1]["sum"], 479)

    async def test_invalid_topic_does_not_write(self):
        await self.importer.receive(self.message(topic="brunata_fetcher/history/warmwasser"))
        self.add.assert_not_called()
        self.store.async_save.assert_not_awaited()

    async def test_correction_updates_existing_timestamps(self):
        await self.importer.receive(self.message())
        old_rows = self.add.call_args.args[2]
        updated = snapshot()
        updated["months"][0]["value"] += 2
        await self.importer.receive(self.message(updated))
        new_rows = self.add.call_args.args[2]
        self.assertEqual([row["start"] for row in old_rows], [row["start"] for row in new_rows])
        self.assertEqual(new_rows[-1]["sum"], 481)

    async def test_storage_failure_does_not_queue_statistics(self):
        self.store.async_save.side_effect = OSError("disk full")
        await self.importer.receive(self.message())
        self.add.assert_not_called()
        self.assertEqual(self.importer.state, {})

    async def test_publish_keeps_current_sensor_topics_separate(self):
        import server
        from smoke_local import CapturingMqttClient
        client = CapturingMqttClient()
        server._publish_history(client, {"monthly_history": {"Heizung": snapshot()}, "history_errors": []})
        self.assertEqual({row[0] for row in client.published}, {"brunata_fetcher/history/heizung", "brunata_fetcher/history/status"})
        self.assertTrue(all(row[2] for row in client.published))


if __name__ == "__main__":
    unittest.main()
