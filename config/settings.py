"""User settings (persisted in SQLite) and secrets (read from environment / .env only)."""
from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field, fields
from typing import Optional

from dotenv import load_dotenv

load_dotenv()


def secret(name: str) -> Optional[str]:
    """Read an API credential from the environment. Never log or display the value."""
    return os.getenv(name) or None


def key_status() -> dict:
    return {n: bool(secret(n)) for n in ("IGNAV_API_KEY", "ORS_API_KEY", "GOOGLE_MAPS_API_KEY")}


@dataclass
class UserSettings:
    # --- journey (example values: change them) ---
    dep_location: str = "Paris, France"
    home_location: str = "Lisbon, Portugal"
    ref_dep_airport: str = "CDG"   # YOUR usual airport near the departure location ("" = none)
    ref_home_airport: str = "LIS"  # YOUR usual airport near home ("" = none)
    trip_type: str = "one-way"     # one-way | round-trip
    flex_days: int = 0             # 0, 1, 3, 7 (applied to outbound and return together)
    passengers: int = 1
    cabin: str = "economy"
    # --- travel preferences ---
    max_stops: int = 2
    allow_self_transfer: bool = False
    allow_overnight_layover: bool = False
    max_layover_hours: float = 6.0
    max_ground_minutes: int = 180
    search_radius_km: int = 250
    max_alt_airports: int = 4      # per side, in addition to the reference airport
    include_small_airports: bool = False
    # --- airport selection (group 1) ---
    excluded_dep_airports: list = field(default_factory=list)   # IATA codes never used on the departure side
    excluded_home_airports: list = field(default_factory=list)  # IATA codes never used on the arrival side
    reference_airports_free: bool = False  # True = old rule "reference airports cost 0 EUR / 0 min". Default: ground transport IS counted
    nearby_km: int = 100                   # "nearby alternative" distance band
    max_regional_alternatives: int = 2     # airports between nearby_km and search_radius_km
    max_distant_alternatives: int = 1      # large hubs between search_radius_km and distant_radius_km
    distant_radius_km: int = 600
    # --- locations (group 2): country / city / optional street address; empty = use the legacy single text fields above ---
    dep_country: str = ""
    dep_city: str = ""
    dep_address: str = ""
    home_country: str = ""
    home_city: str = ""
    home_address: str = ""
    # --- flexible dates (group 7). -1 = use `flex_days` ---
    flex_before: int = -1
    flex_after: int = -1
    min_trip_days: int = 0
    max_trip_days: int = 365
    # --- complete ticket cost (group 6) ---
    need_personal_item: bool = False
    # --- time value per kind of time (multipliers of value_of_time; 1.0 = same value everywhere) (group 9) ---
    tv_flight: float = 1.0
    tv_ground: float = 1.0
    tv_wait: float = 1.0   # airport buffers and layovers
    # --- transport.data.gouv.fr (group 4): opt-in, nothing is downloaded unless you ask ---
    use_datagouv: bool = False
    prefer_public_transport: bool = True   # when public-transport options exist for a leg, prefer them to taxi/car estimates
    gtfs_max_age_days: int = 7
    gtfs_max_mb: int = 250
    gtfs_stop_radius_m: int = 2500
    gtfs_access_buffer_min: int = 20       # walking/transfer allowance at each end of a train/bus ride
    use_realtime: bool = False             # read GTFS-RT only if the feed exists (needs gtfs-realtime-bindings)
    rt_max_age_s: int = 300
    datagouv_daily_downloads: int = 10
    # --- request budgets (group 3) ---
    ignav_daily_cap: int = 60
    ors_daily_cap: int = 300
    warn_requests_threshold: int = 15
    max_trip_hours: float = 30.0   # max door-to-door hours for each direction
    allow_open_jaw: bool = True    # different airports on outbound / return
    # --- financial ---
    currency: str = "EUR"
    max_budget: float = 0.0        # 0 = no limit (compared with ACTUAL cash cost)
    value_of_time: float = 10.0    # EUR per hour of door-to-door travel
    need_checked_bag: bool = False
    need_cabin_bag: bool = False
    include_seat: bool = False
    comfort: str = "balanced"      # cheapest | balanced | comfort  (scales inconvenience penalties)
    checked_bag_fee_estimate: float = 30.0   # per bag, per direction (used only when the offer lacks a fee)
    cabin_bag_fee_estimate: float = 20.0
    seat_fee_estimate: float = 12.0          # per passenger, per direction
    assume_bag_fee_if_unknown: bool = False  # False: unknown allowance => cost MISSING (incomplete)
    payment_fee_pct: float = 0.0             # % of fare, your card's fees
    overnight_hotel_cost: float = 60.0       # estimate per overnight layover
    fx_manual: dict = field(default_factory=dict)  # e.g. {"MAD": 10.8} = units of currency per 1 EUR
    # --- time model ---
    airport_buffer_min: int = 120
    arrival_buffer_min: int = 30
    # --- inconvenience penalties (EUR, before comfort multiplier) ---
    pen_per_stop: float = 15.0
    pen_overnight: float = 40.0
    pen_early_departure: float = 20.0
    early_departure_hour: int = 6
    pen_late_arrival: float = 20.0         # landing between 00:00 and 05:00
    pen_airport_change: float = 50.0
    pen_self_transfer: float = 40.0
    pen_separate_tickets_risk: float = 30.0
    pen_long_wait_per_hour: float = 4.0    # per hour above `long_wait_hours` (discomfort, not time)
    long_wait_hours: float = 4.0
    pen_hard_access: float = 15.0          # access leg with >=2 transfers or > 120 min
    # --- ground transport ---
    ground_mode: str = "auto"              # auto | car | taxi | transit
    driving_kmh: float = 70.0
    detour_factor: float = 1.3
    fuel_l_per_100km: float = 6.5
    fuel_price_per_l: float = 1.85
    car_extras_known: bool = False         # True once you have entered tolls/parking below
    toll_per_100km: float = 0.0
    car_parking_total: float = 0.0
    taxi_base: float = 5.0
    taxi_per_km: float = 1.6
    manual_ground: dict = field(default_factory=dict)  # "dep|LYS" -> {"cost": 12.5, "minutes": 70}
    # --- data sources & API limits ---
    use_live_api: bool = True
    check_airport_support: bool = False   # optional: ask Ignav if an airport is served (1 request per airport, cached 180 days, counted in your caps)
    use_manual_offers: bool = True
    use_demo_data: bool = False
    market: str = "FR"                     # Ignav pricing market (2-letter country code)
    max_searches_per_run: int = 12
    ignav_monthly_cap: int = 150
    ors_monthly_cap: int = 500
    use_google_transit: bool = False       # needs a Google billing account; OFF by default
    google_monthly_cap: int = 300
    flight_cache_minutes: int = 30
    include_incomplete: bool = True
    include_expired: bool = False

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "UserSettings":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in (d or {}).items() if k in known})
