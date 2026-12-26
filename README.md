# ✈️ Flight Finder

**Finds the best way to travel by comparing whole journeys, door to door, instead of just ticket prices.**

A cheap flight from an airport three hours away is often not the cheapest trip. Flight Finder adds up the flight, baggage, ground transport and travel time, then ranks journeys as **Best overall**, **Cheapest** and **Fastest**, and explains each ranking in plain English.

It is a Python and Streamlit app that runs on your own computer. You can try it without any API key, using made-up demo data.

## What it does
- Finds alternative airports around your start and destination, and works out the time and cost of reaching them.
- Searches live fares through the Ignav API, and accepts fares you found yourself as a CSV file.
- Compares flexible dates in a price grid.
- Uses French public-transport timetables from transport.data.gouv.fr (direct trains and buses only).
- Saves journeys and compares up to five side by side.
- Labels every cost as confirmed, estimated, already paid or unknown. **An unknown price is never counted as zero.**
- Stops at daily and monthly request limits, to avoid unexpected API charges.

[FEATURES.md](FEATURES.md) explains every page and calculation.

## Run it
You need Python 3.11 or newer. These commands are for macOS or Linux.

```bash
cd flight-finder        # the folder you downloaded or cloned
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
streamlit run app.py
```

**To try it without a key:** on the Search page, open *Data sources & API limits*, tick *DEMO data* and click *Search*.

**To use live data:** run `cp .env.example .env` and add your own keys to `.env`. That file is ignored by Git.

| Key | Used for | Cost (checked October 2026) |
|---|---|---|
| `IGNAV_API_KEY` | Live fares | First 1,000 requests free, then $2 per 1,000 |
| `ORS_API_KEY` | Driving times | Free plan with quotas |
| `GOOGLE_MAPS_API_KEY` | Public-transport times (optional, off by default) | Needs a billing account |

Set a spending limit in each provider's dashboard as well. The app only counts its own requests.

## Tests
```bash
python -m pytest -q
```
The tests use made-up data. They ignore your `.env` and block network access, so they cannot use up your API quota. `check_live.py` is a separate script that checks the real services, and it asks before using a key.

## How it is organised
| Folder or file | Role |
|---|---|
| `app.py`, `ui_*.py` | Streamlit pages |
| `engine.py` | Plans and runs a search |
| `airports/` | Airport data, address lookup, choice of airports |
| `flight_engine/` | Flight provider, conversion to a common format, exchange rates |
| `transport/` | Driving routes, timetables, ground costs |
| `ranking/` | Costs, time, comfort penalties, rankings |
| `data/` | Local SQLite storage, request limits, demo data |

## Privacy and security
- The app accepts connections from your own computer only. **It has no login, so do not host it online as it is.**
- Settings, saved places and journeys stay in `local_data/`, which Git ignores.
- The places you type are sent to OpenStreetMap's Nominatim, coordinates to OpenRouteService (and Google if enabled), and airports and dates to Ignav.

## Limits
- Prices are indicative until you confirm them on the booking site. The app does not book anything.
- Ignav returned no baggage information in my live check, so baggage stays "unknown" until you add it.
- Timetables contain no ticket prices, and connections with a change are not planned.
- Google Routes and real-time public-transport feeds have not been tested live.

## How it was built
I built this project with help from Claude, an AI coding assistant.

## Data and credits
- Airports: [OurAirports](https://ourairports.com/data/) (public domain)
- Address search: Nominatim, © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright)
- Driving routes: © [openrouteservice.org](https://openrouteservice.org) by HeiGIT, map data © OpenStreetMap contributors
- Exchange rates: European Central Bank, through [Frankfurter](https://frankfurter.dev)
- Timetables: [transport.data.gouv.fr](https://transport.data.gouv.fr); each dataset has its own licence

## Licence
[MIT](LICENSE) for the code. Data from the services above keeps its own terms.
