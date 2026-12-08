# PawHealthAI Vitality Score Engine

## What is the Vitality Score?
The Vitality Score is a 0-100 health tracking metric designed to help pet owners understand their pet's overall well-being. It is using the 4 weeks recorded data straight from PawHealthAI app. This Scoring system would help pet owners be able to keep on track with pet physical and mental health, and Evie (AI bot) be able to use this and give recommendation and advice if a particular action is needed.

## Data 
The data as being said above capture directly from the PawHealthAI app. The data collection are divdied into different data class:

### Pet Profile
This include any personal information from the pet inclding: pet name, birth, breed, postcode, streak (keep on track weekly checkin), consistency, worming compliant, vaccination current, last visit.

### Vet Interaction Log
This is the log of the vet toward pets, mostly captured by the vet and will record all observation from the vet visited.

### Dental Health Log
Design mainly for puppy teeth check-in which to keep on track of the pet dental health.

### Toileting Log
Mainly tracking bowel habits, frquency and acute overrides, this is for the purpose of tracking on digestion system and toilet habit of the pet.

Since v0.3 the weekly toileting answer is **live in the engine**. Before v0.3 it was collected on every check-in and read by nothing: the app asked owners how often their pet was toileting, stored the answer and threw it away. It now feeds the safety net directly (see Layer 2).

### Weight Log
The pet's recorded body weight over time. Weight is **optional and monthly**, not weekly: an owner types a weight into whatever check-in they happen to weigh their pet on, and most check-ins carry none at all. Weights can also arrive from their own log — a vet visit, a bulk import — and either source feeds the same engine.

Because weight runs on a slower clock than the rest of the check-in, it gets its own handling throughout. See [How Weight Affects the Score](#how-weight-affects-the-score).

### Check-in Data
The check-in data records all the pet's health data, including vet interation log, dental health log and toileting log. This is the main data for recording and calculating vitality score for pet.

**What the weekly check-in asks (v0.3).** The engine declares the questions the check-in must put in front of the owner, and a build check fails if the engine relies on a question that is not on that list, or if a question on the list is read by nothing.

| Asked | Questions | Scale |
| --- | --- | --- |
| Every week | Appetite, energy, sleep quality | 1–5 |
| Every week | Activity | Minutes |
| Every week (new in v0.3) | **Mobility** — how easily the pet moves: stiffness, limping, reluctance on stairs | 1–5 |
| Every week | Toileting frequency, water intake | Normal / more / less |
| Every week | Warning signs: blood in stool, vomiting, diarrhoea, breathing difficulty, collapse, seizure, suspected toxin, bleeding, tick, signs of pain, unable to urinate | Yes / no |
| Every week (new in v0.3) | **No urination in 24 hours**, **straining to urinate** | Yes / no |
| One per week, rotating (new in v0.3) | **Happy**, **relaxed**, **sociable** — one of the three each week, so each is asked about once a month | 1–5 |
| Whenever the owner weighs the pet | Body weight | kg |

The list is a *declaration* of what the app must ask, not proof of what it does ask: nothing in the engine can see the app. Confirming the real question set against the app is an open Product task.

## The Three-Layer System
The Vitality Score runs on a carefully designed architecture to ensure it is both smart and safe.

### Layer 1: The Wellness Trend Engine (The "Math")
This layer tracks general, day-to-day wellness based on weekly check-ins.
* **What it tracks:** It looks at factors like activity levels, energy, appetite, sleep quality and, since v0.3, **mobility** — how *well* the pet moves, as distinct from activity, which is how *much* it moves. Two slower signals sit alongside those five: body weight, recorded monthly, and the **rotating happy / relaxed / sociable questions**, each asked about once a month. Both are handled on their own clock (see [How Weight Affects the Score](#how-weight-affects-the-score) and [The Rotating Questions](#the-rotating-questions-happy-relaxed-sociable)).
* **Smart Adjustments:** The engine is customized for the pet's breed and age. For example, high-energy breeds like Vizslas will have their activity levels weighted much more heavily than a low-energy breed. Body condition adjusts this too: for a pet carrying weight above their breed's healthy range, activity counts for more, because sustained low activity matters more for them and it is the lever an owner can actually pull. For a pet below their range, appetite counts for more instead. Mobility is deliberately **not** breed-adjusted: stiffness means the same thing in a Collie and a Pug (see [How Mobility Affects the Score](#how-mobility-affects-the-score)).
* **Signal vs. Noise:** The system knows the difference between a minor fluctuation and a real health issue. A single week of slightly reduced appetite is considered "noise" and won't severely penalize the score. However, reduced appetite combined with lower energy and a behavioral change is a "signal" that triggers a larger score drop. Weight loss and a fall in mobility both join that same tally — either one alongside another declining indicator is treated as more concerning than each on its own. The rotating questions do **not** join it: an answer can be weeks old, and letting it complete a "several indicators declining" pair would let a month-old answer cost a weekly-sized deduction.

### Layer 2: The Red Flag Engine (The "Safety Net")
This is the system's built-in safety mechanism. It handles acute or serious medical signs separately so they don't get lost in the general math.
* **Immediate Action:** If an owner logs a high-severity warning sign—such as blood in the stool or a sudden collapse in appetite combined with lethargy—this layer immediately takes over.
* **Bypassing the Math:** It completely bypasses the 0-100 scoring system and immediately places the pet into the "Action Needed" zone, prompting the owner to contact a vet.
* **Weight triggers:** Three of the safety rules come from the weight log. A **notable unintentional loss** (around 10% of body weight per four weeks) routes to urgent vet review on its own. **Weight loss alongside another sign** — reduced appetite, increased thirst, or low energy on the same check-in — is also urgent, because each of those signs normally needs to repeat before it escalates, so a first occurrence next to real weight loss would otherwise slip through. **Rapid weight gain** in an adult (8% or more per four weeks) prompts a look at portions and treats. It is the advisory half of a response the score shares: gain is deducted on the same ramp as loss, so the number moves too.
* **Urinary triggers (v0.3).** A pet with a urinary blockage can go on eating, drinking, sleeping and moving normally, so every score indicator reads normal and v0.2 called it a healthy dog: score 100, Bright Green. Because a blockage can become critical within hours, v0.3 adds rules that do not depend on the score at all:

  | Reported | Response |
  | --- | --- |
  | **No urination in 24 hours** | **Emergency** — the score is hidden and the owner is told to seek care now |
  | **Straining to urinate** | **Urgent** — checked first among the urgent rules, because it is the most time-critical |
  | Toileting **less** than usual, once | **Advisory** — the score stays, with a note to watch toileting and to seek care now if the pet is straining or not passing urine |
  | Toileting less on **repeated** check-ins | **Urgent** |
  | Toileting less **with vomiting or diarrhoea** | **Urgent** — fluid loss alongside reduced output |
  | Toileting **more** **with increased thirst** | **Urgent** — either alone has an innocent explanation; the pair does not |

  One known limit: the toileting question cannot tell urine from stool, so "toileting less" could be an hours-critical urinary problem or a much slower one. Every rule is worded to be safe under that ambiguity, and splitting the question in two is an open Product decision.
* **Mobility triggers (v0.3).** A fall of **2 or more points** from the pet's own usual mobility, or mobility at **2 or below** on repeated check-ins, routes to urgent vet review. The second rule exists because a dog that was already stiff when it joined has no better normal to fall from, and those are exactly the dogs the mobility question is for. Reported **pain** outranks the mobility rule: "signs of pain" is the more direct observation and the clearer thing to tell a vet.
* **One message per check-in.** The safety net returns a single result, so the order of the rules decides which message the owner sees when several apply. The order is deliberate and tested: emergencies first, then straining, then the other urgent signs, with every urinary rule ranked above mobility. Where a higher rule would otherwise hide a urinary warning, the urinary safety sentence is carried onto the message that is shown.

### Layer 3: Clear, Cautious Explanations
PawHealthAI ensures that pet owners are never left guessing.
* **Evie's Explanations:** Every time the Vitality Score changes, the virtual assistant, Evie, explains exactly *why* in one simple sentence. For example: "Bonnie's score improved this week because her energy and appetite both returned to her normal range".
* **Safety First:** The system avoids making medical diagnoses (like guessing a dog has diabetes). Instead, it stays cautious and focuses on explaining the observed trends and recommending professional vet advice when necessary .
* **Always dated:** Because weight is monthly, any mention of it names the day it was recorded — "the weight comparison uses the reading recorded on 26 Jun 2026" — so nothing implies the pet was weighed this week.
* **Honest about gaps:** If the latest weight fails screening, Evie says the entry looks unusual and asks for it to be re-entered, rather than quietly scoring an older reading. If the last weigh-in has aged past two months, she says it is counting for less and asks for a fresh one. Without that second prompt an owner would watch the score drift upward as an old reading expired and reasonably read it as their pet recovering.
* **No reassurance in front of an instruction (v0.3).** A green week normally ends "No emergency red flags were reported." When an advisory is attached — and the toileting advisory ends "...seek veterinary care now" — that sentence is removed. It is still technically true at advisory level, but given two contradictory sentences an owner will act on the comfortable one.
* **Named, plain-language reasons.** New in v0.3: "moving less easily than usual" for mobility — deliberately not "activity", since a dog doing its usual hour while limping is the case it exists for — and "happiness / relaxation / sociability below usual" for the rotating questions. None of them names a condition.

## How Weight Affects the Score

Weight is the one indicator recorded monthly while everything else is weekly, so it cannot be dropped into the math the same way. The rule the engine follows throughout is that **weight is a safety and context signal first, and a scoring term second** — it can lower a score, it can never raise one, and body size on its own is never a deduction. A *change* in weight does deduct, and it does so **symmetrically**: putting on 5% of body weight in a month costs exactly what taking it off costs. Working in percentages rather than kilos is what makes that fair across sizes — 5 kg off a beagle is a collapse, 5 kg off a Great Dane is a fortnight of wet weather.

### 1. Screening the reading
Before any math runs, a recorded weight is checked:

* It must be physically plausible for the species (roughly 0.5–120 kg for a dog, 0.5–15 kg for a cat). A 60 kg cat is a typo, not a pet.
* Only one reading counts per day; the last one entered wins.
* A jump of more than 25% from the previous reading is rejected — a mistyped 4.0 for 40.0 must never reach the safety rules.

A bad weight degrades to "no weight signal"; it never breaks the check-in. And if the reading that failed is the **newest** one, the owner is asked to re-check it rather than the engine silently scoring an older weight.

### 2. Finding the pet's normal
The baseline is the **median** of up to the last four readings, not the average. A median means one bad entry cannot drag the pet's normal along with it.

### 3. Measuring the change
The change is expressed as a percentage of the baseline, then normalised to a **percent-per-four-weeks rate** so readings taken at irregular intervals stay comparable. The rate is measured against the most recent previous reading that is at least two weeks old — comparing today against a weigh-in from three days ago would turn ordinary scale-to-scale variation into an apparent collapse.

| Rate of change | What it means |
| --- | --- |
| Under 2% per 4 weeks | Noise — hydration, a full bladder, a wet coat, different scales |
| 2–5%, either direction | Counts against the score, gently |
| 5% or more **lost** | Also counts as a declining indicator in the signal-vs-noise tally |
| Around 10% **lost** | The safety net takes over and routes to urgent vet review |
| 8% or more **gained** in an adult | Adds an advisory prompt on top of the deduction |

Only a *loss* joins the signal-vs-noise tally. Gain deducts, but it is not a declining
indicator — letting it in would have a gain read as corroborating a fall in appetite it
has nothing to do with.

### 4. Turning it into points
Between 2% and 10% the deduction ramps smoothly from **0 to 15 points**, in either direction. It stops at 15 because past that point the Red Flag Engine has taken over anyway, and a score is no longer what the owner needs to see. (15 is the ceiling for a pet inside their breed range; for one outside it the ceiling is higher — see "Body condition, not body size" below.)

| Change per 4 weeks | Points removed |
| --- | :---: |
| 2% or less | 0 |
| 3% | −1.88 |
| 5% | −5.63 |
| 8% | −11.25 |
| 10% or more | −15.00 (capped) |

The driver named for the owner follows the direction the pet actually moved — "weight below usual" for a loss, "weight above usual" for a gain. Telling the owner of a pet who has gained that their weight is below usual would be worse than saying nothing.

**Worked example — Scout, a 6-year-old Labrador.** Weighed on three check-ins across two months: 32.0 kg, then 30.6 kg, then 29.4 kg.

* Baseline = median of the two earlier readings = **31.3 kg**
* Change = 1.9 kg below baseline = **6.07%**, over a four-week gap = **6.07% per 4 weeks**
* That sits about halfway between the 2% floor and the 10% line, so it removes **7.6 points**
* Nothing else has moved, so **Scout scores 92 — Bright Green**, with "weight below usual" named as the reason

The score is still reassuring, which is right: a 6% loss is worth mentioning, not worth alarming anyone about. Had the same loss appeared alongside reduced appetite, the Red Flag Engine would have escalated it instead.

### 5. Monthly, and optional
Weight is recorded whenever the owner gets to it — roughly monthly, against weekly check-ins — and the score has to stay steady in between. Two rules make that work:

* **Carry-forward.** A check-in with no weight adds no new reading; the last trend keeps applying unchanged. Weighed in week 4 and then not again, Scout's score holds flat from week 5 through week 12 — the deduction does not spike on whichever week the scales came out.
* **Decay.** The deduction applies in full for eight weeks, then fades to nothing by twelve. An old reading cannot penalise a pet indefinitely.

What is carried forward is the **trend**, never the reading itself. Copying the last weight into blank weeks would look equivalent and is not: it would refill the baseline with duplicates until a genuine loss read as perfectly stable, and it would erase the one fact the decay depends on — when the pet was actually last weighed.

### 6. Body condition, not body size
Separately from the trend, the engine compares the pet against a **healthy adult weight range for their breed**, held per breed and per sex. These come from published breed standards rather than population averages, and the distinction matters: body-condition surveys of UK dogs have put 56–65% of them in the overweight range [5], so a table built from what pets *do* weigh would read a healthy dog as underweight. Overweight risk also varies sharply by breed [6], which is why the reference is held per breed rather than per species.

Being above or below that range **never deducts points**. It does two other things.

**It shifts emphasis between the four indicators:**

* **Above the range** — activity is weighted more heavily, and the drop that counts as "activity below usual" tightens from a 25% fall to 20%.
* **Below the range** — appetite is weighted more heavily, since intake rather than exercise is the lever that matters.

The four indicator weights are always rescaled back to a total of 100% afterwards, so this re-prioritises what matters for that pet rather than simply making the score harsher.

**It sets how much a weight *change* can cost.** A pet already outside their healthy range has more at stake in a weight move than one sitting comfortably inside it, so the same change costs them more: the 15-point ceiling rises to 18 for a pet above their reference, and to 19.5 for one well above or below it. Only the ceiling moves — the percentages at which the deduction starts (2% per four weeks) and tops out (10%) are the same for every pet, so nobody's red-flag thresholds shift.

That ceiling is deliberately kept separate from the four indicator weights rather than being folded in as a fifth. Those four split how much a *behavioural* change can cost; the weight ramp is added on top. Folding it in would have raised weight's importance by lowering everything else, which is a different claim from the one intended.

**Which way the weight is moving leans the emphasis further.** A pet above their range who is *still gaining*, or below it and *still losing*, is moving away from where they should be, so the indicator that is the owner's lever counts for half again as much. A pet moving back towards their range keeps the ordinary emphasis — the situation is resolving, and there is no case for leaning harder on an owner who is already fixing it. Like the deduction itself, this fades out as the reading ages: a weight that has gone stale stops steering which indicators matter.

The table only covers recognised breeds and only applies to adults; crossbreeds and growing animals return "no reference" and are scored without it. A vet-recorded body condition score (the 9-point WSAVA scale) is the proper clinical reference and should override the table wherever one exists.

### 7. When the change is the point
Three situations suppress the deduction and the alarms, because in each of them the number moving is the outcome the pet is meant to be having:

* **A recorded weight-management plan.** An owner deliberately slimming their pet should not be alerted for succeeding. Escalation is suppressed while the loss stays within a safe rate — about 8% per four weeks for a dog, 4% for a cat. Faster than that escalates anyway, plan or not.
* **A growing puppy or kitten.** Gain is expected, so the gain rules switch off entirely until the breed's adult age. The loss thresholds tighten instead, because a growing animal *losing* weight matters more, not less.
* **A pet still below their breed range, regaining.** Coming back up towards a healthy range is the problem resolving, not a new one. Deducting there would take points off a pet for getting better, and would fall hardest on the pets that had the furthest to come back. The advisory is suppressed with it — telling the owner of an underweight pet to review portions and treats would be worse advice than none, and the score and the safety net must not disagree about whether the gain is a problem.

### 8. Confidence
Weight can move the score by real points, so the engine lowers its stated confidence when the weight signal cannot be trusted — a rejected entry, or a reading that has aged past eight weeks. A pet who has simply never been weighed is left alone: with no weight at all the score behaves exactly as it did before weight existed, and claiming reduced confidence would be false precision.

> **Every threshold on this page is a provisional engineering placeholder pending veterinary review**, in line with the rest of the v0.2 engine. The percentages, the 15-point cap and the multipliers that raise it, the eight- and twelve-week decay window and the breed table are all tuning constants, not clinical findings.

## How Mobility Affects the Score

*New in v0.3.* Mobility is the strongest single finding in the research behind v0.3 [9]: in a validated dog quality-of-life survey checked against 2,813 dogs' medical records, the "mobile" domain showed the largest effect of any domain against any condition, against recorded osteoarthritis. Activity minutes cannot see it. A dog still doing its usual hour while stiff or limping looks fine on activity and shows up on mobility.

### Its share of the score
Mobility is asked every week, so it shares the same budget as the four original indicators rather than sitting on top like weight:

| Profile | Appetite | Energy | Sleep | Activity | **Mobility** |
| --- | :---: | :---: | :---: | :---: | :---: |
| Standard | 24% | 24% | 16% | 16% | **20%** |
| High-energy breed | 16% | 20% | 8% | 36% | **20%** |

The other four keep the same proportions to each other that they had in v0.2. That is deliberate: when a pet has no mobility answers, mobility's share is handed back to the other four, which gives **exactly the v0.2 weights**. A pet whose owner never answers the question scores precisely as it did before the question existed.

Mobility gets the same 20% for every breed. The extra activity weight for high-energy breeds exists because a Collie losing a quarter of its activity means more than a Pug losing the same; stiffness means the same in both. If mobility should vary by pet at all, the evidence points at **age** rather than breed. That is a vet decision and has not been built.

### When it counts
A mobility answer moves the score only when there are **at least two earlier answers** to compare it with. One earlier answer is one owner's impression on one week, not a normal. The current answer is never part of the normal it is measured against. Only a fall counts; an improvement never moves the score.

**Worked example — a dog whose usual mobility is 4/5 reports 3/5 this week.** Everything else is steady. The 1-point fall × 20% × 60 = **12 points**: the dog scores **88, Bright Green**, with "moving less easily than usual" named as the reason. A fall of 2 points would go to the safety net instead (see Layer 2).

**A trade-off to know about.** Because mobility shares the budget, answering it makes the other indicators count for slightly less. Measured: a 1-point appetite drop costs 18 points for a pet with no mobility answers (score 82), and 14 points for the same pet with steady mobility answers (score 86). The total weight is unchanged; it is spread over five indicators instead of four.

## The Rotating Questions: Happy, Relaxed, Sociable

*New in v0.3, and the most provisional part of the engine — see [What is still waiting on a vet](#what-is-still-waiting-on-a-vet).* The same research [9] found that happiness and sociability fall with age and with most chronic conditions, and PHAIVIT measured neither. Mood rarely changes overnight, so these questions are asked **one per week, in turn**, which keeps the weekly check-in short.

### The schedule

| Week of the cycle | 1 | 2 | 3 | 4 |
| --- | --- | --- | --- | --- |
| Rotating question | Happy | Relaxed | Sociable | none |

The cycle repeats every four weeks, so each question comes round about once a month. It runs off the **calendar** — weeks since the pet's first check-in — not off a count of completed check-ins. A missed week therefore cannot knock it out of step: week 14 asks week 14's question whether or not week 13 happened. A three-week cycle with no rest week is also supported, in case the vet prefers it.

### How they count

* **A slower unlock.** Each question needs **three earlier answers** — about three months — before it can affect the score. Until then it is collected but has no effect: the "Building Baseline" principle, applied to each question separately. Answers never unlock the overall score early.
* **A small, capped effect.** A fall below the pet's own usual costs **3 points per point fallen**, at most **6 points** for one question and **10 points** for all three together. For scale, a 1-point fall in a weekly indicator costs 12–18 points. A monthly signal can nudge the score; it cannot drive the band.
* **Outside the shared budget.** Like weight, these points come off on top of the five weekly indicators and do not change their weights.
* **Carried forward, then fading.** An answer keeps counting through the weeks the question is not asked, so the score does not jump back and forth. It counts in full for **5 weeks** (one cycle plus a week's grace), then fades to nothing by **9 weeks**, using the same fading curve as weight. If the owner stops answering, the score returns to normal instead of staying low on an answer from months ago.
* **No safety rules.** None of the three questions can trigger the safety net. A low answer is a score input, not an alarm.

**Worked example — Maple.** Happiness was 4/5 in weeks 1, 5 and 9 and is **2/5** in week 13. Three earlier answers unlock it, so the 2-point fall costs **6 points**: Maple scores **94, Bright Green**, with "happiness below usual" named as the reason.

## Missing or Invalid Answers

Every optional input follows one rule: **if it is missing, the engine behaves exactly as if the question did not exist.** A missing answer is never treated as a bad one.

That covers answers that are present but not usable. Mobility and the rotating questions are optional, so an app may send a placeholder such as 0 for a skipped question. Before a v0.3 fix, a 0 for mobility was read as a four-point fall from a usual 4, raised an urgent alert and hid the score. A mistyped 9 in an earlier week did the same from the other side: it pushed the pet's normal up so that an ordinary week read as a fall. Now any answer outside 1–5, a yes/no value or a non-number is treated as **not answered**: no effect on the score, no alert. Mobility and the rotating questions share one check for this, so they cannot disagree about what counts as an answer.

The exception is weight, which already tells the owner when an entry looks wrong. Whether rejected mobility or mood answers should do the same is an open Product question.

## The Health Zones
The score is visualized on a circular meter broken down into four color-coded zones:
* **Bright Green (85–100):** The pet is doing wonderfully. Consistently high scores may trigger community sharing prompts.
* **Medium Green (70–84):** The pet is tracking normally and maintaining standard wellness.
* **Watch Zone / Yellow (50–69):** The pet is below their usual baseline. Evie will prompt the owner to monitor closely and provide a link to book a vet visit via a directory.
* **Action Needed (Below 50):** Indicates a critical drop in wellness or a Red Flag trigger, prompting immediate vet contact.

An **advisory** (the lowest safety-net level: a tick, a single upset stomach, rapid weight gain, toileting less this week) does not change the zone. The score and zone are shown with the advisory attached, so a pet can read "Bright Green, 100" above a note that ends "seek veterinary care now". Whether an advisory should cap the zone is an open decision.

## What is still waiting on a vet

v0.3 is built so that each open decision is a change to a constant, not a redesign. Until those decisions come back, every number introduced in v0.3 is an engineering placeholder.

| Decision | Open question | Current placeholder |
| --- | --- | --- |
| **1. Mobility** | Its share of the score; whether it should vary by age; the alert thresholds | 20% for every pet; urgent on a 2-point fall or at 2/5 or below on repeated check-ins |
| **1. Mobility** | **A pet with long-term stiffness never sees a score.** A dog rated 2/5 every week gets an urgent alert every week, indefinitely, so its score and its rotating answers are never shown. The same dog rated 3/5 shows 100, Bright Green. For known, vet-managed stiffness that is noise owners learn to ignore. | Unchanged, and pinned by a test so any change is deliberate |
| **2. Weight** | Sign-off on the existing thresholds (see [How Weight Affects the Score](#how-weight-affects-the-score)) | As shipped in v0.2 |
| **3. Rotating questions** | Which single question best captures each of happy, relaxed and sociable; whether monthly is the right pace; whether they should count towards "several indicators declining together" | Placeholder questions; 4-week cycle; 3 points per point fallen, capped at 6 / 10; full effect for 5 weeks, gone by 9; not counted towards it |
| **4. Sleep** | Keep, remove or reframe | No change |
| Urinary | Whether 24 hours is right for every species and sex; whether straining should be an emergency; splitting toileting into urine and stool | 24 hours for all pets; straining is urgent; one toileting question |

---

## References

**How to read this list.** These references establish that the engine's *approach* is a recognised one and that its thresholds sit in a plausible range. They are **not** the derivation of the numbers. Every specific constant — the 0–100 scale, the band cut-offs at 85/70/50, the indicator weightings, the 15-point weight cap, the eight- and twelve-week decay window, the breed table itself, and in v0.3 the mobility share and thresholds, the urinary time window and every rotating-question constant — is an engineering placeholder pending veterinary review. Anywhere the two disagree, the literature wins and the constant should change.

### The scoring architecture

**[1]** Royal College of Physicians (2017). *National Early Warning Score (NEWS) 2: Standardising the assessment of acute-illness severity in the NHS.* Updated report of a working party. London: RCP. https://www.rcp.ac.uk/media/a4ibkkbf/news2-final-report_0_0.pdf
> *Supports:* the three-layer shape. NEWS2 aggregates weighted parameters into a single number, sorts it into banded escalation tiers, and allows a clinical trigger to override the aggregate — the same structure as Layer 1 (the math), the Health Zones (the bands) and Layer 2 (the safety net). The precedent for why an override must bypass the score rather than be folded into it.

**[2]** Reid, J., Wiseman-Orr, L. and Scott, M. (2020). Development of an early warning system for owners using a validated health-related quality of life (HRQL) instrument for companion animals and its use in a large cohort of dogs. *Journal of Small Animal Practice*. https://pmc.ncbi.nlm.nih.gov/articles/PMC7541963/
> *Supports:* Layer 1's core premise — that owner-reported behavioural domains, tracked over time against the animal's own history, carry usable early-warning signal. The VetMetrica instrument scores four domains (energy, happiness, activity, calmness) closely comparable to the check-in's appetite, energy, sleep and activity. The nearest published analogue to the Vitality Score, and the reason the score is framed as wellbeing tracking rather than diagnosis.

### Body condition

**[3]** Laflamme, D. P. (1997). Development and validation of a body condition score system for dogs. *Canine Practice*, 22(4), 10–15. *(Companion paper for cats: Laflamme, D. P. (1997). Development and validation of a body condition score system for cats: a clinical tool. Feline Practice, 25(5–6), 13–18.)*
> *Supports:* the 9-point BCS scale as the validated clinical measure of body condition, shown to be repeatable within and between scorers.

**[4]** World Small Animal Veterinary Association, Global Nutrition Committee. *WSAVA Global Nutrition Toolkit.* https://wsava.org/wp-content/uploads/2021/04/WSAVA-Global-Nutrition-Toolkit-English.pdf
> *Supports:* BCS as the international standard, with 4–5/9 ideal for dogs and 5/9 for cats. **This is the reference the breed weight table is a stand-in for.** Where an owner- or vet-recorded BCS exists it should supersede the table entirely, since BCS measures body condition directly while a weight range only infers it from frame.

**[5]** German, A. J. (2018). Dangerous trends in pet obesity. *Veterinary Record*, 182(1), 25. https://bvajournals.onlinelibrary.wiley.com/doi/10.1136/vr.k2
> *Supports:* the scale of overweight in the pet population, and the reason a breed reference must be built from breed standards rather than from what pets actually weigh.

**[6]** Pegram, C., et al. (2021). Frequency, breed predisposition and demographic risk factors for overweight status in dogs in the UK. *Journal of Small Animal Practice*, 62(7). VetCompass Programme, Royal Veterinary College. https://onlinelibrary.wiley.com/doi/10.1111/jsap.13325
> *Supports:* breed-level variation in overweight risk. **Read with care:** this measures overweight status *recorded by a vet in clinical notes* (~5.7% annual period prevalence), which is far below the 56–65% found by direct body-condition assessment [5]. The RVC describes the recorded figure as "the tip of the iceberg." The gap between the two is itself an argument for owner-side weight tracking.

### Weight change as a signal

**[7]** Freeman, L. M., Lachaud, M. P., Matthews, S., Rhodes, L. and Zollers, B. (2016). Evaluation of weight loss over time in cats with chronic kidney disease. *Journal of Veterinary Internal Medicine*, 30(5), 1661–1666. doi:10.1111/jvim.14561, PMID 27527534 https://onlinelibrary.wiley.com/doi/abs/10.1111/jvim.14561
> *Supports:* weight loss as an early-warning signal, and the rough placement of the 5% "notable" and 10% "urgent" thresholds. In a cohort of 569 cats, weight loss was detectable up to three years before CKD diagnosis, with around 10% of body weight lost in the year preceding it. Note this is a *post-hoc* sanity check on thresholds that were chosen by engineering judgement, not their source.

**[8]** Salt, C., Morris, P. J., German, A. J., et al. (2017). Growth standard charts for monitoring bodyweight in dogs of different sizes. *PLoS ONE*, 12(9), e0182064. WALTHAM Centre for Pet Nutrition. doi:10.1371/journal.pone.0182064 https://journals.plos.org/plosone/article?id=10.1371/journal.pone.0182064
> *Supports:* suppressing gain rules while a pet is still growing. Drawn from a primary-care record database holding 3.1 million purebred dogs of the selected breeds aged 10.4 weeks to 2.25 years; centile curves were constructed for 100 breed-specific models, with the clinical charts based on five size categories. **The obvious upgrade path:** the engine currently gates growth on a crude "adult from N months" cut-off per breed; these percentile curves would replace it with a real growth trajectory.

### The v0.3 input set

**[9]** Schmutz, A., Spoford, N., Burghardt, W. and De Meyer, G. (2022). Development and initial validation of a dog quality of life instrument. *Scientific Reports*, 12, 12225.
> *Supports:* the v0.3 additions. An 8-domain, 32-item owner-reported quality-of-life survey, developed by vets, veterinary nutritionists and behaviourists and validated against medical-record data for 2,813 dogs. It is the source of measuring **mobility** separately from activity: the mobile domain showed a scaled effect of −2.66 against recorded osteoarthritis, the largest effect in the study. It is also the source of the **happy, relaxed and sociable** domains, which decline with life stage and with most chronic conditions. **Read with care:** the paper validates its domains, not PHAIVIT's single-question version of them or any of PHAIVIT's weights. Choosing one question per domain is exactly Decision 3. Note too that sleep is not one of the paper's eight domains, which is why Decision 4 exists.

### Known citation gaps

Two parts of the engine are **not** covered by anything above, and should not be presented as though they are:

* **The breed weight table.** No open, normative, per-breed healthy-weight dataset exists. The 19 entries are assembled from published breed standards and are the weakest-sourced component of the system. Reference [4] is the intended replacement wherever a BCS is available.
* **The non-diagnostic constraint.** The engine's most important safety property — that it never names a disease — currently rests on product judgement rather than a cited standard. Veterinary telehealth and VCPR guidance (AVMA, RCVS) is the likely place to look, and this should be resolved before any external publication. 