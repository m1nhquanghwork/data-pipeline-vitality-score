PawHealthAI - Vitality Score Engine v0.3 (Phase 2)

**Report on brief item 1: mobility as a fixed weekly input**
Status: *Provisional - not clinically validated. Every mobility weight and threshold is a placeholder pending Decision 1. Phase 3 not started (blocked on Decision 3).*

> **Update, 9 Dec 2026:** Phase 3 has since been built provisionally, ahead of Decision 3, and combined with this phase. See `vitality_score_engine_v0_3_phase3_report.md`. Two things there affect this report: Phase 3 reuses `scale_reading` from §4.1 as planned in §5, and §6.4 (pets with long-term low mobility never see a score) now also hides their rotating answers.
Owner: Minh · Reviewer: PawHealthAI Product & Engineering Lead

---

## 1. Summary

Phase 2 adds **mobility** (how *well* the pet moves, 1-5) as a fifth weekly
indicator, separate from `activity_minutes` (how *much* it moves). This is the
brief's item 1, backed by the strongest single finding in Schmutz et al. (2022):
a scaled effect of −2.66 for the `mobile` domain against recorded osteoarthritis.

| Brief item | Status |
|------------|--------|
| 1. Mobility as a fixed weekly input | **Shipped, behind provisional numbers.** §2-4. The structure is final; every number is Decision 1's. |
| 2. Body weight | Already shipped in v0.2 - see the Phase 1 report §5. Unchanged. |
| 3. Happy / relaxed / sociable on rotation | **Not started - blocked on Decision 3**, as planned. Phase 2 did build the None-safe baseline path it will need (§5). |
| 4. Sleep review | No code change, as requested. |
| Your urination note | Shipped in Phase 1. Phase 2 keeps every urinary rule ranked above mobility (§3.2). |

Test suite: **160 tests** (124 after Phase 1), **40 JSON fixtures** (36 after
Phase 1), all passing. **No pre-existing fixture was modified, and no expected
score moved.** The plan expected seven pinned fixture scores to need
recomputing; the design in §2.2 made that unnecessary.

## 2. Scoring

### 2.1 Mobility joins the 1.0 budget

Mobility is a behavioural daytime indicator like the other four, so it shares
their budget rather than sitting outside it as weight's capped penalty does.
`Weights.normalised()` previously named the four fields by hand. It now iterates
`INDICATOR_FIELDS`, so the next indicator is a one-line change (action P2.3).

### 2.2 The placeholder split reproduces v0.2 exactly

| Profile | appetite | energy | sleep | activity | **mobility** |
|---------|---------:|-------:|------:|---------:|-------------:|
| standard | 0.24 | 0.24 | 0.16 | 0.16 | **0.20** |
| high_energy | 0.16 | 0.20 | 0.08 | 0.36 | **0.20** |

Mobility takes 0.20 and the other four keep **their v0.2 ratios** (3:3:2:2 and
4:5:2:9) inside the remaining 0.80. The consequence is the important part:
`Weights.without("mobility")` returns exactly the v0.2 weights. When a pet has
no usable mobility signal, its share is redistributed before any body-status
adjustment, so **that pet goes through the v0.2 pipeline unchanged and gets the
v0.2 score.** This is why no fixture moved. The plan's suggested round numbers
(0.25/0.25/0.15/0.15) would have moved every score in the product on a
placeholder nobody has signed off.

Whatever Decision 1 settles on, we recommend keeping this property: pick
mobility's share, then scale the other four in proportion.

### 2.3 When mobility counts

Mobility moves the score only when the current check-in has a reading **and**
the pet has at least **2 previous readings** to compare against
(`MIN_MOBILITY_BASELINE`). A single previous answer is one owner's impression
from one week, not a normal. The current reading is never part of its own
baseline. A 1-point fall costs 0.20 × 60 = **12 points** and adds the driver
*"moving less easily than usual"*. That wording is deliberately not "activity":
a dog doing its usual hour while limping is the case this indicator exists for.
A fall also counts towards the "several indicators declining together"
deduction. An improvement never moves the score.

### 2.4 A property to sign off knowingly

Because mobility shares the budget, **answering the mobility question makes
the other four indicators cheaper.** Measured: a 1-point appetite drop costs
**18 points** for a pet without mobility data (score 82) and **14 points** for
the same pet with stable mobility answers (score 86). The total weight is
unchanged; it is just spread over five indicators instead of four. This follows
directly from joining the budget, and we think it is correct. It is still a
trade-off Decision 1 should accept explicitly, not discover later.

## 3. Red flags

### 3.1 Two routes to urgent

| Trigger | Rule | Constant |
|---------|------|----------|
| `mobility_decline` | Current reading at least **2 points** below the mean of previous readings, with ≥2 previous readings | `MOBILITY_DROP_URGENT = 2.0`, `MIN_MOBILITY_BASELINE = 2` |
| `persistent_low_mobility` | Current reading **≤ 2**, and at least one of the last 3 check-ins also ≤ 2 | `MOBILITY_LOW = 2` |

The second route matters more than it looks. A rule based only on the
baseline cannot see a dog that was already stiff when it joined, because its
baseline is already low. Those are exactly the osteoarthritic dogs the −2.66
effect describes.

### 3.2 Precedence

Rule order decides what gets suppressed, not just what is shown first (Phase 1
report §4.1). So the ranking is deliberate and pinned by tests:

* **Emergency signs** and **reported pain** outrank mobility (action P2.7).
  Reported pain is the more direct observation and a clearer thing to tell a
  vet. Mobility is there for the owner who has not recognised what they are
  seeing as pain.
* **Every Phase 1 urinary rule** (no urination, straining, repeated reduced
  toileting, reduced toileting with GI signs, thirst with increased toileting)
  outranks mobility.
* Mobility (urgent) outranks the **single-week reduced-toileting** monitor.
  That would have dropped the urinary safety sentence, so when toileting is
  reduced the mobility message now carries `URINARY_SAFETY_NOTE`. The sentence
  is held once, so the two copies cannot drift.

## 4. A bug found reviewing Phase 2, fixed

### 4.1 A skipped question read as a collapse in mobility

Mobility is the only **optional** 1-5 indicator. The four original indicators
are required, so they have no "not answered" value that could be mistaken for a
reading. An optional field invites one. Nothing range-checked `mobility_score`,
and measured against the Phase 2 commit:

| Input | Result before | Result after |
|-------|---------------|--------------|
| Baseline 4, current **0** (a "skipped" sentinel) | **Action Needed**, urgent `mobility_decline`, score withheld | 100, Bright Green, no flag |
| History `[9, 9, 4, 4]` (a typo), current 4 | **Action Needed**, urgent `mobility_decline` | 100, Bright Green, no flag |
| Baseline 4, current 9 | 100 (by luck: a rise is ignored) | 100 |

Both failures break the plan's §8 invariant: *a new input must be inert when
absent.* The fix is `models.scale_reading(checkin, field)`. A value outside
1-5, a boolean (`True` is an int in Python) or a non-number reads as `None`.
The baseline, the red-flag rule and the score all read mobility through it, so
they cannot disagree about what counts. Five tests pin this. One of them checks
that a genuine fall is still caught when bad entries sit around it.

The reader takes the field **by name** for two reasons. First, the engine still
names `mobility_score` where it reads it, which is what the Phase 1
silent-emergency guard (`test_every_prompted_field_is_read_by_the_engine`)
searches for. A per-field wrapper hid the name and turned that guard red.
Second, the rotating 1-5 inputs in Phase 3 are optional too, so they will need
the same reader.

**Not built:** an owner-facing driver for a rejected mobility entry, like
weight's *"re-check this entry"*. An out-of-range mobility value is currently
dropped without telling the owner. That matches every other optional signal
except weight. Say if Product wants it surfaced.

## 5. Groundwork for Phase 3

The plan's P3.3, making `BaselineSummary.from_history` None-safe, was a
precondition for mobility too, so it has landed early. `_mean_where_present`
averages only recorded values, returns `None` rather than `0.0` when there are
none (0.0 would be a baseline of "terrible"), and counts readings per field
(`n_mobility`). Together with `scale_reading`, the per-field accumulation path
Phase 3 needs now exists and is tested. The plan's reason to wait still holds:
Decision 3 decides *which* three fields go through it.

## 6. What we need from the vet advisor (Decision 1)

Every value below is an engineering placeholder.

1. **Mobility's share of the budget** - currently 0.20 in both profiles.
2. **Should mobility weighting vary by pet?** We recommend **not by breed**.
   The high-energy activity bump exists because a Collie losing a quarter of its
   activity minutes means more than a Pug doing the same, whereas stiffness
   means the same in both. If it should vary at all, the brief's own evidence
   (an osteoarthritis effect) points at **age**. Age is already available from
   `PetProfile.birth_date`. We have not built it because it is a clinical call.
3. **The urgent thresholds:** a 2-point fall, ≤ 2 repeated, 2 previous
   readings.
4. **The question we would raise first: chronically stiff pets never see a
   score.** Measured: a pet rated 2 every week returns **Action Needed, urgent,
   no score, every week, indefinitely.** The same pet rated 3 returns **100,
   Bright Green.** For a dog whose stiffness is known and already managed by a
   vet, a permanent urgent alert is noise, and owners learn to ignore noise.
   `persistent_appetite_loss` has the same shape, but appetite that stays low is
   rarely a stable managed condition, whereas stiffness often is. Options, all
   small to build once chosen: monitor tier rather than urgent for persistent
   low; urgent only on the first occurrence, then monitor; or a
   "condition under veterinary management" flag on the profile, mirroring the
   managed-weight-loss plan that `weight.py` already supports.

## 7. Unchanged

The two-layer architecture, the "Building Baseline" state, the
fourth-check-in unlock, the non-diagnostic explanation guards, and the rule that
indicator weights sum to 1.0 after any renormalisation (asserted from
`INDICATOR_FIELDS`, so it cannot fall behind a new field). Pets with no
mobility data score exactly as in v0.2. The v0.4 item from the Phase 1 report,
**one red-flag result per check-in**, still stands. Mobility adds one more rule
whose detail can be lost to another rule at the same tier, though never its
tier.

## 8. Deliverables

| File | Change |
|------|--------|
| `phavit/models.py` | `mobility_score` (optional) and its entry in `OWNER_PROMPTED_FIELDS`; None-safe `_mean_where_present`; `avg_mobility` / `n_mobility`; `scale_reading` range guard |
| `phavit/scoring.py` | `INDICATOR_FIELDS`, generalised `normalised()`, `Weights.without()`, five-field placeholder profiles, mobility deviation term, driver and compound-decline tally |
| `phavit/red_flags.py` | `mobility_decline` and `persistent_low_mobility` (urgent), the three provisional constants, `URINARY_SAFETY_NOTE` carry-over |
| `test_case/test_phavit.py` | Section 19, 36 tests including Phase 1 × Phase 2 precedence and the range guard |
| `test_case/*.json` | 4 new fixtures: `Mobility_decline_urgent`, `Mobility_persistently_low`, `Mobility_stiff_but_active`, `Mobility_with_pain` |
| `test_case/README.md` | Counts and Section 19 |

## 9. Verification

```
python -m pytest test_case/test_phavit.py -q     ->  160 passed
python test_case/test_phavit.py                  ->  160/160 passed
```

Each piece of mobility logic was mutation-tested. The change was applied to a
scratch copy and the suite re-run, against an unmutated control at zero
failures.

| Mutation | Tests that fail |
|----------|-----------------|
| Mobility's weight not redistributed when the pet has no mobility data | 5 |
| Persistent-low route removed | 3 |
| Range guard removed (the §4.1 bug) | 3 |
| *"moving less easily than usual"* driver removed | 3 |
| Urinary safety note not carried onto the mobility flag | 2 |
| Mobility left out of the compound-decline tally | 1 |
| Scoring ignores `MIN_MOBILITY_BASELINE` | 1 |
| Fall rule ignores `MIN_MOBILITY_BASELINE` | 1 |

The single-test rows are each pinned by a test written specifically for that
behaviour. They are thin coverage, not missing coverage.
