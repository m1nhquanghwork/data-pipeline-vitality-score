PawHealthAI - Vitality Score Engine v0.3 (Phase 1)

**Response to the v0.3 Model Enhancement Brief, and report on what has shipped**
Status: *Provisional - not clinically validated. Phase 1 only; Phases 2-3 not started.*
Owner: Minh · Reviewer: PawHealthAI Product & Engineering Lead

---

## 1. Summary

The brief proposed four model changes from the Schmutz et al. (2022) 8-domain
instrument, and closed with a separate note of your own about urination
monitoring. **Phase 1 implements that closing note, not the paper-derived
items.** The reason is in §2: it was the only item that needed no veterinary
decision to be correct, and unlike the other three it was not a model
enhancement but a live safety gap in shipped code.

| Brief item | Status |
|------------|--------|
| 1. Mobility as a fixed weekly input | **Not started.** Buildable now; weighting blocked on Decision 1. See §6. |
| 2. Body weight, periodic and carried forward | **Already shipped in v0.2.** See §5 - this changes Decision 2 from an open question into a sign-off. |
| 3. Happy / relaxed / sociable on rotation | **Not started, and should not start** until Decision 3. See §6. |
| 4. Sleep review | **No code change**, as requested. One correction to the brief in §7. |
| Your closing note: urination | **Shipped.** §3-4. |

Test suite: **124 tests** (was 107), **36 JSON fixtures** (was 31), all passing.
No scoring arithmetic changed, so **no pre-existing fixture was modified** and
no expected score moved. Exactly one line of one pre-existing test was edited -
the deliberate tripwire `assert len(EMERGENCY_SIGNS) == 6`, which the plan
predicted would fail and which now reads 7. All 107 original test functions are
still present and passing.

## 2. Why your closing note went first

The note was the sharpest item in the brief, and the code confirmed it twice
over.

**`toileting_status` was a dead field.** Declared on `CheckInData` since v0.2,
populated in all 31 fixtures, and **read by no engine code at all.** Not by
`scoring.py`, not by `red_flags.py`. We were asking owners how often their pet
was toileting, storing the answer, and discarding it. It looked thoroughly
tested, because every fixture had an answer for it.

**`unable_to_urinate` could only fire if the owner volunteered it.** The
emergency sign existed and correctly suppressed the score, but it is a boolean
the owner has to tick and nothing in the check-in asked about urination. This is
your scenario exactly: the pet goes on eating, drinking, sleeping and moving
normally, so all four wellbeing indicators sit at baseline.

We verified this rather than assuming it - the v0.2 engine was reconstructed
from git and your scenario run through it:

```
score = 100   band = Bright Green   override = None
"Dexter's indicators are tracking in line with their usual baseline this week.
 No emergency red flags were reported. Keep up the regular check-ins."
```

Identical output for a pet toileting less, week after week. That is the engine
calling a time-critical emergency a normal dog, in its own words. It is now
pinned as `test_case/Emergency_no_urination_24h.json`.

## 3. What shipped

| Change | Tier | Why it is answerable by an owner who is not monitoring urination |
|--------|------|------------------------------------------------------------------|
| `no_urination_24h` | **emergency** | *"Have you seen them go today?"* is an observation, not a judgement. `unable_to_urinate` asks the owner to have watched their pet try and fail; this does not. |
| `straining_to_urinate` | **urgent** | Straining is the sign an owner notices *without* being asked to count. Urgent rather than emergency because one boolean cannot say whether urine is being produced, and those two cases are hours apart - the pathway hands that distinction back to the owner, who can see it. |
| `toileting_status` wired up | **monitor** single / **urgent** repeated | The dead field, now live. Repetition uses the same three-check-in window as every other repeated-sign rule. |
| `less_frequent` + vomiting or diarrhoea | **urgent** | Fluid loss alongside reduced output. Also fixes a bug - see §4.1. |
| `more_frequent` + increased thirst | **urgent** | Either sign alone has an innocent explanation and needs repetition; the pair is specific enough to act on first appearance, the same reasoning the engine already applies to weight loss alongside another sign. |

Two rankings are deliberate and pinned by tests: `straining_to_urinate` is
**first** among the urgent rules on time-criticality, and reduced toileting
ranks **above** tick-found among the monitors on the assumption an owner may
read only the first line.

**The structural guard.** An emergency sign the owner is never asked about is
unreachable code that passes its own tests - a test sets the field directly,
which is exactly how `unable_to_urinate` shipped looking fully covered. The
check-in's required question set is now declared in the engine as
`models.OWNER_PROMPTED_FIELDS` and asserted two ways: no emergency sign may be
absent from it, and no field in it may go unread by the engine. The second guard
fails against the v0.2 source, confirming it would have caught `toileting_status`
at the time.

**Its limitation, stated plainly.** That set is a *declaration* of what the
check-in must ask, not an observation of what it does ask - nothing in the repo
can see the app. So it catches a sign added without a question, which is the
failure mode going forward, but not a question the app never shipped.
`unable_to_urinate` is listed as prompted, so the guard is green - and your note
says owners are not in practice being asked. If that is right, **the guard is
currently green on a false premise.** Confirming the real question set is the
Product ask in §8.

## 4. Two bugs found reviewing Phase 1, both fixed

Reported because the first one is instructive about the architecture.

### 4.1 Rule order is suppression, not presentation

`RedFlagEngine.evaluate()` returns **one** result per check-in. Ranking the new
single-occurrence reduced-toileting monitor above the existing `single_gi_upset`
monitor therefore meant a pet reported as toileting less **and** vomiting
produced copy byte-identical to toileting less alone. The vomiting was never
mentioned to the owner.

That is strictly less than v0.2 said, on arguably the combination that warrants
the most. Reordering only moves which sign gets dropped, so the combination now
escalates to urgent (`reduced_toileting_with_gi_signs`) with a reason naming
both halves.

### 4.2 A reassurance in front of a care instruction

The green-band copy ends *"No emergency red flags were reported."* Monitor
advisories append after it, and the new toileting advisory ends *"...seek
veterinary care now."* The result read:

> Rex's indicators are tracking in line with their usual baseline this week.
> **No emergency red flags were reported.** Keep up the regular check-ins. Keep
> an eye on how often your pet is toileting... **If they are straining, or not
> passing urine at all, seek veterinary care now.**

Of two contradictory sentences an owner will act on the comfortable one. The
sentence is still *literally* true at monitor tier, which is why nothing flagged
it. `pipeline.py` now strips it when attaching a monitor advisory and preserves
it on clean weeks. This affected the three pre-existing monitor rules
(`tick_found`, `single_gi_upset`, `rapid_weight_gain`) too, so the fix is not
specific to the new rules.

## 5. Brief item 2 is already built

The brief asks for body weight as a periodic, carried-forward input with a
last-updated timestamp and a staleness rule, and lists weight as "Not present"
in v0.2. **The whole subsystem shipped in v0.2** - `phavit/weight.py`, 494 lines,
with its own tests - including the carry-forward pattern the brief recommends
adopting:

* a separate `WeightReading` log on its own cadence, not a weekly check-in field;
* **carry-forward** - the same stored result applies to every check-in until the
  next weigh-in, so the score does not sawtooth on whichever week the weight was
  logged;
* **last-updated timestamp** - `WeightTrendResult.as_of`;
* **staleness** - full effect to 8 weeks, fading linearly to zero at 12, so an
  old reading cannot penalise a pet indefinitely;
* owner-facing copy distinguishing *re-check this entry* from *re-weigh the pet*;
* rate normalised to %/4 weeks so irregular intervals are comparable, with
  median baselining and implausible-entry rejection.

So **Decision 2 is a sign-off on existing numbers, not an open design question.**
The constants wanting review: `NOISE_FLOOR_PCT` 2.0, `NOTABLE_LOSS_PCT` 5.0,
`URGENT_LOSS_PCT` 10.0, `MONITOR_GAIN_PCT` 8.0, `FRESH_WEEKS`/`STALE_WEEKS` 8/12,
`MANAGED_LOSS_MAX_RATE` dog 8.0 / cat 4.0, and the 19-breed
`BREED_WEIGHT_REFERENCE` table.

**One genuine gap the brief does surface.** The paper uses body condition score,
not weight. `weight.py` already documents that a WSAVA 9-point BCS should
supersede the breed table wherever an owner-reported BCS exists, and that the
table returns `no_reference` for every crossbreed. **Adding owner-reported BCS is
better-evidenced than anything in brief item 3** and we would put it forward as
a fifth proposal.

## 6. Why Phases 2 and 3 have not started

**Mobility (item 1) is buildable now but will move every score.** `Weights` is a
frozen dataclass whose four indicator weights are asserted to sum to 1.0, and
`normalised()` hardcodes the four field names. A fifth share re-splits the other
four, which changes every score the engine has produced - seven fixtures pin an
exact score, and one test asserts `46` derived directly from the appetite weight
of 0.30. We recommend mobility joins the 1.0 budget rather than bolting on
outside it, since it is a behavioural daytime indicator of the same kind and the
−2.66 effect size argues for a large share. But the re-split is Decision 1, and
building it with placeholders now means recomputing those fixture scores twice.

**Rotating inputs (item 3) should wait for Decision 3.** The hard part is not the
fields, it is the baseline: `BaselineSummary.from_history` calls
`statistics.mean` unconditionally and would raise on a `None`. Rotating inputs
are absent three weeks in four by design, so the current path cannot hold them -
this is the genuinely different baseline-building path the brief anticipated.
Building that around the wrong three items means rebuilding the accumulation
logic, not renaming a field.

## 7. Two corrections to the brief

1. **Sleep's weight is not "0.15 to 0.20".** It is **0.20** in the standard
   profile and **0.10** in the high-energy profile. Decision 4 should be framed
   against those two numbers.
2. **Weight is not "Not present" in v0.2** as the summary table states - see §5.
   Worth correcting before the table reaches the vet advisor, so a review cycle
   is not spent on a solved problem.

## 8. What we need, and from whom

**From Product:**

* Confirm, field by field, which entries in `OWNER_PROMPTED_FIELDS` the weekly
  check-in actually presents. Anything not asked should be removed, which turns
  the guard red and makes the gap visible rather than notional.
* Make the toileting question mandatory rather than optional context. The engine
  work is inert if the field keeps arriving as its `"normal"` default because the
  owner was never asked.

**From the vet advisor, on Phase 1:**

* Is **24 hours** the right threshold, and should it vary by species and sex? It
  is currently one number for every pet; male cats are the shortest fuse. Both
  fields are already on `PetProfile`, so conditioning on them is small - we have
  not, because the hours are a clinical judgement.
* Is **straining-to-urinate correctly at urgent** rather than emergency?
* Is *"have you seen them urinate today?"* the right question? It asks the owner
  to recall the absence of an event, which is a weaker observation than a
  positive one.

**The open item we would raise first.** `toileting_status` is a single field that
**cannot distinguish urination from defecation.** "Toileting less" could mean a
pet that has not urinated - hours-critical - or has not passed a stool, usually
slower and much less urgent. Every rule built on it is currently hedged to be
safe under that ambiguity. Splitting it into `urination_status` and
`defecation_status` would let the urinary rules be specific instead, and let
constipation run on its own timescale. It is an app change and wants a vet view
on separate thresholds, so we have not built it.

Also open, and pre-existing: a monitor flag still returns **score 100 /
Bright Green** with the advisory attached. `tick_found`, `single_gi_upset` and
`rapid_weight_gain` have always done this and four fixtures assert it, so we
have not changed it - but the urinary advisory makes it hardest to defend.
Should a monitor-tier flag cap the band, or is the attached advisory enough?

## 9. Unchanged, as the brief requires

The two-layer architecture (`RedFlagEngine` first, `VitalityScoreEngine`
second), the "Building Baseline" honest-uncertainty state, the fourth-check-in
unlock, and the non-diagnostic explanation guards are all untouched. Phase 1
adds rules inside the existing safety net rather than altering it, and changes
no scoring arithmetic.

One architectural limitation we are not fixing in Phase 1, for the v0.4 list:
**one result per check-in** means any two rules firing at the same tier still
discard one message. §4.1 fixed the case where ordering dropped a whole *tier*;
same-tier combinations still lose detail, though not safety. Returning a list of
flags instead touches every consumer of `RedFlagResult`, including the Pawport
display and the WS9 referral hooks.

## 10. Deliverables

| File | Change |
|------|--------|
| `phavit/models.py` | Two new urinary fields; `OWNER_PROMPTED_FIELDS` and its limitation note |
| `phavit/red_flags.py` | `no_urination_24h` emergency sign; five new rules; tier section markers |
| `phavit/pipeline.py` | Strips the reassurance when attaching a monitor advisory (§4.2) |
| `phavit/scoring.py` | `NO_EMERGENCY_SENTENCE` extracted so the copy and its removal cannot drift |
| `test_case/test_phavit.py` | Section 18, 17 new tests including the two structural guards |
| `test_case/*.json` | 5 new fixtures: `Emergency_no_urination_24h`, `Straining_to_urinate`, `Reduced_toileting_repeated`, `Reduced_toileting_with_vomiting`, `Thirst_with_increased_toileting` |
| `test_case/README.md` | Counts, Section 18, the live-`toileting_status` warning, measured mutation table |
| `Task description/PHAIVIT_v0_3_action_plan.md` | Full phased plan with per-action file references |
| `Task description/PHAIVIT_silent_emergency_audit.md` | Action P1.5: the audit, the open questions, §7 review findings |

**Note on the last two:** `Task description/` is currently in `.gitignore`, so
both documents are local-only and will not reach anyone who clones the repo -
and `phavit/models.py` carries a comment citing the audit path as where the
Product task is tracked. Either the documents should move somewhere tracked or
that comment should not cite the path.

## 11. Verification

```
python -m pytest test_case/test_phavit.py -q     ->  124 passed
python test_case/test_phavit.py                  ->  124/124 passed
```

Every new rule was mutation-tested rather than assumed covered: each change was
reverted in a scratch copy and the suite re-run, against an unmutated control at
zero failures.

| Mutation | Tests that fail |
|----------|-----------------|
| `toileting_status` unwired again - the v0.2 state | 9 |
| `no_urination_24h` removed from `EMERGENCY_SIGNS` | 5 |
| The reduced-toileting + GI escalation removed (the §4.1 bug) | 2 |
| A field added to `OWNER_PROMPTED_FIELDS` and read by nothing | 2 |
| `straining_to_urinate` demoted below `blood_in_stool` | 1 |
| The reassurance left in front of a monitor advisory (the §4.2 bug) | 1 |
