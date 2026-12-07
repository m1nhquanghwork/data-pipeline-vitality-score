"""
Layer 1 - the 0-100 wellness trend score.

Compares the current check-in against the pet's OWN recent baseline rather than
using fixed deductions. Pure wellbeing math: acute red flags are handled
separately by RedFlagEngine (red_flags.py) and must not be folded in here.
"""

from dataclasses import dataclass, replace
from typing import List, Optional

from .models import (
    BaselineSummary,
    CheckInData,
    PetProfile,
    VitalityScoreResult,
    WeightTrendResult,
    scale_reading,
)
from .red_flags import MIN_MOBILITY_BASELINE
from .rotation import rotating_penalty
from .weight import (
    MAX_WEIGHT_PENALTY,
    declining_strength,
    signal_quality,
    staleness_factor,
    weight_penalty,
)


BAND_BRIGHT = 85
BAND_MEDIUM = 70
BAND_WATCH = 50

# How many score points a full deviation can remove (tuning constant, provisional).
DEVIATION_WEIGHT = 60

# Fraction of baseline activity that must be lost before it counts as a drop.
# Tightened for pets carrying weight above their breed reference, for whom
# sustained low activity matters more.
ACTIVITY_DROP_THRESHOLD = 0.25
ACTIVITY_DROP_THRESHOLD_HEAVY = 0.20

# Placeholder driver used when nothing moved the score. Kept as a constant so
# the explanation layer can tell "nothing to report" from a real driver.
NO_DRIVERS = "all tracked indicators in line with usual baseline"

# A data-quality driver, not a wellbeing one. Listed for the owner and for WS9,
# but excluded from the "compared with their usual baseline" copy - it describes
# the recording, not the pet.
WEIGHT_RECHECK_DRIVER = "last recorded weight needs re-checking"
WEIGHT_STALE_DRIVER = "weight not recorded recently"

# Neither describes the pet, so both are kept out of the "compared with their
# usual baseline" copy and carried as their own sentence instead.
DATA_QUALITY_DRIVERS = (WEIGHT_RECHECK_DRIVER, WEIGHT_STALE_DRIVER)

# The reassuring half of the green-band copy. Held as a constant because
# pipeline.py has to STRIP it when it attaches a monitor-tier advisory: a
# monitor flag is not an emergency, so the sentence stays true, but sitting it
# next to "seek veterinary care now" reads as a contradiction and invites the
# owner to believe the reassuring half. Kept here rather than in pipeline.py so
# the sentence and its removal cannot drift apart.
NO_EMERGENCY_SENTENCE = "No emergency red flags were reported. "

# Extra activity weight for a pet above / well above their breed reference.
# Applied then renormalised - see Weights.normalised().
BODY_STATUS_ACTIVITY_BUMP = {
    "above_reference": 0.05,
    "well_above_reference": 0.10,
}

# The mirror of the activity bump. For a pet BELOW their breed reference the
# lever is intake rather than exercise, so a fall in appetite counts for more.
# Still never a deduction in itself - only a shift in emphasis.
BODY_STATUS_APPETITE_BUMP = {
    "below_reference": 0.10,
}

# How far a weight move can move the score, as a multiple of MAX_WEIGHT_PENALTY,
# for a pet at each body status. A pet already outside their healthy range has
# more at stake in a weight move than one sitting comfortably inside it, so the
# ramp is taller for them.
#
# This scales the ramp only. It does not touch where the deduction starts (2%/4wk)
# or where it tops out (10%/4wk), so the red-flag escalation boundaries are the
# same for every pet - only the number of points differs.
BODY_STATUS_WEIGHT_CAP = {
    "above_reference": 1.2,
    "well_above_reference": 1.3,
    "below_reference": 1.3,
}

# How much further the emphasis leans when the trend is moving the WRONG WAY for
# the pet's body status - above their reference and still gaining, or below it
# and still losing. In both cases the pet is moving away from their healthy
# range, so the lever that matters for them is under more strain.
#
# Deliberately one-sided: a pet moving back TOWARDS their range keeps the base
# emphasis rather than a reduced one. The situation is resolving, and there is
# no case for leaning harder on an owner who is already fixing it - but nor is
# there one for easing off the indicator that is doing the fixing.
ADVERSE_TREND_EMPHASIS = 1.5

# Most points the multiple-indicators-declining rule can remove.
COMPOUND_DECLINE_DEDUCTION = 12.0


# The indicator weights that share the 1.0 budget. Held as a tuple and iterated
# rather than named field by field, so adding the next indicator is a one-line
# change here instead of an edit in normalised(), in every caller that sums the
# weights, and in every test that checks the sum.
INDICATOR_FIELDS = ("appetite", "energy", "sleep", "activity", "mobility")


@dataclass(frozen=True)
class Weights:
    """
    One breed-aware weighting profile. The indicator weights in INDICATOR_FIELDS
    always sum to 1.0 so profiles stay directly comparable (report section 8.2).

    `weight_cap_multiplier` is deliberately NOT one of them and is not
    renormalised with them. Body weight is not another share of the same budget:
    the indicators split how much a behavioural change can cost, while the
    weight ramp is a separate term added on top. Folding it into the sum would
    have raised the weight of one profile by lowering the others, which is a
    different claim from the one intended here.
    """
    appetite: float
    energy: float
    sleep: float
    activity: float
    mobility: float
    activity_drop_threshold: float = ACTIVITY_DROP_THRESHOLD
    weight_cap_multiplier: float = 1.0

    def total(self) -> float:
        return sum(getattr(self, f) for f in INDICATOR_FIELDS)

    def normalised(self) -> "Weights":
        """
        Rescale the indicator weights back to a sum of 1.0.

        This is load-bearing in both directions. Bumping activity without
        renormalising raises the total above 1.0, which makes the score
        uniformly harsher rather than simply re-prioritising activity. Dropping
        an indicator without renormalising lowers the total below 1.0, which
        makes it uniformly gentler - see `without()`.
        """
        total = self.total()
        if total <= 0:
            return self
        return replace(self, **{f: getattr(self, f) / total for f in INDICATOR_FIELDS})

    def without(self, *fields: str) -> "Weights":
        """
        The profile with these indicators carrying no weight, renormalised.

        This is how an indicator that the pet has no data for stops counting.
        Renormalising is the whole point: simply zeroing mobility would leave the
        indicator weights summing to 0.80, and since the score starts at 100 and
        subtracts, a budget under 1.0 means every pet without mobility data
        quietly scores HIGHER than it did before the field existed. Adding an
        input must not inflate the scores of the pets who have no data for it.

        With the placeholder profiles below, dropping mobility reproduces the
        v0.2 four-indicator weights exactly - see BASE_PROFILES.
        """
        zeroed = replace(self, **{f: 0.0 for f in fields})
        return zeroed.normalised()


# PROVISIONAL placeholders pending Decision 1 of the v0.3 brief, which asks what
# weight mobility should carry relative to appetite, energy and activity. These
# are an engineering stand-in and carry no clinical claim.
#
# Mobility is given 0.20 and the remaining 0.80 is split in the SAME RATIO as
# the v0.2 four-indicator profiles (3:3:2:2 standard, 4:5:2:9 high-energy). That
# is deliberate and worth keeping whatever Decision 1 lands on: it means
# `without("mobility")` returns exactly the v0.2 weights, so a pet with no
# mobility data scores identically to v0.2 and the entire existing fixture suite
# keeps its expected scores. The alternative - picking round numbers - would have
# moved every score in the product on a placeholder nobody has signed off.
#
# Mobility gets the SAME 0.20 in both profiles, which is the answer to the
# second half of Decision 1 (does the high-energy activity bump apply to
# mobility?). Our recommendation is no: the activity bump exists because a
# Collie losing a quarter of its activity minutes means more than a Pug losing
# the same, whereas stiffness means the same thing in both. If mobility should
# vary by pet at all, the brief's own evidence points at AGE rather than breed,
# since the -2.66 effect was against osteoarthritis. Age is already available
# via PetProfile.birth_date; we have not built it, because that is Decision 1.
BASE_PROFILES = {
    "high_energy": Weights(0.16, 0.20, 0.08, 0.36, 0.20),
    "standard": Weights(0.24, 0.24, 0.16, 0.16, 0.20),
}


class VitalityScoreEngine:
    """
    Layer 1 - the 0-100 wellness trend score.

    Compares the current check-in against the pet's OWN recent baseline rather
    than using fixed deductions. Only downward deviations reduce the score.
    """

    # The first PHAIVIT score unlocks on the FOURTH completed weekly check-in.
    # This total counts the current check-in, i.e. 3 previous + current = 4.
    MIN_CHECKINS_FOR_SCORE = 4

    def __init__(
        self,
        pet: PetProfile,
        history: List[CheckInData],
        weight_trend: Optional[WeightTrendResult] = None,
    ):
        self.pet = pet
        self.history = history          # PREVIOUS check-ins only (excludes current)
        # Latest stored monthly weight signal. None -> the engine behaves
        # exactly as it did before weight existed.
        self.weight_trend = weight_trend

    def _select_weights(self, at=None, has_mobility: bool = True) -> Weights:
        """
        Pick the weighting profile for this pet.

        Breed energy level chooses the base profile. Where the pet sits against
        their breed reference then does two things: it shifts emphasis towards
        the lever that matters for them - activity for a pet carrying extra
        weight, since sustained low activity is both more consequential and the
        thing an owner can actually pull, intake for a pet who is under their
        range - and it sets how tall the weight ramp is via
        `weight_cap_multiplier`.

        Which WAY the weight is moving then amplifies the emphasis. A pet above
        their reference and still gaining, or below it and still losing, is
        moving away from their healthy range, so the lever leans further. A pet
        moving back towards the range keeps the base emphasis.

        The amplification is applied only while the reading is still fresh
        enough to mean something: a signal that has decayed to nothing must not
        go on steering which indicators matter. `at` is the current check-in
        date; passing None skips the direction step entirely, which is what
        callers that only want the base profile want.

        `has_mobility` drops the mobility share and redistributes it BEFORE any
        body-status bump is applied. The order matters: dropping it first means a
        pet with no mobility data goes through exactly the v0.2 pipeline - v0.2
        weights, then the same bump, then the same renormalisation - so the
        weighting shift behaves identically to before the field existed. Dropping
        it afterwards would leave the bumped profiles subtly different.
        """
        profile = BASE_PROFILES["high_energy" if self.pet.is_high_energy else "standard"]
        if not has_mobility:
            profile = profile.without("mobility")

        trend = self.weight_trend
        body_status = trend.body_status if trend else None
        activity_bump = BODY_STATUS_ACTIVITY_BUMP.get(body_status, 0.0)
        appetite_bump = BODY_STATUS_APPETITE_BUMP.get(body_status, 0.0)
        cap_multiplier = BODY_STATUS_WEIGHT_CAP.get(body_status, 1.0)

        if (
            at is not None
            and trend is not None
            and staleness_factor(trend, at) > 0.0
            and (
                (activity_bump and trend.direction == "gain")
                or (appetite_bump and trend.direction == "loss")
            )
        ):
            # Only ever one of the two is non-zero for a given body status, so
            # scaling both is a no-op on the other.
            activity_bump *= ADVERSE_TREND_EMPHASIS
            appetite_bump *= ADVERSE_TREND_EMPHASIS

        if not activity_bump and not appetite_bump:
            return replace(profile, weight_cap_multiplier=cap_multiplier)

        return replace(
            profile,
            activity=profile.activity + activity_bump,
            appetite=profile.appetite + appetite_bump,
            activity_drop_threshold=(
                ACTIVITY_DROP_THRESHOLD_HEAVY if activity_bump
                else profile.activity_drop_threshold
            ),
            weight_cap_multiplier=cap_multiplier,
        ).normalised()

    def calculate(self, current: CheckInData) -> VitalityScoreResult:
        # Unlock boundary (WS2): the current completed check-in is part of the
        # scoreable set, so the total is previous + 1. The first score appears at
        # 4 total (3 previous + current); fewer than that stays Building Baseline.
        total_checkins = len(self.history) + 1

        if total_checkins < self.MIN_CHECKINS_FOR_SCORE:
            return VitalityScoreResult(
                pet_id=self.pet.pet_id,
                score=None,
                band="Building Baseline",
                baseline_status="building",
                confidence="low",
                override=None,
                drivers=[f"{total_checkins} of {self.MIN_CHECKINS_FOR_SCORE} check-ins collected"],
                explanation=(
                    f"{self.pet.name} is still building a baseline. The first PHAIVIT score "
                    f"unlocks on the {self.MIN_CHECKINS_FOR_SCORE}th weekly check-in, so no "
                    f"score is shown yet. Keep checking in each week."
                ),
                trend="n/a",
            )

        # Deviation baseline is the pet's OWN recent normal from the PREVIOUS
        # check-ins (min_checkins=1: any history is enough once the gate passes).
        baseline = BaselineSummary.from_history(self.history, min_checkins=1)

        # Negative deviations from baseline (only drops reduce wellbeing).
        drop_appetite = max(0.0, baseline.avg_appetite - current.appetite_score)
        drop_energy = max(0.0, baseline.avg_energy - current.energy_score)
        drop_sleep = max(0.0, baseline.avg_sleep - current.sleep_quality_score)
        drop_activity_frac = 0.0
        if baseline.avg_activity and baseline.avg_activity > 0:
            drop_activity_frac = max(
                0.0, (baseline.avg_activity - current.activity_minutes) / baseline.avg_activity
            )

        # Mobility needs BOTH a current reading and a baseline to compare it
        # against. Missing either is no signal, not a zero: its weight is
        # redistributed across the other indicators so the pet scores exactly as
        # it did in v0.2 rather than more gently.
        # The baseline must also rest on MIN_MOBILITY_BASELINE readings, the same
        # bar the red-flag rule uses: a single previous answer is one owner's
        # impression on one week, not a normal to measure a fall against.
        # Out-of-range values read as absent - see models.scale_reading.
        current_mobility = scale_reading(current, "mobility_score")
        has_mobility = (
            current_mobility is not None
            and baseline.avg_mobility is not None
            and baseline.n_mobility >= MIN_MOBILITY_BASELINE
        )
        drop_mobility = (
            max(0.0, baseline.avg_mobility - current_mobility) if has_mobility else 0.0
        )

        # Breed-aware weights (each set sums to 1.0), shifted towards activity when
        # the pet is above their breed weight reference.
        w = self._select_weights(current.timestamp, has_mobility=has_mobility)

        score = 100.0
        drivers: List[str] = []

        score -= drop_appetite * w.appetite * DEVIATION_WEIGHT
        score -= drop_energy * w.energy * DEVIATION_WEIGHT
        score -= drop_sleep * w.sleep * DEVIATION_WEIGHT
        score -= drop_activity_frac * w.activity * DEVIATION_WEIGHT
        score -= drop_mobility * w.mobility * DEVIATION_WEIGHT

        activity_dropped = drop_activity_frac >= w.activity_drop_threshold

        # Weight change from the monthly weight subsystem - loss or gain, on the
        # same ramp, so a move of the same size costs the same either way.
        # Carried forward between weigh-ins and decayed once stale, so the score
        # stays steady rather than spiking on whichever week the weight happened
        # to be logged.
        w_penalty = weight_penalty(
            self.weight_trend,
            current.timestamp,
            cap=MAX_WEIGHT_PENALTY * w.weight_cap_multiplier,
        )
        score -= w_penalty

        # Rotating emotional and social inputs (v0.3 Phase 3). Like weight, a
        # capped term OUTSIDE the 1.0 indicator budget, carried forward between
        # askings and faded once overdue - see rotation.py. Zero for any field
        # with fewer than MIN_ROTATING_READINGS earlier readings, so a pet with
        # no rotating data scores exactly as before.
        #
        # Deliberately NOT in the compound-decline tally below: a reading can be
        # weeks old, and letting it complete a "several indicators declining
        # together" pair would make a month-old answer cost a weekly-sized 12
        # points. Whether it should corroborate at reduced strength is Decision 3.
        r_penalty, rotating_drivers = rotating_penalty(self.history, current)
        score -= r_penalty

        if drop_appetite >= 1:
            drivers.append("appetite below usual")
        if drop_energy >= 1:
            drivers.append("energy below usual")
        if drop_sleep >= 1:
            drivers.append("sleep quality below usual")
        if activity_dropped:
            drivers.append("activity below usual")
        if drop_mobility >= 1:
            # Worded as how they are moving, not how much. "activity below usual"
            # on a dog doing its usual hour but limping would be wrong, and the
            # separation between the two is the point of the whole indicator.
            drivers.append("moving less easily than usual")
        if w_penalty > 0:
            # Name the direction. "weight below usual" on a pet who has gained
            # would be worse than saying nothing at all.
            gained = self.weight_trend is not None and self.weight_trend.direction == "gain"
            drivers.append("weight above usual" if gained else "weight below usual")
        drivers.extend(rotating_drivers)

        # Weight data quality. Neither of these is a wellbeing judgement - they
        # tell the owner what the score could not see, rather than passing
        # silently on an entry we rejected or a reading that has aged out.
        weight_quality = signal_quality(self.weight_trend, current.timestamp)
        if weight_quality == "unreliable":
            drivers.append(WEIGHT_RECHECK_DRIVER)
        elif weight_quality == "stale":
            drivers.append(WEIGHT_STALE_DRIVER)

        # Signal vs noise: multiple indicators declining together is more concerning
        # than a single one-day dip (section 4.3 - "multiple indicators declining together").
        #
        # Summed as a float rather than counted, because weight contributes a
        # decaying strength rather than a yes/no. The deduction is the excess
        # over one declining indicator, capped: two solid indicators give the
        # full deduction and three or more still give the same, exactly as the
        # boolean count did, while a fading weight signal now tapers instead of
        # falling off a cliff.
        # Mobility joins this tally unconditionally, unlike weight GAIN which is
        # excluded: a fall in mobility is unambiguously a decline, so it can only
        # ever corroborate the other indicators falling, never contradict them.
        declining = (
            float(drop_appetite >= 1)
            + float(drop_energy >= 1)
            + float(drop_sleep >= 1)
            + float(activity_dropped)
            + float(drop_mobility >= 1)
            + declining_strength(self.weight_trend, current.timestamp)
        )
        if declining > 1.0:
            score -= COMPOUND_DECLINE_DEDUCTION * min(1.0, declining - 1.0)
            drivers.append("several indicators declining together")

        # Provisional, non-clinical care-compliance nudge.
        if not self.pet.worming_compliant:
            score -= 8.0
            drivers.append("worming treatment overdue")

        final = int(max(0, min(100, round(score))))
        band = self._band(final)
        confidence = "high" if total_checkins >= 6 else "moderate"
        # Weight can now move the score by real points, so a recorded-but-
        # untrustworthy weight signal must not be reported at full confidence.
        # "none" (never weighed, or too few readings) is left alone: with no
        # trend the engine behaves exactly as it did before weight existed.
        if confidence == "high" and weight_quality in ("stale", "unreliable"):
            confidence = "moderate"
        # A data-quality nudge is not a driver of the score, so on its own it must
        # not read as though something moved. Keep the "nothing changed" line.
        if not any(d not in DATA_QUALITY_DRIVERS for d in drivers):
            drivers.insert(0, NO_DRIVERS)
        trend = "stable" if final >= BAND_MEDIUM else "declining vs baseline"

        return VitalityScoreResult(
            pet_id=self.pet.pet_id,
            score=final,
            band=band,
            baseline_status="established",
            confidence=confidence,
            override=None,
            drivers=drivers,
            explanation=self._explain(
                band,
                drivers,
                weight_contributed=w_penalty > 0,
                weight_quality=weight_quality,
            ),
            trend=trend,
        )

    @staticmethod
    def _band(score: int) -> str:
        if score >= BAND_BRIGHT:
            return "Bright Green"
        if score >= BAND_MEDIUM:
            return "Medium Green"
        if score >= BAND_WATCH:
            return "Watch"
        return "Action Needed"

    def _weight_note(self) -> str:
        """
        Weight is recorded monthly, so any mention of it must carry the date of
        the reading. Never let the copy imply it was measured this week.
        """
        trend = self.weight_trend
        if trend is None or trend.as_of is None:
            return ""
        return (
            f" The weight comparison uses the reading recorded on "
            f"{trend.as_of.strftime('%d %b %Y')}."
        )

    def _data_quality_note(self, weight_quality: str) -> str:
        """
        Owner-facing prompt about the weight RECORDING rather than the pet.

        Deliberately plain, and never built from WeightTrendResult.notes - those
        are internal diagnostics and must not reach owner copy.

        The stale prompt matters because the score quietly RISES as an old weight
        signal decays. Without it an owner sees an improving number and has no
        way to know it reflects an expiring reading, not a recovering pet.
        """
        if weight_quality == "unreliable":
            return (
                """
                The most recent weight entry looks unusual, so it has not been used here - please check it and re-enter it if it was a typo."""
            )
        if weight_quality == "stale":
            trend = self.weight_trend
            when = (
                f" is from {trend.as_of.strftime('%d %b %Y')}"
                if trend is not None and trend.as_of is not None
                else " is getting old"
            )
            return (
                f" The last recorded weight{when}, so it is counting for less here - "
                f"a fresh weigh-in would keep this accurate."
            )
        return ""

    def _explain(
        self,
        band: str,
        drivers: List[str],
        weight_contributed: bool = False,
        weight_quality: str = "none",
    ) -> str:
        name = self.pet.name
        # The stale note already names the reading date, so the routine "which
        # reading was used" line would just repeat it back.
        dates_the_reading = weight_contributed and weight_quality != "stale"
        note = self._weight_note() if dates_the_reading else ""
        note += self._data_quality_note(weight_quality)
        real_drivers = [d for d in drivers if d != NO_DRIVERS and d not in DATA_QUALITY_DRIVERS]

        if band in ("Bright Green", "Medium Green"):
            # A green band can still carry a driver (a weight drop, an overdue
            # worming nudge). Reassuring copy must not contradict it.
            if real_drivers:
                driver_text = ", ".join(real_drivers[:2])
                return (
                    f"{name} is still tracking well overall this week, though {driver_text} "
                    f"compared with their usual baseline. {NO_EMERGENCY_SENTENCE}"
                    f"Keep an eye on it and keep up the regular check-ins.{note}"
                )
            return (
                f"{name}'s indicators are tracking in line with their usual baseline this week. "
                f"{NO_EMERGENCY_SENTENCE}Keep up the regular check-ins.{note}"
            )
        driver_text = ", ".join(real_drivers[:2]) if real_drivers else "small changes from baseline"
        return (
            f"{name}'s score is lower this week mainly because {driver_text} compared with their "
            f"usual baseline. This is a wellbeing trend, not a diagnosis. If it continues or "
            f"worsens, veterinary advice should be considered.{note}"
        )
