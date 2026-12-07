"""
WS5 - product-state and safety tests for the PHAIVIT engine.

Covers the eight states the actionable plan requires:
  1. Building baseline with fewer than four total check-ins
  2. First score generated on the fourth completed check-in
  3. Bright / Medium Green for stable check-ins
  4. Watch or Action Needed for multiple declining indicators
  5. Emergency override suppresses the score
  6. Monitor override attaches an advisory while preserving the score
  7. High-energy breed weighting affects activity impact
  8. Malformed or missing optional fields fail safely

...and the weight subsystem (weight.py) feeding those same layers:
  9.  Inert with no, insufficient or implausible weight data
  10. Trend maths: noise floor, median baseline, rate normalised by elapsed time
  11. Monthly cadence: carry-forward between weigh-ins, decay once stale
  12. Escalations: severe loss, loss alongside another sign, rapid gain
  13. Suppressions: managed weight plans, growing puppies
  14. Weighting profiles stay normalised when body status shifts them
  15. Weights arriving on the check-ins themselves, blank weeks included
  16. Data-quality prompts: re-check a bad entry, re-weigh a stale one

Runs two ways:
  * with pytest:   python -m pytest test_case/test_phavit.py
  * standalone:    python test_case/test_phavit.py   (no pytest needed)
"""

import dataclasses
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import List

# Allow standalone execution (`python test_case/test_phavit.py`) by putting the
# repo root on sys.path. Under pytest the root conftest.py already handles this.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from phavit.models import (
    OWNER_PROMPTED_FIELDS,
    CheckInData,
    PetProfile,
    VitalityScoreResult,
    WeightReading,
    WeightTrendResult,
)
from phavit.pipeline import process_checkin
from phavit.red_flags import EMERGENCY_SIGNS
from phavit.scoring import (
    ADVERSE_TREND_EMPHASIS,
    BASE_PROFILES,
    BODY_STATUS_ACTIVITY_BUMP,
    BODY_STATUS_WEIGHT_CAP,
    DATA_QUALITY_DRIVERS,
    NO_DRIVERS,
    INDICATOR_FIELDS,
    NO_EMERGENCY_SENTENCE,
    VitalityScoreEngine,
    WEIGHT_RECHECK_DRIVER,
    WEIGHT_STALE_DRIVER,
)
from phavit.weight import (
    FRESH_WEEKS,
    MAX_WEIGHT_PENALTY,
    MIN_SPAN_WEEKS,
    compute_weight_trend,
    declining_strength,
    readings_from_checkins,
    signal_quality,
    staleness_factor,
    trend_from_checkins,
    weight_penalty,
)

TEST_DIR = Path(__file__).resolve().parent


def indicator_total(w) -> float:
    """
    Sum of the weights sharing the 1.0 budget, driven off INDICATOR_FIELDS.

    Every one of these assertions used to name the four fields by hand, so
    adding mobility broke four tests that were each still correct about what
    they meant. Reading the field list from the engine means the next indicator
    does not.
    """
    return sum(getattr(w, f) for f in INDICATOR_FIELDS)

VALID_BANDS = {
    "Bright Green", "Medium Green", "Watch", "Action Needed", "Building Baseline",
}

# Disease NAMES must NEVER surface in a user-facing explanation. Note we do NOT
# list "diagnosis"/"disease" here: the engine deliberately uses them in its safe
# disclaimers ("this is a wellbeing trend, not a diagnosis").
DISEASE_WORDS = [
    "diabetes", "cancer", "parvo", "kidney disease", "pancreatitis",
    "arthritis", "tumour", "tumor", "leukaemia", "leukemia",
]

# Fixed dates so the weight tests never drift relative to "now".
CHECKIN_DAY = datetime(2026, 7, 20)
LAST_WEIGH_IN = date(2026, 7, 18)


# --------------------------------------------------------------------------- #
# Builders                                                                     #
# --------------------------------------------------------------------------- #
def mk_checkin(pet_id: str = "pet_1", **kw) -> CheckInData:
    """A check-in with sensible defaults; override any field via kwargs."""
    base = dict(
        pet_id=pet_id,
        timestamp=datetime(2026, 7, 20),
        appetite_score=4,
        energy_score=4,
        sleep_quality_score=4,
        activity_minutes=60,
    )
    base.update(kw)
    return CheckInData(**base)


def make_history(pet_id: str, n: int, appetite=4, energy=4, sleep=4, activity=60) -> List[CheckInData]:
    """A stable synthetic baseline: the same scores repeated n times."""
    return [
        CheckInData(
            pet_id=pet_id,
            timestamp=datetime(2026, 1, i + 1),
            appetite_score=appetite,
            energy_score=energy,
            sleep_quality_score=sleep,
            activity_minutes=activity,
        )
        for i in range(n)
    ]


def history_with(pet_id: str, n_clean: int = 3, **flags) -> List[CheckInData]:
    """
    Stable history whose MOST RECENT entry carries the given flags. Used to set
    up the "repeated sign" rules, which look back over the last three check-ins.
    """
    return make_history(pet_id, n_clean) + [mk_checkin(pet_id, **flags)]


def make_pet(pet_id="pet_1", name="Rex", high_energy=False, worming=True) -> PetProfile:
    return PetProfile(
        pet_id=pet_id, name=name, species="dog", breed="Labrador", sex="male",
        post_code=4217, birth_date=date(2020, 1, 1), is_high_energy=high_energy,
        worming_compliant=worming, vaccination_current=True,
    )


# --------------------------------------------------------------------------- #
# Weight builders                                                              #
# --------------------------------------------------------------------------- #
def monthly_weights(kgs: List[float], last_on: date = LAST_WEIGH_IN) -> List[WeightReading]:
    """Readings ~4 weeks apart, oldest first, ending on `last_on`."""
    n = len(kgs)
    return [
        WeightReading(kg=kg, at=last_on - timedelta(weeks=4 * (n - 1 - i)))
        for i, kg in enumerate(kgs)
    ]


def trend_for(kgs, *, species="dog", breed="Labrador", sex="male",
              birth_date=date(2020, 1, 1), plan=False, last_on=LAST_WEIGH_IN):
    """The stored monthly weight signal for a series of readings."""
    return compute_weight_trend(
        monthly_weights(kgs, last_on),
        species=species, breed=breed, sex=sex,
        birth_date=birth_date, weight_management_plan=plan,
    )


def score_with(trend, pet=None, **checkin_kw):
    """Run a full check-in with a stored weight trend attached."""
    pet = pet or make_pet()
    return process_checkin(
        pet,
        make_history(pet.pet_id, 4),
        mk_checkin(pet.pet_id, timestamp=CHECKIN_DAY, **checkin_kw),
        weight_trend=trend,
    )


# --------------------------------------------------------------------------- #
# Typo-tolerant loaders for the real JSON fixtures                             #
# --------------------------------------------------------------------------- #
def load_pet_profile(p: dict) -> PetProfile:
    return PetProfile(
        pet_id=p["pet_id"],
        name=p["pet_name"],                    # JSON uses pet_name
        species=p["species"],
        breed=p["breed"],
        sex=p["sex"],
        post_code=int(p["postcode"]),          # JSON uses postcode
        birth_date=date.fromisoformat(p["birth_date"]),
        is_high_energy=p["is_high_energy"],
        worming_compliant=p["worming_compliant"],
        vaccination_current=p["vaccination_current"],
        weight_management_plan=p.get("weight_management_plan", False),
    )


def load_checkin(c: dict) -> CheckInData:
    return CheckInData(
        pet_id=c["pet_id"],
        timestamp=datetime.fromisoformat(c["timestamp"].replace("Z", "+00:00")),
        # `appetite_scorew` is a typo in the fixtures; fall back gracefully.
        appetite_score=c.get("appetite_score", c.get("appetite_scorew")),
        energy_score=c["energy_score"],
        sleep_quality_score=c["sleep_quality_score"],
        activity_minutes=c["activity_minutes"],
        # Absent -> None, which the engine reads as "no mobility signal" and
        # scores exactly as v0.2 did. Defaulting to a number here would silently
        # move every older fixture's score.
        mobility_score=c.get("mobility_score"),
        toileting_status=c.get("toileting_status", "normal"),
        water_intake_status=c.get("water_intake_status", "normal"),
        blood_in_stool=c.get("blood_in_stool", False),
        vomiting=c.get("vomiting", False),
        # `diarrhea` (and non-ASCII variants) are typos in the fixtures.
        diarrhoea=c.get("diarrhoea", c.get("diarrhea", False)),
        breathing_difficulty=c.get("breathing_difficulty", False),
        collapse=c.get("collapse", False),
        seizure=c.get("seizure", False),
        suspected_toxin_ingestion=c.get("suspected_toxin_ingestion", False),
        unable_to_urinate=c.get("unable_to_urinate", False),
        severe_bleeding=c.get("severe_bleeding", False),
        tick_found=c.get("tick_found", False),
        pain_or_discomfort_signs=c.get("pain_or_discomfort_signs", False),
        no_urination_24h=c.get("no_urination_24h", False),
        straining_to_urinate=c.get("straining_to_urinate", False),
        weight_kg=c.get("weight_kg"),
        owner_concern_level=c.get("owner_concern_level"),
        # v0.3 Phase 3: absent on most check-ins by design.
        happy_score=c.get("happy_score"),
        relaxed_score=c.get("relaxed_score"),
        sociable_score=c.get("sociable_score"),
    )


def load_previous_checkins(data: dict, pet_id: str) -> List[CheckInData]:
    """
    A scenario may declare its own history. When it does not, fall back to the
    synthetic stable baseline so the older fixtures keep working unchanged.
    """
    raw = data.get("previous_checkins")
    if raw is None:
        return make_history(pet_id, 4)
    return [load_checkin(c) for c in raw]


def load_weight_trend(data: dict, pet: PetProfile):
    """Build the stored monthly weight signal from a scenario's `weight_log`."""
    log = data.get("weight_log") or {}
    raw = log.get("readings")
    if not raw:
        return None
    readings = [
        WeightReading(kg=float(r["kg"]), at=date.fromisoformat(r["at"])) for r in raw
    ]
    return compute_weight_trend(
        readings,
        species=pet.species,
        breed=pet.breed,
        sex=pet.sex,
        birth_date=pet.birth_date,
        weight_management_plan=pet.weight_management_plan,
    )


def run_scenario(path: Path):
    """
    Load one scenario JSON and run it through the full pipeline.

    Schema (everything except pet_profile / check_in_data is optional):
      scenario           - one-line human description
      pet_profile        - as before, plus optional weight_management_plan
      previous_checkins  - explicit history; synthetic stable baseline if absent
      weight_log.readings- [{kg, at}] monthly weigh-ins, any order
      check_in_data      - the current weekly check-in
      expected           - declared outcome, asserted by the scenario test below
    """
    data = json.loads(path.read_text(encoding="utf-8"))
    pet = load_pet_profile(data["pet_profile"])
    trend = load_weight_trend(data, pet)
    result = process_checkin(
        pet,
        load_previous_checkins(data, pet.pet_id),
        load_checkin(data["check_in_data"]),
        weight_trend=trend,
    )
    return data, pet, result


def _assert_no_disease_terms(text: str) -> None:
    low = text.lower()
    for word in DISEASE_WORDS:
        assert word not in low, f"disease term '{word}' leaked into: {text!r}"


# --------------------------------------------------------------------------- #
# 1. Building baseline with fewer than four total check-ins                    #
# --------------------------------------------------------------------------- #
def test_building_baseline_under_four_total():
    pet = make_pet()
    # 2 previous + current = 3 total -> still building.
    r = process_checkin(pet, make_history(pet.pet_id, 2), mk_checkin(pet.pet_id))
    assert r.score is None
    assert r.band == "Building Baseline"
    assert r.baseline_status == "building"
    assert r.confidence == "low"


# --------------------------------------------------------------------------- #
# 2. First score generated on the fourth completed check-in                    #
# --------------------------------------------------------------------------- #
def test_first_score_unlocks_on_fourth_checkin():
    pet = make_pet()
    # 3 previous + current = 4 total -> first score.
    r4 = process_checkin(pet, make_history(pet.pet_id, 3), mk_checkin(pet.pet_id))
    assert r4.score is not None
    assert r4.baseline_status == "established"

    # And exactly one fewer (2 previous) must still be building — proves the boundary.
    r3 = process_checkin(pet, make_history(pet.pet_id, 2), mk_checkin(pet.pet_id))
    assert r3.score is None


# --------------------------------------------------------------------------- #
# 3. Bright / Medium Green for stable check-ins                                #
# --------------------------------------------------------------------------- #
def test_stable_checkin_scores_green():
    pet = make_pet()
    r = process_checkin(pet, make_history(pet.pet_id, 4), mk_checkin(pet.pet_id))
    assert r.score == 100
    assert r.band in ("Bright Green", "Medium Green")
    assert r.override is None


# --------------------------------------------------------------------------- #
# 4. Watch or Action Needed for multiple declining indicators                  #
# --------------------------------------------------------------------------- #
def test_multiple_declines_drop_the_band():
    pet = make_pet()
    hist = make_history(pet.pet_id, 4, appetite=4, energy=4, sleep=4, activity=60)
    current = mk_checkin(pet.pet_id, appetite_score=2, energy_score=2, activity_minutes=20)
    r = process_checkin(pet, hist, current)
    assert r.score < 70
    assert r.band in ("Watch", "Action Needed")
    # The multi-decline signal should be reflected in the drivers.
    assert any("several indicators" in d for d in r.drivers)


# --------------------------------------------------------------------------- #
# 5. Emergency override suppresses the score                                   #
# --------------------------------------------------------------------------- #
def test_emergency_override_suppresses_score():
    pet = make_pet()
    hist = make_history(pet.pet_id, 4)   # plenty of history, otherwise good vitals
    for sign in ("collapse", "suspected_toxin_ingestion"):
        r = process_checkin(pet, hist, mk_checkin(pet.pet_id, **{sign: True}))
        assert r.score is None, sign
        assert r.band == "Action Needed", sign
        assert r.override is not None and r.override.severity_tier == "emergency", sign
        _assert_no_disease_terms(r.explanation)


def test_urgent_override_suppresses_score():
    pet = make_pet()
    hist = make_history(pet.pet_id, 4)
    # Blood in stool with low energy -> urgent.
    r = process_checkin(pet, hist, mk_checkin(pet.pet_id, blood_in_stool=True, energy_score=2))
    assert r.score is None
    assert r.band == "Action Needed"
    assert r.override.severity_tier == "urgent"
    assert r.override.trigger == "blood_in_stool"


# --------------------------------------------------------------------------- #
# 6. Monitor override attaches an advisory while preserving the score          #
# --------------------------------------------------------------------------- #
def test_monitor_override_keeps_score_and_adds_advisory():
    pet = make_pet()
    hist = make_history(pet.pet_id, 4)
    r = process_checkin(pet, hist, mk_checkin(pet.pet_id, vomiting=True))  # single GI upset
    assert r.score is not None                      # score preserved
    assert r.override is not None and r.override.severity_tier == "monitor"
    assert r.override.recommended_user_pathway in r.explanation  # advisory attached
    _assert_no_disease_terms(r.explanation)


# --------------------------------------------------------------------------- #
# 7. High-energy breed weighting affects activity impact                       #
# --------------------------------------------------------------------------- #
def test_high_energy_weighting_amplifies_activity_drop():
    hist_normal = make_history("pet_n", 4)
    hist_high = make_history("pet_h", 4)
    # Only activity drops; every other vital equals baseline.
    drop = dict(activity_minutes=20)
    normal = process_checkin(make_pet("pet_n", high_energy=False),
                             hist_normal, mk_checkin("pet_n", **drop))
    high = process_checkin(make_pet("pet_h", high_energy=True),
                           hist_high, mk_checkin("pet_h", **drop))
    # The same activity drop must hurt the high-energy breed more.
    assert high.score < normal.score


# --------------------------------------------------------------------------- #
# 8. Malformed or missing optional fields fail safely                          #
# --------------------------------------------------------------------------- #
def test_missing_optional_fields_are_safe():
    pet = make_pet()
    hist = make_history(pet.pet_id, 4)
    # Only the required fields supplied; every optional field falls back to default.
    minimal = CheckInData(
        pet_id=pet.pet_id, timestamp=datetime(2026, 7, 20),
        appetite_score=4, energy_score=4, sleep_quality_score=4, activity_minutes=60,
    )
    r = process_checkin(pet, hist, minimal)
    assert isinstance(r, VitalityScoreResult)
    assert r.band in VALID_BANDS
    assert r.score is None or 0 <= r.score <= 100


def test_loader_tolerates_fixture_typos():
    # A payload carrying the real fixtures' misspellings must still load and run.
    data = {
        "pet_profile": {
            "pet_id": "pet_x", "pet_name": "Typo", "species": "dog", "breed": "Vizsla",
            "sex": "female", "postcode": "4000", "birth_date": "2022-01-01",
            "is_high_energy": True, "worming_compliant": True, "vaccination_current": True,
        },
        "check_in_data": {
            "pet_id": "pet_x", "timestamp": "2026-04-29T10:15:00Z",
            "appetite_scorew": 3, "energy_score": 4, "sleep_quality_score": 4,
            "activity_minutes": 65, "diarrhea": False,
        },
    }
    pet = load_pet_profile(data["pet_profile"])
    current = load_checkin(data["check_in_data"])
    assert current.appetite_score == 3          # picked up despite the typo key
    r = process_checkin(pet, make_history("pet_x", 4), current)
    assert r.band in VALID_BANDS


# --------------------------------------------------------------------------- #
# Fixture smoke test: every real JSON loads, runs, and stays safe              #
# --------------------------------------------------------------------------- #
def test_all_fixtures_load_run_and_stay_non_diagnostic():
    fixtures = sorted(TEST_DIR.glob("*.json"))
    assert fixtures, "no JSON fixtures found in test_case/"
    for path in fixtures:
        _, _, r = run_scenario(path)
        assert r.band in VALID_BANDS, path.name
        assert r.score is None or 0 <= r.score <= 100, path.name
        assert r.baseline_status in {"established", "building", "override"}, path.name
        _assert_no_disease_terms(r.explanation)


def test_every_scenario_matches_its_declared_expectation():
    """
    Each fixture declares its expected outcome in the JSON itself, so a vet or
    product reviewer can read the scenario and its expectation without opening
    any Python. The expectation is written BEFORE the engine runs, so a fixture
    can never be back-fitted to whatever the engine happens to output.
    """
    fixtures = sorted(TEST_DIR.glob("*.json"))
    for path in fixtures:
        data, _, r = run_scenario(path)
        exp = data.get("expected")
        assert exp, f"{path.name} declares no `expected` block"
        who = path.name

        assert r.band == exp["band"], f"{who}: band {r.band!r} != {exp['band']!r}"
        assert (r.score is not None) == exp["score_present"], f"{who}: score {r.score!r}"

        if "score" in exp:
            assert r.score == exp["score"], f"{who}: score {r.score!r} != {exp['score']!r}"
        for field in ("confidence", "trend", "baseline_status"):
            if field in exp:
                assert getattr(r, field) == exp[field], f"{who}: {field} {getattr(r, field)!r}"

        tier = r.override.severity_tier if r.override else None
        assert tier == exp.get("override_tier"), f"{who}: tier {tier!r}"
        if "override_trigger" in exp:
            trigger = r.override.trigger if r.override else None
            assert trigger == exp["override_trigger"], f"{who}: trigger {trigger!r}"

        reason = r.override.clinical_reason_for_escalation if r.override else ""
        for fragment in exp.get("override_reason_includes", []):
            assert fragment in reason, f"{who}: reason {reason!r} missing {fragment!r}"
        for fragment in exp.get("override_reason_excludes", []):
            assert fragment not in reason, f"{who}: reason {reason!r} should not mention {fragment!r}"

        wt = r.weight_trend
        for key, attr in (
            ("weight_status", "status"),
            ("weight_direction", "direction"),
            ("weight_body_status", "body_status"),
            ("weight_managed", "managed"),
            ("weight_is_growing", "is_growing"),
        ):
            if key in exp:
                assert wt is not None, f"{who}: expected {key} but no weight_log"
                assert getattr(wt, attr) == exp[key], (
                    f"{who}: {attr} {getattr(wt, attr)!r} != {exp[key]!r}"
                )

        for fragment in exp.get("drivers_include", []):
            assert any(fragment in d for d in r.drivers), f"{who}: driver {fragment!r} missing from {r.drivers}"
        if "explanation_includes" in exp:
            assert exp["explanation_includes"] in r.explanation, who


# --------------------------------------------------------------------------- #
# 9. Weight: inert without usable data (backwards compatibility)               #
# --------------------------------------------------------------------------- #
def test_no_weight_data_leaves_score_untouched():
    """The whole feature must be inert when no weight has been recorded."""
    pet = make_pet()
    without = process_checkin(pet, make_history(pet.pet_id, 4), mk_checkin(pet.pet_id))
    assert without.score == 100
    assert without.weight_trend is None


def test_single_reading_is_insufficient_and_inert():
    trend = trend_for([30.0])
    assert trend.status == "insufficient"
    assert weight_penalty(trend, CHECKIN_DAY) == 0.0
    assert score_with(trend).score == 100


def test_stable_weight_costs_nothing():
    trend = trend_for([30.0, 30.2, 29.9, 30.1])
    assert trend.direction == "stable"
    assert score_with(trend).score == 100


# --------------------------------------------------------------------------- #
# 10. Weight: trend maths                                                      #
# --------------------------------------------------------------------------- #
def test_noise_floor_absorbs_small_changes():
    # ~1.5% down: scales, hydration, time of day.
    trend = trend_for([30.0, 30.0, 30.0, 29.55])
    assert trend.direction == "stable"
    assert weight_penalty(trend, CHECKIN_DAY) == 0.0


def test_median_baseline_resists_one_bad_entry():
    # A single high outlier inside the window must not create a fake "loss".
    clean = trend_for([30.0, 30.0, 30.0, 30.0])
    with_outlier = trend_for([30.0, 34.0, 30.0, 30.0])
    assert with_outlier.baseline_kg == clean.baseline_kg


def test_notable_loss_lowers_the_score_with_a_driver():
    trend = trend_for([30.0, 30.0, 30.0, 28.2])          # ~6% down
    assert trend.direction == "loss"
    r = score_with(trend)
    assert r.score is not None and r.score < 100
    assert any("weight below usual" in d for d in r.drivers)
    # Monthly cadence: the copy must date the reading, not imply it is from this week.
    assert "reading recorded on" in r.explanation
    # And reassuring copy must not contradict a driver that just cost points.
    assert "tracking in line with their usual baseline" not in r.explanation


def test_rate_is_normalised_by_elapsed_time():
    """The same 6% loss spread over 12 weeks is gentler than over 4."""
    fast = compute_weight_trend(
        [WeightReading(30.0, date(2026, 6, 20)), WeightReading(28.2, date(2026, 7, 18))],
        species="dog", breed="Labrador", sex="male", birth_date=date(2020, 1, 1),
    )
    slow = compute_weight_trend(
        [WeightReading(30.0, date(2026, 4, 25)), WeightReading(28.2, date(2026, 7, 18))],
        species="dog", breed="Labrador", sex="male", birth_date=date(2020, 1, 1),
    )
    assert fast.rate_per_4w > slow.rate_per_4w
    assert weight_penalty(fast, CHECKIN_DAY) > weight_penalty(slow, CHECKIN_DAY)


# --------------------------------------------------------------------------- #
# 11. Weight: data quality                                                     #
# --------------------------------------------------------------------------- #
def test_mistyped_weight_never_fires_an_alert():
    """4.0 typed for 40.0 must be excluded, not treated as an 87% collapse."""
    trend = trend_for([30.0, 30.0, 30.0, 3.0])
    assert trend.status == "implausible"
    r = score_with(trend)
    assert r.score is not None              # no override
    assert r.score == 100                   # and no deduction
    assert r.override is None


def test_out_of_species_range_is_discarded():
    trend = trend_for([5.0, 5.0, 5.0, 60.0], species="cat", breed="Siamese")
    assert trend.status in ("implausible", "insufficient")
    assert weight_penalty(trend, CHECKIN_DAY) == 0.0


# --------------------------------------------------------------------------- #
# 12. Weight: monthly cadence - carry-forward and staleness                    #
# --------------------------------------------------------------------------- #
def test_penalty_is_stable_between_weigh_ins():
    """
    Carry-forward: the same stored trend applied on consecutive weekly check-ins
    must produce the same deduction, so the score does not sawtooth.
    """
    trend = trend_for([30.0, 30.0, 30.0, 28.2], last_on=date(2026, 7, 18))
    week1 = weight_penalty(trend, datetime(2026, 7, 20))
    week2 = weight_penalty(trend, datetime(2026, 7, 27))
    week3 = weight_penalty(trend, datetime(2026, 8, 3))
    assert week1 == week2 == week3 > 0


def test_stale_trend_decays_to_nothing():
    trend = trend_for([30.0, 30.0, 30.0, 28.2], last_on=date(2026, 1, 10))
    assert staleness_factor(trend, datetime(2026, 2, 20)) == 1.0     # < 8 weeks
    mid = staleness_factor(trend, datetime(2026, 3, 20))             # between 8 and 12
    assert 0.0 < mid < 1.0
    assert staleness_factor(trend, datetime(2026, 7, 20)) == 0.0     # long stale
    assert weight_penalty(trend, datetime(2026, 7, 20)) == 0.0


# --------------------------------------------------------------------------- #
# 13. Weight: safety escalations and suppressions                              #
# --------------------------------------------------------------------------- #
def test_severe_loss_escalates_to_urgent():
    trend = trend_for([30.0, 30.0, 30.0, 26.4])          # ~12% down
    r = score_with(trend)
    assert r.score is None
    assert r.band == "Action Needed"
    assert r.override.severity_tier == "urgent"
    assert r.override.trigger == "notable_weight_loss"
    _assert_no_disease_terms(r.explanation)


def test_loss_with_low_appetite_escalates_even_when_not_repeated():
    """
    Appetite loss alone needs repetition to escalate; alongside real weight loss
    a first occurrence should still be caught.
    """
    trend = trend_for([30.0, 30.0, 30.0, 28.2])          # ~6% down, below the urgent line
    r = score_with(trend, appetite_score=2)
    assert r.score is None
    assert r.override.trigger == "weight_loss_with_signs"
    assert r.override.severity_tier == "urgent"
    _assert_no_disease_terms(r.explanation)


def test_rapid_gain_deducts_and_carries_the_advisory():
    trend = trend_for([30.0, 30.0, 30.0, 33.0])          # ~10% up
    r = score_with(trend)
    assert r.score is not None                            # score preserved
    assert r.score < 100                                  # but gain now costs points
    assert r.override is not None and r.override.severity_tier == "monitor"
    assert r.override.trigger == "rapid_weight_gain"
    # The driver must name the direction the pet actually moved.
    assert any("weight above usual" in d for d in r.drivers)
    assert not any("weight below usual" in d for d in r.drivers)


def test_gain_and_loss_of_the_same_size_cost_the_same():
    """
    The symmetry that makes the deduction defensible: the ramp is driven by rate,
    not direction, so 5% off and 5% on are the same number of points. Checked at
    several sizes rather than one, because a single pair would also pass if both
    directions were pinned to the cap.
    """
    for down, up in ((29.1, 30.9), (28.5, 31.5), (27.6, 32.4)):
        lost = weight_penalty(trend_for([30.0, 30.0, 30.0, down]), CHECKIN_DAY)
        gained = weight_penalty(trend_for([30.0, 30.0, 30.0, up]), CHECKIN_DAY)
        assert lost > 0
        assert abs(gained - lost) < 1e-9, f"{down} vs {up}: {gained} != {lost}"


def test_gain_penalty_is_monotonic_and_caps():
    points = [
        weight_penalty(trend_for([30.0, 30.0, 30.0, kg]), CHECKIN_DAY)
        for kg in (30.5, 31.0, 31.5, 32.0, 33.0)
    ]
    assert points == sorted(points)
    at_line = weight_penalty(trend_for([30.0, 30.0, 30.0, 33.0]), CHECKIN_DAY)   # 10%
    far_past = weight_penalty(trend_for([30.0, 30.0, 30.0, 36.0]), CHECKIN_DAY)  # 20%
    assert at_line == far_past == MAX_WEIGHT_PENALTY


def test_small_gain_is_absorbed_by_the_noise_floor():
    """The same floor that protects loss must protect gain, or every full
    water bowl becomes a deduction."""
    trend = trend_for([30.0, 30.0, 30.0, 30.45])          # ~1.5% up
    assert trend.direction == "stable"
    assert weight_penalty(trend, CHECKIN_DAY) == 0.0


def test_growing_puppy_gain_is_never_deducted():
    puppy_birth = date(2026, 2, 1)
    trend = trend_for([12.0, 12.0, 12.0, 13.5], birth_date=puppy_birth)   # ~12.5% up
    assert trend.is_growing
    assert weight_penalty(trend, CHECKIN_DAY) == 0.0


def test_underweight_pet_regaining_is_not_penalised():
    """
    Recovery is not decline. A pet below their breed reference putting weight
    back on must not lose points for it, and must not be told to cut portions -
    both layers have to agree that this gain is the problem resolving.
    """
    trend = trend_for([7.5, 7.5, 7.5, 8.4], breed="Beagle")   # ~12% up, still under
    assert trend.direction == "gain"
    assert trend.body_status == "below_reference"
    assert weight_penalty(trend, CHECKIN_DAY) == 0.0
    assert trend.tier is None
    assert score_with(trend).score == 100


def test_gain_does_not_join_the_declining_tally():
    """
    Gain deducts, but it is not a DECLINING indicator - the compound rule is
    about several signs falling together. Letting gain in would have it read as
    corroborating a fall in appetite it has nothing to do with.
    """
    trend = trend_for([30.0, 30.0, 30.0, 33.0])          # ~10% up
    assert declining_strength(trend, CHECKIN_DAY) == 0.0


def test_growing_puppy_gain_is_not_flagged():
    puppy_birth = date(2026, 2, 1)                        # ~5 months at the reading
    trend = trend_for([12.0, 12.0, 12.0, 13.5], birth_date=puppy_birth)
    assert trend.is_growing
    assert trend.tier is None
    assert score_with(trend).override is None


def test_managed_loss_does_not_alarm_or_deduct():
    """An owner successfully slimming an overweight dog must not be alerted."""
    kgs = [40.0, 40.0, 40.0, 37.6]                        # ~6%/4wk, within the safe rate
    unmanaged = trend_for(kgs, plan=False)
    managed = trend_for(kgs, plan=True)

    assert unmanaged.tier is None and weight_penalty(unmanaged, CHECKIN_DAY) > 0
    assert managed.managed is True
    assert weight_penalty(managed, CHECKIN_DAY) == 0.0
    assert score_with(managed).score == 100


def test_loss_faster_than_the_plan_allows_still_escalates():
    trend = trend_for([40.0, 40.0, 40.0, 35.0], plan=True)   # ~12.5%/4wk
    assert trend.managed is False
    assert trend.tier == "urgent"


# --------------------------------------------------------------------------- #
# 14. Weight: weighting profiles stay normalised                               #
# --------------------------------------------------------------------------- #
def test_every_profile_sums_to_one():
    for name, profile in BASE_PROFILES.items():
        assert abs(indicator_total(profile) - 1.0) < 1e-9, name


def test_body_status_bump_renormalises():
    """Shifting emphasis to activity must not raise the total deduction capacity."""
    pet = make_pet()
    heavy = trend_for([44.0, 44.0, 44.0, 44.0])          # well above the Labrador range
    assert heavy.body_status in ("above_reference", "well_above_reference")

    w = VitalityScoreEngine(pet, [], weight_trend=heavy)._select_weights()
    assert abs(indicator_total(w) - 1.0) < 1e-9
    assert w.activity > BASE_PROFILES["standard"].activity


def test_above_reference_amplifies_an_activity_drop():
    pet = make_pet()
    in_range = trend_for([32.0, 32.0, 32.0, 32.0])
    heavy = trend_for([44.0, 44.0, 44.0, 44.0])
    assert in_range.body_status == "in_reference"

    normal = score_with(in_range, pet=pet, activity_minutes=20)
    above = score_with(heavy, pet=pet, activity_minutes=20)
    assert above.score < normal.score


def test_unknown_breed_has_no_reference():
    trend = trend_for([30.0, 30.0, 30.0, 30.0], breed="Labrador cross")
    assert trend.body_status == "no_reference"


# --------------------------------------------------------------------------- #
# 14b. Weight: the profile's weight-ramp cap                                   #
# --------------------------------------------------------------------------- #
def fake_trend_at(rate, direction="loss", body_status="in_reference"):
    """A hand-built trend at an exact rate, for arithmetic that does not need
    real readings to get there."""
    return WeightTrendResult(
        status="ok", direction=direction, pct_change=rate, rate_per_4w=rate,
        baseline_kg=32.0, current_kg=30.0, as_of=LAST_WEIGH_IN,
        body_status=body_status,
    )


def _weights_for(body_status, direction, rate, at=CHECKIN_DAY):
    """The profile a pet at this body status and trend direction would get."""
    trend = fake_trend_at(rate, direction=direction, body_status=body_status)
    return VitalityScoreEngine(make_pet(), [], weight_trend=trend)._select_weights(at)


def test_cap_multiplier_follows_body_status():
    """A pet outside their healthy range has more at stake in a weight move."""
    assert _weights_for("in_reference", "stable", 0.0).weight_cap_multiplier == 1.0
    assert _weights_for("no_reference", "stable", 0.0).weight_cap_multiplier == 1.0
    for status, expected in BODY_STATUS_WEIGHT_CAP.items():
        assert _weights_for(status, "stable", 0.0).weight_cap_multiplier == expected
        assert expected > 1.0, status


def test_taller_ramp_costs_more_for_the_same_loss():
    """
    The cap scales the deduction, so the same 6%/4wk loss costs an already-heavy
    pet more than one sitting inside their range.
    """
    in_range = trend_for([32.0, 32.0, 32.0, 30.1])       # ~6%/4wk, in reference
    heavy = trend_for([46.0, 46.0, 46.0, 43.2])          # ~6%/4wk, above reference
    assert in_range.body_status == "in_reference"
    assert heavy.body_status in ("above_reference", "well_above_reference")
    assert abs(in_range.rate_per_4w - heavy.rate_per_4w) < 0.2

    assert score_with(heavy).score < score_with(in_range).score


def test_cap_does_not_move_the_escalation_boundaries():
    """
    A taller ramp must change only how many points a change costs, never where
    the deduction starts or where it tops out. Otherwise the profile would be
    quietly moving the red-flag thresholds around with it.
    """
    trend = trend_for([44.0, 44.0, 44.0, 44.0])          # heavy, but stable
    tall = VitalityScoreEngine(make_pet(), [], weight_trend=trend)._select_weights(CHECKIN_DAY)
    cap = MAX_WEIGHT_PENALTY * tall.weight_cap_multiplier
    assert cap > MAX_WEIGHT_PENALTY

    # Still nothing at the noise floor, and still capped from the escalation line on.
    at_floor = fake_trend_at(2.0)
    assert weight_penalty(at_floor, CHECKIN_DAY, cap=cap) == 0.0
    at_line = weight_penalty(fake_trend_at(10.0), CHECKIN_DAY, cap=cap)
    far_past = weight_penalty(fake_trend_at(20.0), CHECKIN_DAY, cap=cap)
    assert at_line == far_past == cap


def test_default_cap_is_unchanged_for_callers_that_pass_none():
    """weight.py must stay usable without knowing profiles exist."""
    trend = fake_trend_at(10.0)
    assert weight_penalty(trend, CHECKIN_DAY) == MAX_WEIGHT_PENALTY


# --------------------------------------------------------------------------- #
# 14c. Weight: trend direction amplifies the emphasis                          #
# --------------------------------------------------------------------------- #
def test_adverse_direction_leans_further_on_the_lever():
    """
    Above their range and still gaining, or below it and still losing, the pet is
    moving away from their healthy range, so the indicator that is the owner's
    lever counts for more.
    """
    holding = _weights_for("above_reference", "stable", 0.0)
    worsening = _weights_for("above_reference", "gain", -6.0)
    assert worsening.activity > holding.activity

    holding_thin = _weights_for("below_reference", "stable", 0.0)
    worsening_thin = _weights_for("below_reference", "loss", 6.0)
    assert worsening_thin.appetite > holding_thin.appetite


def test_favourable_direction_keeps_the_base_emphasis():
    """
    Moving back towards the healthy range is the situation resolving. It must not
    lean harder on an owner already fixing it - and equally must not ease off the
    indicator doing the fixing, so the profile matches the stable case exactly.
    """
    holding = _weights_for("above_reference", "stable", 0.0)
    slimming = _weights_for("above_reference", "loss", 6.0)
    assert slimming == holding

    holding_thin = _weights_for("below_reference", "stable", 0.0)
    regaining = _weights_for("below_reference", "gain", -6.0)
    assert regaining == holding_thin


def test_amplified_profiles_still_sum_to_one():
    """The renormalisation has to survive the larger bump too."""
    for status in ("above_reference", "well_above_reference"):
        w = _weights_for(status, "gain", -6.0)
        assert abs(indicator_total(w) - 1.0) < 1e-9, status
    w = _weights_for("below_reference", "loss", 6.0)
    assert abs(indicator_total(w) - 1.0) < 1e-9


def test_a_decayed_trend_no_longer_steers_the_emphasis():
    """
    A weight signal that has faded to nothing must not go on deciding which
    indicators matter. Its deduction is already zero by then; the emphasis has
    to expire with it.
    """
    fresh = _weights_for("above_reference", "gain", -6.0, at=CHECKIN_DAY)
    long_stale = _weights_for(
        "above_reference", "gain", -6.0,
        at=datetime.combine(LAST_WEIGH_IN, datetime.min.time()) + timedelta(weeks=16),
    )
    assert fresh.activity > long_stale.activity
    assert long_stale == _weights_for("above_reference", "stable", 0.0)


def test_emphasis_multiplier_is_the_single_dial():
    """The amplified bump is exactly the base bump times the constant."""
    base = _weights_for("well_above_reference", "stable", 0.0)
    amplified = _weights_for("well_above_reference", "gain", -6.0)
    profile = BASE_PROFILES["standard"]
    base_bump = BODY_STATUS_ACTIVITY_BUMP["well_above_reference"]

    # Rebuild both profiles by hand: bump activity, then renormalise, and check
    # the engine landed on the same numbers.
    for bump, got in ((base_bump, base), (base_bump * ADVERSE_TREND_EMPHASIS, amplified)):
        raw_total = 1.0 + bump
        assert abs(got.activity - (profile.activity + bump) / raw_total) < 1e-9


# --------------------------------------------------------------------------- #
# Output contract                                                              #
# --------------------------------------------------------------------------- #
def test_weight_trend_is_carried_on_every_path():
    trend = trend_for([30.0, 30.0, 30.0, 28.2])
    scored = score_with(trend)                                   # scored path
    override = score_with(trend, collapse=True)                  # emergency path
    assert scored.weight_trend is trend
    assert override.weight_trend is trend
    assert override.score is None


# =========================================================================== #
# 15. System analysis                                                         #
#                                                                             #
# These 20 probe the engine's behaviour rather than its product states:       #
# band boundaries, monotonicity, what the baseline is and is not sensitive    #
# to, red-flag precedence, and how the weight signal interacts with the       #
# existing math. Several of them pin down behaviour that is currently only    #
# implicit, so a future tuning change fails loudly instead of drifting.       #
# =========================================================================== #

# --- Band boundaries and clamping ------------------------------------------ #
def test_band_boundaries_are_exact():
    """The published cut-offs are 85 / 70 / 50 - inclusive at the lower edge."""
    band = VitalityScoreEngine._band
    assert band(100) == "Bright Green"
    assert band(85) == "Bright Green"
    assert band(84) == "Medium Green"
    assert band(70) == "Medium Green"
    assert band(69) == "Watch"
    assert band(50) == "Watch"
    assert band(49) == "Action Needed"
    assert band(0) == "Action Needed"


def test_score_is_clamped_to_zero_under_extreme_decline():
    """Deductions far exceeding 100 must floor at 0, never go negative."""
    pet = make_pet(worming=False)
    hist = make_history(pet.pet_id, 4, appetite=5, energy=5, sleep=5, activity=60)
    current = mk_checkin(pet.pet_id, appetite_score=1, energy_score=1,
                         sleep_quality_score=1, activity_minutes=0)
    r = process_checkin(pet, hist, current)
    assert r.score == 0
    assert r.band == "Action Needed"


def test_improvement_above_baseline_never_exceeds_100():
    """Only downward deviations count; a great week cannot bank credit."""
    pet = make_pet()
    hist = make_history(pet.pet_id, 4, appetite=2, energy=2, sleep=2, activity=20)
    current = mk_checkin(pet.pet_id, appetite_score=5, energy_score=5,
                         sleep_quality_score=5, activity_minutes=200)
    r = process_checkin(pet, hist, current)
    assert r.score == 100


# --- Monotonicity ---------------------------------------------------------- #
def test_score_decreases_monotonically_with_appetite():
    pet = make_pet()
    hist = make_history(pet.pet_id, 4)
    scores = [
        process_checkin(pet, hist, mk_checkin(pet.pet_id, appetite_score=a)).score
        for a in (4, 3, 2, 1)
    ]
    assert scores == sorted(scores, reverse=True)
    assert len(set(scores)) == len(scores), "each further drop must cost something"


def test_weight_penalty_is_monotonic_in_loss_rate():
    penalties = [
        weight_penalty(trend_for([30.0, 30.0, 30.0, kg]), CHECKIN_DAY)
        for kg in (29.1, 28.5, 27.9, 27.3)      # 3%, 5%, 7%, 9% down
    ]
    assert penalties == sorted(penalties)
    assert len(set(penalties)) == len(penalties)


def test_weight_penalty_caps_at_the_escalation_boundary():
    """Past the urgent line the deduction stops growing - Layer 2 takes over."""
    at_line = weight_penalty(trend_for([30.0, 30.0, 30.0, 27.0]), CHECKIN_DAY)   # 10%
    far_past = weight_penalty(trend_for([30.0, 30.0, 30.0, 24.0]), CHECKIN_DAY)  # 20%
    assert at_line == far_past == 15.0


# --- What the baseline is (and is not) sensitive to ------------------------ #
def test_current_checkin_is_excluded_from_its_own_baseline():
    """
    WS2 boundary guard. Baseline is PREVIOUS check-ins only; folding the current
    one in would soften every drop against itself.
    """
    pet = make_pet()
    hist = make_history(pet.pet_id, 4, appetite=4)
    r = process_checkin(pet, hist, mk_checkin(pet.pet_id, appetite_score=1))
    # Baseline 4, drop 3 -> 3 * 0.30 * 60 = 54. Including current would give 2.4.
    assert r.score == 46


def test_confidence_upgrades_with_history_length():
    pet = make_pet()
    assert process_checkin(pet, make_history(pet.pet_id, 3), mk_checkin(pet.pet_id)).confidence == "moderate"
    assert process_checkin(pet, make_history(pet.pet_id, 4), mk_checkin(pet.pet_id)).confidence == "moderate"
    assert process_checkin(pet, make_history(pet.pet_id, 5), mk_checkin(pet.pet_id)).confidence == "high"


def test_baseline_mean_is_pulled_by_a_single_bad_week():
    """
    Documents a real asymmetry: the wellbeing baseline is a MEAN over history,
    so one bad week lowers the bar and flatters the next score. The weight
    module deliberately uses a median instead.
    """
    pet = make_pet()
    clean = make_history(pet.pet_id, 4, appetite=4)
    with_dip = make_history(pet.pet_id, 3, appetite=4) + make_history(pet.pet_id, 1, appetite=2)
    current = mk_checkin(pet.pet_id, appetite_score=3)
    assert process_checkin(pet, with_dip, current).score > process_checkin(pet, clean, current).score


# --- Red-flag precedence --------------------------------------------------- #
def test_emergency_outranks_urgent():
    pet = make_pet()
    r = process_checkin(pet, make_history(pet.pet_id, 4),
                        mk_checkin(pet.pet_id, collapse=True, blood_in_stool=True, energy_score=2))
    assert r.override.severity_tier == "emergency"
    assert r.override.trigger == "collapse"


def test_emergency_outranks_weight_loss():
    r = score_with(trend_for([30.0, 30.0, 30.0, 26.4]), collapse=True)   # 12% loss
    assert r.override.severity_tier == "emergency"
    assert r.override.trigger == "collapse"


def test_blood_in_stool_outranks_weight_loss():
    """Both are urgent; the acute sign is the one the owner is told about."""
    r = score_with(trend_for([30.0, 30.0, 30.0, 26.4]), blood_in_stool=True)
    assert r.override.trigger == "blood_in_stool"


def test_urgent_outranks_monitor():
    pet = make_pet()
    r = process_checkin(pet, make_history(pet.pet_id, 4),
                        mk_checkin(pet.pet_id, blood_in_stool=True, tick_found=True))
    assert r.override.severity_tier == "urgent"
    assert r.score is None


# --- Weight interacting with the existing math ----------------------------- #
def test_weight_loss_with_activity_drop_trips_multi_decline():
    """Weight counts towards the signal-vs-noise tally alongside the vitals."""
    r = score_with(trend_for([30.0, 30.0, 30.0, 28.2]), activity_minutes=20)  # 6% down
    assert any("several indicators declining together" in d for d in r.drivers)
    assert any("weight below usual" in d for d in r.drivers)


def test_sub_notable_loss_deducts_but_does_not_count_as_declining():
    """A 4% loss is worth points but is not yet a 'declining indicator'."""
    r = score_with(trend_for([30.0, 30.0, 30.0, 28.8]), activity_minutes=20)  # 4% down
    assert any("weight below usual" in d for d in r.drivers)
    assert not any("several indicators declining together" in d for d in r.drivers)


def test_body_status_still_applies_when_loss_is_managed():
    """
    Suppressing the deduction must not suppress the weighting shift: a pet on a
    diet is still carrying the weight that makes activity matter more.
    """
    pet = make_pet()
    managed = trend_for([44.0, 44.0, 44.0, 42.0], plan=True)
    assert managed.managed is True
    assert weight_penalty(managed, CHECKIN_DAY) == 0.0
    assert managed.body_status == "above_reference"

    w = VitalityScoreEngine(pet, [], weight_trend=managed)._select_weights()
    assert w.activity > BASE_PROFILES["standard"].activity


def test_cat_and_dog_managed_ceilings_differ():
    """Cats are held to a slower safe loss rate than dogs."""
    rate_6pct_dog = trend_for([30.0, 30.0, 30.0, 28.2], plan=True)
    rate_6pct_cat = trend_for([5.0, 5.0, 5.0, 4.7], species="cat",
                              breed="Domestic Shorthair", plan=True)
    assert rate_6pct_dog.managed is True     # within the 8%/4wk dog ceiling
    assert rate_6pct_cat.managed is False    # over the 4%/4wk cat ceiling


def test_growing_pet_uses_tightened_loss_threshold():
    """The same 8% loss escalates for a growing pet but not for an adult."""
    series = [12.0, 12.0, 12.0, 11.04]
    puppy = trend_for(series, birth_date=date(2026, 2, 1))
    adult = trend_for(series, birth_date=date(2020, 1, 1))
    assert puppy.is_growing and puppy.tier == "urgent"
    assert adult.is_growing is False and adult.tier is None


# --- Staleness and reading hygiene ----------------------------------------- #
def test_staleness_boundaries_are_exact():
    trend = trend_for([30.0, 30.0, 30.0, 28.2], last_on=date(2026, 1, 10))
    on = lambda weeks: datetime(2026, 1, 10) + timedelta(weeks=weeks)
    assert staleness_factor(trend, on(8)) == 1.0     # still fresh at the edge
    assert staleness_factor(trend, on(10)) == 0.5    # halfway through the fade
    assert staleness_factor(trend, on(12)) == 0.0    # fully expired at the edge


def test_readings_are_sorted_and_deduplicated():
    """Out-of-order input and a same-day correction must not change the answer."""
    ordered = compute_weight_trend(
        [WeightReading(30.0, date(2026, 6, 20)), WeightReading(28.2, date(2026, 7, 18))],
        species="dog", breed="Labrador", sex="male", birth_date=date(2020, 1, 1),
    )
    messy = compute_weight_trend(
        [WeightReading(30.0, date(2026, 7, 18)),      # superseded same-day entry
         WeightReading(30.0, date(2026, 6, 20)),      # out of order
         WeightReading(28.2, date(2026, 7, 18))],     # the correction
        species="dog", breed="Labrador", sex="male", birth_date=date(2020, 1, 1),
    )
    assert messy.status == "ok"
    assert messy.rate_per_4w == ordered.rate_per_4w
    assert messy.current_kg == 28.2


# =========================================================================== #
# 16. Core engine coverage (non-weight)                                       #
#                                                                             #
# The rules the weight work plugs into: every emergency sign, the four        #
# red-flag rules that previously never fired in any test, the repeated-sign   #
# look-back window, and the score/output contract.                            #
# =========================================================================== #

# --- Tier 1: every safety rule actually fires ------------------------------ #
def test_every_emergency_sign_suppresses_the_score():
    """
    Driven off EMERGENCY_SIGNS itself, so a newly added sign is covered
    automatically instead of silently going untested.
    """
    pet = make_pet()
    hist = make_history(pet.pet_id, 4)
    assert len(EMERGENCY_SIGNS) == 7, "emergency list changed - review this test"

    for field_name, reason in EMERGENCY_SIGNS.items():
        r = process_checkin(pet, hist, mk_checkin(pet.pet_id, **{field_name: True}))
        assert r.score is None, field_name
        assert r.band == "Action Needed", field_name
        assert r.baseline_status == "override", field_name
        assert r.override.severity_tier == "emergency", field_name
        assert r.override.trigger == field_name, field_name
        assert r.override.clinical_reason_for_escalation == reason, field_name
        assert r.override.vet_validation_required is True, field_name
        _assert_no_disease_terms(r.explanation)


def test_repeated_vomiting_escalates_to_urgent():
    pet = make_pet()
    hist = history_with(pet.pet_id, 3, vomiting=True)      # vomited last check-in too
    r = process_checkin(pet, hist, mk_checkin(pet.pet_id, vomiting=True))
    assert r.score is None
    assert r.override.severity_tier == "urgent"
    assert r.override.trigger == "repeated_vomiting"


def test_persistent_increased_thirst_escalates_to_urgent():
    pet = make_pet()
    hist = history_with(pet.pet_id, 3, water_intake_status="increased")
    r = process_checkin(pet, hist, mk_checkin(pet.pet_id, water_intake_status="increased"))
    assert r.score is None
    assert r.override.trigger == "persistent_increased_thirst"
    _assert_no_disease_terms(r.explanation)


def test_pain_signs_escalate_to_urgent():
    pet = make_pet()
    r = process_checkin(pet, make_history(pet.pet_id, 4),
                        mk_checkin(pet.pet_id, pain_or_discomfort_signs=True))
    assert r.score is None
    assert r.override.severity_tier == "urgent"
    assert r.override.trigger == "pain_signs"


def test_tick_found_is_monitor_and_keeps_the_score():
    """Previously only set alongside blood in stool, so this rule never ran."""
    pet = make_pet()
    r = process_checkin(pet, make_history(pet.pet_id, 4),
                        mk_checkin(pet.pet_id, tick_found=True))
    assert r.score is not None                      # monitor never hides the score
    assert r.override.severity_tier == "monitor"
    assert r.override.trigger == "tick_found"


# --- Tier 2: branches inside rules that were only half-covered ------------- #
def test_lookback_window_stops_counting_after_three_checkins():
    """
    "Repeated" means within the last three check-ins. A sign older than that is
    stale and must fall back to the single-occurrence monitor tier.
    """
    pet = make_pet()
    # Vomiting four check-ins back: outside the window.
    stale = [mk_checkin(pet.pet_id, vomiting=True)] + make_history(pet.pet_id, 3)
    r = process_checkin(pet, stale, mk_checkin(pet.pet_id, vomiting=True))
    assert r.override.trigger == "single_gi_upset"
    assert r.override.severity_tier == "monitor"
    assert r.score is not None

    # Same sign one check-in back: inside the window, escalates.
    fresh = history_with(pet.pet_id, 3, vomiting=True)
    r2 = process_checkin(pet, fresh, mk_checkin(pet.pet_id, vomiting=True))
    assert r2.override.trigger == "repeated_vomiting"


def test_blood_in_stool_reason_reflects_energy_level():
    pet = make_pet()
    hist = make_history(pet.pet_id, 4)
    with_lethargy = process_checkin(pet, hist,
                                    mk_checkin(pet.pet_id, blood_in_stool=True, energy_score=2))
    alone = process_checkin(pet, hist,
                            mk_checkin(pet.pet_id, blood_in_stool=True, energy_score=4))
    assert "low energy" in with_lethargy.override.clinical_reason_for_escalation
    assert "low energy" not in alone.override.clinical_reason_for_escalation
    assert alone.override.severity_tier == "urgent"      # still urgent on its own


def test_single_diarrhoea_is_monitor():
    pet = make_pet()
    r = process_checkin(pet, make_history(pet.pet_id, 4),
                        mk_checkin(pet.pet_id, diarrhoea=True))
    assert r.override.trigger == "single_gi_upset"
    assert "Diarrhoea" in r.override.clinical_reason_for_escalation
    assert r.score is not None


# --- Tier 3: score math ---------------------------------------------------- #
def test_sleep_drop_registers_a_driver():
    """Sleep was the only vital with no driver coverage."""
    pet = make_pet()
    hist = make_history(pet.pet_id, 4, sleep=4)
    r = process_checkin(pet, hist, mk_checkin(pet.pet_id, sleep_quality_score=2))
    assert any("sleep quality below usual" in d for d in r.drivers)
    assert r.score == 76                            # 2 points * 0.20 * 60 = 24


def test_worming_penalty_is_eight_points():
    hist = make_history("pet_w", 4)
    current = mk_checkin("pet_w")
    compliant = process_checkin(make_pet("pet_w", worming=True), hist, current)
    overdue = process_checkin(make_pet("pet_w", worming=False), hist, current)
    assert compliant.score - overdue.score == 8
    assert any("worming treatment overdue" in d for d in overdue.drivers)


def test_trend_field_reflects_state():
    pet = make_pet()
    hist = make_history(pet.pet_id, 4)
    assert process_checkin(pet, hist, mk_checkin(pet.pet_id)).trend == "stable"

    declining = mk_checkin(pet.pet_id, appetite_score=2, energy_score=2, activity_minutes=20)
    assert process_checkin(pet, hist, declining).trend == "declining vs baseline"

    building = process_checkin(pet, make_history(pet.pet_id, 2), mk_checkin(pet.pet_id))
    assert building.trend == "n/a"

    override = process_checkin(pet, hist, mk_checkin(pet.pet_id, collapse=True))
    assert override.trend == "override"


def test_zero_activity_baseline_does_not_divide_by_zero():
    """An indoor pet with no logged activity must not blow up the maths."""
    pet = make_pet()
    hist = make_history(pet.pet_id, 4, activity=0)
    assert process_checkin(pet, hist, mk_checkin(pet.pet_id, activity_minutes=0)).score == 100
    # Activity above a zero baseline is an improvement, never a penalty.
    assert process_checkin(pet, hist, mk_checkin(pet.pet_id, activity_minutes=30)).score == 100


# --- Tier 4: output contract ----------------------------------------------- #
def test_monitor_advisory_prepends_to_drivers():
    pet = make_pet()
    r = process_checkin(pet, make_history(pet.pet_id, 4), mk_checkin(pet.pet_id, vomiting=True))
    assert r.drivers[0] == r.override.clinical_reason_for_escalation
    assert len(r.drivers) > 1, "the score's own drivers must be preserved beneath it"


def test_override_explanation_wording_differs_by_tier():
    pet = make_pet()
    hist = make_history(pet.pet_id, 4)
    emergency = process_checkin(pet, hist, mk_checkin(pet.pet_id, collapse=True))
    urgent = process_checkin(pet, hist, mk_checkin(pet.pet_id, pain_or_discomfort_signs=True))
    assert "safety alert" in emergency.explanation
    assert "safety prompt" in urgent.explanation
    for r in (emergency, urgent):
        assert "not a diagnosis" in r.explanation


def test_pet_id_propagates_on_every_path():
    pet = make_pet("pet_abc")
    hist = make_history(pet.pet_id, 4)
    paths = [
        process_checkin(pet, hist, mk_checkin(pet.pet_id)),                      # scored
        process_checkin(pet, hist, mk_checkin(pet.pet_id, collapse=True)),       # override
        process_checkin(pet, make_history(pet.pet_id, 1), mk_checkin(pet.pet_id)),  # building
    ]
    assert all(r.pet_id == "pet_abc" for r in paths)


def test_engine_is_deterministic():
    pet = make_pet()
    hist = make_history(pet.pet_id, 4)
    current = mk_checkin(pet.pet_id, appetite_score=3, sleep_quality_score=2)
    a = process_checkin(pet, hist, current)
    b = process_checkin(pet, hist, current)
    assert (a.score, a.band, a.drivers, a.explanation, a.trend) == \
           (b.score, b.band, b.drivers, b.explanation, b.trend)


def test_building_baseline_result_contents():
    pet = make_pet()
    r = process_checkin(pet, make_history(pet.pet_id, 2), mk_checkin(pet.pet_id))
    assert r.drivers == ["3 of 4 check-ins collected"]
    assert "still building a baseline" in r.explanation
    assert "4th weekly check-in" in r.explanation
    assert pet.name in r.explanation
    _assert_no_disease_terms(r.explanation)


def test_every_result_carries_an_explanation_and_a_driver():
    """No product surface should ever receive an empty reason."""
    pet = make_pet()
    hist = make_history(pet.pet_id, 4)
    cases = [
        mk_checkin(pet.pet_id),                                        # nothing wrong
        mk_checkin(pet.pet_id, appetite_score=2),                      # a dip
        mk_checkin(pet.pet_id, vomiting=True),                         # monitor
        mk_checkin(pet.pet_id, pain_or_discomfort_signs=True),         # urgent
        mk_checkin(pet.pet_id, seizure=True),                          # emergency
    ]
    for current in cases:
        for history in (hist, make_history(pet.pet_id, 1)):            # scored and building
            r = process_checkin(pet, history, current)
            assert r.explanation.strip(), (current, len(history))
            assert r.drivers and all(d.strip() for d in r.drivers), (current, len(history))
            _assert_no_disease_terms(r.explanation)


# =========================================================================== #
#                                                                             #
#   SECTION 17 - WEIGHT ON THE CHECK-IN STREAM, AND DATA-QUALITY PROMPTS      #
#                                                                             #
# =========================================================================== #

WEEKLY_START = datetime(2026, 5, 1)


def _weekly(pet_id: str, weights: dict, n: int = 21, **kw) -> List[CheckInData]:
    """
    n weekly check-ins from WEEKLY_START. `weights` maps week index -> kg; any
    week not listed carries no weight at all, which is the normal case.
    """
    return [
        mk_checkin(pet_id, timestamp=WEEKLY_START + timedelta(weeks=w),
                   weight_kg=weights.get(w), **kw)
        for w in range(n)
    ]


def _at(weeks: float, **kw) -> CheckInData:
    """A check-in `weeks` after the last weigh-in, for ageing a stored trend."""
    ts = datetime.combine(LAST_WEIGH_IN, datetime.min.time()) + timedelta(weeks=weeks)
    return mk_checkin("pet_1", timestamp=ts, **kw)


def _score_aged(trend, weeks: float, **kw):
    pet = make_pet()
    return process_checkin(pet, make_history(pet.pet_id, 4), _at(weeks, **kw),
                           weight_trend=trend)


# --- Collecting weights off the check-ins ---------------------------------- #
def test_readings_from_checkins_skips_weeks_with_no_weight():
    cis = _weekly("pet_1", {0: 32.0, 4: 30.6, 8: 29.4}, n=9)
    readings = readings_from_checkins(cis)
    assert [r.kg for r in readings] == [32.0, 30.6, 29.4]
    assert [r.at for r in readings] == sorted(r.at for r in readings)


def test_readings_from_checkins_is_empty_when_nothing_was_weighed():
    assert readings_from_checkins(_weekly("pet_1", {}, n=6)) == []


def test_explicit_reading_wins_over_a_checkin_on_the_same_day():
    cis = _weekly("pet_1", {0: 30.0}, n=1)
    same_day = WeightReading(kg=28.0, at=cis[0].timestamp.date())
    readings = readings_from_checkins(cis, extra=[same_day])
    # validate_readings() keeps the LAST entry for a date, so the explicit
    # weigh-in must sort after the value recorded on the check-in.
    assert readings[-1].kg == 28.0


def test_trend_from_checkins_is_none_when_no_weight_was_ever_recorded():
    pet = make_pet()
    assert trend_from_checkins(pet, _weekly(pet.pet_id, {}, n=8)) is None


def test_pipeline_derives_the_trend_when_none_is_supplied():
    pet = make_pet()
    cis = _weekly(pet.pet_id, {0: 32.0, 4: 30.6, 8: 29.4}, n=9)
    r = process_checkin(pet, cis[:-1], cis[-1])          # no weight_trend argument
    assert r.weight_trend is not None
    assert r.weight_trend.status == "ok"
    assert r.weight_trend.direction == "loss"
    assert "weight below usual" in r.drivers


def test_a_supplied_trend_takes_precedence_over_the_checkin_stream():
    pet = make_pet()
    cis = _weekly(pet.pet_id, {0: 32.0, 4: 30.6, 8: 29.4}, n=9)
    stored = trend_for([30.0, 30.0, 30.0])              # stable, unrelated to the stream
    r = process_checkin(pet, cis[:-1], cis[-1], weight_trend=stored)
    assert r.weight_trend is stored
    assert "weight below usual" not in r.drivers


def test_no_weight_anywhere_leaves_the_engine_pre_weight():
    pet = make_pet()
    cis = _weekly(pet.pet_id, {}, n=9)
    r = process_checkin(pet, cis[:-1], cis[-1])
    assert r.weight_trend is None
    assert r.score == 100
    assert r.confidence == "high"
    assert r.drivers == [NO_DRIVERS]


# --- Weekly but optional: blank weeks carry the trend, not the reading ------ #
def test_blank_weeks_hold_the_score_steady():
    pet = make_pet()
    cis = _weekly(pet.pet_id, {0: 32.0, 4: 29.4})
    weighed_on = cis[4].timestamp.date()

    scored = [process_checkin(pet, cis[:w], cis[w]) for w in range(5, 12)]
    scores = {r.score for r in scored}
    assert len(scores) == 1, "score moved on weeks with no weigh-in: %s" % scores
    assert scores.pop() < 100, "the loss should still be deducting"
    # The reading is carried, never re-dated - that is what staleness runs on.
    assert all(r.weight_trend.as_of == weighed_on for r in scored)


def test_the_signal_expires_rather_than_persisting_forever():
    pet = make_pet()
    cis = _weekly(pet.pet_id, {0: 32.0, 4: 29.4})
    late = process_checkin(pet, cis[:18], cis[18]).score
    early = process_checkin(pet, cis[:10], cis[10]).score
    assert late > early


# --- No cliff as the signal ages ------------------------------------------- #
def test_declining_strength_tapers_instead_of_switching_off():
    trend = trend_for([32.0, 32.0, 29.4])
    strengths = [declining_strength(trend, _at(w).timestamp)
                 for w in (FRESH_WEEKS, 9, 10, 11, 12)]
    assert strengths[0] == 1.0
    assert strengths[-1] == 0.0
    assert strengths == sorted(strengths, reverse=True)
    assert all(0.0 < x < 1.0 for x in strengths[1:-1]), strengths


def test_score_has_no_cliff_as_the_weight_signal_expires():
    trend = trend_for([32.0, 32.0, 29.4])
    weeks = [8, 9, 10, 11, 11.9, 12, 13]
    scores = [_score_aged(trend, w, sleep_quality_score=2).score for w in weeks]
    jumps = [abs(b - a) for a, b in zip(scores, scores[1:])]
    assert max(jumps) <= 7, dict(zip(weeks, scores))
    # The old boolean tally moved this pair by 12 points on no new data.
    assert abs(scores[weeks.index(12)] - scores[weeks.index(11.9)]) <= 2


def test_compound_rule_is_unchanged_for_non_weight_indicators():
    pet = make_pet()
    hist = make_history(pet.pet_id, 4)
    one = process_checkin(pet, hist, mk_checkin(pet.pet_id, sleep_quality_score=3))
    two = process_checkin(pet, hist,
                          mk_checkin(pet.pet_id, sleep_quality_score=3,
                                     appetite_score=3))
    three = process_checkin(pet, hist,
                            mk_checkin(pet.pet_id, sleep_quality_score=3,
                                       appetite_score=3, energy_score=3))
    assert "several indicators declining together" not in one.drivers
    for r in (two, three):
        assert "several indicators declining together" in r.drivers
    # Adding a third indicator costs only its own weighted deviation: the
    # compound deduction is already capped, exactly as the boolean count was.
    assert (three.score - two.score) == -round(0.30 * 60)


# --- Data-quality prompts --------------------------------------------------- #
def test_signal_quality_names_each_state():
    fresh = trend_for([32.0, 32.0, 31.8])
    assert signal_quality(None, CHECKIN_DAY) == "none"
    assert signal_quality(trend_for([30.0]), CHECKIN_DAY) == "none"
    assert signal_quality(trend_for([32.0, 32.0, 3.2]), CHECKIN_DAY) == "unreliable"
    assert signal_quality(fresh, _at(1).timestamp) == "ok"
    assert signal_quality(fresh, _at(FRESH_WEEKS + 1).timestamp) == "stale"


def test_stale_weight_prompts_a_reweigh_and_lowers_confidence():
    trend = trend_for([32.0, 32.0, 31.8])
    pet = make_pet()
    r = process_checkin(pet, make_history(pet.pet_id, 6), _at(FRESH_WEEKS + 2),
                        weight_trend=trend)
    assert WEIGHT_STALE_DRIVER in r.drivers
    assert "fresh weigh-in" in r.explanation
    assert r.confidence == "moderate"


def test_fresh_weight_prompts_nothing():
    trend = trend_for([32.0, 32.0, 31.8])
    pet = make_pet()
    r = process_checkin(pet, make_history(pet.pet_id, 6), _at(1), weight_trend=trend)
    assert WEIGHT_STALE_DRIVER not in r.drivers
    assert r.confidence == "high"


def test_implausible_entry_asks_the_owner_to_recheck_it():
    trend = trend_for([32.0, 32.0, 3.2])
    r = score_with(trend)
    assert trend.status == "implausible"
    assert WEIGHT_RECHECK_DRIVER in r.drivers
    assert "re-enter it" in r.explanation


def test_a_data_quality_prompt_is_not_a_wellbeing_driver():
    trend = trend_for([32.0, 32.0, 3.2])
    r = score_with(trend)
    # Nothing about the PET moved, so the "nothing changed" line must survive...
    assert NO_DRIVERS in r.drivers
    # ...and the prompt must not be read back as a deviation from baseline.
    for driver in DATA_QUALITY_DRIVERS:
        assert ("though %s" % driver) not in r.explanation
    _assert_no_disease_terms(r.explanation)


def test_stale_prompt_does_not_repeat_the_reading_date():
    trend = trend_for([32.0, 32.0, 29.4])
    pet = make_pet()
    r = process_checkin(pet, make_history(pet.pet_id, 6), _at(FRESH_WEEKS + 2),
                        weight_trend=trend)
    assert r.explanation.count(trend.as_of.strftime("%d %b %Y")) == 1


# --- Rate anchoring and the underweight profile ---------------------------- #
def test_rate_anchors_on_a_reading_at_least_min_span_old():
    # A monthly log, then the owner re-weighs three days later on other scales.
    readings = [
        WeightReading(32.0, date(2026, 4, 3)),
        WeightReading(32.0, date(2026, 5, 1)),
        WeightReading(32.0, date(2026, 5, 29)),
        WeightReading(31.0, date(2026, 6, 1)),
    ]
    trend = compute_weight_trend(readings, species="dog", breed="Labrador",
                                 sex="male", birth_date=date(2020, 1, 1))
    assert trend.weeks_span > MIN_SPAN_WEEKS
    # Measuring a 3.1% change over a floored 2 weeks would report ~6.25%/4w.
    assert trend.rate_per_4w < 4.0


def test_below_reference_shifts_appetite_and_stays_normalised():
    pet = make_pet()
    under = trend_for([22.0, 22.0])
    assert under.body_status == "below_reference"

    plain = VitalityScoreEngine(pet, make_history(pet.pet_id, 4))._select_weights()
    shifted = VitalityScoreEngine(
        pet, make_history(pet.pet_id, 4), weight_trend=under)._select_weights()

    assert shifted.appetite > plain.appetite
    assert abs(indicator_total(shifted) - 1.0) < 1e-9
    # An appetite drop therefore costs an underweight pet more.
    assert score_with(under, appetite_score=3).score < \
           score_with(None, appetite_score=3).score


# =========================================================================== #
#                                                                             #
#   SECTION 18 - URINARY SIGNS AND THE SILENT-EMERGENCY GUARD (v0.3 Phase 1)  #
#                                                                             #
# The gap these cover: a pet with a developing urinary problem goes on eating, #
# drinking, resting and moving normally, so all four wellbeing vitals read at  #
# baseline and the engine returns a reassuring green score. v0.2 had exactly   #
# one field that would have caught it - `unable_to_urinate` - and it could     #
# only be set by an owner who was already watching for it.                     #
# =========================================================================== #

# --- The field that was collected and read by nothing ---------------------- #
def test_reduced_toileting_is_no_longer_ignored():
    """
    `toileting_status` shipped in v0.2 on the model and in every fixture, and no
    engine code read it. A pet toileting less, with everything else at baseline,
    scored 100 and Bright Green.
    """
    pet = make_pet()
    r = process_checkin(pet, make_history(pet.pet_id, 4),
                        mk_checkin(pet.pet_id, toileting_status="less_frequent"))
    assert r.override is not None, "reduced toileting produced no flag at all"
    assert r.override.trigger == "reduced_toileting"
    assert r.override.severity_tier == "monitor"
    assert r.score is not None              # monitor never hides the score
    _assert_no_disease_terms(r.explanation)


def test_repeated_reduced_toileting_escalates_to_urgent():
    pet = make_pet()
    hist = history_with(pet.pet_id, 3, toileting_status="less_frequent")
    r = process_checkin(pet, hist,
                        mk_checkin(pet.pet_id, toileting_status="less_frequent"))
    assert r.override.trigger == "persistent_reduced_toileting"
    assert r.override.severity_tier == "urgent"
    assert r.score is None
    _assert_no_disease_terms(r.explanation)


def test_normal_and_more_frequent_toileting_alone_do_not_flag():
    """The rule has to be specific, or every hot week becomes an alert."""
    pet = make_pet()
    hist = make_history(pet.pet_id, 4)
    for status in ("normal", "more_frequent"):
        r = process_checkin(pet, hist, mk_checkin(pet.pet_id, toileting_status=status))
        assert r.override is None, status
        assert r.score == 100, status


def test_increased_thirst_and_toileting_escalate_together_on_first_appearance():
    """
    Either sign alone needs repetition, and either alone has an innocent
    explanation. The pair is specific enough to act on immediately.
    """
    pet = make_pet()
    hist = make_history(pet.pet_id, 4)                      # no prior signs at all
    r = process_checkin(pet, hist, mk_checkin(
        pet.pet_id, toileting_status="more_frequent", water_intake_status="increased"))
    assert r.override.trigger == "increased_thirst_and_toileting"
    assert r.override.severity_tier == "urgent"
    assert r.score is None
    _assert_no_disease_terms(r.explanation)

    # Thirst alone, unrepeated, must still stay quiet - the pair is doing the work.
    alone = process_checkin(pet, hist,
                            mk_checkin(pet.pet_id, water_intake_status="increased"))
    assert alone.override is None


# --- The new owner-answerable urinary signs -------------------------------- #
def test_no_urination_in_24h_is_an_emergency():
    """
    Phavit's scenario: the owner is not monitoring urination, so they cannot
    answer "can your pet urinate?". They CAN answer "have you seen them go
    today?" - and a male dog that has not, while still eating and drinking, is
    the case the engine has to stop calling a normal dog.
    """
    pet = make_pet()
    r = process_checkin(pet, make_history(pet.pet_id, 4), mk_checkin(
        pet.pet_id, no_urination_24h=True,
        # Everything the v0.2 engine looked at is perfectly normal.
        appetite_score=4, energy_score=4, sleep_quality_score=4, activity_minutes=60))
    assert r.override.severity_tier == "emergency"
    assert r.override.trigger == "no_urination_24h"
    assert r.score is None
    assert r.band == "Action Needed"
    _assert_no_disease_terms(r.explanation)


def test_straining_to_urinate_is_urgent_and_escalates_to_the_owner():
    """
    Urgent, not emergency: one boolean cannot say whether urine is being
    produced, and that distinction is hours. The pathway hands it back to the
    owner rather than guessing.
    """
    pet = make_pet()
    r = process_checkin(pet, make_history(pet.pet_id, 4),
                        mk_checkin(pet.pet_id, straining_to_urinate=True))
    assert r.override.trigger == "straining_to_urinate"
    assert r.override.severity_tier == "urgent"
    assert r.score is None
    assert "little or no urine" in r.override.recommended_user_pathway
    _assert_no_disease_terms(r.explanation)


def test_a_normal_week_is_still_a_normal_week():
    """
    The whole section must be inert by default. Four new rules that fire on a
    healthy pet would be worse than the gap they close.
    """
    pet = make_pet()
    r = process_checkin(pet, make_history(pet.pet_id, 4), mk_checkin(pet.pet_id))
    assert r.override is None
    assert r.score == 100
    assert r.band == "Bright Green"


# --- Precedence ------------------------------------------------------------ #
def test_urinary_emergency_outranks_everything_else():
    pet = make_pet()
    r = process_checkin(pet, make_history(pet.pet_id, 4), mk_checkin(
        pet.pet_id, no_urination_24h=True, straining_to_urinate=True,
        toileting_status="less_frequent", blood_in_stool=True, tick_found=True))
    assert r.override.severity_tier == "emergency"
    assert r.override.trigger == "no_urination_24h"


def test_straining_outranks_the_other_urgent_signs():
    """
    Ranked first among urgent on time-criticality: hours, not days. Pinned so a
    later rule cannot be inserted above it without this failing.
    """
    pet = make_pet()
    r = process_checkin(pet, make_history(pet.pet_id, 4), mk_checkin(
        pet.pet_id, straining_to_urinate=True, blood_in_stool=True, energy_score=2))
    assert r.override.trigger == "straining_to_urinate"


def test_reduced_toileting_outranks_tick_found():
    """Also a deliberate ranking: the owner may only read the first line."""
    pet = make_pet()
    r = process_checkin(pet, make_history(pet.pet_id, 4), mk_checkin(
        pet.pet_id, toileting_status="less_frequent", tick_found=True))
    assert r.override.trigger == "reduced_toileting"
    assert r.override.severity_tier == "monitor"
    assert r.score is not None


def test_reduced_toileting_with_a_gi_sign_escalates_and_names_both():
    """
    Regression guard on a bug this phase introduced and then fixed.

    Only ONE result is returned per check-in, so rule ORDER is suppression, not
    presentation. Ranking the reduced-toileting monitor above `single_gi_upset`
    made a pet reported as toileting less AND vomiting produce copy identical to
    toileting less alone - the vomiting was never mentioned. That is strictly
    less than v0.2 said, on the combination that warrants the most.

    Reordering would only have moved which sign got dropped, so the combination
    escalates instead and the reason names the GI sign explicitly.
    """
    pet = make_pet()
    hist = make_history(pet.pet_id, 4)
    for sign, label in (("vomiting", "vomiting"), ("diarrhoea", "diarrhoea")):
        r = process_checkin(pet, hist, mk_checkin(
            pet.pet_id, toileting_status="less_frequent", **{sign: True}))
        assert r.override.trigger == "reduced_toileting_with_gi_signs", sign
        assert r.override.severity_tier == "urgent", sign
        reason = r.override.clinical_reason_for_escalation
        # Both halves of the picture must survive into the owner-facing reason.
        assert label in reason, f"{sign} dropped from {reason!r}"
        assert "Reduced toileting" in reason, sign
        _assert_no_disease_terms(r.explanation)

    # A GI sign WITHOUT the toileting change is untouched - still monitor tier.
    plain = process_checkin(pet, hist, mk_checkin(pet.pet_id, vomiting=True))
    assert plain.override.trigger == "single_gi_upset"
    assert plain.override.severity_tier == "monitor"


def test_a_monitor_advisory_does_not_follow_a_reassurance():
    """
    The green-band copy ends "No emergency red flags were reported." A monitor
    advisory is appended after it, and some of those advisories end in "seek
    veterinary care now" - so the pet's own result told the owner both that
    nothing was flagged and that they may need care now. Of two contradictory
    sentences an owner will act on the comfortable one.

    Still literally true at monitor tier, which is exactly why it had to go:
    nothing would have flagged it as a bug.
    """
    pet = make_pet()
    hist = make_history(pet.pet_id, 4)

    flagged = process_checkin(pet, hist,
                              mk_checkin(pet.pet_id, toileting_status="less_frequent"))
    assert flagged.override.severity_tier == "monitor"
    assert NO_EMERGENCY_SENTENCE.strip() not in flagged.explanation
    assert flagged.override.recommended_user_pathway in flagged.explanation

    # And it must survive on a clean week, where it is the reassurance that is
    # the whole point of the sentence.
    clean = process_checkin(pet, hist, mk_checkin(pet.pet_id))
    assert clean.override is None
    assert NO_EMERGENCY_SENTENCE.strip() in clean.explanation

    # Including on a green week that carries a driver, which uses the other
    # branch of the copy.
    nudged = process_checkin(make_pet(worming=False), hist, mk_checkin(pet.pet_id))
    assert NO_EMERGENCY_SENTENCE.strip() in nudged.explanation


def test_repeated_toileting_urgent_outranks_single_occurrence_monitor():
    pet = make_pet()
    hist = history_with(pet.pet_id, 3, toileting_status="less_frequent")
    r = process_checkin(pet, hist,
                        mk_checkin(pet.pet_id, toileting_status="less_frequent"))
    assert r.override.severity_tier == "urgent"
    assert r.score is None


def test_toileting_lookback_respects_the_three_checkin_window():
    """Same window as every other repeated-sign rule, not a new one."""
    pet = make_pet()
    stale = ([mk_checkin(pet.pet_id, toileting_status="less_frequent")]
             + make_history(pet.pet_id, 3))
    r = process_checkin(pet, stale,
                        mk_checkin(pet.pet_id, toileting_status="less_frequent"))
    assert r.override.trigger == "reduced_toileting"        # fell back to monitor
    assert r.override.severity_tier == "monitor"


# --- P1.5: the silent-emergency guard -------------------------------------- #
def test_no_emergency_sign_is_unreachable():
    """
    The structural guard, and the point of the whole phase.

    An emergency sign the owner is never asked about arrives as its False
    default forever: the rule is in the code, covered by its own passing test,
    and cannot fire in production. Tests alone could not catch that, because a
    test sets the field directly - which is exactly how `unable_to_urinate`
    shipped looking fully covered.

    So the check-in's question set is declared in the engine and asserted here.
    Adding an emergency sign now forces the question to be added with it, or
    forces an explicit decision not to ask.
    """
    unreachable = sorted(set(EMERGENCY_SIGNS) - OWNER_PROMPTED_FIELDS)
    assert not unreachable, (
        "emergency signs the owner is never asked about, so they can never fire: "
        f"{unreachable}"
    )


def test_prompted_fields_all_exist_on_the_model():
    """
    The guard above is only worth anything if the declared question set is real.
    A typo in OWNER_PROMPTED_FIELDS would silently weaken it.
    """
    fields = {f.name for f in dataclasses.fields(CheckInData)}
    unknown = sorted(OWNER_PROMPTED_FIELDS - fields)
    assert not unknown, f"declared prompted fields not on CheckInData: {unknown}"


def test_every_prompted_field_is_read_by_the_engine():
    """
    The other half of the dead-field problem. `toileting_status` was asked,
    stored, and read by nothing - so was every scenario fixture's answer to it.
    A question we ask and then ignore is worse than one we never ask: it tells
    the owner we are watching something we are not.

    Checked by source inspection rather than behaviour, because "is this field
    ever consulted" is not observable from the outside - which is how it went
    unnoticed for a whole version.
    """
    # Every engine module, discovered rather than listed. The list used to be
    # hard-coded to four files, so when v0.3 Phase 3 put its reads in a new
    # rotation.py the guard could not see them at all. models.py is excluded
    # because it DECLARES every field - scanning it would pass everything.
    # __init__.py only re-exports.
    package = Path(__file__).resolve().parents[1] / "phavit"
    source = "".join(
        p.read_text(encoding="utf-8")
        for p in sorted(package.glob("*.py"))
        if p.name not in ("models.py", "__init__.py")
    )
    ignored = sorted(f for f in OWNER_PROMPTED_FIELDS if f not in source)
    assert not ignored, f"fields asked of the owner and read by no engine code: {ignored}"


# =========================================================================== #
#                                                                             #
#   SECTION 19 - MOBILITY AS A FIFTH WEEKLY INDICATOR (v0.3 Phase 2)          #
#                                                                             #
# Mobility is how WELL the pet moves, measured separately from how MUCH        #
# (activity_minutes). Every weight and threshold below is a placeholder        #
# pending Decision 1 - these tests pin the STRUCTURE (absent data is neutral,  #
# the baseline excludes the current reading, pain outranks mobility) so the    #
# numbers can change without the behaviour drifting.                          #
# =========================================================================== #
from phavit.models import BaselineSummary  # noqa: E402
from phavit.red_flags import (  # noqa: E402
    MIN_MOBILITY_BASELINE,
    MOBILITY_DROP_URGENT,
    MOBILITY_LOW,
    URINARY_SAFETY_NOTE,
)

# The v0.2 four-indicator profiles. Dropping mobility must reproduce them
# exactly, or every pet without mobility data quietly changes score.
V02_PROFILES = {
    "standard": (0.30, 0.30, 0.20, 0.20),
    "high_energy": (0.20, 0.25, 0.10, 0.45),
}


def mobility_history(pet_id: str, readings, **kw) -> List[CheckInData]:
    """Stable history with one mobility reading (or None) per check-in, oldest first."""
    hist = make_history(pet_id, len(readings), **kw)
    return [dataclasses.replace(h, mobility_score=m) for h, m in zip(hist, readings)]


# --- Weighting profiles ---------------------------------------------------- #
def test_dropping_mobility_reproduces_the_v02_weights_exactly():
    for name, profile in BASE_PROFILES.items():
        w = profile.without("mobility")
        got = (w.appetite, w.energy, w.sleep, w.activity)
        assert all(abs(a - b) < 1e-9 for a, b in zip(got, V02_PROFILES[name])), (name, got)
        assert w.mobility == 0.0
        assert abs(indicator_total(w) - 1.0) < 1e-9


def test_mobility_share_is_not_breed_dependent():
    """P2.8: stiffness means the same in a Collie and a Pug, so no high-energy bump."""
    assert BASE_PROFILES["standard"].mobility == BASE_PROFILES["high_energy"].mobility


# --- Baseline -------------------------------------------------------------- #
def test_mobility_baseline_averages_only_recorded_readings():
    b = BaselineSummary.from_history(mobility_history("p", [None, 4, None, 2]))
    assert b.avg_mobility == 3
    assert b.n_mobility == 2
    assert b.n_checkins == 4        # the four required vitals are unaffected


def test_mobility_baseline_with_no_readings_is_none_not_zero():
    """0.0 would be a baseline of 'terrible'; None means no comparison at all."""
    b = BaselineSummary.from_history(mobility_history("p", [None] * 4))
    assert b.avg_mobility is None
    assert b.n_mobility == 0
    assert b.avg_appetite == 4


# --- Absent data is neutral ------------------------------------------------ #
def test_no_mobility_data_scores_exactly_as_v02():
    """The existing appetite-drop test pins 46 with the v0.2 0.30 weight."""
    pet = make_pet()
    r = process_checkin(pet, make_history(pet.pet_id, 4),
                        mk_checkin(pet.pet_id, appetite_score=1))
    assert r.score == 46            # 100 - 3 * 0.30 * 60


def test_current_mobility_without_a_baseline_is_ignored():
    """First week the question is answered: nothing to compare against yet."""
    pet = make_pet()
    hist = make_history(pet.pet_id, 4)                       # no mobility at all
    for m in (1, 3, 5):
        r = process_checkin(pet, hist, mk_checkin(pet.pet_id, mobility_score=m))
        assert r.score == 100, m
        assert r.override is None, m


def test_baseline_without_a_current_reading_is_ignored():
    """A week the owner skipped the question is no signal, not a drop."""
    pet = make_pet()
    r = process_checkin(pet, mobility_history(pet.pet_id, [4, 4, 4, 4]),
                        mk_checkin(pet.pet_id, mobility_score=None))
    assert r.score == 100
    assert r.override is None


def test_a_single_previous_mobility_reading_is_not_a_baseline():
    """
    Score and red flag share one bar (MIN_MOBILITY_BASELINE). With only one
    earlier answer, a 1-point fall must not cost score any more than it can
    raise a flag - and once a second reading exists, it does.
    """
    pet = make_pet()
    thin = make_history(pet.pet_id, 3) + mobility_history(pet.pet_id, [4])
    r = process_checkin(pet, thin, mk_checkin(pet.pet_id, mobility_score=3))
    assert r.score == 100
    assert "moving less easily than usual" not in r.drivers

    enough = make_history(pet.pet_id, 2) + mobility_history(pet.pet_id, [4, 4])
    r = process_checkin(pet, enough, mk_checkin(pet.pet_id, mobility_score=3))
    assert r.score == 88


def test_answering_mobility_redistributes_rather_than_adds_weight():
    """
    The same appetite drop costs less once mobility takes its 0.20 share, because
    appetite falls from 0.30 to 0.24. This is the score ripple Decision 1 has to
    accept or change: an owner who answers the mobility question sees a gentler
    score for the same appetite drop.
    """
    pet = make_pet()
    r = process_checkin(pet, mobility_history(pet.pet_id, [4, 4, 4, 4]),
                        mk_checkin(pet.pet_id, appetite_score=1, mobility_score=4))
    assert r.score == 57            # round(100 - 3 * 0.24 * 60)


# --- Scoring --------------------------------------------------------------- #
def test_a_one_point_mobility_drop_costs_its_share():
    pet = make_pet()
    r = process_checkin(pet, mobility_history(pet.pet_id, [4, 4, 4, 4]),
                        mk_checkin(pet.pet_id, mobility_score=3))
    assert r.score == 88            # 100 - 1 * 0.20 * 60
    assert r.band == "Bright Green"
    assert "moving less easily than usual" in r.drivers
    assert r.override is None       # 1 point is below MOBILITY_DROP_URGENT
    _assert_no_disease_terms(r.explanation)


def test_mobility_costs_the_same_for_high_energy_breeds():
    pet = make_pet(high_energy=True)
    r = process_checkin(pet, mobility_history(pet.pet_id, [4, 4, 4, 4]),
                        mk_checkin(pet.pet_id, mobility_score=3))
    assert r.score == 88


def test_mobility_improvement_never_raises_or_lowers_the_score():
    pet = make_pet()
    r = process_checkin(pet, mobility_history(pet.pet_id, [3, 3, 3, 3]),
                        mk_checkin(pet.pet_id, mobility_score=5))
    assert r.score == 100
    assert r.drivers[0] == NO_DRIVERS


def test_mobility_is_separate_from_activity():
    """The whole point of the indicator: a dog doing its usual hour while stiff."""
    pet = make_pet()
    r = process_checkin(pet, mobility_history(pet.pet_id, [4, 4, 4, 4]),
                        mk_checkin(pet.pet_id, mobility_score=3, activity_minutes=60))
    assert "moving less easily than usual" in r.drivers
    assert "activity below usual" not in r.drivers


def test_mobility_joins_the_compound_decline_tally():
    pet = make_pet()
    hist = mobility_history(pet.pet_id, [4, 4, 4, 4])
    appetite_only = process_checkin(pet, hist,
                                    mk_checkin(pet.pet_id, appetite_score=3, mobility_score=4))
    both = process_checkin(pet, hist,
                           mk_checkin(pet.pet_id, appetite_score=3, mobility_score=3))
    assert appetite_only.score == 86                         # round(100 - 14.4)
    assert "several indicators declining together" not in appetite_only.drivers
    assert both.score == 62                                  # round(100 - 14.4 - 12 - 12)
    assert both.band == "Watch"
    assert "several indicators declining together" in both.drivers


# --- Red flag, path 1: a fall from the pet's own baseline ------------------ #
def test_a_two_point_mobility_fall_is_urgent():
    pet = make_pet()
    r = process_checkin(pet, mobility_history(pet.pet_id, [4, 4, 4, 4]),
                        mk_checkin(pet.pet_id, mobility_score=4 - int(MOBILITY_DROP_URGENT)))
    assert r.override.trigger == "mobility_decline"
    assert r.override.severity_tier == "urgent"
    assert r.score is None
    assert r.band == "Action Needed"
    _assert_no_disease_terms(r.explanation)
    _assert_no_disease_terms(r.override.clinical_reason_for_escalation)


def test_mobility_fall_needs_enough_previous_readings():
    """One earlier reading is not a baseline the red flag will trust."""
    pet = make_pet()
    readings = [None] * (4 - (MIN_MOBILITY_BASELINE - 1)) + [5] * (MIN_MOBILITY_BASELINE - 1)
    r = process_checkin(pet, mobility_history(pet.pet_id, readings),
                        mk_checkin(pet.pet_id, mobility_score=3))
    assert r.override is None


def test_mobility_baseline_excludes_the_current_reading():
    """
    Previous [4, 4] -> baseline 4, a fall of 2, urgent. If the current 2 were
    folded in, the baseline would be 3.33 and the fall 1.33 - no flag.
    """
    pet = make_pet()
    r = process_checkin(pet, mobility_history(pet.pet_id, [None, None, 4, 4]),
                        mk_checkin(pet.pet_id, mobility_score=2))
    assert r.override.trigger == "mobility_decline"


# --- Red flag, path 2: persistently low ------------------------------------ #
def test_an_already_stiff_pet_is_still_caught():
    """
    A pet that joined stiff has no better baseline to fall from, so path 1 is
    blind to it. These are the osteoarthritic dogs the -2.66 effect is about.
    """
    pet = make_pet()
    r = process_checkin(pet, mobility_history(pet.pet_id, [2, 2, 2, 2]),
                        mk_checkin(pet.pet_id, mobility_score=MOBILITY_LOW))
    assert r.override.trigger == "persistent_low_mobility"
    assert r.override.severity_tier == "urgent"
    assert r.score is None
    _assert_no_disease_terms(r.explanation)


def test_a_single_low_mobility_week_is_not_persistent():
    pet = make_pet()
    r = process_checkin(pet, mobility_history(pet.pet_id, [3, 3, 3, 3]),
                        mk_checkin(pet.pet_id, mobility_score=2))
    assert r.override is None                                 # fall of 1, no prior low
    assert r.score == 88


def test_persistent_low_only_looks_back_three_checkins():
    pet = make_pet()
    r = process_checkin(pet, mobility_history(pet.pet_id, [2, 3, 3, 3]),
                        mk_checkin(pet.pet_id, mobility_score=2))
    assert r.override is None


def test_unanswered_weeks_do_not_count_as_low():
    pet = make_pet()
    r = process_checkin(pet, mobility_history(pet.pet_id, [2, None, None, None]),
                        mk_checkin(pet.pet_id, mobility_score=2))
    assert r.override is None


# --- Precedence ------------------------------------------------------------ #
def test_reported_pain_outranks_the_mobility_rule():
    """P2.7: a stiff dog with reported pain gets the pain pathway."""
    pet = make_pet()
    r = process_checkin(pet, mobility_history(pet.pet_id, [4, 4, 4, 4]),
                        mk_checkin(pet.pet_id, mobility_score=1,
                                   pain_or_discomfort_signs=True))
    assert r.override.trigger == "pain_signs"
    assert r.override.severity_tier == "urgent"


def test_emergency_outranks_the_mobility_rule():
    pet = make_pet()
    r = process_checkin(pet, mobility_history(pet.pet_id, [4, 4, 4, 4]),
                        mk_checkin(pet.pet_id, mobility_score=1, collapse=True))
    assert r.override.severity_tier == "emergency"
    assert r.override.trigger == "collapse"


# --- Phase 1 x Phase 2: urinary signs alongside a mobility fall ------------ #
# The engine returns ONE flag per check-in, so rule order decides what the owner
# is told. These pin the order between the two phases so a later reshuffle of
# the rule chain cannot quietly bury a urinary sign under a mobility message.
def test_no_urination_outranks_a_mobility_fall():
    """A Phase 1 emergency sign must win over the Phase 2 urgent rule."""
    pet = make_pet()
    r = process_checkin(pet, mobility_history(pet.pet_id, [4, 4, 4, 4]),
                        mk_checkin(pet.pet_id, mobility_score=2, no_urination_24h=True))
    assert r.override.trigger == "no_urination_24h"
    assert r.override.severity_tier == "emergency"
    assert r.score is None


def test_straining_to_urinate_outranks_a_mobility_fall():
    """Both urgent: straining is ranked first among urgent rules and keeps that place."""
    pet = make_pet()
    r = process_checkin(pet, mobility_history(pet.pet_id, [4, 4, 4, 4]),
                        mk_checkin(pet.pet_id, mobility_score=2, straining_to_urinate=True))
    assert r.override.trigger == "straining_to_urinate"
    assert r.override.severity_tier == "urgent"


def test_thirst_and_toileting_outranks_a_mobility_fall():
    pet = make_pet()
    r = process_checkin(pet, mobility_history(pet.pet_id, [4, 4, 4, 4]),
                        mk_checkin(pet.pet_id, mobility_score=2,
                                   water_intake_status="increased",
                                   toileting_status="more_frequent"))
    assert r.override.trigger == "increased_thirst_and_toileting"


def test_mobility_fall_carries_the_urinary_note_when_toileting_is_reduced():
    """
    Mobility (urgent) outranks single-week reduced toileting (monitor), so the
    owner sees the mobility message. It must still carry the urinary safety note
    the monitor advisory would have given, or that line is lost entirely.
    """
    pet = make_pet()
    r = process_checkin(pet, mobility_history(pet.pet_id, [4, 4, 4, 4]),
                        mk_checkin(pet.pet_id, mobility_score=2,
                                   toileting_status="less_frequent"))
    assert r.override.trigger == "mobility_decline"
    assert r.override.severity_tier == "urgent"
    assert URINARY_SAFETY_NOTE in r.override.recommended_user_pathway
    _assert_no_disease_terms(r.override.recommended_user_pathway)


def test_persistent_low_mobility_also_carries_the_urinary_note():
    pet = make_pet()
    r = process_checkin(pet, mobility_history(pet.pet_id, [2, 2, 2, 2]),
                        mk_checkin(pet.pet_id, mobility_score=2,
                                   toileting_status="less_frequent"))
    assert r.override.trigger == "persistent_low_mobility"
    assert URINARY_SAFETY_NOTE in r.override.recommended_user_pathway


def test_mobility_message_has_no_urinary_note_when_toileting_is_normal():
    pet = make_pet()
    r = process_checkin(pet, mobility_history(pet.pet_id, [4, 4, 4, 4]),
                        mk_checkin(pet.pet_id, mobility_score=2))
    assert URINARY_SAFETY_NOTE not in r.override.recommended_user_pathway


def test_reduced_toileting_advisory_still_carries_its_safety_note():
    """Without mobility data the Phase 1 monitor rule is unchanged."""
    pet = make_pet()
    r = process_checkin(pet, make_history(pet.pet_id, 4),
                        mk_checkin(pet.pet_id, toileting_status="less_frequent"))
    assert r.override.trigger == "reduced_toileting"
    assert r.override.severity_tier == "monitor"
    assert URINARY_SAFETY_NOTE in r.override.recommended_user_pathway


def test_mobility_red_flag_does_not_fire_on_a_normal_week():
    pet = make_pet()
    r = process_checkin(pet, mobility_history(pet.pet_id, [4, 4, 4, 4]),
                        mk_checkin(pet.pet_id, mobility_score=4))
    assert r.override is None
    assert r.score == 100
    assert r.band == "Bright Green"


# --- Out-of-range mobility is no signal ------------------------------------ #
# Mobility is the only optional 1-5 indicator, so it is the one an app is likely
# to fill with a sentinel when the question is skipped. Before scale_reading
# existed, a 0 read as a four-point fall and fired an urgent flag, and a typo of
# 9 in history turned an ordinary week into one. Out of range must behave
# exactly like absent: same score, same band, no flag.
from phavit.models import scale_reading  # noqa: E402

OUT_OF_RANGE_MOBILITY = [0, -1, 6, 9, 42, True, "3"]


def test_scale_reading_accepts_only_the_1_to_5_scale():
    for v in (1, 2, 3, 4, 5, 2.5):
        assert scale_reading(mk_checkin(mobility_score=v), "mobility_score") == v, v
    for v in OUT_OF_RANGE_MOBILITY + [None]:
        assert scale_reading(mk_checkin(mobility_score=v), "mobility_score") is None, v
    # A field the check-in does not have at all is absent, not an error. (This
    # used `happy_score` until Phase 3 added that field to the model.)
    assert not hasattr(mk_checkin(), "no_such_score")
    assert scale_reading(mk_checkin(), "no_such_score") is None


def test_out_of_range_current_mobility_scores_as_if_absent():
    """A skipped-question sentinel must not withhold the score or fire a flag."""
    pet = make_pet()
    hist = mobility_history(pet.pet_id, [4, 4, 4, 4])
    absent = process_checkin(pet, hist, mk_checkin(pet.pet_id, appetite_score=2))
    for v in OUT_OF_RANGE_MOBILITY:
        r = process_checkin(pet, hist,
                            mk_checkin(pet.pet_id, appetite_score=2, mobility_score=v))
        assert r.override is None, v
        assert (r.score, r.band) == (absent.score, absent.band), v
        assert "moving less easily than usual" not in r.drivers, v


def test_out_of_range_history_does_not_poison_the_mobility_baseline():
    """A mistyped 9 must not lift the baseline so a normal week reads as a fall."""
    pet = make_pet()
    r = process_checkin(pet, mobility_history(pet.pet_id, [9, 9, 4, 4]),
                        mk_checkin(pet.pet_id, mobility_score=4))
    assert r.override is None
    assert r.score == 100

    b = BaselineSummary.from_history(mobility_history("p", [0, 9, 4, 2]))
    assert b.avg_mobility == 3
    assert b.n_mobility == 2        # only the two real readings count


def test_out_of_range_history_does_not_count_towards_persistent_low():
    """A 0 in the look-back window is not a 'low' week."""
    pet = make_pet()
    r = process_checkin(pet, mobility_history(pet.pet_id, [0, 0, 0, 0]),
                        mk_checkin(pet.pet_id, mobility_score=2))
    assert r.override is None or r.override.trigger != "persistent_low_mobility"


def test_a_genuine_fall_still_fires_beside_out_of_range_history():
    """The guard drops bad entries; it must not hide a real fall among them."""
    pet = make_pet()
    r = process_checkin(pet, mobility_history(pet.pet_id, [0, 4, 9, 4]),
                        mk_checkin(pet.pet_id, mobility_score=2))
    assert r.override.trigger == "mobility_decline"
    assert r.override.severity_tier == "urgent"


# --------------------------------------------------------------------------- #
# 20. v0.3 Phase 3: rotating emotional and social inputs                       #
# --------------------------------------------------------------------------- #
# Every constant under test is a placeholder pending Decision 3. Tests are
# written against the constants, not literal numbers, wherever the number is
# the decision rather than the behaviour.
import dataclasses  # noqa: E402
from phavit import rotation as rot  # noqa: E402
from phavit.cadence import linear_decay  # noqa: E402
from phavit.rotation import (  # noqa: E402
    MAX_ROTATING_PENALTY,
    MIN_ROTATING_READINGS,
    ROTATING_DRIVERS,
    ROTATING_FIELD_CAP,
    ROTATING_FIELDS,
    ROTATING_POINTS_PER_UNIT,
    ROTATING_STALE_WEEKS,
    ROTATION_CYCLE_WEEKS,
    field_signal,
    question_due,
    rotation_slot,
)

ROT_START = datetime(2026, 1, 5, 9, 0)      # a Monday; week 0 of the cycle


def week(i: int, day: int = 0) -> datetime:
    return ROT_START + timedelta(weeks=i, days=day)


def rot_checkin(pet_id: str, i: int, value=4, **kw) -> CheckInData:
    """
    The check-in for week `i`, answering whichever rotating question is due
    that week with `value`. Pass value=None to leave it unanswered.
    """
    f = rotation_slot(ROT_START, week(i))
    if f is not None and f not in kw:
        kw[f] = value
    return mk_checkin(pet_id, timestamp=week(i), **kw)


def rot_history(pet_id: str, n_weeks: int, value=4, at=None) -> List[CheckInData]:
    """`n_weeks` weekly check-ins on the schedule. `at` maps week -> value."""
    at = at or {}
    return [rot_checkin(pet_id, i, at.get(i, value)) for i in range(n_weeks)]


def first_week_unlocked(field: str) -> int:
    """The first week `field` is asked with MIN_ROTATING_READINGS before it."""
    asked = [i for i in range(200) if rotation_slot(ROT_START, week(i)) == field]
    return asked[MIN_ROTATING_READINGS]


HAPPY_UNLOCK = first_week_unlocked("happy_score")


# --- Scheduler (P3.2) ------------------------------------------------------ #
def test_rotation_asks_each_field_once_per_cycle_in_order():
    slots = [rotation_slot(ROT_START, week(i)) for i in range(2 * ROTATION_CYCLE_WEEKS)]
    one_cycle = slots[:ROTATION_CYCLE_WEEKS]
    assert [s for s in one_cycle if s] == list(ROTATING_FIELDS)
    assert slots[ROTATION_CYCLE_WEEKS:] == one_cycle        # it repeats


def test_default_cycle_is_monthly_with_a_rest_week():
    """The brief's 'roughly monthly': 3 fields in a 4-week cycle."""
    assert ROTATION_CYCLE_WEEKS == 4
    assert rotation_slot(ROT_START, week(3)) is None


def test_a_three_week_cycle_has_no_rest_week():
    """Decision 3 may prefer 3 weeks; the scheduler must already support it."""
    slots = [rotation_slot(ROT_START, week(i), cycle_weeks=3) for i in range(6)]
    assert slots == list(ROTATING_FIELDS) * 2


def test_slot_is_fixed_by_the_calendar_week_not_the_day():
    """Checking in on a Thursday instead of a Monday is the same week's question."""
    for day in range(7):
        assert rotation_slot(ROT_START, week(1, day)) == rotation_slot(ROT_START, week(1))


def test_a_missed_week_does_not_desynchronise_the_cycle():
    """Stateless: week 5's question is week 5's whether or not week 4 happened."""
    pet = make_pet()
    full = [rot_checkin(pet.pet_id, i) for i in range(5)]
    missed = [c for c in full if c.timestamp != week(4)]
    assert question_due(full, week(5)) == question_due(missed, week(5))
    assert question_due(missed, week(5)) == rotation_slot(ROT_START, week(5))


def test_first_ever_checkin_gets_the_first_question():
    assert question_due([], week(0)) == ROTATING_FIELDS[0]


def test_question_due_anchors_on_the_earliest_checkin_whatever_the_order():
    hist = [rot_checkin("p", i) for i in range(4)]
    assert question_due(list(reversed(hist)), week(4)) == question_due(hist, week(4))


# --- Shared decay (P3.6) --------------------------------------------------- #
def test_linear_decay_shape():
    assert linear_decay(0, 8, 12) == 1.0
    assert linear_decay(8, 8, 12) == 1.0
    assert linear_decay(10, 8, 12) == 0.5
    assert linear_decay(12, 8, 12) == 0.0
    assert linear_decay(50, 8, 12) == 0.0
    assert linear_decay(-1, 8, 12) == 1.0       # clock skew never exceeds 1.0


def test_weight_staleness_is_unchanged_by_the_shared_curve():
    """Lifting the curve into cadence.py must not move a single weight number."""
    trend = trend_for([30.0, 29.0, 28.0, 27.0])
    for weeks_after, expected in ((0, 1.0), (FRESH_WEEKS, 1.0), (10, 0.5), (12, 0.0)):
        at = trend.as_of + timedelta(weeks=weeks_after)
        assert staleness_factor(trend, at) == expected, weeks_after


# --- Baseline and unlock (P3.3, P3.4) -------------------------------------- #
def test_no_rotating_data_scores_exactly_as_before():
    pet = make_pet()
    r = process_checkin(pet, make_history(pet.pet_id, 4),
                        mk_checkin(pet.pet_id, appetite_score=1))
    assert r.score == 46            # 100 - 3 * 0.30 * 60, unchanged since v0.2


def test_a_field_below_its_unlock_count_contributes_nothing():
    """1 and 2 earlier readings: collected, shown nowhere in the score."""
    pet = make_pet()
    asked = [i for i in range(40) if rotation_slot(ROT_START, week(i)) == "happy_score"]
    for n_earlier in range(MIN_ROTATING_READINGS):
        i = asked[n_earlier]
        r = process_checkin(pet, rot_history(pet.pet_id, i),
                            rot_checkin(pet.pet_id, i, value=1))
        if r.score is not None:     # early weeks may still be Building Baseline
            assert r.score == 100, (n_earlier, r.score)
            assert ROTATING_DRIVERS["happy_score"] not in r.drivers


def test_the_field_unlocks_on_its_nth_earlier_reading():
    pet = make_pet()
    s = field_signal(rot_history(pet.pet_id, HAPPY_UNLOCK),
                     rot_checkin(pet.pet_id, HAPPY_UNLOCK, value=3), "happy_score")
    assert s.unlocked and s.n_baseline == MIN_ROTATING_READINGS
    assert s.baseline == 4 and s.latest == 3 and s.drop == 1


def test_current_reading_is_excluded_from_its_own_baseline():
    pet = make_pet()
    s = field_signal(rot_history(pet.pet_id, HAPPY_UNLOCK),
                     rot_checkin(pet.pet_id, HAPPY_UNLOCK, value=1), "happy_score")
    assert s.baseline == 4          # the 1 is measured against 4, not dragged into it


def test_out_of_range_rotating_values_are_no_signal():
    """A 'not asked' sentinel must not read as a fall, nor poison the baseline."""
    pet = make_pet()
    for bad in (0, -1, 6, 9, True, "3"):
        cur = rot_checkin(pet.pet_id, HAPPY_UNLOCK, value=bad)
        r = process_checkin(pet, rot_history(pet.pet_id, HAPPY_UNLOCK), cur)
        assert r.score == 100, bad
        hist = rot_history(pet.pet_id, HAPPY_UNLOCK, at={0: bad})
        s = field_signal(hist, rot_checkin(pet.pet_id, HAPPY_UNLOCK), "happy_score")
        assert s.baseline == 4, bad


def test_rotating_data_never_unlocks_the_score_early():
    """A pet with rotating answers but under four check-ins is still building."""
    pet = make_pet()
    r = process_checkin(pet, rot_history(pet.pet_id, 2, value=5),
                        rot_checkin(pet.pet_id, 2, value=1))
    assert r.band == "Building Baseline" and r.score is None


# --- Scoring contribution (P3.5) ------------------------------------------- #
def rot_score(drop: int, field="happy_score", pet=None, **kw):
    """Score at the field's unlock week with a fall of `drop` from a baseline of 4."""
    pet = pet or make_pet()
    asked = [i for i in range(60) if rotation_slot(ROT_START, week(i)) == field]
    i = asked[MIN_ROTATING_READINGS]
    return process_checkin(pet, rot_history(pet.pet_id, i),
                           rot_checkin(pet.pet_id, i, value=4 - drop, **kw))


def test_a_one_point_fall_costs_its_points_and_names_the_driver():
    r = rot_score(1)
    assert r.score == round(100 - ROTATING_POINTS_PER_UNIT)
    assert ROTATING_DRIVERS["happy_score"] in r.drivers
    assert r.band == "Bright Green"
    _assert_no_disease_terms(r.explanation)


def test_a_single_field_is_capped():
    assert rot_score(3).score == round(100 - ROTATING_FIELD_CAP)


def test_all_three_fields_together_are_capped():
    """The three fields' penalties add, then stop at MAX_ROTATING_PENALTY."""
    pet = make_pet()
    last = max(first_week_unlocked(f) for f in ROTATING_FIELDS)
    hist = rot_history(pet.pet_id, last)
    # Every field's most recent reading falls to 1 (carried forward to `last`).
    for f in ROTATING_FIELDS:
        i = max(j for j in range(last + 1) if rotation_slot(ROT_START, week(j)) == f)
        if i < last:
            hist[i] = dataclasses.replace(hist[i], **{f: 1})
    r = process_checkin(pet, hist, rot_checkin(pet.pet_id, last, value=1))
    assert 3 * ROTATING_FIELD_CAP > MAX_ROTATING_PENALTY   # else the cap is untested
    assert r.score == round(100 - MAX_ROTATING_PENALTY)
    for f in ROTATING_FIELDS:
        assert ROTATING_DRIVERS[f] in r.drivers


def test_a_monthly_fall_costs_less_than_the_same_weekly_fall():
    """P3.5: a monthly signal must not swing the score like a weekly one."""
    weekly = process_checkin(make_pet(), make_history("pet_1", 4),
                             mk_checkin("pet_1", sleep_quality_score=3))
    assert 100 - rot_score(1).score < 100 - weekly.score


def test_rotating_penalty_sits_outside_the_indicator_budget():
    """It subtracts on top; it does not re-split appetite/energy/sleep/activity."""
    alone = rot_score(0, appetite_score=3).score
    both = rot_score(1, appetite_score=3).score
    assert alone - both == ROTATING_POINTS_PER_UNIT


def test_rotating_fall_does_not_join_the_compound_decline_tally():
    r = rot_score(2, appetite_score=3)
    assert "several indicators declining together" not in r.drivers


def test_an_improvement_never_moves_the_score():
    assert rot_score(-1).score == 100


# --- Carry-forward and staleness (P3.6) ------------------------------------ #
def test_a_fall_is_carried_through_the_weeks_it_is_not_asked():
    """No sawtooth: the same penalty until the field is asked again."""
    pet = make_pet()
    i = HAPPY_UNLOCK
    hist = rot_history(pet.pet_id, i) + [rot_checkin(pet.pet_id, i, value=2)]
    scores = []
    for k in range(1, ROTATION_CYCLE_WEEKS):
        r = process_checkin(pet, hist, rot_checkin(pet.pet_id, i + k))
        scores.append(r.score)
        hist = hist + [rot_checkin(pet.pet_id, i + k)]
    assert scores == [round(100 - 2 * ROTATING_POINTS_PER_UNIT)] * len(scores)


def test_the_next_reading_replaces_the_carried_one():
    pet = make_pet()
    i = HAPPY_UNLOCK
    hist = rot_history(pet.pet_id, i + ROTATION_CYCLE_WEEKS, at={i: 2})
    r = process_checkin(pet, hist, rot_checkin(pet.pet_id, i + ROTATION_CYCLE_WEEKS, value=4))
    assert ROTATING_DRIVERS["happy_score"] not in r.drivers


def test_an_unanswered_field_fades_to_nothing():
    """All three stop being answered: the score returns to neutral, not stuck low."""
    pet = make_pet()
    i = HAPPY_UNLOCK
    hist = rot_history(pet.pet_id, i) + [rot_checkin(pet.pet_id, i, value=1)]
    later = i + int(ROTATING_STALE_WEEKS) + 1
    r = process_checkin(pet, hist, mk_checkin(pet.pet_id, timestamp=week(later)))
    assert r.score == 100
    assert ROTATING_DRIVERS["happy_score"] not in r.drivers


def test_a_partly_faded_reading_costs_partly():
    pet = make_pet()
    i = HAPPY_UNLOCK
    hist = rot_history(pet.pet_id, i) + [rot_checkin(pet.pet_id, i, value=2)]
    fresh = rot.ROTATING_FRESH_WEEKS
    mid = (fresh + ROTATING_STALE_WEEKS) / 2
    s = field_signal(hist, mk_checkin(pet.pet_id, timestamp=week(i) + timedelta(weeks=mid)),
                     "happy_score")
    assert s.freshness == 0.5
    assert s.penalty == 0.5 * 2 * ROTATING_POINTS_PER_UNIT


# --- Safety net is untouched ----------------------------------------------- #
def test_rotating_fields_never_raise_a_red_flag():
    """Phase 3 adds no red-flag rule: the lowest possible answers are a score input."""
    pet = make_pet()
    r = rot_score(3)
    assert r.override is None


def test_an_emergency_still_overrides_a_rotating_fall():
    r = rot_score(3, collapse=True)
    assert r.override.severity_tier == "emergency"
    assert r.score is None


# --------------------------------------------------------------------------- #
# 21. v0.3 cross-phase: Phases 1, 2 and 3 on the same pet                      #
# --------------------------------------------------------------------------- #
# Each phase's own section was written before the others existed, so none of
# them can see an interaction. These run the three together on one pet.
from phavit.models import OWNER_PROMPTED_FIELDS as _PROMPTED  # noqa: E402
from phavit.red_flags import URINARY_SAFETY_NOTE as _URINARY_NOTE  # noqa: E402
from phavit.scoring import NO_EMERGENCY_SENTENCE as _NO_EMERGENCY  # noqa: E402


def all_phase_history(pet_id: str, n_weeks: int, mobility=4, rotating=4,
                      mob_at=None, rot_at=None) -> List[CheckInData]:
    """Weekly history with mobility every week and the rotating question due."""
    mob_at = mob_at or {}
    hist = rot_history(pet_id, n_weeks, value=rotating, at=rot_at)
    return [dataclasses.replace(h, mobility_score=mob_at.get(i, mobility))
            for i, h in enumerate(hist)]


def all_phase_checkin(pet_id: str, i: int, mobility=4, rotating=4, **kw) -> CheckInData:
    return rot_checkin(pet_id, i, value=rotating, mobility_score=mobility, **kw)


def test_rotating_fields_are_declared_as_prompted():
    """Phase 1's dead-field guard must cover Phase 3's questions too."""
    assert set(ROTATING_FIELDS) <= _PROMPTED
    for f in ROTATING_FIELDS:
        assert f in {fl.name for fl in dataclasses.fields(CheckInData)}, f


def test_every_optional_scale_field_agrees_on_what_counts_as_an_answer():
    """Mobility (Phase 2) and the rotating fields (Phase 3) share one reader."""
    for v in (1, 3, 5, 2.5, 0, -1, 6, 9, True, "3", None):
        mob = scale_reading(mk_checkin(mobility_score=v), "mobility_score")
        happy = rot._reading(mk_checkin(happy_score=v), "happy_score")
        assert mob == happy, v


def test_mobility_and_rotating_penalties_are_independent():
    """
    Mobility re-splits the 1.0 budget; rotating sits outside it. Together they
    must simply add: the mobility score, minus the rotating points, exactly.
    """
    pet = make_pet()
    i = HAPPY_UNLOCK
    hist = all_phase_history(pet.pet_id, i)
    mob_only = process_checkin(pet, hist, all_phase_checkin(pet.pet_id, i, mobility=3))
    both = process_checkin(pet, hist, all_phase_checkin(pet.pet_id, i, mobility=3, rotating=3))
    assert mob_only.score == round(100 - 1 * BASE_PROFILES["standard"].mobility * 60)
    assert both.score == mob_only.score - ROTATING_POINTS_PER_UNIT
    assert "moving less easily than usual" in both.drivers
    assert ROTATING_DRIVERS["happy_score"] in both.drivers


def test_a_rotating_fall_does_not_complete_a_compound_pair_with_mobility():
    pet = make_pet()
    i = HAPPY_UNLOCK
    r = process_checkin(pet, all_phase_history(pet.pet_id, i),
                        all_phase_checkin(pet.pet_id, i, mobility=3, rotating=2))
    assert "several indicators declining together" not in r.drivers
    # ...whereas mobility with a weekly indicator still does.
    r = process_checkin(pet, all_phase_history(pet.pet_id, i),
                        all_phase_checkin(pet.pet_id, i, mobility=3, appetite_score=3))
    assert "several indicators declining together" in r.drivers


def test_an_urgent_mobility_flag_still_withholds_the_score_with_rotating_data():
    pet = make_pet()
    i = HAPPY_UNLOCK
    r = process_checkin(pet, all_phase_history(pet.pet_id, i),
                        all_phase_checkin(pet.pet_id, i, mobility=2, rotating=1))
    assert r.override.trigger == "mobility_decline"
    assert r.score is None


def test_a_urinary_emergency_overrides_everything_else():
    pet = make_pet()
    i = HAPPY_UNLOCK
    r = process_checkin(pet, all_phase_history(pet.pet_id, i),
                        all_phase_checkin(pet.pet_id, i, mobility=2, rotating=1,
                                          no_urination_24h=True))
    assert r.override.severity_tier == "emergency"
    assert r.override.trigger == "no_urination_24h"


def test_a_monitor_advisory_keeps_the_rotating_penalty_and_its_safety_copy():
    """
    Phase 1's monitor path rewrites the explanation (drops the reassurance,
    appends the advisory). Phase 3's driver and points must survive it, and
    the Phase 1 safety copy must survive Phase 3's driver.
    """
    pet = make_pet()
    i = HAPPY_UNLOCK
    r = process_checkin(pet, all_phase_history(pet.pet_id, i),
                        all_phase_checkin(pet.pet_id, i, rotating=2,
                                          toileting_status="less_frequent"))
    assert r.override.trigger == "reduced_toileting"
    assert r.override.severity_tier == "monitor"
    assert r.score == round(100 - 2 * ROTATING_POINTS_PER_UNIT)
    assert ROTATING_DRIVERS["happy_score"] in r.drivers
    assert _NO_EMERGENCY not in r.explanation
    assert _URINARY_NOTE in r.explanation
    _assert_no_disease_terms(r.explanation)


def test_chronic_low_mobility_hides_the_rotating_signal():
    """
    PINS CURRENT BEHAVIOUR for the vet advisor, not a property we endorse.
    A pet rated 2 for mobility every week is urgent every week (Phase 2 report
    s6.4), so its score - and with it every rotating input - is never shown.
    Phase 3 collects mood and sociability for this pet and cannot surface them.
    Change this test when Decision 1 settles persistent-low mobility.
    """
    pet = make_pet()
    i = HAPPY_UNLOCK
    r = process_checkin(pet, all_phase_history(pet.pet_id, i, mobility=2),
                        all_phase_checkin(pet.pet_id, i, mobility=2, rotating=1))
    assert r.override.trigger == "persistent_low_mobility"
    assert r.score is None
    assert ROTATING_DRIVERS["happy_score"] not in r.drivers


# --------------------------------------------------------------------------- #
# Standalone runner (works without pytest installed)                           #
# --------------------------------------------------------------------------- #
def _run_standalone() -> int:
    tests = sorted((n, f) for n, f in globals().items()
                   if n.startswith("test_") and callable(f))
    failures = 0
    for name, fn in tests:
        try:
            fn()
            print(f"  PASS  {name}")
        except Exception as exc:  # noqa: BLE001 - report every failure
            failures += 1
            print(f"  FAIL  {name}: {type(exc).__name__}: {exc}")
    print(f"\n{len(tests) - failures}/{len(tests)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(_run_standalone())
