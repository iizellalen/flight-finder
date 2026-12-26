# Flight Finder — every feature, explained

This guide walks through the app page by page, then explains how the numbers are calculated, where the data comes from, and how the app keeps your costs at €0.
For setup and troubleshooting, see `README.md`.

---

## 1. The big idea

A cheap ticket from an airport 3 hours away is often not the cheapest *journey*. Flight Finder compares **whole journeys, door to door**:

```
your place → (ground transport) → airport → flight(s) → airport → (ground transport) → destination
```

For each journey it shows four numbers:

| Number | What it means |
|---|---|
| **You pay** | Extra cash you still have to spend: tickets, baggage, seats, fees, ground transport. A `+` after it means some costs are still unknown. |
| **Door to door** | Total time from leaving your place to arriving at your destination, including airport waiting time. |
| **Connections** | Number of plane changes. |
| **Effective cost** | *You pay* + the value of your travel time + an allowance for hassle (early flights, connections…). It is a **comparison tool, not a price**. |

Four promises run through the whole app:
* **Nothing is invented.** An unknown price stays "unknown" (never €0). Estimates are labelled as estimates.
* **Excluded airports are removed first**, before any routing or flight request is made.
* **Your reference airports are not free.** Getting to them costs time and money too, unless you tick the setting that makes them free.
* **It costs €0/month.** Every paid or limited service has hard caps that stop the app before you would be charged.

---

## 2. 🔎 Search page

### Places
* **Country + city** is enough. Any country in the world works.
* **Street address (optional)** makes ground-transport times and costs precise. Without it they are measured from the city centre, and the results say so.
* **Saved places**: save a place you use often (home, work, family) and pick it from the list next time.
* You can also type `latitude,longitude` (e.g. `45.76,4.83`) in the city box.
* Addresses are looked up with OpenStreetMap (Nominatim) and cached for 90 days. With no internet, the app falls back to an approximate position (that of the nearest airport in the city) and says so clearly.

### Preferred (reference) airports — optional
Type the IATA code(s) of your usual airports (e.g. `LYS`). They are:
* searched **first**, and used as the baseline for the "extra minutes / extra € vs reference" columns;
* **not free by default**: their ground transport is counted like any other airport. Tick "treat my reference airports as free" to go back to the old rule (0 € / 0 min).

### Dates
* **One-way or round trip.**
* **Flexible dates**: search *N days before* and *M days after* your dates. More dates mean more requests, and the request estimate tells you how many before you search.
* **Minimum / maximum trip length** (round trip): date pairs that are too short or too long are never searched.
* Dates in the past are never searched.

### Travel preferences
Max stops, self-transfers (separate tickets) allowed or not, overnight layovers allowed or not, max layover, max ground time to an airport, max total door-to-door time, search radius, number of alternative airports per side, small airports on/off, and **different outbound/return airports** (open-jaw).

### Airport exclusions
Pick airports you never want to use, separately for the start and the destination side. Type a name, city, IATA code or country code. Exclusions are saved immediately and are applied **before anything else**: an excluded airport never costs a routing request or a flight request, even if it is also one of your reference airports (the exclusion wins, and you get a warning).

### Money & time
Display currency, maximum budget (compared with *You pay*), **value of your time** (€/hour), baggage needs (checked / cabin), seat selection, and a preference (`cheapest` / `balanced` / `comfort`) that scales the hassle allowance (×0.5 / ×1 / ×1.5).

### Data sources & limits
* **Live flight API (Ignav)**: real prices; needs a free key in `.env`.
* **Manual offers (CSV)**: flights you found yourself (see the 📥 page).
* **Demo data**: made-up offers for trying the app. Always labelled as fictional, and it can't be booked.
* **Max flight searches this run**: the hard limit for one search.

### 📏 Estimate how many requests this search needs
Shows how many flight requests the search would plan, how many are already cached (free), how many new ones it would send, and how many you have left under your caps. **It sends no flight request itself.**

### Save this search
Saves all these settings under a name so you can load them again later.

---

## 3. 📊 Results page

### Top of the page
* **Warnings** (approximate location, demo data, limits reached…) are always shown first.
* **ℹ️ About this search** (expandable): when it ran, how many live requests and cache hits, which exchange rates were used, and notes such as "N lower-priority searches were not run to respect your limits".
* Quick controls: value of your time, preference, show/hide journeys with unknown costs, and **🔄 Refresh prices** (clears the flight cache and goes back to Search).

### Our take
Three boxes (**⭐ Best overall**, **🏆 Cheapest**, **⚡ Fastest**), each with *You pay* and *Door to door*, plus a plain-English comparison, e.g. "costs €15 more, gets you there 10 h earlier, at your time value that's worth about €134". If the top two are within a few euros, it says there is no clear winner.

### The three rankings (tabs)
| Ranking | Sorted by |
|---|---|
| ⭐ Best overall | effective cost, then time (journeys with all costs known first) |
| 🏆 Cheapest | *You pay*, then effective cost (complete journeys first) |
| ⚡ Fastest | door-to-door hours, then *You pay* |

Each result card shows *You pay*, *Door to door*, *Connections* and *Effective cost* first, then:
* why it got this rank, in plain English;
* risks (separate tickets, overnight layover, very early departure…);
* how fresh the price is (and whether it came from the cache 📦);
* **Details** and **💾 Save** buttons;
* **How was this calculated?** (expandable): a simple breakdown, and optionally every single cost line.

### 📅 Date grid (flexible dates)
A heatmap of departure date × return date showing *You pay* or *Effective cost*. Cheaper is darker green.
* Grey = not searched or no result. **No price is ever filled in for a date that wasn't searched.**
* It shows the cheapest departure date, the cheapest return date, the best overall combination and the price spread.
* Pick a date combination and open its details directly.

### 📋 Table and 🔍 What was searched
* A sortable table of the best journeys.
* The full request log (every planned flight request: results, no results, failed, or not searched because of a limit) and the list of journeys excluded by your filters, with the reason.

### ✈️ Airports considered (expandable)
1. **Why each airport was kept or dropped**: one line per airport with the reason:
   * *Excluded by you*: removed before any request;
   * *Your reference airport*: searched first;
   * *Kept: nearby/regional alternative, about N min by ground*;
   * *Ground time over your limit (236 min > 180 min)*;
   * *Too far*: enough quicker-to-reach airports of that type were already kept;
   * *Not served by the flight provider* (only if the optional airport check is on);
   * then, for kept airports: how many flight searches ran and how many found something, *NOT searched: request limit reached*, or *route(s) known to return nothing on 2+ recent searches*.
2. **Ground-access costs**: for every kept airport, the mode, minutes and cost, and the difference from your reference airport. You can type your own cost/minutes in the override columns and click *Apply overrides*.

---

## 4. 🧾 Details page

Everything about one journey:
* **Headline numbers**: You pay, Already paid, Door to door, Effective cost.
* **Flights**: each flight number, airport, local departure/arrival time and duration.
* **What you pay**: a simple breakdown, plus an optional list of every cost line with its status (confirmed, estimated, already paid, unknown).
* **Ticket cost check**: what the source says about baggage, personal item, fees and fare conditions. Missing information can be **added by you** (bag fees, seat fee, mandatory charges, refundability…). Your additions are remembered for that flight and can be removed.
* **Ground options** for each airport leg: taxi, car, train/bus from timetables, your manual journeys. Shows which option is used and why, and lets you **enter a real price** for a train/bus.
* **Time and inconvenience**: the time split (ground, airport waiting, flight, layovers) and every hassle allowance with its reason.
* **Source and freshness**: when the price was observed, whether it is verified, and notes such as "price per adult × 2 passengers (assumes identical fares)".
* **🔗 Booking links** (live offers): one click uses **1 Ignav request**. The links are then **kept for 30 days**, so clicking again costs nothing, and they are saved with the journey. Links can expire on Ignav's side; the final price is only confirmed on the booking site.
* Demo offers show a short note that they are made-up data with nothing to book.
* **💾 Save this journey** under a name.

---

## 5. 💾 Saved page

### Open one
* The journey is **re-scored with today's settings** but with the flights and ground legs **exactly as saved**. No API is called just by opening it.
* **Are these prices still current?** Each price shows its age; live prices older than 2 hours are flagged "may be outdated".
* **🔄 Refresh flight prices** (uses requests): re-searches only the live flights. Your manual prices, segment statuses and notes are kept. A flight that can't be found again keeps its old price, still marked with its age.
* **Booking links** fetched earlier are shown again, with the date they were fetched.
* **Segments: what is already booked?** For each part of the journey: *not booked / already purchased / cancelled / no longer used*, the amount paid, whether it is refundable, and whether you still intend to use it. The rules:
  * purchased + non-refundable (or unknown) → **already paid**: not counted again as cash, but its time still counts;
  * purchased + refundable → still a visible cost (using it means not claiming the refund);
  * cancelled / no longer used → that leg becomes "unknown" (you need another way).
* **Delete** a saved journey.

### Compare side by side (2–5 journeys)
One table with: You pay, Already paid, Effective cost, Door-to-door time, Time in the air, Ground transport per airport, Waiting time, Baggage, Connections, Unknown expenses, and Booking links (including the ones you fetched). ✅ marks the best value in each row where the journeys differ, and the rows that differ are listed. There is deliberately no single overall score hiding the downsides.

---

## 6. 🚆 Train & bus page

### 💶 Manual entry
Enter train/bus prices or whole journeys you found yourself: stations, date, operator, optional departure time, price, and whether it is purchased or refundable. A price is matched to a timetable journey only when the stations, date and operator match (and the time, if you gave one). Nothing is matched loosely.

### 🌍 Public timetables (transport.data.gouv.fr)
transport.data.gouv.fr is a **catalogue of open timetables**, not a journey planner, and timetables contain **no prices**.
1. **Find a network**: load the catalogue (1 request, cached 24 h) and search, e.g. "Lyon".
2. **Download a timetable**: only when you click. The size is checked first, your maximum size and daily download cap apply, and an unchanged file is not downloaded again.
3. **Timetables on this computer**: each with its validity dates and freshness. Old files are flagged, and a date outside the validity period is never shown as covered. You can delete a timetable here.
4. **Try it**: direct trains/buses between your place and an airport on a date.

Then, when ranking, each airport leg looks for a **direct** train/bus that gets you to the airport in time (or leaves after you land), adding your walking/transfer allowance at each end.
* **Faster timetable lookups**: the first lookup on a timetable builds a small local index next to the file (a few seconds for big networks). Later lookups use it, and it is rebuilt only when the file changes. Results are exactly the same as without the index.
* **Real-time (optional)**: delays and cancellations are shown only if the network publishes a fresh GTFS-RT feed that really lists that trip. Needs `pip install gtfs-realtime-bindings`.

---

## 7. 📥 Manual offers page

Import flights you found elsewhere from a CSV file. Download the template first: it has columns for each direction (airports, local times, duration, stops, layovers, overnight, airport change, carrier, flight numbers) and for the full ticket cost (baggage included, bag fees, seat fee, booking fee, personal item, mandatory charges, refundability, change policy, cancellation fee, booking URL…). Invalid rows are reported, not guessed. Manual offers are ranked with **exactly the same rules** as live ones. You can delete one offer or all of them.

---

## 8. ⚙️ Settings page

| Tab | What you can set |
|---|---|
| Penalties & time | Airport buffer before departure, arrival buffer, and every hassle allowance: per connection, overnight layover, very early departure (and from what hour), very late arrival, airport change, self-transfer, separate-tickets risk, long wait (per hour above a threshold), awkward airport access |
| Fees & baggage | Estimates for checked bag, cabin bag and seat (used only when the offer doesn't give them); "assume I pay the fee when the allowance is unknown" (off = the cost stays unknown); card payment fee %; hotel estimate per overnight layover |
| Ground transport | Preferred mode (auto/car/taxi/transit), fuel use and price, tolls and parking (car cost stays unknown until you confirm you entered them), taxi base fare and per-km rate, average speed and detour factor for estimates |
| API & usage | Which keys are configured (never their values), Ignav monthly cap, pricing market, **check with Ignav that candidate airports are served** (optional, off by default), ORS cap, Google Routes (off by default, needs billing), flight cache duration, this month's usage with an estimated cost, and *Test Ignav connection* (1 request) |
| Maintenance | Clear the flight cache, clear the route/address/exchange-rate cache, update the airport list from OurAirports, reset all settings |
| Limits, time value & public transport | Value of time per kind of time (flight / ground / waiting multipliers), personal item required, **daily request caps** (Ignav, ORS, timetable downloads), "warn me above N new requests", and every public-timetable setting (use them, prefer them over taxi/car, re-download age, maximum file size, stop search radius, walking allowance, real-time on/off and maximum age) |

Click **💾 Save settings** to keep changes.

---

## 9. How the numbers are calculated

### You pay (cash still to spend)
The sum of every cost line: flight price × passengers, baggage, seats, booking/payment fees, hotel for overnight layovers, and ground transport to and from each airport. Each line has a status:
* **Confirmed**: given by the source;
* **Estimated**: your setting or a formula (e.g. a taxi at €5 + €1.60/km);
* **Already paid**: a ticket you bought, which isn't counted again;
* **Unknown**: the source doesn't say and you haven't entered it. The journey then shows `+` and "Some costs unknown".

Foreign currencies are converted with European Central Bank rates (Frankfurter). Currencies the ECB doesn't publish (e.g. MAD) need a manual rate.

### Door-to-door time
`ground to airport + airport buffer + flight + layovers + ground from airport + arrival buffer`, for each direction. Every minute is counted once. Layovers use local times at the same airport, so they are always correct.

### Effective cost
`You pay + time value + hassle allowances`.
* **Time value** = hours × your €/hour × the multiplier for that kind of time (flight / ground / waiting).
* **Hassle allowances** never re-count time: a long layover's hours are already in the time value, and the allowance only covers the discomfort above your threshold. All allowances are multiplied by your preference (cheapest ×0.5, balanced ×1, comfort ×1.5).

### Round trips from one-way tickets
With open-jaw allowed, the cheapest one-way offers in each direction are combined into round trips (respecting your trip-length limits). Without it, real round-trip fares are searched for each valid date pair.

---

## 10. How requests are planned (and capped)

Flight requests are sorted by priority, and only the best ones up to your limit are sent:
1. dates closest to the ones you chose;
2. routes **not** known to be empty: a route that returned nothing on 2+ recent searches (in the last 14 days) and never anything is searched **last**. It is never removed, only moved back;
3. your reference-airport pairs. A reference pair whose route came back empty twice also drops back, but it still goes **first among the empty routes**;
4. airports that are quickest to reach.

Requests left over are listed as "not searched (request limit)", never hidden. Before every paid call the app checks your **daily and monthly caps** and stops when one is reached. Results are cached (flights for the minutes you choose, OpenRouteService routes for 30 days, addresses for 90 days, exchange rates for 24 h, the timetable catalogue for 24 h, booking links for 30 days, the airport check for 180 days), and cached answers cost nothing.

### Optional: check that an airport is served (off by default)
When on, before keeping an alternative airport the app asks Ignav's airport search whether it knows that airport. That costs **1 request per new airport**, counted in your caps; the answer is cached for 180 days. An airport is dropped only when the answer clearly doesn't contain it. If the answer is unclear or the request limit is reached, the airport is **kept**. The request estimate (📏) only uses answers already cached and never sends this request.

---

## 11. Data sources

| Source | Used for | Cost | Limits the app respects |
|---|---|---|---|
| Ignav | Flight prices, booking links, optional airport check | First 1,000 requests free, then $2 / 1,000 | Your daily + monthly caps (hard stop), per-search cap, cache |
| OpenRouteService | Real driving time/distance | Free plan | Your daily + monthly caps, 30-day cache |
| Google Routes (optional, off) | Public-transport time and fare | Needs a billing account | Monthly cap; answers kept in memory for 1 hour, never saved to disk |
| Nominatim (OpenStreetMap) | Address lookup | Free | Max 1 request/second, app identified, 90-day cache |
| Frankfurter (ECB) | Exchange rates | Free | 24 h cache |
| transport.data.gouv.fr | Train/bus timetables, optional real-time | Free open data | Downloads only on click, 1 request/second, daily download cap, size limit |
| OurAirports | Airport list | Free | Updated only when you click |

French public transport uses **transport.data.gouv.fr only**: no SNCF API, no Tictactrip, no paid aggregator, no scraping.

### What the real services return (checked live on 31 Oct 2026)
* **Ignav flight search**: prices per adult (in EUR in the live check, market FR), marked `verified`, with an `observed_at` time. **No baggage information** is returned, so baggage stays "unknown" until you add it.
* **Ignav airport search**: a text search (searching `LYS` also returned `CLN` and `PMW`); the app checks for the exact code.
* **transport.data.gouv.fr catalogue**: 810 datasets, 488 with a GTFS timetable. Lyon is covered by the TCL network. The catalogue does not report file sizes, so `check_live.py` asks the server for them without downloading.
* **OpenRouteService** and **Nominatim**: formats as the app expects.

---

## 12. `check_live.py`: checking the real services

```bash
python check_live.py                         # free checks
python check_live.py --gtfs                  # + one small Lyon timetable: download, stops, validity, index, 2 lookups (timed)
python check_live.py --gtfs --max-mb 80      # allow a bigger timetable
python check_live.py --gtfs --resource 81943 # test that exact timetable (id from the list)
python check_live.py --ignav                 # + 1 Ignav flight search (asks YES first)
python check_live.py --ignav-airport         # + 1 Ignav airport search (asks YES first)
python check_live.py --ors                   # + 1 OpenRouteService request (asks YES first)
```
Each check prints PASS / FAIL / SKIP with its duration. Keys are never printed. Raw answers are saved in `local_data/live_check/` (never committed). Requests are counted in your usage and caps.

---

## 13. Privacy and files

* The app only accepts connections from your own computer (`.streamlit/config.toml`). It has no login, so do not host it online as it is.
* To do its job it sends the places you type to Nominatim, coordinates to OpenRouteService (and Google, if you turn it on), and airports and dates to Ignav.
* API keys live only in `.env` (never committed, never shown). The app reads them through `config/settings.py`.
* Everything the app saves stays on your computer in `local_data/`: settings, caches, saved journeys, manual offers, downloaded timetables and their indexes. `local_data/` is never committed.
