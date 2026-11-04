"""What the workbook's own formulas did to produce an input, and - where the
shape is one the framework knows - what method that was.

A developer's workbook derives inputs the market does not quote: a discount
factor from a zero rate, a factor between two curve nodes, a time from two
dates. The framework prices from the numbers those formulas produced, so what
the formulas DID is part of what a reader needs. Until now the record said
only how many cells were involved - "formula_cells: 11" - and nothing about
the method or the cells it read.

Disclosure, never a verdict. Nothing here is a test: it carries no status,
opens no gap, and cannot change what a run concludes. Where a derivation's
shape reproduces one of the methods in METHODS it is named; where it does not,
that is said plainly and the formulas are shown regardless. An unrecognised
shape is not a finding - workbooks are built in ways this list does not cover,
and saying so is the honest outcome rather than guessing a name onto someone's
model.

A method is named from the shape of the whole formula, anchored at both ends,
never from a pattern found somewhere inside one. It is not recomputed to
confirm it: that would need to know which of the cells it reads is which, and
a dependency list is in formula-token order and deduplicated, so it cannot
say. Guessing that assignment to confirm a name would be a worse risk than
the one it guards against.

What it cannot reach, and says so per entry: a reference built at calculation
time (INDIRECT, OFFSET), a link into a workbook that was not submitted, and a
call into VBA. A pasted column has no formula at all, and no walk recovers a
derivation that is not in the file.
"""
from __future__ import annotations

import math
import re

VERSION = "input-derivation.v1"
# How far back from the input a reading is followed. Three hops reaches a
# discount factor, the rate and time it was built from, and the dates those
# came from - past that a curve sheet becomes its own document.
MAX_DEPTH = 3
# A curve column is shown by its first cells, not by all four hundred: the
# formula repeats down the column, so the shape is in the first of them.
MAX_CELLS_PER_INPUT = 3
# References a static walk cannot resolve, each named rather than dropped.
DYNAMIC = ("INDIRECT", "OFFSET")


def label_reader(submission):
    """`label(sheet, cell)` - the words naming a cell: in a row of figures (a
    table) its column's heading, otherwise the nearest text to its left.

    Shared with model_documentation.downstream_outputs, which read cells the
    same way; one spelling of it, so the two cannot drift apart.
    """
    from openpyxl.utils.cell import column_index_from_string, coordinate_from_string, get_column_letter
    text, figures = {}, set()
    for c in (submission.get("workbook_evidence") or {}).get("cells") or []:
        value = c.get("value")
        if isinstance(value, str) and not value.startswith("=") and not re.fullmatch(r"\d{4}-\d{2}-\d{2}(T.*)?", value.strip()):
            text[(c.get("sheet"), c.get("cell"))] = value
        elif isinstance(value, (int, float)) and not isinstance(value, bool) or c.get("type") == "f":
            figures.add((c.get("sheet"), c.get("cell")))

    def label(sheet, cell):
        try: column, row = coordinate_from_string(cell)
        except (ValueError, TypeError): return None
        index = column_index_from_string(column)
        if any((sheet, f"{get_column_letter(c)}{row}") in figures for c in range(1, index)):
            for r in range(row - 1, max(0, row - 40), -1):
                found = text.get((sheet, f"{column}{r}"))
                if found: return " ".join(str(found).split())[:80]
        for c in range(index - 1, 0, -1):
            found = text.get((sheet, f"{get_column_letter(c)}{row}"))
            if found: return " ".join(str(found).split())[:80]
        return None
    return label


# Function names kept as themselves by the normaliser; everything else that
# looks like a name is a reference to a cell or a named range.
FUNCTIONS = frozenset("""EXP LN LOG LOG10 SQRT ABS MAX MIN SUM PRODUCT POWER ROUND IF IFERROR AND OR NOT
    INDEX MATCH VLOOKUP HLOOKUP LOOKUP FORECAST TREND SLOPE INTERCEPT COUNT AVERAGE STDEV PI
    YEARFRAC DAYS DAYS360 EOMONTH DATE TODAY NOW YEAR MONTH DAY WORKDAY EDATE
    ROW ROWS COLUMN COLUMNS OFFSET INDIRECT NORM NORMSDIST NORMSINV""".split())
_NAME = re.compile(r"[A-Z_][A-Z0-9_.]*")
_CELL = re.compile(r"\b[A-Z]{1,3}\d{1,7}(?::[A-Z]{1,3}\d{1,7})?\b")


def shape(formula):
    """A formula reduced to its arithmetic shape: every reference becomes `R`,
    sheet qualifiers and `$` go, and a division by 100 goes with them because
    percent is a unit rather than part of the shape. Numbers are kept - a 365
    and a 2 are what tell one method from another."""
    text = str(formula or "").lstrip("=").upper().replace("$", "")
    text = re.sub(r"'[^']*'!", "", text)                       # 'Term Sheet'!C8 -> C8
    text = re.sub(r"\b[A-Z_][A-Z0-9_.]*!", "", text)            # Curve!B2 -> B2
    text = re.sub(r"\[[^\]]*\]", "[]", text)                   # an external link, kept visible
    text = "".join(text.split())
    def name(match):
        word = match.group(0)
        if word in FUNCTIONS or word.startswith("_XLFN."): return word
        return "R"
    text = re.sub(r"_XLFN\.[A-Z0-9_.]+", lambda m: m.group(0), text)
    text = _NAME.sub(name, text)
    text = _CELL.sub("R", text)
    return text.replace("R/100", "R")


# The methods this framework can name, as the shape each one takes once
# normalised. Deliberately short: a name put on a derivation is a statement
# about someone's model, and the cost of a wrong one is far higher than the
# cost of saying a shape was not recognised. `convention` ties the method to
# the framework's own vocabulary (workbook_conventions.CURVE_DESCRIPTIONS)
# where one corresponds; None where the method is not a curve interpolation.
METHODS = (
    ("log-linear in the discount factor", "log_linear_discount",
     (r"^EXP\(LN\(R\)\+\(LN\(R\)-LN\(R\)\)\*\(R-R\)/\(R-R\)\)$",
      r"^EXP\(LN\(R\)\+\(R-R\)/\(R-R\)\*\(LN\(R\)-LN\(R\)\)\)$")),
    ("log-linear in the discount factor", "log_linear_discount",
     (r"^R\*\(R/R\)\^\(\(R-R\)/\(R-R\)\)$",)),
    ("linear between the two nodes", None,
     (r"^R\+\(R-R\)\*\(R-R\)/\(R-R\)$", r"^R\+\(R-R\)/\(R-R\)\*\(R-R\)$")),
    ("a discount factor from a continuously compounded rate", None,
     (r"^EXP\(-R\*R\)$", r"^EXP\(-R\*\(R-R\)/36[05]\)$")),
    ("a discount factor from an annually compounded rate", None,
     (r"^\(1\+R\)\^\(-R\)$", r"^\(1\+R\)\^-R$")),
    ("a discount factor from a simple rate", None,
     (r"^1/\(1\+R\*R\)$", r"^1/\(1\+R\*R/36[05]\)$")),
    ("the continuous equivalent of an annually compounded rate", None,
     (r"^LN\(1\+R\)$",)),
    ("a year fraction on Actual/365", None, (r"^\(R-R\)/365$",)),
    ("a year fraction on Actual/360", None, (r"^\(R-R\)/360$",)),
)
# An exact-node guard wrapped round an interpolation - IF(xb=xa, a, ...) - is
# the commonest way one is written and is not part of the method.
GUARD = re.compile(r"^IF\(R=R,R,(?P<inner>.+)\)$")



def classify(formula, reads=(), saved=None):
    """(method, convention, None) for a shape the framework knows, else
    (None, None, why). The guard round an interpolation is unwrapped first.

    The match is on the WHOLE normalised expression, anchored at both ends -
    not a pattern found somewhere inside one. A formula whose entire body is
    EXP(LN(R)+(LN(R)-LN(R))*(R-R)/(R-R)) is a log-linear interpolation; there
    is no other plausible reading of it, which is what lets the shape stand on
    its own. `reads` and `saved` are accepted and unused: recomputing the
    method to confirm it would need to know which read is which, and the
    dependency list is in formula-token order and deduplicated, so it cannot
    say. Guessing the assignment to confirm a name would be a worse risk than
    the one it guards against.
    """
    text = shape(formula)
    if not text: return None, None, "the cell holds no formula"
    guarded = GUARD.match(text)
    inner = guarded.group("inner") if guarded else text
    for name, convention, patterns in METHODS:
        if not any(re.match(p, inner) for p in patterns): continue
        return name, convention, None
    for word in DYNAMIC:
        if word + "(" in text:
            return None, None, (f"it builds its reference with {word}, which is decided when Excel calculates and "
                                "cannot be followed from the file")
    if "[]" in text: return None, None, "it reads a workbook that was not submitted"
    if re.search(r"\bR\(", text):
        # A name the normaliser did not recognise as a function, called as one:
        # a workbook's own VBA function, which never runs here.
        return None, None, ("it calls a function of the workbook's own, whose arithmetic is in the macro project "
                            "rather than in the formula")
    return None, None, "its shape is not one the framework names"


def expand(reference, sheet, named, limit=MAX_CELLS_PER_INPUT):
    """The first `limit` (sheet, cell) addresses a reference covers."""
    from openpyxl.utils.cell import get_column_letter, range_boundaries
    reference = str(reference or "")
    if reference in (named or {}):
        return [a for item in named[reference]
                for a in expand(item.get("range", ""), item.get("sheet") or sheet, None, limit)][:limit]
    if "!" in reference:
        sheet, reference = reference.rsplit("!", 1)
        sheet = sheet.strip("'").replace("''", "'")
    reference = reference.replace("$", "").upper()
    try: left, top, right, bottom = range_boundaries(reference)
    except (ValueError, TypeError): return []
    if None in (left, top, right, bottom): return []
    out = []
    for row in range(top, bottom + 1):
        for column in range(left, right + 1):
            out.append((sheet, f"{get_column_letter(column)}{row}"))
            if len(out) >= limit: return out
    return out


def trace(submission, sheet, reference, depth=MAX_DEPTH):
    """How the cells of `reference` were computed, and what they read.

    [{cell, formula, method, convention, unnamed, reads: [{cell, label, value,
    formula}], depth}] - the cells of the input first, then what those read,
    to `depth` hops. A cell with no formula ends that branch: it is a stored
    value, which is where a derivation stops.
    """
    formulas = {(f.get("sheet"), f.get("cell")): f for f in submission.get("formulas") or []}
    named = submission.get("named_ranges") or {}
    label = label_reader(submission)
    values = {(c.get("sheet"), c.get("cell")): c.get("value")
              for c in (submission.get("workbook_evidence") or {}).get("cells") or []}

    def value_at(key):
        entry = formulas.get(key)
        if entry and entry.get("saved") is not None: return entry["saved"]
        held = values.get(key)
        return None if isinstance(held, str) and held.startswith("=") else held

    steps, seen = [], set()
    frontier = [(key, 0) for key in expand(reference, sheet, named)]
    while frontier:
        key, level = frontier.pop(0)
        if key in seen or level > depth or len(steps) >= 40: continue
        seen.add(key)
        entry = formulas.get(key)
        if not entry: continue                       # a stored value: the branch ends here
        reads = []
        for ref in dict.fromkeys(entry.get("dependencies") or []):
            for address in expand(ref, key[0], named, limit=1):
                reads.append({"cell": f"{address[0]}!{address[1]}", "label": label(*address),
                              "value": value_at(address), "computed": address in formulas})
                if level < depth: frontier.append((address, level + 1))
        method, convention, unnamed = classify(entry.get("formula"), reads, value_at(key))
        steps.append({"cell": f"{key[0]}!{key[1]}", "formula": entry.get("formula"), "saved": value_at(key),
                      "method": method, "convention": convention, "unnamed": unnamed,
                      "depth": level, "reads": reads})
    return steps


# The output is several hops from the arithmetic that matters: a leg's present
# value reads a coupon row, which reads an interpolated factor, which reads the
# curve. Six hops reaches it on the workbooks seen; the cell limit is what
# stops a schedule of four hundred rows from being walked in full.
OUTPUT_DEPTH = 6
OUTPUT_CELLS = 400
# A range read by the output is followed over this many of its cells. One
# would be enough to find each shape - the formula repeats down a column - but
# then the count reported beside it would say "1 cell" where forty rows do it,
# which is a smaller truth than no count at all.
OUTPUT_RANGE_CELLS = 60


def methods_behind(submission, spec=None, depth=OUTPUT_DEPTH, limit=OUTPUT_CELLS):
    """The named methods the workbook's own calculation uses behind its mapped
    outputs: [{method, convention, formula, cells, examined}].

    This is where an interpolation actually lives. The framework reads a
    curve's nodes as an input and does its own interpolation between them, so
    a workbook interpolating between the same nodes does it in its OWN
    arithmetic - behind the output, not in any input. Until this, nothing in
    the record said which method that was.

    Reported, not judged. Where the workbook also STATES its interpolation as
    a convention, a reader has both facts side by side and can see whether
    they agree; the framework does not conclude it for them.
    """
    spec = spec or submission.get("specification") or {}
    formulas = {(f.get("sheet"), f.get("cell")): f for f in submission.get("formulas") or []}
    named_ranges = submission.get("named_ranges") or {}
    values = {(c.get("sheet"), c.get("cell")): c.get("value")
              for c in (submission.get("workbook_evidence") or {}).get("cells") or []}

    def value_at(key):
        entry = formulas.get(key)
        if entry and entry.get("saved") is not None: return entry["saved"]
        held = values.get(key)
        return None if isinstance(held, str) and held.startswith("=") else held

    start = [(cell.get("sheet"), cell.get("cell")) for cell in (spec.get("outputs") or {}).values()
             if isinstance(cell, dict) and cell.get("sheet") and cell.get("cell")]
    found, seen, frontier, examined = {}, set(), [(k, 0) for k in start], 0
    while frontier and examined < limit:
        key, level = frontier.pop(0)
        if key in seen or level > depth: continue
        seen.add(key)
        entry = formulas.get(key)
        if not entry: continue
        examined += 1
        reads = []
        for ref in dict.fromkeys(entry.get("dependencies") or []):
            covers = expand(ref, key[0], named_ranges, limit=OUTPUT_RANGE_CELLS)
            # Only the first of a range is read as an argument of this cell's
            # own method; the rest are followed, but they are other rows'
            # arguments, not this one's.
            reads += [{"cell": f"{a[0]}!{a[1]}", "value": value_at(a)} for a in covers[:1]]
            if level < depth: frontier += [(a, level + 1) for a in covers]
        method, convention, _ = classify(entry.get("formula"), reads, value_at(key))
        if not method: continue
        # One entry per method and shape: the formula repeats down a column,
        # and forty identical rows are one fact about the workbook.
        signature = (method, shape(entry.get("formula")))
        kept = found.setdefault(signature, {"method": method, "convention": convention,
                                            "formula": entry.get("formula"), "cells": []})
        if len(kept["cells"]) < MAX_CELLS_PER_INPUT: kept["cells"].append(f"{key[0]}!{key[1]}")
        kept["count"] = kept.get("count", 0) + 1
    out = sorted(found.values(), key=lambda e: (-e["count"], e["method"]))
    for entry in out: entry["examined"] = examined
    return out


def stated_interpolation(spec):
    """{path: value} for every curve interpolation the specification holds, so
    a reader can set what the workbook SAYS beside what its cells do."""
    spec = spec or {}
    return {path: value for path, value in (flatten(spec.get("inputs") or {})).items()
            if path.endswith(".interpolation")}


def flatten(inputs):
    from workbook_specification import flatten_inputs
    return flatten_inputs(inputs)


def describe(submission, spec=None):
    """{path: {method, convention, unnamed, steps, cells}} for every input the
    workbook computed with its own formulas. Empty for a workbook that holds
    its inputs as stored values - there is then no derivation to show.

    The method reported for the input is the one its OWN cells take; what the
    cells further back do is in `steps` for a reader to follow.
    """
    spec = spec or submission.get("specification") or {}
    out = {}
    for path, source in (spec.get("provenance") or {}).items():
        if not isinstance(source, dict) or source.get("basis") != "saved" or not source.get("sheet"): continue
        reference = source.get("range") or source.get("cell")
        if not reference: continue
        steps = trace(submission, source["sheet"], reference)
        own = [s for s in steps if s["depth"] == 0]
        named = next((s for s in own if s["method"]), None)
        out[path] = {"version": VERSION, "sheet": source["sheet"], "reference": reference,
                     "method": named["method"] if named else None,
                     "convention": named["convention"] if named else None,
                     "unnamed": None if named else (own[0]["unnamed"] if own else "no formula was found in these cells"),
                     "cells": len(own), "steps": steps}
    return out
