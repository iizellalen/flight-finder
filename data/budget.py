"""Request budgets and the facts about each data source's limits (as documented by the provider; verify in each dashboard).
Nothing here invents a quota: where a provider publishes none, the entry says so."""
from __future__ import annotations

from typing import Optional

PROVIDER_FACTS = {
    "ignav": dict(label="Ignav (flight prices)", paid="Free first 1,000 requests, then $2 per 1,000 successful requests (per ignav.com/pricing)",
                  limits="No fixed rate limit found in the docs; this app enforces your own daily + monthly caps",
                  caching="Fares are 'indicative': cached here only for the minutes you choose, always shown with their age",
                  counted="Per successful request: each one-way/round-trip search, booking-link lookup or airport search"),
    "ors": dict(label="OpenRouteService (driving)", paid="Free plan, no card; paid plans exist",
                limits="Daily and per-minute quotas apply: see your openrouteservice.org dashboard for your exact numbers",
                caching="Routes cached 30 days in this app", counted="Per directions request"),
    "google": dict(label="Google Routes (transit, optional)", paid="Needs a billing account; free monthly usage per SKU, then PAID",
                   limits="Per-SKU monthly free caps (see Google pricing page)", caching="Kept in memory for 1 hour, never saved to disk",
                   counted="Per route request"),
    "nominatim": dict(label="OpenStreetMap Nominatim (addresses)", paid="Free public server",
                      limits="Max 1 request per second, must identify the app, no bulk use", caching="Results cached 90 days",
                      counted="Per search (a search with 2 places = 2 requests, cached afterwards)"),
    "frankfurter": dict(label="Frankfurter (ECB exchange rates)", paid="Free, no key", limits="Fair use; no hard limit documented",
                        caching="Cached 24 hours", counted="1 request per day"),
    "datagouv-catalogue": dict(label="transport.data.gouv.fr catalogue", paid="Free open data",
                               limits="No numeric quota is published in the documentation I checked. Individual feeds (e.g. a regional operator's real-time API) may have their own quotas",
                               caching="Catalogue cached 24 hours", counted="Per catalogue download (one big file)"),
    "datagouv-download": dict(label="transport.data.gouv.fr timetable files", paid="Free open data",
                              limits="No numeric quota published. This app downloads only when you click, reuses files, and waits between requests",
                              caching="Files kept locally; re-downloaded only when older than your limit", counted="Per file download"),
}

# provider -> (monthly cap field, daily cap field) in UserSettings
CAP_FIELDS = {"ignav": ("ignav_monthly_cap", "ignav_daily_cap"), "ors": ("ors_monthly_cap", "ors_daily_cap"),
              "google": ("google_monthly_cap", None), "datagouv-download": (None, "datagouv_daily_downloads")}


def remaining(provider: str, s, storage) -> Optional[int]:
    """Requests left before one of your caps is hit (None = no cap configured)."""
    month, day = CAP_FIELDS.get(provider, (None, None))
    left = []
    if month:
        left.append(getattr(s, month) - storage.usage_get(provider))
    if day:
        left.append(getattr(s, day) - storage.usage_day_get(provider))
    return None if not left else max(0, min(left))


def check(provider: str, s, storage) -> tuple:
    rem = remaining(provider, s, storage)
    if rem is not None and rem <= 0:
        return False, f"{PROVIDER_FACTS.get(provider, {}).get('label', provider)}: your daily or monthly request cap is reached."
    return True, ""


def table(s, storage) -> list:
    rows = []
    for key, f in PROVIDER_FACTS.items():
        month, day = CAP_FIELDS.get(key, (None, None))
        rows.append({"Source": f["label"], "Used today": storage.usage_day_get(key), "Used this month": storage.usage_get(key),
                     "Your caps (day / month)": f"{getattr(s, day) if day else '—'} / {getattr(s, month) if month else '—'}",
                     "Price": f["paid"], "Limits": f["limits"], "Caching": f["caching"], "Counted": f["counted"]})
    return rows
