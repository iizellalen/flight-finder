"""Groups 5-6: manual transport prices, accounting (paid / refundable / unknown), duplicate prevention, ticket-cost details, time values."""
from datetime import date, datetime

import pytest

from config.settings import UserSettings
from data.storage import Storage
from flight_engine.normalizer import apply_extras, parse_csv, csv_template
from models import ESTIMATE, MISSING, USER, Cost, GroundLeg, GroundOption, Itinerary, TransportEntry
from ranking.cost_calculator import compute_lines, totals, totals_detail
from ranking.fatigue_model import slice_minutes
from ranking.ranking import run_ranking, score
from tests.fixtures import FX, StubResolver, offer, paid_leg, settings, sl
from transport import manual_prices as mp
from transport.costs import AccessResolver, choose_option

D = date(2026, 12, 7)


def entry(**kw) -> TransportEntry:
    base = dict(entry_id="e1", kind="price", mode="train", operator="Rail Zeta", from_station="Gare Alpha", to_station="Aeroport Beta", date="2026-12-07",
                dep_time="07:00", price=20.0, currency="EUR", passengers=1, per_person=True, confirmed=True)
    base.update(kw)
    return TransportEntry(**base)


def journey(**kw):
    base = dict(trip_id="T1", mode="train", agency="Rail Zeta", from_name="Gare Alpha", to_name="Aéroport Beta", dep=datetime(2026, 12, 7, 7, 0), key="k1")
    base.update(kw)
    return base


# ---------------------------------------------------------------- validation + matching
def test_validation_rejects_bad_entries():
    assert mp.validate_entry(entry()) == []
    errs = " ".join(mp.validate_entry(entry(mode="plane", from_station="", date="2026-13-40", dep_time="8h", price=-1, passengers=0, currency="EURO")))
    for word in ("Train or Bus", "stations", "date", "08:30", "negative", "passengers", "Currency"):
        assert word in errs
    assert "airport" in " ".join(mp.validate_entry(entry(kind="journey")))            # journey needs airport + side
    assert mp.validate_entry(entry(kind="journey", role="dep", airport="LYS")) == []
    assert "purchased" in " ".join(mp.validate_entry(entry(purchased=True, price=None)))


def test_price_matches_only_the_right_journey():
    e = entry()
    assert mp.match_price([e], journey(), D)[0] is e
    assert mp.match_price([e], journey(to_name="Aeroport  Beta"), D)[0] is e                    # accents / spacing do not matter
    assert mp.match_price([e], journey(dep=datetime(2026, 12, 7, 9, 0)), D)[0] is None           # different departure time
    assert mp.match_price([e], journey(from_name="Gare Gamma"), D)[0] is None                     # similar city, other station
    assert mp.match_price([e], journey(agency="Other Rail"), D)[0] is None                        # other operator
    assert mp.match_price([e], journey(mode="bus"), D)[0] is None                                 # train price is not a bus price
    assert mp.match_price([e], journey(), date(2026, 12, 8))[0] is None                           # other date
    assert mp.match_price([entry(operator="")], journey(), D)[1].endswith("operator not compared")
    # manual association by the user
    assert mp.match_price([entry(from_station="Somewhere", linked_key="k1")], journey(), D)[0] is not None
    assert mp.match_price([entry(status="cancelled")], journey(), D)[0] is None                   # cancelled entries are ignored


# ---------------------------------------------------------------- accounting rules
def test_not_purchased_counts_as_additional_cash_per_person_or_group():
    assert mp.entry_cost(entry(), 2, FX).amount == 40 and mp.entry_cost(entry(), 2, FX).status == USER
    g = mp.entry_cost(entry(per_person=False, passengers=3), 2, FX)
    assert g.amount == 20 and g.status == ESTIMATE and "group price" in g.note               # mismatch is flagged, never silently scaled
    assert mp.entry_cost(entry(confirmed=False), 1, FX).status == ESTIMATE                        # estimate stays an estimate
    assert mp.entry_cost(entry(price=None), 1, FX).status == MISSING                              # unknown price never becomes 0
    assert mp.entry_cost(entry(currency="XYZ"), 1, FX).status == MISSING                          # unknown currency => unknown


def test_purchased_nonrefundable_is_already_paid_not_additional():
    c = mp.entry_cost(entry(purchased=True, refundable="no", amount_paid=18.0), 1, FX)
    assert c.already_paid and c.amount == 18.0 and c.cash == 0.0
    unk = mp.entry_cost(entry(purchased=True, refundable="unknown"), 1, FX)
    assert unk.already_paid and "unknown" in unk.note and "non-refundable" in unk.note            # visible assumption
    ref = mp.entry_cost(entry(purchased=True, refundable="yes"), 1, FX)
    assert not ref.already_paid and ref.cash == 20.0 and "refund" in ref.note                     # refundable: NOT treated as free


def leg(role, iata, cost):
    return GroundLeg(role, iata, GroundOption("train", 60, None, cost, 0))


def test_paid_ticket_is_not_counted_again_but_time_still_counts():
    it = Itinerary([offer("f", 100, [sl("LYS", "CMN", minutes=200)])])
    paid = Cost(18.0, USER, "paid", already_paid=True, ref="e1")
    legs = [(leg("dep", "LYS", paid), StubResolver().leg("home", "CMN"))]
    s = settings(value_of_time=10.0, airport_buffer_min=0, arrival_buffer_min=0)
    sc, _ = score(it, type("R", (), {"leg": lambda self, role, iata, at=None, outbound=True: legs[0][0] if role == "dep" else legs[0][1]})(), s, FX)
    assert sc.actual_total == 100 and sc.already_paid == 18.0                                      # not added to cash
    assert sc.hours == pytest.approx((60 + 200) / 60)                                              # its 60 min still count
    assert sc.effective == pytest.approx(100 + sc.hours * 10)                                      # effective = cash + time (+ penalties)
    assert "has-paid" in sc.flags


def test_unknown_price_makes_total_incomplete_never_zero():
    it = Itinerary([offer("f", 100)])
    legs = [(leg("dep", "LYS", Cost.missing("no fare")), StubResolver().leg("home", "CMN"))]
    lines = compute_lines(it, legs, settings(), FX)
    cash, complete, missing = totals(lines)
    assert not complete and cash == 100 and "no fare" in missing[0]
    d = totals_detail(lines)
    assert d["unknown"] and d["cash"] == 100


def test_same_manual_ticket_is_never_counted_twice():
    it = Itinerary([offer("rt", 200, [sl("LYS", "CMN"), sl("CMN", "LYS", day=7)])])
    c = Cost(25.0, USER, "my ticket", ref="e1")
    legs = [(leg("dep", "LYS", c), StubResolver().leg("home", "CMN")), (StubResolver().leg("home", "CMN"), leg("dep", "LYS", c))]
    lines = compute_lines(it, legs, settings(), FX)
    assert sum(l.cost.cash for l in lines if l.section == "access" and l.cost.known) == 25.0       # counted once
    assert any("already counted" in l.cost.note for l in lines)


def test_segment_status_purchased_refundable_cancelled_and_no_double_count():
    it = Itinerary([offer("f", 100)])
    legs = [(StubResolver().leg("dep", "LYS"), StubResolver().leg("home", "CMN"))]
    s = settings()
    key = "flight:f"
    base = totals(compute_lines(it, legs, s, FX))[0]
    paid = totals_detail(compute_lines(it, legs, s, FX, {key: {"status": "purchased", "amount_paid": 90.0, "refundable": "no", "intend": True}}))
    assert paid["cash"] == base - 100 and paid["already_paid"] == 90.0                             # replaced by the amount really paid, no double count
    ref = totals_detail(compute_lines(it, legs, s, FX, {key: {"status": "purchased", "amount_paid": 90.0, "refundable": "yes", "intend": True}}))
    assert ref["cash"] == base - 100 + 90.0 and ref["already_paid"] == 0                           # refundable: kept as a cost
    gone = totals(compute_lines(it, legs, s, FX, {key: {"status": "cancelled"}}))
    assert not gone[1] and "another way" in gone[2][0]                                            # cancelled: leg becomes unknown, not free
    unused = totals(compute_lines(it, legs, s, FX, {key: {"status": "purchased", "intend": False, "amount_paid": 50.0}}))
    assert not unused[1]
    nopay = totals(compute_lines(it, legs, s, FX, {key: {"status": "purchased", "refundable": "no"}}))
    assert nopay[1] and nopay[0] == base - 100                                                     # no amount typed: the offer's price is reused as 'already paid'


# ---------------------------------------------------------------- resolver integration (manual journeys feed the same ranking)
def test_manual_journey_is_a_ground_option_used_by_the_ranking(tmp_path):
    st = Storage(str(tmp_path / "m.sqlite"))
    from models import GeoPoint
    s = UserSettings(ref_dep_airport="", ref_home_airport="", use_datagouv=False)
    st.save_entry(entry(entry_id="j1", kind="journey", role="dep", airport="LYS", direction="to_airport", dep_time="06:00", arr_time="07:10", price=12.0))
    res = AccessResolver(s, {"dep": GeoPoint(45.764, 4.835), "home": GeoPoint(33.57, -7.59)}, st, FX)
    at = datetime(2026, 12, 7, 10, 0)
    lg = res.leg("dep", "LYS", at=at, outbound=True)
    assert lg.option.mode == "train" and lg.option.minutes == 70 and lg.option.cost.cash == 12.0 and lg.option.entry_id == "j1"
    assert any(o.source == "manual journey" for o in lg.alternatives)
    other = res.leg("dep", "LYS", at=datetime(2026, 12, 9, 10, 0), outbound=True)   # another date: the entry does not apply
    assert other.option.mode != "train"
    back = res.leg("dep", "LYS", at=at, outbound=False)                              # other direction: does not apply
    assert back.option.entry_id is None


def test_public_transport_with_unknown_price_beats_taxi_guess_but_is_incomplete():
    pub = GroundOption("train", 80, None, Cost.missing("fare"), 0, "transport.data.gouv.fr")
    taxi = GroundOption("taxi", 60, 90, Cost(150.0, ESTIMATE, "taxi"), 0)
    s = UserSettings(prefer_public_transport=True)
    assert choose_option([pub, taxi], s).mode == "train"
    assert choose_option([pub, taxi], UserSettings(prefer_public_transport=False)).mode == "taxi"
    priced = GroundOption("train", 80, None, Cost(0.0, USER, "paid", already_paid=True), 0)
    assert choose_option([taxi, pub, priced], s).entry_id is None and choose_option([taxi, pub, priced], s).cost.already_paid  # an already-paid ticket costs 0 extra cash


# ---------------------------------------------------------------- group 6: complete ticket cost
def test_personal_item_mandatory_charges_optional_extras():
    o = offer("t", 100, personal_item_included=None, mandatory_charges=9.0, mandatory_note="airport fee", optional_extras=[{"label": "meal", "amount": 15.0}])
    legs = [(StubResolver().leg("dep", "LYS"), StubResolver().leg("home", "CMN"))]
    plain = compute_lines(Itinerary([o]), legs, settings(), FX)
    cash, complete, _ = totals(plain)
    assert cash == 109.0 and complete                                                              # mandatory charge added, optional meal NOT added
    assert any(l.optional and "meal" in l.label for l in plain)
    need = compute_lines(Itinerary([o]), legs, settings(need_personal_item=True), FX)
    assert not totals(need)[1]                                                                     # unknown allowance => unknown, not assumed included
    ok = compute_lines(Itinerary([offer("t2", 100, personal_item_included=1)]), legs, settings(need_personal_item=True), FX)
    assert totals(ok) == (100, True, [])
    no = compute_lines(Itinerary([offer("t3", 100, personal_item_included=0)]), legs, settings(need_personal_item=True), FX)
    assert not totals(no)[1]                                                                       # not included + fee unknown => unknown


def test_cabin_bag_fee_from_offer_and_no_double_counting_when_included():
    legs = [(StubResolver().leg("dep", "LYS"), StubResolver().leg("home", "CMN"))]
    s = settings(need_cabin_bag=True, cabin_bag_fee_estimate=20)
    assert totals(compute_lines(Itinerary([offer("a", 100, cabin_bags_included=1)]), legs, s, FX))[0] == 100
    assert totals(compute_lines(Itinerary([offer("b", 100, cabin_bags_included=0, cabin_bag_fee=14.0)]), legs, s, FX))[0] == 114
    assert totals(compute_lines(Itinerary([offer("c", 100, cabin_bags_included=0)]), legs, s, FX))[0] == 120  # estimate, labelled
    lines = compute_lines(Itinerary([offer("c", 100, cabin_bags_included=0)]), legs, s, FX)
    assert [l.cost.status for l in lines if l.section == "baggage"] == [ESTIMATE]


def test_manual_additions_are_applied_without_erasing_source_data():
    o = offer("x", 100, checked_bags_included=0)
    out = apply_extras([o], {o.signature(): {"checked_bag_fee": 25.0, "refundable": True}})
    assert out[0].checked_bag_fee == 25.0 and out[0].refundable is True and out[0].price == 100 and o.checked_bag_fee is None  # original untouched
    legs = [(StubResolver().leg("dep", "LYS"), StubResolver().leg("home", "CMN"))]
    assert totals(compute_lines(Itinerary(out), legs, settings(need_checked_bag=True), FX))[0] == 125
    assert apply_extras([o], {})[0] is o


def test_csv_supports_new_ticket_columns():
    header = csv_template().splitlines()[0].split(",")
    row = {c: "" for c in header}
    row.update({"offer_label": "mine", "price_total_all_passengers": "50", "out_origin": "aaa", "out_destination": "bbb", "out_depart_local": "2026-12-05 09:00",
                "out_arrive_local": "2026-12-05 11:00", "out_duration_min": "120", "out_stops": "0", "personal_item_included": "1", "cabin_bag_fee": "15",
                "mandatory_charges": "4", "refundable": "no", "change_policy": "fee 30", "cancellation_fee": "40"})
    offers, errs = parse_csv(",".join(header) + "\n" + ",".join(row[c] for c in header) + "\n")
    o = offers[0]
    assert not errs and o.personal_item_included == 1 and o.cabin_bag_fee == 15 and o.mandatory_charges == 4 and o.refundable is False and o.cancellation_fee == 40


# ---------------------------------------------------------------- time value per kind of time, no double counting
def test_time_value_multipliers_count_each_minute_once():
    s = settings(airport_buffer_min=60, arrival_buffer_min=0, value_of_time=10.0)
    g = paid_leg("dep", "GVA", 0, minutes=60)
    t = slice_minutes(sl(minutes=300, stops=1, layovers=[100]), g, StubResolver().leg("home", "CMN"), s)
    assert t["parts"] == {"ground to airport": 60, "airport buffer": 60.0, "flight": 200.0, "layovers": 100.0, "ground from airport": 0.0, "arrival buffer": 0.0}
    assert t["total_min"] == 420 == t["weighted_min"]                                              # defaults: same value everywhere
    s2 = settings(airport_buffer_min=60, arrival_buffer_min=0, tv_flight=2.0, tv_ground=0.5, tv_wait=0.0)
    t2 = slice_minutes(sl(minutes=300, stops=1, layovers=[100]), g, StubResolver().leg("home", "CMN"), s2)
    assert t2["weighted_min"] == 60 * 0.5 + 200 * 2.0 + 0 and t2["total_min"] == 420               # fastest ranking still uses real duration
    it = Itinerary([offer("tv", 100, [sl(minutes=300, stops=1, layovers=[100])])])
    sc, _ = score(it, StubResolver(), settings(airport_buffer_min=0, arrival_buffer_min=0, value_of_time=10.0, tv_flight=2.0, tv_wait=0.0), FX)
    assert sc.time_cost == pytest.approx(200 / 60 * 2 * 10)
