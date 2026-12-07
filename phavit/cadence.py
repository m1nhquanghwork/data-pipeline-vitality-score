"""
Shared decay for signals that are recorded less often than weekly.

Weight (monthly weigh-ins) and the rotating emotional and social inputs
(roughly monthly, v0.3 Phase 3) have the same problem: a reading is taken on one
week and has to keep meaning something on the weeks in between, but it must not
go on meaning something forever. Both answer it the same way - full effect while
fresh, then a straight-line fade to nothing - so the curve lives here once
rather than being reimplemented per signal (v0.3 action plan, P3.6).
"""


def linear_decay(age_weeks: float, fresh_weeks: float, stale_weeks: float) -> float:
    """
    How much of a reading still applies after `age_weeks`.

    1.0 up to `fresh_weeks`, fading linearly to 0.0 at `stale_weeks`, and 0.0
    from then on. A negative age (a reading dated after the check-in, which a
    clock skew between devices can produce) counts as fresh rather than being
    extrapolated past 1.0.
    """
    if age_weeks <= fresh_weeks:
        return 1.0
    if age_weeks >= stale_weeks:
        return 0.0
    return (stale_weeks - age_weeks) / (stale_weeks - fresh_weeks)
