# Brunata Fetcher with monthly Home Assistant history

Community extension of [MtheK/brunata-fetcher-ha-addon](https://github.com/MtheK/brunata-fetcher-ha-addon)
for the BRUNATA-METRONA Munich BRUdirekt portal.

## Changes

- Install libatomic1 before invoking Playwright's bundled Node (upstream issue #8).
- Check headless Chromium startup during the image build.
- Remove automatic screenshots/HTML dumps, whose failure could abort consumption reads.
- Read dated HZ01/WW01 monthly kWh values through the existing authenticated session.
- Publish retained monthly snapshots separately from current MQTT sensor states.
- Import monthly history through the optional `brunata_history` custom integration
  into dedicated external Home Assistant statistics.
- Validate units, missing/zero months, duplicate delivery, corrections and time zones.

## Installation

1. Back up Home Assistant and the current add-on configuration.
2. Install the local `brunata_fetcher` add-on or use a published fork repository
   after its repository metadata has been updated. Rebuild an existing local
   add-on after replacing its source files; a restart alone does not update code.
3. Set portal credentials in the add-on options, enable `fetch_history`, select
   supported energy types and keep a 24-hour scan interval. Empty advanced MQTT
   fields use Supervisor discovery of the already configured broker.
4. Copy `custom_components/brunata_history` to HA's `config/custom_components`,
   restart Home Assistant Core, then add **BRUdirekt Monatsverlauf** under
   Settings > Devices & services. Do not change the existing MQTT integration.
5. Start the add-on. Confirm monthly history publication in its log and the
   external statistics `brunata_history:heizung` and `brunata_history:warmwasser`.
6. Add the card from `examples/dashboard-monatsverlauf.yaml` to an editable
   dashboard. Display monthly `change`, not the current last-month sensor alone.

Only run one instance: MQTT client/discovery IDs currently assume a single unit.
Only the reporting year loaded by the current portal run is fetched. Previously
imported years persist in HA's managed storage. Empty/future months are omitted;
missing months are never filled with invented zero values. Room allocation
units and kWh/m2 benchmark data are not treated as energy consumption.
Warm water is heating energy in kWh, not water volume. Cold-water monthly
history is not implemented.

## Historical resolution

The source contains monthly totals, not daily measurements. For HA's hourly
statistics format each month has an opening cumulative value and a closing
value in its final Europe/Berlin hour. This is a monthly accounting convention:
daily/hourly graphs would misleadingly put consumption at month end. Use monthly
charts. Existing MQTT sensor history is not overwritten or backdated. Avoid
counting the original live sensor and the new external statistic twice in energy
summaries.

## Validation and status

A user has confirmed operation on HAOS amd64: current sensor values, automatic
monthly publication, external statistics and monthly charts. This is a single
installation report, not a general compatibility guarantee. Automated offline
tests cover parsing, context discovery, statistics construction and HA adapter
calls using stubs. The authoring environment did not independently run Docker,
a live portal session or an actual HA Recorder. ARM64 is not live verified.

```sh
python -m unittest discover -s tests -v
python brunata_fetcher/smoke_local.py
```

Tests require paho-mqtt; Windows also needs tzdata. Production history code adds
no Python dependencies. A full Chromium image build can be storage-intensive;
resource usage has not been measured. Existing lower-bound dependency versions
are retained and builds are not bit-for-bit reproducible.

## Privacy

Portal credentials belong only in HA add-on options. No personal unit IDs,
session tokens, cookies, user logs or actual consumption examples are included.
Monthly example JSON files contain synthetic data and must not be imported.
Diagnostics log counters and safe failure categories only. No raw database writes
are used; the HA integration calls the external statistics API.

## Development and attribution

Based on the original MtheK add-on. Existing upstream authorship/history is
preserved. Test fixtures are synthetic and all portal credentials remain local.
The GitHub workflow builds the amd64 image and runs offline checks without
portal or broker credentials. A successful CI run is not a live portal test.
