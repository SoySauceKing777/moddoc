# Wiring the live market feed into the workbench

Goal: a reviewer on a run's page can press one button to pre-fill the run's
market-data template from the free tier-C feed (`market_feed.py`), see where
every number came from, confirm it exactly as today, and have the report cite
the snapshot beside the workbook hash.

Rules that must survive unchanged: nothing is defaulted; the reviewer confirms
every value; a feed value for the wrong date, or from sources that disagree,
fills nothing and says why; derived values (cents→rand, DF from a rate, a
listed contract's IV) say so. No existing endpoint, record or test changes
behaviour. Everything below is additive.

Touches: `workflow_service.py`, `workflow_api.py`, `quant_model_view.html`,
`model_documentation.py`, `README.md`, tests. Does not touch `market_data.py`,
`market_feed.py` (already in place, 15 tests), pricing, assessment or RDF.

## 1. Service: take a snapshot and pre-fill the template

`workflow_service.py`, beside `market_data_template` / `attach_market_data`:

```
def market_data_from_feed(self, identifier, *, requested_by, mapping, valuation_date=None):
```
- `requested_by`: named reviewer (same rule as `attach_market_data`: blank → ValueError).
- `mapping`: `{case_id: {"spot": "<subject>", "discount_factor": ["ZAR", "rate_3m"]}}`.
  Only fields in `market_data.CASE_COLUMNS` are accepted; unknown case ids rejected.
- `valuation_date`: default = the run's confirmed system date; if the cases
  disagree on it, refuse ("cases carry different valuation dates").
- Steps:
  1. Derive the request from the mapping: FX pairs, equity symbols, currencies
     for rates. Call `market_feed.take_snapshot(valuation_date, ...)` with a
     `market_feed.Http()` that records `raw_log`.
  2. Store the snapshot as an immutable artifact beside screenshots:
     `{"kind": "market_feed_snapshot", "version": market_feed.VERSION,
       "sha256": snap.sha256(), "taken_at", "valuation_date", "json": snap.to_json(),
       "raw": raw_log, "requested_by", "mapping"}`.
     Append to `submission["market_feed_snapshots"]` (a list; never replaced).
  3. `template = market_data.template(sub)`; `filled, log = market_feed.fill_template(template, snap, mapping)`.
  4. Return `{"snapshot_sha256", "filled_template": base64(filled), "filename",
     "log": log, "observations": [asdict(o) for o in snap.observations], "notes": snap.notes}`.
- It does **not** call `attach_market_data`. The reviewer downloads the filled
  template, checks it, and uploads it through the existing path, with their
  name on it. (Keeps "a named reviewer attaches market data" as the one gate.)
- `_note(identifier, "market_feed", requested_by, f"Feed snapshot {sha[:12]}: {n} values, {m} refused")`
  so the run's conversation shows it.
- Network failure of every provider → still a stored snapshot (all error
  observations) and a filled template with nothing filled; the note says so.
  No exception reaches the API.
- Environment: `TWELVEDATA_API_KEY` optional; absent → Twelve Data observations
  carry the error and the other providers decide.

Link snapshot → upload: in `attach_market_data`, if the uploaded file's
`source` cells contain `feed:` tags, record on the stored market data
`"feed_snapshots": [sha256 of every snapshot on the submission whose
observations match those tags]` (match on `provider:identifier@time`). This is
what the report cites. If a tag matches no stored snapshot, add an issue:
"source cites a feed snapshot this run does not hold".

## 2. API

`workflow_api.py`, next to the two existing market-data routes:

- `POST /api/workflow/thread/<id>/market-data/from-feed`
  body `{"requested_by", "mapping", "valuation_date"?}` → the dict above.
- `GET  /api/workflow/thread/<id>/market-feed-snapshots` → list of
  `{sha256, taken_at, valuation_date, requested_by, counts}` (no raw).
- `GET  /api/workflow/thread/<id>/market-feed-snapshot/<sha256>` → full record.
- Errors: ValueError → 422 as elsewhere; unknown thread → 404.

## 3. Workbench

`quant_model_view.html`, Runs page, in the market-data step (where the
template download and upload sit):

- Button **Pre-fill from live feed**. Opens a small form: reviewer name
  (prefilled as elsewhere), valuation date (prefilled), and one row per priced
  case: case id, product, a `spot` subject box (prefilled from the case's
  instrument where obvious: `USD/ZAR` for an FX case, `NPN.JO` for a JSE
  equity), and a tick "discount factor from ZAR 3M JIBAR".
- On success: a quiet top-bar line "Snapshot a1b2c3… : 7 values filled, 2
  refused", a **Download filled template** link, and a fold listing every
  observation: field, subject, value, currency, provider, time, delayed /
  derived flags, or the refusal reason. The upload control is unchanged and
  sits right under it.
- A **Snapshots** fold on the run listing every snapshot (sha, time, who).

No auto-attach, no silent retries, no pop-ups.

## 4. Report provenance

`model_documentation.py`, where `sources` is built (the `'id':'workbook'` entry):

- If `submission["market_data"]` carries `feed_snapshots`, append one source per
  snapshot: `{'id': 'market_feed_<sha12>', 'title': 'Live market-data snapshot',
  'sha256': sha, 'kind': 'Market data', 'taken_at', 'providers': [...]}`.
- In the inputs section, each input whose template `source` carried a `feed:` tag
  prints that tag (provider, identifier, time, delayed/derived) as its provenance.
- Add to limitations when any used observation is `delayed` or `derived`:
  "Some market data came from delayed or derived free-feed quotes; see Sources."
- Reproducibility section: the snapshot sha beside the workbook sha.

## 5. README

Under the evidence workflow's step 4 (Market data): one paragraph — the feed,
the four providers, the rules, that the reviewer still attaches, and that the
snapshot is cited in the report. Under Layout: `market_feed.py` one line.

## 6. Tests (all offline; reuse `tests/test_market_feed.py` fakes)

- `tests/test_workflow_service.py`: `market_data_from_feed` on the existing
  evidence fixture with a FakeHttp — snapshot stored and immutable (second call
  appends, never replaces); filled template has values only where blank; log
  carries refusals; all-providers-down yields a snapshot of errors and no raise;
  blank `requested_by` → ValueError; unknown case id → ValueError.
- `attach_market_data` with `feed:` tags → `feed_snapshots` recorded; a tag with
  no matching snapshot → issue text present.
- `tests/test_workflow_api.py`: the three routes, 422 on bad body, 404 on bad thread.
- `tests/test_model_documentation.py`: the market-feed source appears in
  `sources`, the limitation appears when a delayed observation was used, and
  the sha appears in reproducibility.
- Full suite still green: `python -m pytest tests/`.

## 7. Acceptance run (manual, on the machine with Excel)

1. `samples\run_market_feed.bat` succeeds (Naspers in rand, IV present or an honest error).
2. Open a run with a USD/ZAR FX case; press *Pre-fill from live feed*; the filled
   template downloads; `spot` is filled with `feed:twelvedata:USD/ZAR@…` in `source`;
   upload it under a name; validation runs; the PDF's Sources lists the snapshot
   sha and the inputs table shows the feed tag.
3. Repeat with the machine offline: snapshot stored with errors, nothing filled,
   the note says why, nothing crashes.

## Order of work

1 → 6 (service + its tests) → 2 → 4 → 3 → 5 → 7. Steps 1–2 and 4 are small;
3 is the only UI work. Suggested sequencing for the running session: finish its
current test-and-amend loop first; this is a separate branch of work.
