PawHealthAI - Vitality Score Engine v0.3 (Phase 3, and Phases 1-3 combined)

**Report on brief item 3 (rotating happy / relaxed / sociable inputs), and on combining all three v0.3 phases**
Status: *Provisional - not clinically validated. Phase 3 was built AHEAD of Decision 3, on request; the plan recommended waiting. Every Phase 3 field name and constant is a placeholder.*
Owner: Minh · Reviewer: PawHealthAI Product & Engineering Lead

---

## 1. Summary

| Brief item | Status |
|------------|--------|
| 1. Mobility as a fixed weekly input | Shipped in Phase 2 (see the Phase 2 report). Numbers pending Decision 1. |
| 2. Body weight | Shipped in v0.2. Pending sign-off (Decision 2). |
| 3. Happy / relaxed / sociable on rotation | **Built provisionally.** §2-4. The structure is complete; which question to ask for each domain, and every number, is Decision 3. |
| 4. Sleep review | No code change, as requested. |
| Your urination note | Shipped in Phase 1. |

Phase 3 was built and tested **on its own first** (branch `v0.3-phase3`, cut from
v0.2 with no Phase 1 or 2 code), then **merged with Phases 1 and 2** (branch
`v0.3-combined`), and checked for anything incompatible.

| | Tests | JSON scenarios | Result |
|---|---:|---:|---|
| v0.2 baseline | 107 | 31 | all pass |
| Phase 3 alone, on v0.2 | 135 | 36 | all pass; 10/10 mutations caught |
| Phases 1 + 2 (before the merge) | 160 | 40 | all pass |
| **Phases 1 + 2 + 3 combined** | **196** | **45** | **all pass; every Phase 2 and Phase 3 mutation still caught** |

The merge found **three incompatibilities**, all fixed (§5). None of them made
a test fail. All three only showed up when the merged code was read for
meaning, which is why that review was done rather than trusting a green suite.

## 2. What Phase 3 adds

### 2.1 The inputs

`happy_score`, `relaxed_score` and `sociable_score` on `CheckInData`, each an
optional 1-5 rating that defaults to `None`. None means *not asked this week*,
never *scored badly*. **The names are placeholders.** Decision 3 asks which
single question best captures each domain. The engine treats the three
identically, so renaming them changes `rotation.ROTATING_FIELDS` and three lines
of `models.py`, nothing else.

### 2.2 The scheduler (plan action P3.2)

`rotation.py`. The brief asks for "one per week on a rotating schedule, so that
over a month all three are covered", via "a fixed 3 to 4 week cycle".

| Week of cycle | 0 | 1 | 2 | 3 |
|---|---|---|---|---|
| Question (`ROTATION_CYCLE_WEEKS = 4`) | happy | relaxed | sociable | none (rest week) |

Each question is asked monthly. The plan's §4.2 wrote `% 3`, which conflicts with
its own "absent three check-ins in four" and "3 values ≈ 3 months". Four weeks
satisfies both and matches the brief's "roughly monthly". A 3-week cycle with no
rest week is supported and tested, in case Decision 3 prefers it.

The scheduler is **stateless**. The question is worked out from *calendar weeks
since the first check-in*, not from a counter stored on the profile and not
from the number of check-ins completed. It can be replayed from history,
needs no migration, and a missed week cannot shift the cycle. The app
calls `question_due(previous_checkins, at)`.

### 2.3 How the inputs count (P3.3 - P3.6)

| Rule | Constant | Why |
|---|---|---|
| Baseline per field, over earlier valid readings only; the current reading is never in its own baseline | - | Rotating fields are absent ~3 weeks in 4, so the weekly mean-over-every-check-in cannot hold them |
| A field moves the score only after **3 earlier readings** (~3 months) | `MIN_ROTATING_READINGS = 3` | The "Building Baseline" principle applied to each field. Collected and shown before that, but no effect |
| **3 points** per point fallen | `ROTATING_POINTS_PER_UNIT = 3.0` | A weekly 1-point fall costs 12-18. A monthly signal costs at most a quarter of that |
| Capped at **6** per field and **10** in total | `ROTATING_FIELD_CAP`, `MAX_ROTATING_PENALTY` | Can tip a borderline band, never drive one |
| **Outside** the 1.0 indicator budget | - | Like weight: re-splitting the budget for a monthly signal would let it swing a weekly score |
| Latest reading **carried forward**; full effect to **5 weeks**, fading to 0 at **9** | `ROTATING_FRESH_WEEKS`, `ROTATING_STALE_WEEKS` (derived from the cycle) | No jump back and forth between askings; an abandoned question stops counting |
| **Not** in the "several indicators declining together" tally | - | A reading can be weeks old; letting it complete a pair would make a month-old answer cost a weekly-sized 12 points |
| **No red-flag rule** | - | The plan specifies none. A low answer is a score input, not an alarm |

Drivers: *"happiness below usual"*, *"relaxation below usual"*, *"sociability below
usual"*. These are named only when a field is unlocked, has fallen by at least a
point, and still carries weight, so a fully faded reading is never reported as a
reason.

### 2.4 Shared decay (P3.6)

The plan said to lift weight's staleness curve into a shared module "if the shape
generalises cleanly", and it did. `cadence.linear_decay(age, fresh, stale)` is now
used by both, and `weight.staleness_factor` calls it. A test pins weight's
numbers at 0, 8, 10 and 12 weeks, so moving the code changed no weight result.
Phases 1 and 2 never touched `weight.py`, so this caused no merge conflict.

## 3. Phase 3 tested on its own

Built on `main` (v0.2) so that "individually" meant exactly that: no urinary
rules, no mobility, nothing from Phases 1-2.

* **All 107 v0.2 tests pass unchanged**, so a pet with no rotating data scores
  exactly as in v0.2.
* **Section 20, 28 tests:** the scheduler (order, rest week, 3-week cycle,
  check-in day within the week, a missed week, first check-in, unordered
  history); the shared decay curve; the unlock at 0, 1, 2 and 3 earlier readings;
  baseline excluding the current reading; out-of-range answers as no signal;
  per-field and total caps; monthly costing less than weekly; outside the budget;
  out of the compound tally; improvements ignored; carry-forward; replacement by
  the next reading; partial and full fade; the safety net untouched.
* **5 JSON scenarios (P3.7)**, each with its expected outcome worked out by hand
  before running:

| Scenario | Expected |
|---|---|
| `Rotating_happiness_dip` - 3 months; happiness 4, 4, 4 then 2 | 94, Bright Green, "happiness below usual" |
| `Rotating_missed_week` - week 13 skipped; week 14 still asks sociability, 4 → 3 | 97 |
| `Rotating_below_unlock` - happiness 1/5 on only its third asking | 100 (not yet unlocked) |
| `Rotating_all_stale` - all three fell to 1, then were not answered for 10 weeks | 100 (all faded) |
| `Rotating_building_baseline` - rotating answers on a third check-in | Building Baseline |

**Mutation testing, Phase 3 alone** (each change applied to a scratch copy;
control at zero failures):

| Mutation | Tests that fail |
|---|---:|
| Current reading folded into its own baseline | 8 |
| Rotating penalty not applied to the score | 6 |
| No carry-forward | 3 |
| No staleness decay | 3 |
| Rotating drivers not shown | 3 |
| Unlock rule removed | 2 |
| Per-field cap removed | 1 |
| Total cap removed | 1 |
| Range guard removed | 1 |
| Scheduler counts check-ins instead of calendar weeks | 1 |

## 4. The merge

`v0.3-phase3` merged into the Phase 1 + 2 branch. The textual conflicts were
trivial: two new imports on the same line of `scoring.py`, and the README's
counts and section table. `models.py` and the test file merged without conflict.
The merged suite passed **188/188** straight away.

That number was not taken as the answer. Each phase's tests were written before
the others existed, so a passing merged suite shows that no phase broke another
phase's *expectations*. It does not show that the phases make sense together.
The merged code was therefore read for meaning, and three real problems turned
up.

## 5. Three incompatibilities found, all fixed

### 5.1 Phase 1's dead-field guard could not see Phase 3

This is the important one. Phase 1 added a structural guard,
`test_every_prompted_field_is_read_by_the_engine`, because `toileting_status`
had shipped as a question the app asked and the engine never read. It checks
that every field in `OWNER_PROMPTED_FIELDS` is read somewhere in the engine.

Measured on the merged code:

| Field | Declared as asked of the owner? | Visible to the guard? |
|---|---|---|
| `happy_score` | No | No |
| `relaxed_score` | No | No |
| `sociable_score` | No | No |

There were two separate gaps. The rotating questions *are* put in front of the
owner but were not declared. And the guard searched a hard-coded list of four
files, so Phase 3's new `rotation.py` was outside it. Declaring the fields
correctly would have turned the guard red even though they *are* read. The
outcome: if Phase 3 were later disconnected from the score, the guard built
for exactly that failure would have stayed green.

**Fix:** the three fields are declared, with a note that they are asked on
rotation. The guard now finds the engine modules itself instead of using a
fixed list, so no future module can fall outside it. `models.py`, which
declares every field, and `__init__.py`, which only re-exports, are excluded.
A new test keeps `ROTATING_FIELDS` and the declared set matched.

**What the guard still cannot do:** it checks that a field's name appears in
engine code, not that the code is actually called. Disconnecting
`rotating_penalty` from the score would leave the name visible in `rotation.py`.
That case is caught by behavioural tests instead (8 fail on the combined code).

### 5.2 Two copies of the same range check

Phase 2's fix added `models.scale_reading`, which treats a mobility answer
outside 1-5 as not answered. Phase 3, built without Phase 2, had to write its
own check, `rotation._reading`. The two were identical, so nothing was wrong
yet. Two copies of a safety check drift, though, and mobility and mood answers
would then disagree about what counts. `rotation._reading` now uses
`scale_reading`, and a cross-phase test checks that both give the same verdict
on eleven values: valid, out of range, yes/no, text and empty.

### 5.3 A Phase 2 test silently stopped testing what it said

A Phase 2 test asserted that reading *"a field the check-in does not have at
all"* returns None, and used `happy_score` as that field. After the merge
`happy_score` exists. The test still passed, because the field defaults to
None, but it was no longer testing what its comment said. It now uses a field
that is checked not to exist.

## 6. Cross-phase tests (Section 21)

Eight tests that run all three phases on the same pet. None of the per-phase
sections could test these combinations.

| Test | Finding |
|---|---|
| Rotating fields are declared as asked | §5.1, held in place |
| Mobility and rotating fields agree on what counts as an answer | §5.2, held in place |
| Mobility and rotating penalties are independent | Mobility re-splits the budget and rotating sits outside it, so together they simply add: 88 for mobility alone, 85 with a 1-point happiness fall too |
| A rotating fall does not complete a compound pair with mobility | ...while mobility + appetite still does |
| An urgent mobility flag still withholds the score with rotating data present | |
| A urinary emergency overrides mobility and rotating falls | |
| Monitor advisory + rotating fall | The rotating points and driver survive Phase 1's rewrite of the explanation, the reassuring sentence is still removed, and the urinary safety note is still present |
| Chronic low mobility hides the rotating signal | See §7 |

**Mutation testing on the combined code:** every Phase 2 and Phase 3 mutation is
still caught, most by more tests than before. For example, removing the shared
range check now fails 4 tests, covering mobility and the rotating fields
together. Phase 3's own range-check mutation no longer applies, because that
check now lives in the shared reader (§5.2).

## 7. One interaction for the vet advisor

**A pet with long-term stiffness collects mood answers that it can never
show.** The Phase 2 report (§6.4) raised that a pet rated 2/5 for mobility every
week gets an urgent alert every week, so the score is withheld indefinitely.
Phase 3 makes that worse: its happiness, relaxation and sociability answers
are collected but can never reach the owner, because they only show through
the score. Older, stiffer dogs are also the group in which the research behind
v0.3 found those domains falling. `test_chronic_low_mobility_hides_the_rotating_signal`
records the current behaviour so that any change to it is deliberate. Its
docstring says plainly that it records this behaviour rather than endorsing it.

## 8. What we need, and from whom

**From the vet advisor (Decision 3):**

1. Which single question best captures each of happy, relaxed and sociable?
2. Is monthly (4-week cycle, one rest week) the right pace, or should it be a
   3-week cycle with no rest week?
3. Is 3 earlier readings (~3 months) the right unlock, and are 3 points per
   point fallen, capped at 6 per field and 10 in total, the right size?
4. Should a fall in a rotating field count towards "several indicators declining
   together", perhaps at reduced strength while it fades?

**From Decision 1, now more pressing (§7):** what should happen for pets with
long-term, managed low mobility.

**From Product:** an out-of-range mobility or rotating answer is currently
ignored without telling the owner. Weight's *"re-check this entry"* is the
precedent if it should be shown.

## 9. Unchanged

The two-layer architecture, Building Baseline and the fourth-check-in unlock,
the non-diagnostic guards, and the rule that indicator weights sum to 1.0. A pet
with no rotating data scores exactly as it did before Phase 3. A pet with no
mobility data either scores exactly as in v0.2. The v0.4 item from the Phase 1
report, one red-flag result per check-in, still stands.

## 10. Deliverables

| File | Change |
|------|--------|
| `phavit/rotation.py` | **New.** Scheduler, `question_due`, per-field signal, capped penalty, provisional constants |
| `phavit/cadence.py` | **New.** `linear_decay`, shared by weight and the rotating fields |
| `phavit/models.py` | Three rotating fields; declared in `OWNER_PROMPTED_FIELDS` (§5.1) |
| `phavit/scoring.py` | Rotating penalty and drivers, outside the budget and the compound tally |
| `phavit/weight.py` | `staleness_factor` uses `linear_decay`; behaviour unchanged |
| `phavit/__init__.py` | Exports `question_due`, `ROTATING_FIELDS` |
| `test_case/test_phavit.py` | Section 20 (28 tests), Section 21 (8 cross-phase tests), the guard now finds engine modules itself, the Phase 2 test fix (§5.3), loader reads the rotating fields |
| `test_case/Rotating_*.json` | 5 scenarios |
| `test_case/README.md` | Counts and Sections 20-21 |
| `PawHealthAI_Vitality_Score.md` | Updated for all of v0.3 |

## 11. Verification

```
python -m pytest test_case/test_phavit.py -q     ->  196 passed
python test_case/test_phavit.py                  ->  196/196 passed
```

Branches: `v0.3-phase3` (Phase 3 alone, on v0.2) and `v0.3-combined` (all three
phases; pushed to origin).
