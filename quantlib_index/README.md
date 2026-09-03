# quantlib_index

A searchable index of the installed QuantLib, so an agent can **look up** the
pricing engine it needs instead of being shown all 1,442 symbols up front.

Pull, not push. Advertising QuantLib's surface as tools — one MCP tool per
function, or a giant enum in the prompt — costs context on every turn and makes
selection *harder*, because "which of 5,000 functions" is a worse question than
"which of these nine engines price a Swaption". This package answers the second
question.

```
QuantLib 1.43
  1442 symbols indexed
   195 engines mapped to the instruments they price
    58 symbols with verified usage snippets
```

## Use

```python
from quantlib_index import answer, format_answer, engines_for, lookup, search

# The main entry point: a whole pricing decision, split by axis.
result = answer("price a bermudan swaption with a one factor short rate model")
result["instrument"]["name"]              # 'Swaption'
[e["name"] for e in result["engines"]]    # ['TreeSwaptionEngine', 'JamshidianSwaptionEngine', ...]
[m["name"] for m in result["models"]]     # ['HullWhite', 'Vasicek', ...]

format_answer(result)                     # the same thing as prompt-ready text

engines_for("Swaption")                   # every engine that will price one
lookup("FdHullWhiteSwaptionEngine")       # constructor signature, defaults, bindings
search("negative rates", category="PricingEngine")
```

From the shell:

```bash
python -m quantlib_index.cli "bermudan swaption hull white finite difference"
python -m quantlib_index.cli --show BachelierSwaptionEngine
python -m quantlib_index.cli --engines-for Swaption
python -m quantlib_index.cli --stats
```

## What's in it

Three sources, none of them a hand-written cheat sheet:

| Source | Gives | Authority |
|---|---|---|
| `dir(QuantLib)` + SWIG docstrings | every symbol, every constructor overload, defaults, methods, class hierarchy | exact — it *is* the installed library |
| QuantLib C++ headers | which engine attaches to which instrument | declarative (`class AnalyticEuropeanEngine : public VanillaOption::engine`) |
| QuantLib-SWIG examples & test suite | verified runnable snippets, concrete subclass pairings | working code |

The engine→instrument map is the part that matters. QuantLib's Python bindings
do not express it: `setPricingEngine()` accepts *any* engine and only raises when
`NPV()` is first called, so a mis-paired engine survives construction and every
check that doesn't actually evaluate a price. 195 of 199 engines are mapped;
each carries its `provenance`, so you can tell a fact (`cpp-header` 109,
`swig-template` 65) from a guess (`inferred-from-name` 21).

`vocabulary.py` is the only hand-maintained file. It holds two things: synonyms
bridging the agent's language to QuantLib's ("finite difference" → `Fd*`,
"negative rates" → `Bachelier`), and the cautions that produce a plausible wrong
number rather than an exception — evaluation date pinning, dual-curve
discounting, normal vs lognormal vol conventions. Those are attached to whatever
the search returns, so the agent sees them *while* choosing.

## Why lexical, not embeddings

This index is searched by identifier, and identifiers are where dense retrieval
is weakest. `FdHullWhiteSwaptionEngine`, `FdG2SwaptionEngine` and
`TreeSwaptionEngine` sit almost on top of each other in embedding space while
being three different modelling decisions, and an embedding of
`BachelierSwaptionEngine` carries no signal about negative rates.

What discriminates here is the morphology of the name, which splits cleanly:

```
FdHullWhiteSwaptionEngine  ->  fd | hull | white | swaption | engine
```

So the tokeniser splits CamelCase, the scorer weights the name far above the
prose, and the synonym table carries the domain meaning. The result is
deterministic, instant, offline, and reproducible — which the audit trail of a
model document needs anyway. No Chroma, no Ollama, no new dependencies:
stdlib only, given QuantLib.

## Rebuilding

The index describes the QuantLib that is *installed*. An index built against a
different version is worse than none — it will confidently offer a constructor
that no longer exists. `test_quantlib_index.py` fails loudly if they drift.

```bash
python -m quantlib_index.build_index          # offline, uses the shipped corpus.json
```

To refresh the harvested corpus against newer upstream sources:

```bash
git clone --depth 1 https://github.com/lballabio/QuantLib.git
git clone --depth 1 https://github.com/lballabio/QuantLib-SWIG.git
python -m quantlib_index.build_index \
    --headers QuantLib/ql --swig QuantLib-SWIG/SWIG --corpus QuantLib-SWIG/Python
```

## Wiring it into ModDoc

`ModelAgent` currently shows the LLM every engine in `pricing/engine.py`'s
catalog. That's the right pattern — select from an enumerable set, clamp the
answer — and it stays. This index widens what can be in the catalog without
widening the prompt: retrieve the handful of relevant QuantLib symbols first,
then ask the LLM to choose among those.

```python
from quantlib_index import answer, format_answer

context.api_context = format_answer(answer(context.product))
```

As a Claude Agent SDK tool (in-process, so it shares the QuantLib session rather
than serialising curves over JSON):

```python
from claude_agent_sdk import tool, create_sdk_mcp_server
from quantlib_index import answer, format_answer

@tool("search_quantlib_api",
      "Find the QuantLib instrument, pricing engine and model for a product. "
      "Returns constructor signatures, engine/instrument compatibility and "
      "verified usage snippets.",
      {"query": str})
async def search_quantlib_api(args):
    text = format_answer(answer(args["query"]))
    return {"content": [{"type": "text", "text": text}]}

server = create_sdk_mcp_server("quantlib", tools=[search_quantlib_api])
```

One tool, not five thousand.

## Limits

- Retrieval, not judgement. It narrows 1,442 symbols to five plausible engines;
  it does not know that a Bermudan exercise rules out `BlackSwaptionEngine`.
  That belongs in the engine registry's `applies_when` conditions, and the
  answer is only *verified* by cross-engine reconciliation and the static
  no-arbitrage checks — not by this index.
- 4 engines are unmapped (`MC*ForwardEuropean*`), and 21 mappings are inferred
  from the engine's name rather than read from the headers. Check `provenance`
  before relying on one.
- Snippets come from upstream examples and are illustrative, not a test suite.
  They are evidence a pairing works, not evidence it is right for your trade.
