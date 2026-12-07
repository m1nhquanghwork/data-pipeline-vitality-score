"""
Rotating emotional and social inputs - v0.3 Phase 3.

The brief asks for happy, relaxed (daytime) and sociable, but not every week:
"one per week on a rotating schedule, so that over a month all three are
covered, while the weekly check-in stays the same length it is today". Each is
therefore present on about one check-in in four, and the weekly baseline path
(which averages every check-in) cannot hold them. This module is the separate,
slower path the brief anticipated.

Everything here is PROVISIONAL pending Decision 3 (which item per domain, and
whether a monthly cadence is right). The structure is built so that each of
those answers is a change to one constant.

Design, by plan action:

  P3.2  The scheduler is STATELESS: the slot is derived from whole weeks since
        the pet's first check-in. No cursor on the profile, no migration, and a
        missed week does not shift the cycle - the next check-in simply lands
        in the slot its date says.
  P3.3  Baselines are per field, over recorded readings only.
  P3.4  A field moves the score only after MIN_ROTATING_READINGS earlier
        readings. Until then it is collected and contributes nothing - the
        "Building Baseline" principle applied per field.
  P3.5  The contribution sits OUTSIDE the 1.0 indicator budget as a small
        capped deduction, like weight. A monthly signal must not swing a
        weekly score as hard as a weekly signal does.
  P3.6  A reading is carried forward to the check-ins between askings and
        fades once overdue, using the same curve as weight (cadence.py).
"""

from dataclasses import dataclass
from datetime import date, datetime
from statistics import mean
from typing import List, Optional, Sequence, Tuple

from .cadence import linear_decay
from .models import CheckInData


# --------------------------------------------------------------------------- #
# Provisional constants - ALL pending Decision 3                               #
# --------------------------------------------------------------------------- #
# Asked in this order, one per week.
ROTATING_FIELDS = ("happy_score", "relaxed_score", "sociable_score")

# Length of one cycle. With 4 and three fields, weeks 0-2 ask one each and week
# 3 asks none, so each field is asked monthly - the brief's "roughly monthly".
# Set to 3 for a tighter cycle with no rest week; the scheduler handles both.
ROTATION_CYCLE_WEEKS = 4

# Earlier readings a field needs before it can move the score. At a monthly
# cadence 3 readings is about a quarter: slow, which is the price of a short
# check-in, and the brief accepts it for domains that rarely change acutely.
MIN_ROTATING_READINGS = 3

# A reading counts in full until the next asking is a week overdue, then fades
# to nothing over one more cycle. Expressed off the cycle so they move with it.
ROTATING_FRESH_WEEKS = ROTATION_CYCLE_WEEKS + 1
ROTATING_STALE_WEEKS = 2 * ROTATION_CYCLE_WEEKS + 1

# Points per 1-point fall below the field's own baseline. For scale: a 1-point
# fall in a weekly indicator costs 12-18 points. A monthly signal costs a
# quarter of that at most, so it can tip a borderline band but never drive one.
ROTATING_POINTS_PER_UNIT = 3.0
# Most any one field can remove, and most all three together can remove.
ROTATING_FIELD_CAP = 6.0
MAX_ROTATING_PENALTY = 10.0

# Owner-facing driver per field. Plain and non-diagnostic, in the same
# "<thing> below usual" shape as the weekly drivers.
ROTATING_DRIVERS = {
    "happy_score": "happiness below usual",
    "relaxed_score": "relaxation below usual",
    "sociable_score": "sociability below usual",
}

_SCALE = (1, 5)


# --------------------------------------------------------------------------- #
# Scheduler (P3.2)                                                             #
# --------------------------------------------------------------------------- #
def _as_date(when) -> Optional[date]:
    if isinstance(when, datetime):
        return when.date()
    return when if isinstance(when, date) else None


def rotation_slot(first_checkin, at, cycle_weeks: int = ROTATION_CYCLE_WEEKS) -> Optional[str]:
    """
    The rotating question due on the check-in dated `at`, or None for a rest week.

    Derived from whole weeks since `first_checkin`, so it is replayable from
    history alone. A missed week does not desynchronise anything: the cycle is
    tied to the calendar, not to a count of check-ins completed.
    """
    start, when = _as_date(first_checkin), _as_date(at)
    if start is None or when is None:
        return None
    weeks = max(0, (when - start).days // 7)
    idx = weeks % cycle_weeks
    return ROTATING_FIELDS[idx] if idx < len(ROTATING_FIELDS) else None


def question_due(previous: Sequence[CheckInData], at) -> Optional[str]:
    """
    Which rotating question the check-in flow should ask on `at`.

    The entry point for the app. The first check-in anchors the cycle; with no
    history the current check-in is the first, so it gets slot 0.
    """
    dates = [_as_date(c.timestamp) for c in previous]
    dates = [d for d in dates if d is not None]
    first = min(dates) if dates else at
    return rotation_slot(first, at)


# --------------------------------------------------------------------------- #
# Per-field signal (P3.3 - P3.6)                                               #
# --------------------------------------------------------------------------- #
def _reading(checkin: CheckInData, field: str) -> Optional[float]:
    """
    The field's value if it is a usable 1-5 reading, else None.

    These fields are optional, so they invite a "not asked" sentinel (0, -1) or
    a stray boolean. Any of those is no signal, never a fall. `True` is an int
    in Python, hence the explicit bool check.
    """
    v = getattr(checkin, field, None)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    lo, hi = _SCALE
    return v if lo <= v <= hi else None


@dataclass
class RotatingSignal:
    """One rotating field's state at a given check-in."""
    field: str
    n_baseline: int                  # earlier readings the baseline rests on
    baseline: Optional[float]        # mean of those, or None
    latest: Optional[float]          # most recent reading, carried forward
    latest_at: Optional[date]
    unlocked: bool                   # enough earlier readings to count
    drop: float                      # baseline - latest, floored at 0
    freshness: float                 # 1.0 fresh -> 0.0 stale
    penalty: float                   # points this field removes


def _readings(history: Sequence[CheckInData], field: str) -> List[Tuple[date, float]]:
    out = []
    for c in history:
        v, d = _reading(c, field), _as_date(c.timestamp)
        if v is not None and d is not None:
            out.append((d, v))
    out.sort(key=lambda t: t[0])
    return out


def field_signal(
    previous: Sequence[CheckInData], current: CheckInData, field: str
) -> RotatingSignal:
    """
    The field's carried-forward signal at `current`.

    The LATEST reading is the current check-in's if it has one, otherwise the
    most recent earlier one - that is the carry-forward, so the score does not
    snap back to neutral on the three weeks a field is not asked. The baseline
    is the mean of the readings BEFORE the latest, so a reading is never part
    of the normal it is measured against.
    """
    readings = _readings(list(previous) + [current], field)
    at = _as_date(current.timestamp)
    if not readings or at is None:
        return RotatingSignal(field, 0, None, None, None, False, 0.0, 0.0, 0.0)

    latest_at, latest = readings[-1]
    earlier = [v for _, v in readings[:-1]]
    baseline = mean(earlier) if earlier else None
    unlocked = len(earlier) >= MIN_ROTATING_READINGS
    drop = max(0.0, baseline - latest) if (unlocked and baseline is not None) else 0.0
    freshness = linear_decay(
        (at - latest_at).days / 7.0, ROTATING_FRESH_WEEKS, ROTATING_STALE_WEEKS
    )
    penalty = min(ROTATING_FIELD_CAP, drop * ROTATING_POINTS_PER_UNIT) * freshness
    return RotatingSignal(
        field, len(earlier), baseline, latest, latest_at,
        unlocked, drop, freshness, penalty,
    )


def rotating_penalty(
    previous: Sequence[CheckInData], current: CheckInData
) -> Tuple[float, List[str]]:
    """
    Points the rotating inputs remove from the score, and the drivers to show.

    A driver is named only for a field that is unlocked, has fallen by at least
    a whole point, and still carries weight - a faded reading moving nothing
    must not be reported as though it did.
    """
    total, drivers = 0.0, []
    for f in ROTATING_FIELDS:
        s = field_signal(previous, current, f)
        total += s.penalty
        if s.drop >= 1 and s.penalty > 0:
            drivers.append(ROTATING_DRIVERS[f])
    return min(MAX_ROTATING_PENALTY, total), drivers
