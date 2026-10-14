"""What the installed QuantLib offers that the recipe interpreter can build.

Built by introspecting QuantLib in a subprocess - never in the server process,
which does not import QuantLib - and written once per (QuantLib version,
interpreter version) under output/quantlib_catalogue/. Every name in
`pricing_recipes.SHAPES` that QuantLib exposes is listed as available with its
argument kinds; every engine, process, payoff, exercise, option or model class
QuantLib exposes that the interpreter has no shape for is listed as
unavailable, so the pricer-search agent sees the gap instead of guessing
around it.

    python quantlib_catalogue.py --build
"""
from __future__ import annotations
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from pricing_recipes import (KINDS, QUANTLIB_VERSION, RECIPE_INTERPRETER_VERSION, SHAPE_CLASSES, SHAPES, catalogue_key)
from workbench_store import now

ROOT = Path(__file__).parent
CATALOGUE_DIR = Path(os.environ.get("QM_CATALOGUE_DIR") or ROOT / "output" / "quantlib_catalogue")
_INTERESTING = re.compile(r"(Engine|Process|Payoff|Exercise|Option|Model)$")


class CatalogueUnavailable(RuntimeError):
    """The catalogue could not be built or read: an environment fault."""


def catalogue_path():
    return CATALOGUE_DIR / (catalogue_key().replace("+", "_") + ".json")


def build_entries():
    import QuantLib as ql
    if ql.__version__ != QUANTLIB_VERSION:
        raise CatalogueUnavailable(f"Installed QuantLib is {ql.__version__}; the validated version is {QUANTLIB_VERSION}")
    exposed = set(dir(ql))
    entries = []
    for name, shape in SHAPES.items():
        # Some shapes are named for what they are (ZeroYieldCurve), not for
        # the QuantLib class they construct; it is the class that must exist.
        cls = SHAPE_CLASSES.get(name, name)
        available = cls in exposed
        entries.append({"name": name, "available": available,
                        "shape": {"args": list(shape.args), "builds": shape.builds,
                                  "numerical_class": shape.numerical_class, "rejects_zero_vol": shape.rejects_zero_vol},
                        "note": shape.note,
                        "doc": ((getattr(ql, cls).__doc__ or "") if available else "").strip()[:400],
                        "reason": None if available else "the installed QuantLib does not expose this class"})
    for name in sorted(exposed):
        if name in SHAPES or name.startswith("_") or not _INTERESTING.search(name): continue
        entries.append({"name": name, "available": False, "shape": None, "note": "",
                        "doc": (getattr(ql, name).__doc__ or "").strip()[:200],
                        "reason": "no interpreter shape; propose not_expressible if the model needs it"})
    return {"key": catalogue_key(), "quantlib_version": ql.__version__,
            "interpreter_version": RECIPE_INTERPRETER_VERSION, "built_at": now(),
            "kinds": {kind: spec.gloss for kind, spec in KINDS.items()}, "entries": entries}


def build(path=None):
    path = Path(path or catalogue_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(build_entries(), indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def load(*, build_if_missing=True, timeout=120):
    """The catalogue for the current key, built in a subprocess on first use."""
    path = catalogue_path()
    if not path.exists():
        if not build_if_missing: raise CatalogueUnavailable(f"No catalogue built at {path}")
        try:
            completed = subprocess.run([sys.executable, __file__, "--build"], capture_output=True, text=True,
                                       encoding="utf-8", timeout=timeout,
                                       env={**os.environ, "QM_CATALOGUE_DIR": str(CATALOGUE_DIR)})
        except subprocess.TimeoutExpired as exc:
            raise CatalogueUnavailable(f"Catalogue build timed out after {timeout:.0f} seconds") from exc
        if completed.returncode != 0 or not path.exists():
            raise CatalogueUnavailable("Catalogue build failed: " + (completed.stderr or completed.stdout or "no output").strip()[-1500:])
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CatalogueUnavailable(f"Catalogue unreadable: {exc}") from exc
    if data.get("key") != catalogue_key():
        raise CatalogueUnavailable(f"Catalogue key {data.get('key')!r} is not the current {catalogue_key()!r}")
    return data


def search(catalogue, query, limit=20):
    """Token match over names, notes, docs, kinds and classes; available first."""
    tokens = [t for t in re.split(r"[^a-z0-9]+", str(query).lower()) if len(t) > 1]
    scored = []
    for entry in catalogue["entries"]:
        haystack = " ".join([entry["name"], entry.get("note") or "", entry.get("doc") or "",
                             " ".join((entry.get("shape") or {}).get("args") or []),
                             (entry.get("shape") or {}).get("builds") or "",
                             (entry.get("shape") or {}).get("numerical_class") or ""]).lower()
        score = sum(2 if t in entry["name"].lower() else 1 for t in tokens if t in haystack)
        if score or not tokens: scored.append((entry["available"], score, entry))
    scored.sort(key=lambda x: (not x[0], -x[1], x[2]["name"]))
    return [entry for _, _, entry in scored[:max(1, min(int(limit), 50))]]


def describe(catalogue, name):
    return next((e for e in catalogue["entries"] if e["name"] == name), None)


def summary(catalogue):
    available = [e["name"] for e in catalogue["entries"] if e["available"]]
    return {"key": catalogue["key"], "quantlib_version": catalogue["quantlib_version"],
            "interpreter_version": catalogue["interpreter_version"], "built_at": catalogue.get("built_at"),
            "available": available, "unavailable": len(catalogue["entries"]) - len(available),
            "kinds": catalogue.get("kinds", {})}


if __name__ == "__main__":
    if "--build" in sys.argv:
        try:
            print(build())
        except Exception as exc:  # noqa: BLE001 - the caller reads stderr
            print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
            sys.exit(1)
    else:
        print(json.dumps(summary(load()), indent=2))
