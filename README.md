# Brunata Fetcher Home Assistant Add-on

> [!WARNING]
> ## This add-on is no longer maintained
>
> Its successor is the integration
> **[brunata-fetcher-ha](https://github.com/MtheK/brunata-fetcher-ha)**. It needs no
> add-on, no browser and no MQTT, works with every type of Home Assistant installation
> and adds all earlier months to the statistics. Its setup recognizes this add-on and
> continues the existing entities with their history. See
> [Coming from an add-on](https://github.com/MtheK/brunata-fetcher-ha#coming-from-an-add-on).
>
> Version 0.2.2 is the last one. It only fixes the installation.
>
> **Do you want to continue the add-on?** This repository stays public under the
> [MIT license](LICENSE), so you are welcome to fork it. There is already a maintained
> version without a browser:
> [ChristophHornung/brunata-fetcher-ha-addon](https://github.com/ChristophHornung/brunata-fetcher-ha-addon).
>
> *Deutsch: Dieses Add-on wird nicht mehr gepflegt. Nachfolger ist die Integration
> [brunata-fetcher-ha](https://github.com/MtheK/brunata-fetcher-ha), die vorhandene
> Entitäten samt Verlauf übernimmt. Das Repository bleibt öffentlich, falls jemand daran
> weiterarbeiten möchte.*

Home Assistant add-on that logs in to the Brunata user portal, fetches
consumption data, and publishes entities via MQTT Discovery.

Keywords: Brunata München Nutzerportal, BRUdirekt, BRUNATA-METRONA

## Features

- Scrapes Brunata portal data with Playwright inside the add-on container
- Publishes Home Assistant MQTT Discovery topics automatically
- Supports the energy types `Heizung`, `Kaltwasser`, and `Warmwasser`
- Uses Supervisor MQTT service discovery when manual MQTT settings are empty
- Provides portal query health as a binary sensor (`device_class: problem`)
- Sends a Home Assistant persistent notification when portal queries fail

## Requirements

- Home Assistant OS / Supervised with Add-on Store
- MQTT broker available (for example `core-mosquitto`)
- Brunata portal credentials (`email`, `password`)

## Installation

1. Add this repository in Home Assistant Add-on Store.
2. Install `Brunata Fetcher`.
3. Configure required options (`email`, `password`).
4. Start the add-on and check log (fetch duration ~20s).
5. Verify entities appear in Home Assistant (MQTT: BRUdirekt).

## Configuration

Main options:

- `email` (required)
- `password` (required)
- `energy_types` (checkboxes)
- `scan_interval_hours` (1..168)

Advanced options:

- `mqtt_host`
- `mqtt_port`
- `mqtt_user`
- `mqtt_password`
- `scraper_url`

Notes:

- If advanced MQTT host/user/password are left empty, the add-on attempts to
  use Supervisor service discovery (`/services/mqtt`).
- `mqtt_port` remains configurable and defaults to `1883`.

## Published entities

Core sensors:

- Energy sensors for selected energy types
- `Letztes Update` (portal update date)
- `Letzte Portal-Abfrage` (timestamp)
- `Naechste Portal-Abfrage` (timestamp)

Health sensor:

- `Portal-Abfrage Problem` (binary sensor)
  - `ON` means latest portal query failed
  - `OFF` means latest portal query succeeded
  - Icon switches dynamically:
    - healthy: `mdi:check-decagram-outline`
    - problem: `mdi:alert-decagram-outline`

## How query success is evaluated

A query is considered successful only if:

- at least one configured energy value is present, and
- `last_update_date` is present and plausible in format `DD.MM.YYYY`

If validation fails, the query is treated as failed.

## Troubleshooting

- Check add-on logs first.
- Verify `SUPERVISOR_TOKEN present: true` is logged at startup.
- Verify MQTT connection logs (`MQTT broker connection acknowledged`).
- If no entities appear, confirm MQTT integration is enabled in Home Assistant.
- If portal fails repeatedly, check credentials and whether Brunata selectors
  still match the current portal UI.

## Other portals and projects

This add-on only works with the Munich portal (nutzerportal.brunata-muenchen.de,
BRUdirekt). Cologne, Hamburg, Minol and Brunata Online use other systems, and accounts
of one do not work with another.

An up-to-date list of portals, systems and projects is in the
[README of the integration](https://github.com/MtheK/brunata-fetcher-ha#other-portals-and-projects).

## Development notes

- Runtime behavior is implemented in `brunata_fetcher/server.py`.
- Scraping logic is in `brunata_fetcher/_brunata_scraper.py`.
- Local smoke checks: `python3 brunata_fetcher/smoke_local.py`
- Local one-shot scraper run with `.env` credentials:
  - `cp brunata_fetcher/.env.example brunata_fetcher/.env`
  - Edit `brunata_fetcher/.env` and set `BRUNATA_EMAIL` and `BRUNATA_PASSWORD`
  - Run: `cd brunata_fetcher && python3 run_scraper_once.py --env-file .env`
- Release history: `brunata_fetcher/CHANGELOG.md`

If you continue the add-on, keep these three things:

- **The first line of `run.sh`:** `with-contenv` passes `SUPERVISOR_TOKEN` to the script.
  The MQTT service discovery and the notifications need this token.
- **The browser is part of the image:** Chromium is installed when the image is built, not
  when the add-on starts.
- **Unique IDs and MQTT topics:** Home Assistant identifies the entities by the unique IDs
  (`brunata_fetcher_*`). If they change, it creates new entities without history. The
  integration also recognizes this add-on by them.
