# quantlib_index/build_index.py
#
# Assembles index.json from the installed QuantLib plus the harvested
# corpus, and is the only entry point you need to re-run.
#
#   python -m quantlib_index.build_index
#
# Regenerate it whenever the pinned QuantLib version changes. The index
# describes the library that is installed, so an index built against a
# different version is worse than no index at all: it will confidently
# offer an agent a constructor signature that no longer exists.
#
# The corpus (engine/instrument bindings and verified usage snippets,
# mined from the QuantLib C++ headers and the QuantLib-SWIG examples) is
# shipped pre-harvested as corpus.json, so the normal rebuild needs no
# network and no checkouts. To refresh it against newer upstream
# sources, clone the repositories and pass them explicitly:
#
#   git clone --depth 1 https://github.com/lballabio/QuantLib.git
#   git clone --depth 1 https://github.com/lballabio/QuantLib-SWIG.git
#   python -m quantlib_index.build_index \
#       --headers QuantLib/ql --swig QuantLib-SWIG/SWIG \
#       --corpus QuantLib-SWIG/Python
#
# To also refresh from nhaga/QuantLib-Python-Docs' human-curated
# reference (fills gaps and upgrades name-shape guesses; never overrides
# a header-derived binding - see harvest.py's module docstring):
#
#   git clone --depth 1 https://github.com/nhaga/QuantLib-Python-Docs.git
#   python -m quantlib_index.build_index --python-docs QuantLib-Python-Docs
#
# Any of --headers/--swig/--corpus/--python-docs triggers a full
# re-harvest, not an incremental one: whichever of the four you omit is
# harvested as empty for this run, not carried over from the existing
# corpus.json. Pass --python-docs together with --headers/--swig/--corpus
# in the same invocation, or you will overwrite corpus.json with a
# strictly worse version that has lost the C++-header/SWIG-example data.

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

import QuantLib as ql

from .harvest import write_corpus
from .introspect import build_symbols

HERE = Path(__file__).parent
INDEX_PATH = HERE / "index.json"
CORPUS_PATH = HERE / "corpus.json"


def load_corpus(path: Path) -> dict:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))

    return {"header_pairs": {}, "corpus_pairs": {}, "snippets": {}}


def build(corpus: dict, symbols: dict) -> dict:
    """Merge introspection with the harvested corpus into one index."""

    header_pairs = corpus.get("header_pairs", {})
    corpus_pairs = corpus.get("corpus_pairs", {})
    snippets = corpus.get("snippets", {})

    # The hand-written Python dispatchers (MCEuropeanEngine, which picks
    # between MCPREuropeanEngine and MCLDEuropeanEngine on a traits
    # string) are functions rather than classes, so introspection files
    # them under Function. They are engines to every caller, and to the
    # example code, so they are reclassified here and inherit the
    # instrument binding of the sibling they dispatch to.
    for name, symbol in symbols.items():
        if symbol.kind != "function" or not name.endswith("Engine"):
            continue

        for prefix in ("MCPR", "MCLD"):
            sibling = prefix + name[2:] if name.startswith("MC") else None

            if sibling in header_pairs:
                symbol.category = "PricingEngine"
                header_pairs.setdefault(name, dict(header_pairs[sibling]))
                break

    engine_map = {}

    for engine in (n for n, s in symbols.items() if s.category == "PricingEngine"):
        declared = header_pairs.get(engine, {})

        # Instrument classes the engine is actually used with in the
        # example corpus. These are usually concrete subclasses of the
        # declared base - DiscountingBondEngine is declared against Bond
        # and used with FixedRateBond - so both are worth keeping: the
        # first is the rule, the second is the proof.
        observed = corpus_pairs.get(engine, {})

        if not declared and not observed:
            continue

        engine_map[engine] = {
            "instrument": declared.get("instrument"),
            "provenance": declared.get("provenance", "corpus-only"),
            "observed_with": sorted(observed, key=lambda k: -observed[k]),
        }

    # Inverted view: every engine that will price a given instrument,
    # including engines declared against one of its base classes.
    instrument_engines = {}

    for engine, entry in engine_map.items():
        targets = set(entry["observed_with"])

        if entry["instrument"]:
            targets.add(entry["instrument"])

        for target in targets:
            instrument_engines.setdefault(target, []).append(engine)

            # An engine declared against Bond also prices FixedRateBond,
            # so push it down to every subclass in the bindings.
            for name, symbol in symbols.items():
                if target in symbol.bases and symbol.category == "Instrument":
                    instrument_engines.setdefault(name, []).append(engine)

    for name in instrument_engines:
        instrument_engines[name] = sorted(set(instrument_engines[name]))

    # Fold the harvested facts back onto the symbol records so a single
    # lookup answers "what can I do with this class".
    for name, symbol in symbols.items():
        symbol.examples = snippets.get(name, [])

        if name in engine_map:
            entry = engine_map[name]
            symbol.prices = sorted(
                {entry["instrument"]} - {None} | set(entry["observed_with"])
            )

        if name in instrument_engines:
            symbol.engines = instrument_engines[name]

    return {
        "quantlib_version": ql.__version__,
        "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "counts": {
            "symbols": len(symbols),
            "engines_mapped": len(engine_map),
            "instruments_with_engines": len(instrument_engines),
            "symbols_with_examples": sum(1 for s in symbols.values() if s.examples),
        },
        "engine_map": engine_map,
        "instrument_engines": instrument_engines,
        "symbols": {name: symbol.to_dict() for name, symbol in symbols.items()},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--headers", help="path to a QuantLib checkout's ql/ directory")
    parser.add_argument("--swig", help="path to a QuantLib-SWIG checkout's SWIG/ directory")
    parser.add_argument("--corpus", nargs="*", help="directories of QuantLib Python examples")
    parser.add_argument("--python-docs", help="path to a local clone of nhaga/QuantLib-Python-Docs")
    parser.add_argument("--out", default=str(INDEX_PATH))
    args = parser.parse_args()

    symbols = build_symbols(ql)

    if args.headers or args.corpus or args.python_docs:
        engines = {n for n, s in symbols.items() if s.category == "PricingEngine"}
        instruments = {n for n, s in symbols.items() if s.category == "Instrument"}

        corpus = write_corpus(
            args.headers, args.swig, args.corpus, args.python_docs, engines, instruments, CORPUS_PATH
        )
        print(f"harvested corpus -> {CORPUS_PATH}")
    else:
        corpus = load_corpus(CORPUS_PATH)

    index = build(corpus, symbols)

    out = Path(args.out)
    out.write_text(json.dumps(index, separators=(",", ":")), encoding="utf-8")

    counts = index["counts"]
    print(f"QuantLib {index['quantlib_version']} -> {out} ({out.stat().st_size / 1e6:.1f} MB)")
    print(
        f"  {counts['symbols']} symbols, "
        f"{counts['engines_mapped']} engines mapped to instruments, "
        f"{counts['symbols_with_examples']} with verified examples"
    )


if __name__ == "__main__":
    main()
