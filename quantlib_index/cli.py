# quantlib_index/cli.py
#
# Command line access to the index, mostly so you can sanity-check what
# an agent will be shown before wiring it into a prompt.
#
#   python -m quantlib_index.cli "bermudan swaption short rate model"
#   python -m quantlib_index.cli --raw "negative rates swaption"
#   python -m quantlib_index.cli --show FdHullWhiteSwaptionEngine
#   python -m quantlib_index.cli --engines-for Swaption
#   python -m quantlib_index.cli --stats

import argparse
import json

from .search import (
    answer,
    describe,
    engines_for,
    format_answer,
    format_results,
    load,
    lookup,
    search,
)


def main():
    parser = argparse.ArgumentParser(description="Search the QuantLib API index.")
    parser.add_argument("query", nargs="?", help="free-text query")
    parser.add_argument("--raw", action="store_true",
                        help="flat ranking instead of the instrument/engine/model breakdown")
    parser.add_argument("--show", help="print one symbol by exact name")
    parser.add_argument("--engines-for", dest="engines_for",
                        help="list every engine that prices an instrument")
    parser.add_argument("--category", help="restrict a --raw search to one category")
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--json", action="store_true", help="emit JSON instead of text")
    parser.add_argument("--stats", action="store_true", help="index summary")
    args = parser.parse_args()

    if args.stats:
        index = load()
        print(f"QuantLib {index['quantlib_version']}, built {index['built_at']}")
        for key, value in index["counts"].items():
            print(f"  {key.replace('_', ' ')}: {value}")
        return

    if args.show:
        symbol = lookup(args.show)

        if not symbol:
            raise SystemExit(f"no symbol named {args.show!r}")

        print(json.dumps(symbol, indent=2) if args.json else describe(symbol))
        return

    if args.engines_for:
        engines = engines_for(args.engines_for)

        if args.json:
            print(json.dumps(engines, indent=2))
        else:
            print(f"{len(engines)} engines price {args.engines_for}:")
            for engine in engines:
                print(f"  {engine}")
        return

    if not args.query:
        raise SystemExit("nothing to do - pass a query, --show, --engines-for or --stats")

    if args.raw:
        results = search(args.query, limit=args.limit, category=args.category)
        print(json.dumps(results, indent=2) if args.json else format_results(results))
        return

    result = answer(args.query, limit=args.limit)
    print(json.dumps(result, indent=2) if args.json else format_answer(result))


if __name__ == "__main__":
    main()
