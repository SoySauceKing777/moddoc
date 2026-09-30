# Knowledge-base stress set — 2026-09-25

Twenty workbooks, none naming its model, run through the live workbench
strictly on what the framework already knows: the registered adapters, the
approved digital recipe and the researched cards in the knowledge graph. No
web research and no pricer search. Each workbook hides one difficulty;
`expected.json` says what a correct run looks like. Rebuild them with
`python samples\build_stress_workbooks.py`.

## Results

| | Round 1 (no lessons) | Round 2 (5 lessons + 2 code fixes) | Round 3 (6 lessons) |
|---|---|---|---|
| Model identified correctly | 17/20 | 20/20 | **20/20** |
| Priced, or refused, exactly as it should be | 16/20 | 19/20 | **20/20** |
| Mappings the framework had to reject | 62 | 0 | **0** |
| Agent spend | $1.96 | $1.71 | $1.67 |

Every priced workbook agrees with its own native Excel recalculation to at most
5.5e-10 absolute (2.6e-14 relative, on the swap).

## What went wrong in round 1, and what fixed it

| Workbook | Error | Whose | Fix |
|---|---|---|---|
| k02 rates in percent | Agent mapped 5, 20 and 1 as decimal rate, volatility and yield — while noting they were percentages — and the framework priced a nonsense 36.99 | Agent | Lesson L004, plus a code guard: a rate above 100% or a volatility above 500% is refused as "looks like a percentage", never rescaled |
| k10 digital put | Agent picked the call-only digital recipe for a put; the Excel check caught 5.90 vs 3.62 | Agent | Lesson L005 |
| k02, k12, k14, k17 | Cells labelled "Quoted" and "Position" were not mapped, so the Excel check could not run | Agent | Lesson L001 |
| k06, k07, k21 swaps | Every leg field also proposed as a scalar input: 18, 15 and 28 rejected mappings | Agent | Lesson L002 |
| k08, k20 large trees | The agent ran out of budget ($0.50) reading 1,500 and 20,000 near-identical formula cells | Code | Repeated formula shapes are now sent once with their count, range and example cells; the 200-step tree now costs $0.13 and is fully identified |
| k06 (round 2) | Agent named the shared schedule in its explanation but did not map it | Agent | Lesson L006 |

Correct refusals (not errors): k03 volatility given only as a variance, k04
discount factor computed from a rate and no delivery date, k05 no delivery
date, k09 a spot tree with dividends (documented from the researched CRR card),
k15 CDS (documentation-only adapter; curves cannot be mapped for credit),
k16 Fama-French (documented from its researched card), k17 valuation date
stored as an Excel serial number.

## Lessons

The six identification lessons are in
`quant_model_sources/agent_lessons/identification.md`. They were approved by
"Claude (on instruction from Tafara Kanyemba)" and can be retired from the
workbench's Agent lessons tab. Of the proposer's drafts, several were rejected:
one repeated a fix already in code, one would have made the agent invent
values, one misread the fault, and one would have stopped unsupported models
from mapping the inputs the pricer search needs. The two most serious faults
left no record the proposer could see and were written by hand.
