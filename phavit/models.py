"""
Typed data models for the PHAIVIT scoring engine.

These are plain dataclasses so the engine can be imported, tested and called
from check-in completion flows without any notebook or framework dependency.
"""

from dataclasses import dataclass, field
from datetime import datetime, date
from typing import List, Optional
import statistics


@dataclass
class PetProfile:
    """Static information about a pet. Drives breed-aware weighting only."""
    pet_id: str
    name: str
    species: str                   # "dog" | "cat"
    breed: str
    sex: str                       # "male" | "female"
    post_code: int
    birth_date: date
    is_high_energy: bool           # e.g. Vizsla, Border Collie -> activity weighted higher
    worming_compliant: bool        # provisional, non-clinical care-compliance nudge
    vaccination_current: bool

    # Owner has recorded a deliberate weight-management plan. Suppresses the
    # weight-loss escalation while the loss stays within a safe rate, so owners
    # doing the right thing are not alarmed for succeeding.
    weight_management_plan: bool = False


@dataclass
class CheckInData:
    """
    A single weekly check-in payload.

    Wellbeing scores use a 1-5 scale (1 = very poor, 5 = excellent).
    Acute signals are booleans and feed ONLY the red-flag override layer.
    """
    pet_id: str
    timestamp: datetime

    # --- Core wellbeing vitals (1-5) ---
    appetite_score: int
    energy_score: int
    sleep_quality_score: int
    activity_minutes: int                 # raw activity, compared against baseline

    # --- Mobility (1-5), v0.3 ---
    # Measured SEPARATELY from activity, which is the strongest single finding in
    # Schmutz et al. (2022): the paper's `mobile` domain showed a scaled effect of
    # -2.66 against recorded osteoarthritis, the largest effect of any domain
    # against any condition in the study and more than three times the next
    # largest. `activity_minutes` is how much the pet moved; this is how WELL they
    # move - stiffness, lameness, reluctance on stairs. A dog still doing its
    # usual 60 minutes while limping is invisible to activity and visible here.
    #
    # Typed Optional although the brief specifies a FIXED weekly input, because
    # those are two different requirements. That it is always asked is a property
    # of the check-in flow, enforced via OWNER_PROMPTED_FIELDS below. How the
    # ENGINE behaves when a payload arrives without it is a separate question,
    # and the answer has to be "degrade to no signal", never "crash" or "assume a
    # value" - every other optional signal in the engine already works that way.
    # scoring.py redistributes mobility's weight when it is absent, so a pet with
    # no mobility data scores exactly as it did in v0.2 rather than more gently.
    mobility_score: Optional[int] = None

    # --- Toileting / hydration context ---
    toileting_status: str = "normal"      # "normal" | "more_frequent" | "less_frequent"
    water_intake_status: str = "normal"   # "normal" | "increased" | "decreased"

    # --- Acute / red-flag signals (booleans) ---
    blood_in_stool: bool = False
    vomiting: bool = False
    diarrhoea: bool = False
    breathing_difficulty: bool = False
    collapse: bool = False
    seizure: bool = False
    suspected_toxin_ingestion: bool = False
    unable_to_urinate: bool = False
    severe_bleeding: bool = False
    tick_found: bool = False
    pain_or_discomfort_signs: bool = False

    # --- Urinary signs an owner can answer WITHOUT monitoring urination ---
    # `unable_to_urinate` above asks the owner for a judgement: it needs them to
    # have watched their pet try and fail. An owner who is not tracking toileting
    # cannot answer it, and a pet that is still eating and drinking otherwise
    # reads as a completely normal week - so the one field that would have caught
    # a time-critical urinary problem is never set. These two are observations
    # rather than judgements, which is what such an owner can actually report.
    no_urination_24h: bool = False        # "I have not seen them urinate today"
    straining_to_urinate: bool = False    # posturing / straining, with or without result

    # --- Optional context (NOT direct health-score drivers) ---
    # Optional and usually absent - owners weigh roughly monthly, not weekly.
    # weight.readings_from_checkins() is the ONLY reader of this field; it turns
    # the recorded weights into the WeightReading log the weight subsystem runs on.
    weight_kg: Optional[float] = None
    owner_concern_level: Optional[int] = None    # 1-5 owner subjective worry, advisory only

    # --- Rotating emotional and social inputs (1-5), v0.3 Phase 3 ---
    # Three of the Schmutz et al. (2022) daytime domains PHAIVIT had none of.
    # Asked ONE PER WEEK on a fixed cycle (see rotation.py), so each is present
    # on roughly one check-in in four and absent, by design, on the rest. None
    # therefore means "not asked this week", never "scored badly".
    #
    # FIELD NAMES AND QUESTIONS ARE PLACEHOLDERS pending Decision 3, which asks
    # which single item best proxies each domain. The engine treats the three
    # identically, so renaming them is a change to rotation.ROTATING_FIELDS and
    # these three lines, nothing else.
    happy_score: Optional[int] = None
    relaxed_score: Optional[int] = None
    sociable_score: Optional[int] = None


# Fields the weekly check-in flow MUST put in front of the owner.
#
# This is a contract on the app, asserted from the engine side, because the
# engine is the only place that knows which fields are load-bearing for safety.
# A boolean the owner is never asked arrives as its `False` default forever, so
# the rule behind it can never fire: the sign is in the code, covered by tests,
# and unreachable in production. That is not a hypothetical - it is how
# `unable_to_urinate` shipped.
#
# Anything in red_flags.EMERGENCY_SIGNS and absent from this set is a SILENT
# EMERGENCY, and test_no_emergency_sign_is_unreachable() fails on it. Adding a
# sign to the engine therefore forces the question into the check-in, or forces
# an explicit, reviewed decision not to ask it.
#
# LIMITATION, read this before trusting the guard. This set is a DECLARATION of
# what the check-in must ask, not an observation of what it does ask - nothing
# in this repo can see the app. So it catches a sign added to the engine without
# a question, which is the failure mode going forward, but it cannot catch a
# question the app silently stopped asking. `unable_to_urinate` is the live
# example: it is listed here, so the guard passes, and the original report of
# this gap says owners are not in practice being asked about urination. If that
# is right, the entry below is aspirational and the guard is green on a false
# premise. Confirming the real question set against the app is a Product task,
# tracked in Task description/PHAIVIT_silent_emergency_audit.md; until it comes
# back, treat every entry here as unverified.
OWNER_PROMPTED_FIELDS = frozenset({
    # Core wellbeing vitals.
    "appetite_score",
    "energy_score",
    "sleep_quality_score",
    "activity_minutes",
    # A fixed weekly input per the v0.3 brief, so it belongs here even though
    # the engine tolerates its absence.
    "mobility_score",
    # Toileting and hydration. Asked every week, not optional context: a pet can
    # be eating, drinking and resting normally while a urinary problem develops,
    # and these are the only questions that would show it.
    "toileting_status",
    "water_intake_status",
    # Acute signs.
    "blood_in_stool",
    "vomiting",
    "diarrhoea",
    "breathing_difficulty",
    "collapse",
    "seizure",
    "suspected_toxin_ingestion",
    "unable_to_urinate",
    "severe_bleeding",
    "tick_found",
    "pain_or_discomfort_signs",
    "no_urination_24h",
    "straining_to_urinate",
    # Rotating emotional and social inputs (v0.3 Phase 3). Put in front of the
    # owner one per week rather than every week - rotation.question_due() says
    # which - but they ARE asked, so they belong here: a rotating question the
    # engine stopped reading is the same dead-field failure as toileting_status.
    # Must equal rotation.ROTATING_FIELDS; a test holds the two together.
    "happy_score",
    "relaxed_score",
    "sociable_score",
})


def _mean_where_present(values) -> Optional[float]:
    """
    Mean of the values that are actually there, or None if none are.

    `statistics.mean` raises on a None and raises again on an empty sequence, so
    a field that is not recorded on every check-in cannot go through it directly.
    Mobility is the first such field, and the rotating emotional and social
    inputs proposed in the v0.3 brief will be absent far more often than not -
    so this is deliberately general rather than a mobility special case.

    Returning None rather than 0.0 matters: 0.0 is a baseline of "terrible", and
    every drop would be measured against it. None means "no baseline", which the
    score reads as no signal.
    """
    present = [v for v in values if v is not None]
    return statistics.mean(present) if present else None


# The owner-rated scale. Anything outside it is not a reading.
SCORE_SCALE = (1, 5)


def scale_reading(checkin: "CheckInData", field: str) -> Optional[float]:
    """
    The check-in's `field` if it is a usable 1-5 reading, else None.

    For OPTIONAL scale fields - today `mobility_score`, and the rotating
    happy/relaxed/sociable inputs of Phase 3 when they land. Every consumer of
    such a field (the baseline, the red-flag rules, the score) reads it through
    here, so they cannot disagree about what counts. The field is passed by name
    rather than wrapped in a per-field helper so that engine code still names
    the field it reads, which is what test_every_prompted_field_is_read_by_the_
    engine looks for.

    Being optional is what makes these need this when the four required
    indicators do not. A required field has no "not answered" value to confuse
    with a reading, but an optional one invites a sentinel: an app sending 0 for
    a skipped question was read, before this guard, as a fall of four points
    from a baseline of 4, and fired an URGENT flag that withheld the score. A
    mistyped 9 in history did the same from the other side, lifting the
    baseline so that an ordinary week of 4 read as a 2.5-point fall.

    So out of range is treated exactly like absent: no signal, never a penalty
    and never an alert. That is the invariant every optional input already
    keeps (v0.3 action plan, section 8). `bool` is refused explicitly because
    `True` is an int in Python and would otherwise pass as a 1.
    """
    v = getattr(checkin, field, None)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    lo, hi = SCORE_SCALE
    return v if lo <= v <= hi else None


@dataclass
class BaselineSummary:
    """The pet's own recent normal, computed from history. Section 4.3."""
    n_checkins: int
    has_baseline: bool
    avg_appetite: Optional[float] = None
    avg_energy: Optional[float] = None
    avg_sleep: Optional[float] = None
    avg_activity: Optional[float] = None
    avg_mobility: Optional[float] = None
    # How many check-ins actually carried a mobility reading. The four original
    # indicators are required, so `n_checkins` speaks for them; mobility can be
    # absent from any number of them and the score needs to know how thin the
    # comparison is before it leans on it.
    n_mobility: int = 0

    @classmethod
    def from_history(cls, history: List["CheckInData"], min_checkins: int = 4) -> "BaselineSummary":
        n = len(history)
        if n == 0:
            return cls(n_checkins=0, has_baseline=False)
        mobility = [scale_reading(h, "mobility_score") for h in history]
        return cls(
            n_checkins=n,
            has_baseline=n >= min_checkins,
            avg_appetite=statistics.mean(h.appetite_score for h in history),
            avg_energy=statistics.mean(h.energy_score for h in history),
            avg_sleep=statistics.mean(h.sleep_quality_score for h in history),
            avg_activity=statistics.mean(h.activity_minutes for h in history),
            avg_mobility=_mean_where_present(mobility),
            n_mobility=sum(1 for m in mobility if m is not None),
        )


@dataclass
class WeightReading:
    """
    A single recorded body weight. Weight is logged MONTHLY, on its own cadence,
    not once per weekly check-in - so it is kept apart from CheckInData.
    """
    kg: float
    at: date


@dataclass
class WeightTrendResult:
    """
    Output of the weight subsystem (weight.py). Computed when a new weight is
    recorded, stored, then read by the weekly pipeline - it is never recomputed
    from scratch inside a check-in.

    `rate_per_4w` is the headline number: percent body weight LOST per 4 weeks
    (negative means gain). Normalising to a 4-week rate makes readings taken at
    irregular intervals comparable.
    """
    status: str                        # "ok" | "insufficient" | "implausible"
    direction: str = "unknown"         # "loss" | "gain" | "stable" | "unknown"
    pct_change: float = 0.0            # % change over the window (positive = loss)
    rate_per_4w: float = 0.0           # % per 4 weeks (positive = loss)
    baseline_kg: Optional[float] = None
    current_kg: Optional[float] = None
    as_of: Optional[date] = None       # date of the LATEST valid reading
    weeks_span: float = 0.0
    body_status: str = "no_reference"  # vs breed reference; see weight.body_status()
    is_growing: bool = False           # under the breed's adult age - growth expected
    managed: bool = False              # loss is within a recorded weight plan
    tier: Optional[str] = None         # "urgent" | "monitor" | None (trend-only rules)
    # Internal diagnostics (which readings were rejected and why). Carried for
    # support and debugging - never rendered into owner-facing copy.
    notes: List[str] = field(default_factory=list)


@dataclass
class RedFlagResult:
    """
    Output of the safety override layer. Replaces the old, unsafe
    `potential_diseases` field with safe, internal-only escalation fields. Section 4.5.
    """
    triggered: bool
    trigger: Optional[str] = None                      # short machine label, e.g. "collapse"
    severity_tier: Optional[str] = None                # "emergency" | "urgent" | "monitor"
    clinical_reason_for_escalation: Optional[str] = None
    recommended_user_pathway: Optional[str] = None
    vet_validation_required: bool = False


@dataclass
class VitalityScoreResult:
    """Unified, product-facing result. Never contains a disease name."""
    pet_id: str
    score: Optional[int]               # 0-100, or None while building baseline / on override
    band: str                          # Bright Green | Medium Green | Watch | Action Needed | Building Baseline
    baseline_status: str               # "established" | "building" | "override"
    confidence: str                    # "high" | "moderate" | "low"
    override: Optional[RedFlagResult]  # populated whenever a red flag fired
    drivers: List[str] = field(default_factory=list)
    explanation: str = ""              # plain-English, safe, non-diagnostic
    trend: str = "n/a"
    # Latest weight signal, carried through for Pawport display and the WS9
    # referral hooks. None whenever no weight has been recorded.
    weight_trend: Optional["WeightTrendResult"] = None
