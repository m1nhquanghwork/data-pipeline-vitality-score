from dataclasses import replace
from statistics import mean
from typing import List, Optional

from .models import CheckInData, RedFlagResult, WeightTrendResult, scale_reading
from .weight import declining_strength, staleness_factor


# Mobility escalation thresholds (v0.3). ALL PROVISIONAL - Decision 1 of the
# enhancement brief asks what weight and threshold mobility should carry, and
# none of these three numbers has veterinary sign-off.
#
# A 1-5 owner-rated scale means a 2-point fall is the difference between "fine"
# and "struggling", which is why it is the line rather than 1 (too noisy on a
# coarse scale) or 3 (only reachable from the very top of the range).
MOBILITY_DROP_URGENT = 2.0
# At or below this, mobility is low in absolute terms whatever the baseline.
MOBILITY_LOW = 2
# Previous readings needed before a baseline-relative fall is trusted. Mobility
# can be absent from any check-in, so this counts READINGS, not check-ins.
MIN_MOBILITY_BASELINE = 2


# The safety sentence carried by the reduced-toileting advisory. Held once so
# that any rule which outranks reduced toileting can carry it along: the engine
# returns a single flag, so without this the owner would lose the one line that
# tells them when a urinary change has become time-critical.
URINARY_SAFETY_NOTE = (
    "If they are straining, or not passing urine at all, seek veterinary care now."
)


# Emergency signs: any one hides the reassuring score and routes to emergency
# care. Field name on CheckInData -> safe, non-diagnostic escalation reason.
#
# Every key here MUST also appear in models.OWNER_PROMPTED_FIELDS. A sign the
# owner is never asked about cannot fire - see the note on that constant.
EMERGENCY_SIGNS = {
    "collapse": "Collapse or loss of consciousness reported",
    "breathing_difficulty": "Difficulty breathing reported",
    "seizure": "Seizure activity reported",
    "severe_bleeding": "Severe or uncontrolled bleeding reported",
    "suspected_toxin_ingestion": "Suspected ingestion of a toxic substance",
    "unable_to_urinate": "Inability to urinate reported",
    "no_urination_24h": "No urination passed in 24 hours reported",
}


class RedFlagEngine:
    """
    Layer 2 - the safety net. Three escalation tiers:
      * emergency : seek emergency care now (no reassuring score is shown)
      * urgent    : action needed / urgent vet review pathway
      * monitor   : watch band with a safe explanation
    Acute signs are NEVER reassured away by the wellbeing math.
    """

    def __init__(
        self,
        history: Optional[List[CheckInData]] = None,
        weight_trend: Optional[WeightTrendResult] = None,
    ):
        # Recent history lets us spot *repeated* signs (e.g. thirst over weeks).
        self.history = history or []
        # Latest stored monthly weight signal; None -> no weight rules apply.
        self.weight_trend = weight_trend

    def _mobility_decline(self, current: CheckInData) -> Optional[RedFlagResult]:
        """
        A mobility fall worth escalating, or None.

        Kept out of `evaluate()` because it needs a baseline, and computing one
        inside the rule chain would put the only history-derived arithmetic in
        this module in the middle of a list of boolean checks.

        Note the baseline here is the mean of PREVIOUS mobility readings only,
        matching scoring.py. The current reading is never folded into the
        baseline it is measured against.
        """
        # Read through scale_reading so an out-of-range value - a "skipped"
        # sentinel of 0, a typo of 9 - is no signal rather than a fall.
        score = scale_reading(current, "mobility_score")
        if score is None:
            return None

        previous = [
            m for m in (scale_reading(h, "mobility_score") for h in self.history)
            if m is not None
        ]

        # Path 1: a fall from the pet's own established normal.
        if len(previous) >= MIN_MOBILITY_BASELINE:
            baseline = mean(previous)
            if baseline - score >= MOBILITY_DROP_URGENT:
                return RedFlagResult(
                    True, "mobility_decline", "urgent",
                    f"Reported mobility has fallen from about {baseline:.1f} to "
                    f"{score} out of 5 compared with recent check-ins",
                    "A change of this size in how easily your pet is moving may "
                    "need veterinary review, especially if it persists.",
                    True,
                )

        # Path 2: persistently low, with no better baseline to have fallen from.
        recent = self.history[-3:]
        if score <= MOBILITY_LOW and any(
            (scale_reading(h, "mobility_score") or 5) <= MOBILITY_LOW for h in recent
        ):
            return RedFlagResult(
                True, "persistent_low_mobility", "urgent",
                "Reported mobility has stayed low across repeated check-ins",
                "Ongoing difficulty moving may need veterinary review, "
                "particularly in an older pet.",
                True,
            )

        return None

    def _weight_loss_present(self, current: CheckInData) -> bool:
        """
        A usable, unmanaged loss at or past the notable threshold, not yet fully
        stale. Delegates to weight.py so the safety net and the score agree on
        what counts as a loss rather than each keeping their own copy of the rule.
        """
        return declining_strength(self.weight_trend, current.timestamp) > 0.0

    def evaluate(self, current: CheckInData) -> RedFlagResult:
        # ---------- TIER 1: EMERGENCY ----------
        for field_name, reason in EMERGENCY_SIGNS.items():
            if getattr(current, field_name):
                return RedFlagResult(
                    triggered=True,
                    trigger=field_name,
                    severity_tier="emergency",
                    clinical_reason_for_escalation=reason,
                    recommended_user_pathway=(
                        "Seek emergency veterinary care now. Reported signs may be serious "
                        "and need urgent professional assessment."
                    ),
                    vet_validation_required=True,
                )

        recent = self.history[-3:]   # look back a few check-ins for "repeated" patterns

        low_energy = current.energy_score <= 2

        # ---------- TIER 2: URGENT ----------

        # Straining to urinate. Ranked FIRST among the urgent rules, above the
        # other acute signs, because it is the one that can become
        # time-critical within hours rather than days.
        #
        # Urgent rather than emergency because the single boolean cannot tell us
        # whether anything is being produced, and those two cases are hours
        # apart in how fast they matter. Rather than guess, the pathway hands
        # that distinction back to the owner, who can see it - the one
        # observation they do not need to have been tracking toileting to make.
        if current.straining_to_urinate:
            return RedFlagResult(
                True, "straining_to_urinate", "urgent",
                "Straining or discomfort when trying to urinate reported",
                "Straining to urinate needs prompt veterinary review. If your pet is "
                "straining repeatedly and passing little or no urine, treat it as an "
                "emergency and seek care now.",
                True,
            )

        # Blood in stool, especially alongside lethargy.
        if current.blood_in_stool:
            reason = "Blood in stool reported"
            if low_energy:
                reason += " together with low energy"
            return RedFlagResult(
                True, "blood_in_stool", "urgent", reason,
                "Reported signs may be concerning. Veterinary review is recommended soon.",
                True,
            )

        # Notable unintentional weight loss. The tier was decided by weight.py at
        # weigh-in; re-check freshness here so a long-stale reading cannot keep
        # firing an alert week after week.
        wt = self.weight_trend
        if (
            wt is not None
            and wt.tier == "urgent"
            and staleness_factor(wt, current.timestamp) > 0.0
        ):
            return RedFlagResult(
                True, "notable_weight_loss", "urgent",
                f"Recorded weight is about {abs(wt.pct_change):.0f}% lower than the "
                f"recent average - about {abs(wt.rate_per_4w):.0f}% per 4 weeks "
                f"(reading of {wt.as_of.strftime('%d %b %Y')})",
                "A drop in body weight of this size may need veterinary review, "
                "especially if it was not expected.",
                True,
            )

        # Weight loss alongside another sign on this check-in. Each of the signs
        # below needs REPETITION to escalate on its own, so a first occurrence
        # next to real weight loss would otherwise slip through entirely.
        if self._weight_loss_present(current):
            companion = None
            if current.appetite_score <= 2:
                companion = "reduced appetite"
            elif current.water_intake_status == "increased":
                companion = "increased thirst"
            elif low_energy:
                companion = "low energy"
            if companion:
                return RedFlagResult(
                    True, "weight_loss_with_signs", "urgent",
                    f"Weight loss since recent readings together with {companion}",
                    "This combination may need veterinary review, especially if it "
                    "continues.",
                    True,
                )

        # Repeated vomiting across recent check-ins.
        if current.vomiting and any(h.vomiting for h in recent):
            return RedFlagResult(
                True, "repeated_vomiting", "urgent",
                "Repeated vomiting across recent check-ins",
                "Repeated vomiting may need veterinary review, especially if it continues.",
                True,
            )

        # Reduced toileting across repeated check-ins. `toileting_status` has
        # been collected since v0.2 and read by nothing, so a pet toileting less
        # week after week scored as a completely normal pet.
        if current.toileting_status == "less_frequent" and any(
            h.toileting_status == "less_frequent" for h in recent
        ):
            return RedFlagResult(
                True, "persistent_reduced_toileting", "urgent",
                "Reduced toileting frequency across repeated check-ins",
                "A sustained drop in how often your pet is toileting may need "
                "veterinary review. If they are straining, or not passing urine at "
                "all, seek emergency care now.",
                True,
            )

        # Reduced toileting alongside vomiting or diarrhoea.
        #
        # This rule exists because ONE result is returned per check-in, so rule
        # order is not just presentation - a lower rule is silently dropped.
        # Ranking the single-occurrence reduced-toileting monitor above
        # `single_gi_upset` therefore meant a pet reported as both toileting less
        # AND vomiting produced copy identical to toileting less alone: the
        # vomiting was never mentioned to the owner at all. That is strictly
        # less than v0.2 said, on the combination that warrants the most.
        #
        # Escalating instead of reordering is the fix, because reordering only
        # moves which sign gets dropped. Fluid loss alongside reduced output is
        # also a worse picture than either sign on its own, so this follows
        # `weight_loss_with_signs` above: a combination escalates where each
        # single sign would still be waiting for repetition.
        if current.toileting_status == "less_frequent" and (
            current.vomiting or current.diarrhoea
        ):
            sign = "vomiting" if current.vomiting else "diarrhoea"
            return RedFlagResult(
                True, "reduced_toileting_with_gi_signs", "urgent",
                f"Reduced toileting frequency together with {sign}",
                "Losing fluid while toileting less than usual may need veterinary "
                "review. Make sure they can get to water, and if they are straining "
                "or not passing urine at all, seek emergency care now.",
                True,
            )

        # Toileting more AND drinking more on the same check-in. Each sign needs
        # repetition to escalate on its own, and both are easy to explain away
        # singly - hot weather, a new water bowl. Together they are a specific
        # enough pair to escalate on first appearance, the same reasoning as
        # weight loss alongside another sign above.
        if (
            current.toileting_status == "more_frequent"
            and current.water_intake_status == "increased"
        ):
            return RedFlagResult(
                True, "increased_thirst_and_toileting", "urgent",
                "Increased toileting frequency together with increased thirst",
                "Drinking and toileting more than usual together may need veterinary "
                "review, especially if it continues.",
                True,
            )

        # Increased thirst across repeated check-ins.
        if current.water_intake_status == "increased" and any(
            h.water_intake_status == "increased" for h in recent
        ):
            return RedFlagResult(
                True, "persistent_increased_thirst", "urgent",
                "Increased thirst across repeated check-ins",
                "Increased thirst may require veterinary review, especially if it persists or "
                "appears with changes in appetite, weight, urination, or energy.",
                True,
            )

        # Persistent appetite loss across repeated check-ins.
        if current.appetite_score <= 2 and any(h.appetite_score <= 2 for h in recent):
            return RedFlagResult(
                True, "persistent_appetite_loss", "urgent",
                "Persistent low appetite across repeated check-ins",
                "Ongoing reduced appetite may need veterinary review if it continues.",
                True,
            )

        # Signs of pain / painful movement.
        #
        # Deliberately ranked ABOVE the mobility rule below (brief Decision 1,
        # action P2.7). A stiff dog whose owner has also reported pain should be
        # given the pain pathway: it is the more direct observation, and
        # "reported signs of pain" is a clearer thing for a vet to be told than
        # a trend in a 1-5 scale. Mobility catches the pet whose owner has NOT
        # recognised what they are seeing as pain, which is the gap it is for.
        if current.pain_or_discomfort_signs:
            return RedFlagResult(
                True, "pain_signs", "urgent",
                "Signs of pain or discomfort reported",
                "Reported signs of pain may need veterinary review.",
                True,
            )

        # Mobility decline (v0.3). Two ways in:
        #
        #   * a fall of MOBILITY_DROP_URGENT or more from the pet's own baseline,
        #     which needs MIN_MOBILITY_BASELINE readings to compare against;
        #   * a low absolute score repeated across the look-back window, which
        #     catches a pet that was already stiff when they joined and so has no
        #     better baseline to fall from.
        #
        # The second path matters more than it looks: a baseline-relative rule
        # alone would be blind to exactly the osteoarthritic dogs the brief's
        # -2.66 effect size is about, because their baseline is already low.
        #
        # THRESHOLD AND TIER ARE PROVISIONAL - Decision 1. The drop size, the
        # repetition count and whether this is urgent or monitor are all clinical
        # calls. The structure is built so that changing them is changing the two
        # constants in this module.
        mobility_flag = self._mobility_decline(current)
        if mobility_flag is not None:
            # Mobility outranks the reduced-toileting MONITOR rule below, so a
            # pet with both would otherwise lose that rule's urinary safety note.
            # Carry it across. (Repeated reduced toileting, or reduced toileting
            # with GI signs, is urgent and ranked above this, so it is never lost.)
            if current.toileting_status == "less_frequent":
                mobility_flag = replace(
                    mobility_flag,
                    recommended_user_pathway=(
                        f"{mobility_flag.recommended_user_pathway} Toileting was also "
                        f"reported as less frequent than usual. {URINARY_SAFETY_NOTE}"
                    ),
                )
            return mobility_flag
        
        # ---------- TIER 3: MONITOR ----------

        # Reduced toileting on a single check-in. Ranked above the other monitor
        # rules deliberately: a tick and one loose stool are unpleasant, a pet
        # that has stopped toileting is the early end of something that gets
        # time-critical. If the owner only reads the first line, this is the one
        # worth spending it on.
        if current.toileting_status == "less_frequent":
            return RedFlagResult(
                True, "reduced_toileting", "monitor",
                "Reduced toileting frequency reported on a single check-in",
                "Keep an eye on how often your pet is toileting and make sure they can "
                f"get to water. {URINARY_SAFETY_NOTE}",
                True,
            )

        if current.tick_found:
            return RedFlagResult(
                True, "tick_found", "monitor",
                "Tick found",
                "Remove the tick safely and monitor the area. Seek veterinary advice if you "
                "are unsure or your pet seems unwell.",
                True,
            )

        if current.vomiting or current.diarrhoea:
            sign = "Vomiting" if current.vomiting else "Diarrhoea"
            return RedFlagResult(
                True, "single_gi_upset", "monitor",
                f"{sign} reported on a single check-in",
                "Monitor closely and ensure access to water. Seek veterinary advice if it "
                "continues beyond a day or worsens.",
                True,
            )

        # Rapid weight gain in an adult. The score deduction is applied by
        # scoring.py on the same ramp as loss; this is the advisory that goes
        # with it. Suppressed entirely while a pet is still growing.
        if (
            wt is not None
            and wt.tier == "monitor"
            and staleness_factor(wt, current.timestamp) > 0.0
        ):
            return RedFlagResult(
                True, "rapid_weight_gain", "monitor",
                f"Recorded weight is about {abs(wt.pct_change):.0f}% higher than the "
                f"recent average - about {abs(wt.rate_per_4w):.0f}% per 4 weeks "
                f"(reading of {wt.as_of.strftime('%d %b %Y')})",
                "Consider reviewing portions and treats, and seek veterinary advice "
                "if the gain was unexpected.",
                True,
            )

        # No red flags. Mild single-day dips are handled by the score's Watch band.
        return RedFlagResult(triggered=False)