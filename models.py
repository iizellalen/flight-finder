"""Shared data models. Everything the ranking engine computes is in EUR internally."""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Optional

# ---- cost provenance ---------------------------------------------------------
VERIFIED, USER, ESTIMATE, MISSING, REFERENCE = "verified", "user", "estimate", "missing", "reference"
STATUS_LABEL = {
    VERIFIED: "✅ verified",
    USER: "✍️ user-entered",
    ESTIMATE: "≈ estimate",
    MISSING: "❓ missing",
    REFERENCE: "🏠 reference airport (0 by your rule)",
}


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)  # naive UTC, simple & consistent


@dataclass
class Cost:
    amount: Optional[float]  # EUR; None = unknown (NEVER treated as zero)
    status: str
    note: str = ""
    already_paid: bool = False  # money already spent (non-refundable ticket you intend to use): NOT additional cash
    ref: Optional[str] = None   # id of the manual ticket this cost came from (prevents counting it twice)

    @property
    def cash(self) -> Optional[float]:
        """Additional cash still to be paid (0 when already paid, None when unknown)."""
        return None if self.amount is None else (0.0 if self.already_paid else self.amount)

    @property
    def known(self) -> bool:
        return self.amount is not None

    @staticmethod
    def missing(note: str = "") -> "Cost":
        return Cost(None, MISSING, note)

    @staticmethod
    def reference(note: str = "Designated reference airport: access cost = 0 by your explicit rule") -> "Cost":
        return Cost(0.0, REFERENCE, note)


@dataclass
class GeoPoint:
    lat: float
    lon: float
    label: str = ""
    source: str = ""  # coordinates | nominatim | airport-dataset | cache
    precise: bool = False  # True only when an exact street address was found


# ---- flights -----------------------------------------------------------------
@dataclass
class Segment:
    carrier_code: str = ""
    carrier_name: str = ""
    flight_number: str = ""
    dep_airport: str = ""
    arr_airport: str = ""
    dep_local: Optional[datetime] = None
    arr_local: Optional[datetime] = None
    duration_min: Optional[int] = None


@dataclass
class Slice:
    """One direction of travel (e.g. outbound), possibly with connections."""
    origin: str
    destination: str
    dep_local: datetime  # local time at origin
    arr_local: datetime  # local time at destination
    duration_min: int  # elapsed time incl. layovers (time-zone safe, from the source)
    n_stops: int = 0
    layovers: list = field(default_factory=list)  # minutes, one per connection (may be empty = unknown)
    overnight: bool = False
    airport_change: bool = False
    carrier: str = ""
    flight_numbers: str = ""
    segments: list = field(default_factory=list)


@dataclass
class FlightOffer:
    offer_id: str
    provider: str  # "ignav" | "manual-csv" | "DEMO"
    kind: str  # "live" | "manual" | "demo"
    slices: list
    price: float  # TOTAL for all passengers, in `currency`
    currency: str = "EUR"
    passengers: int = 1
    cabin: str = "economy"
    direction: str = "out"  # one-way offers only: "out" (A->B) or "in" (B->A)
    price_status: str = "verified"  # verified | unverified | user | demo
    checked_bags_included: Optional[int] = None
    cabin_bags_included: Optional[int] = None
    checked_bag_fee: Optional[float] = None  # per bag, per slice, in `currency`
    seat_fee: Optional[float] = None  # per passenger, per slice, in `currency`
    booking_fee: Optional[float] = None
    accommodation_cost: Optional[float] = None
    other_costs: Optional[float] = None
    requires_self_transfer: bool = False
    booking_url: Optional[str] = None
    provider_ref: Optional[str] = None
    fare_conditions: str = ""
    retrieved_at: datetime = field(default_factory=utcnow)
    expires_at: Optional[datetime] = None
    from_cache: bool = False
    notes: list = field(default_factory=list)
    # ---- complete ticket cost information (None / "" = UNKNOWN, never assumed) ----
    personal_item_included: Optional[int] = None
    cabin_bag_fee: Optional[float] = None       # per bag per direction, in `currency`
    mandatory_charges: Optional[float] = None   # compulsory charges NOT included in `price`, in `currency`
    mandatory_note: str = ""
    optional_extras: list = field(default_factory=list)  # [{"label": ..., "amount": ...}] shown, never added unless you need them
    refundable: Optional[bool] = None
    change_policy: str = ""
    cancellation_fee: Optional[float] = None

    def signature(self) -> str:
        parts = []
        for sl in self.slices:
            if sl.segments:
                parts.append(",".join(f"{s.carrier_code}{s.flight_number}@{s.dep_local:%Y%m%dT%H%M}" for s in sl.segments))
            else:
                parts.append(f"{sl.origin}-{sl.destination}@{sl.dep_local:%Y%m%dT%H%M}/{sl.carrier}{sl.flight_numbers}")
        return "|".join(parts) + f"#{self.cabin}#{self.passengers}"

    def is_expired(self, now: Optional[datetime] = None) -> bool:
        return self.expires_at is not None and (now or utcnow()) > self.expires_at


@dataclass
class Itinerary:
    offers: list  # 1 offer (one-way or round-trip fare) or 2 one-way offers (outbound + inbound)

    @property
    def slice_refs(self) -> list:
        return [(o, sl) for o in self.offers for sl in o.slices]

    @property
    def slices(self) -> list:
        return [sl for _, sl in self.slice_refs]

    @property
    def id(self) -> str:
        return hashlib.sha1("||".join(o.signature() + o.provider for o in self.offers).encode()).hexdigest()[:12]


# ---- ground transport --------------------------------------------------------
@dataclass
class GroundOption:
    mode: str  # car | taxi | transit | manual
    minutes: Optional[float]
    distance_km: Optional[float]
    cost: Cost
    transfers: int = 0
    source: str = "estimate"
    note: str = ""
    entry_id: Optional[str] = None  # manual ticket/journey used for this option
    detail: dict = field(default_factory=dict)  # stations, departures, operator, real-time info...


@dataclass
class GroundLeg:
    role: str  # "dep" (around departure location) | "home" (around home location)
    iata: str
    option: Optional[GroundOption]
    reference: bool = False   # True ONLY when the "reference airports are free" rule applies (cost 0, time 0)
    feasible: bool = True
    note: str = ""
    is_preferred: bool = False  # one of the user's reference airports (display / baseline only)
    alternatives: list = field(default_factory=list)  # every GroundOption that was considered for this leg

    @property
    def minutes(self) -> Optional[float]:
        if self.reference:
            return 0.0
        return self.option.minutes if self.option else None

    @property
    def cost(self) -> Cost:
        if self.reference:
            return Cost.reference()
        return self.option.cost if self.option else Cost.missing(f"No ground-access data for {self.iata}")

    @property
    def transfers(self) -> int:
        return self.option.transfers if self.option else 0


# ---- JSON (de)serialisation of offers (cache + manual-offer storage) ----------
def _iso(o):
    if isinstance(o, datetime):
        return o.isoformat()
    raise TypeError(type(o))


def _dt(v):
    return datetime.fromisoformat(v) if isinstance(v, str) else v


def offer_to_json(o: FlightOffer) -> str:
    return json.dumps(asdict(o), default=_iso)


def offer_from_dict(d: dict) -> FlightOffer:
    slices = []
    for s in d["slices"]:
        segs = [Segment(**{**g, "dep_local": _dt(g.get("dep_local")), "arr_local": _dt(g.get("arr_local"))}) for g in s.get("segments", [])]
        slices.append(Slice(**{**s, "dep_local": _dt(s["dep_local"]), "arr_local": _dt(s["arr_local"]), "segments": segs}))
    d = {**d, "slices": slices, "retrieved_at": _dt(d.get("retrieved_at")) or utcnow(), "expires_at": _dt(d.get("expires_at"))}
    return FlightOffer(**d)


def offer_from_json(s: str) -> FlightOffer:
    return offer_from_dict(json.loads(s))


# ---- manual train / bus prices and journeys --------------------------------------
@dataclass
class TransportEntry:
    entry_id: str
    kind: str = "price"             # "price" (ticket price for a journey) | "journey" (a whole journey entered by hand)
    mode: str = "train"             # train | bus
    operator: str = ""
    from_station: str = ""
    to_station: str = ""
    date: str = ""                  # YYYY-MM-DD
    dep_time: str = ""              # HH:MM (optional)
    arr_time: str = ""
    price: Optional[float] = None
    currency: str = "EUR"
    passengers: int = 1
    per_person: bool = True         # False = the price is for the whole group
    purchased: bool = False
    refundable: str = "unknown"     # yes | no | unknown
    confirmed: bool = False         # confirmed price (True) or estimate (False)
    intend_to_use: bool = True
    status: str = "active"          # active | cancelled | unused
    amount_paid: Optional[float] = None
    notes: str = ""
    role: str = ""                  # journeys: "dep" | "home" = which end of the trip the airport belongs to
    airport: str = ""               # journeys: IATA code of the airport this journey connects to
    direction: str = "to_airport"   # journeys: "to_airport" (leaving your place) | "from_airport" (arriving at your destination)
    linked_key: str = ""            # price manually associated with a discovered journey
    created_at: str = ""
    updated_at: str = ""


def entry_to_json(e: TransportEntry) -> str:
    return json.dumps(asdict(e))


def entry_from_json(s: str) -> TransportEntry:
    d = json.loads(s)
    known = {f for f in TransportEntry.__dataclass_fields__}
    return TransportEntry(**{k: v for k, v in d.items() if k in known})
