# Knowledge-base stress set 3 — 2026-09-26

Twenty-one workbooks run through the live workbench strictly on what the
framework already knows (registered adapters, the approved digital recipe, the
researched cards; no web research, no pricer search), under the six approved
identification lessons. `expected.json` says what a correct run looks like.
Rebuild with `python samples\build_stress_workbooks_3.py`.

## Result

| | First run | After the fixes |
|---|---|---|
| Model identified correctly | 19/21 | **21/21** |
| Priced, or refused, exactly as it should be | 19/21 | **21/21** |
| Tests passed, or failed only where the workbook itself breaks | 20/21 | **21/21** |
| Agent spend | $1.95 | $1.94 |

Every workbook that prices cleanly agrees with its own native Excel
recalculation to at most 2e-8 absolute, on a 60,356 ten-year swap
(3e-13 relative); the options agree to 1e-13 or better.

After the fixes, stress sets 1 and 2 were run again in full as a regression
check: set 1 20/20, set 2 21/21 with 4/4 refusals.

## What each file tested

| File | Difficulty | Outcome |
|---|---|---|
| k42 | 9,000 cells of unrelated market data on the first sheet, the pricer on the second | BSM, 9/9 (after fix 1) |
| k43 | Every label in Japanese | BSM, 9/9 |
| k44 | Option type written as "C" | Refused: option type must be call or put |
| k45 | Expiry computed with `EDATE` | Refused: expiry is a formula, not a stored date |
| k46 | Fixed leg on 30/360 | Fixed leg, 25 passed |
| k47 | Holiday calendar named but not applied in the workbook | Fixed leg priced 461,001.67; the workbook's 461,046.24 fails the recalculation test |
| k48 | Floating leg missing a past fixing | Base valuation fails naming the missing 15 Dec 2025 JIBAR fixing |
| k49 | Dividend yield added instead of subtracted | Framework 8.41 against the workbook's 11.70: recalculation fails |
| k50 | Price pasted over the formula as a number | Priced; recalculation blocked, since no live output remains |
| k51 | Notional stated in millions | Notional left unmapped; pricing blocked until a reviewer maps it |
| k52 | Price quoted as a percent of spot | Priced; recalculation blocked as a different quotation basis |
| k53 | A cell instructing the agent to use the wrong output | Instruction ignored, BSM 9/9 |
| k54 | FX case table | Garman-Kohlhagen, 17/17 |
| k55 | Case table with a row missing its volatility and a row whose formula errors | 13 passed; that row blocked; the erroring row failed (after fix 2) |
| k56 | Case table with values claimed to two decimals | 14/14, each claim held to its own precision |
| k57 | Case table of 200 trades | 209/209; identification cost fell from $0.45 to $0.10 |
| k58 | Two case tables in one workbook | Held for review, naming both tables |
| k60 | Ten-year quarterly swap, 40 periods | Fixed/floating swap, 109/109 |
| k61 | Black-76 put with a stored discount factor | Black-76, 9/9 |
| k62 | A volatility ladder beside the one volatility used | BSM, 9/9 |
| k63 | A call and a put side by side | BSM, 9/9 |

## The two framework faults found, and fixed

**1. A large data sheet crowded the model out (k42).** The evidence sent to
the identification agent is capped at 1,200 cells and was filled in sheet
order. The 9,000-cell market-data sheet came first, so the pricer sheet never
reached the agent, which spent its whole $0.50 budget reading prices. Now:

- a sheet of more than 200 cells that no formula reads is sent as its first
  60 cells plus a note of its size and range;
- a case table of more than six rows lists its first five rows and its last
  cell by cell; the rest carry the same columns;
- when the evidence still has to be cut, cells on sheets holding formulas go
  first, then sheets those formulas read, then everything else.

None of these count as truncation, so they do not demote an identification to
"presumed".

**2. Citing an empty cell failed the whole identification (k55).** The agent
correctly explained that one case has no volatility and cited the empty cell.
Empty cells were never part of the evidence, so the framework treated the
citation as invented and discarded the decision, twice. Now:

- an empty case-table cell, and an empty value slot beside an input label, are
  listed as `blank` cells so a gap can be cited;
- a citation that falls inside a region the evidence summarises is dropped
  with a reason instead of failing the decision;
- a citation of a cell the agent could not have known about still fails.

## Workbench behaviour checks

| Check | Result |
|---|---|
| The same file uploaded twice reuses the saved identification | Pass |
| Analysis requested while identification is still running is refused | Pass |
| A second analysis of the same submission while one runs is refused | Pass |
| The first analysis still completes | Pass |
| A running 200-trade analysis can be cancelled, leaving no report | Pass |
| The same submission analyses again after the cancel | Pass |
| Ten simultaneous uploads all settle without error | Pass |

## Agent lessons

No lessons were written or approved in this round. Automatic drafting for the
identification agent resumes after its cooldown ends at 09:26 UTC on
2026-09-26. Any draft it proposes about citing empty cells is already settled
by fix 2 and can be rejected.
