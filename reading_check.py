"""The reading check: does the framework's reading of a workbook reproduce it?

The identification agent reads a workbook - which cells are the inputs, which
conventions apply - and everything downstream rests on that reading. A
reading is only as good as it reproduces the workbook. So, after every
identification, the framework builds its own copy of the workbook from the
reading - with the audit workbook's fixed, tested builders, never formulas an
agent wrote - has Excel calculate the copy and the submitted workbook, and
compares the two. When they agree, it changes one input in both (the
notional, the spot) and compares again: two calculations can meet on one
number by coincidence, rarely under a change as well.

A reading that does not reproduce the workbook, or that cannot be priced at
all, is held for the reviewer. Beside it the framework lists the alternative
readings it can try for free - a curve mapped both as discount factors and as
zero rates, say, each on its own - every one already rebuilt and compared.
Nothing is adopted and nothing is spent without the reviewer's click: the
alternatives and an agent retry are buttons (`workflow_service.adopt_reading`,
`retry_reading`).

States:
  confirmed      the copy reproduces the workbook, before and after a perturbation
  differs        the copy prices, but not to the workbook's value
  incomplete     the reading cannot be priced as it stands
  not_checkable  nothing to rebuild: no adapter, a recipe, a case table, an outsized lattice
  not_checked    Excel could not run the comparison; the run goes on as it did before
  error          the copy and QuantLib disagree, or the workbook would not recalculate
"""
from __future__ import annotations

import copy
import math
from pathlib import Path

VERSION = "reading-check.v1"
# Variant outcomes, best first. A reading that reproduces the workbook from
# stored cells alone is preferred to one that leans on cells the workbook computes.
RANK = {"matches": 0, "differs": 1, "incomplete": 2, "not_checked": 3, "error": 4, "not_checkable": 5}
FEEDBACK_SOURCE = "reading_check"


def _now():
    from workbench_store import now      # the store's own format, so records sort together
    return now()


def applicable(submission):
    """(True, None) when the reading can be rebuilt, else (False, why not)."""
    from audit_workbook import MAX_LATTICE_STEPS
    from pricing_engine import ADAPTERS, family_of
    if submission.get("submission_type") == "evidence":
        return False, "System-test evidence has no model reading to rebuild"
    spec = submission.get("specification") or {}
    adapter = spec.get("adapter")
    if not adapter:
        return False, "No registered adapter was chosen, so there is no reading to rebuild"
    if ((submission.get("case_table") or {}).get("rows")):
        return False, "A case table is checked case by case in the validation"
    if (ADAPTERS.get(adapter) or {}).get("recipe"):
        return False, "An approved QuantLib recipe has no closed form registered to lay out in Excel"
    family = family_of(adapter)
    if family not in ("black_scholes", "interest_rate_swap", "binomial_tree"):
        return False, f"No Excel rebuild is registered for the {family} family"
    if family == "binomial_tree" and int((spec.get("inputs") or {}).get("steps") or 0) > MAX_LATTICE_STEPS:
        return False, f"A lattice over {MAX_LATTICE_STEPS} steps is too large to lay out node by node"
    if not (spec.get("outputs") or {}).get("value"):
        return False, "No workbook output is mapped to compare a copy with"
    return True, None


# ---------------------------------------------------------------------------
# The submitted workbook, recalculated once and only when there is a copy to
# compare it with: an environment without Excel never starts one for nothing.
# ---------------------------------------------------------------------------

class _Original:
    def __init__(self, submission, timeout):
        self.submission, self.timeout = submission, timeout
        self._value, self._error = None, None

    def binding(self):
        from workflow_service import binding_for
        return binding_for(self.submission)

    def value(self):
        if self._value is None and self._error is None:
            import workbook_execution
            try:
                bare = {**self.binding(), "input_cells": {}, "structured_cells": []}
                self._value = float(workbook_execution.execute_workbook(self.submission["path"], bare, {},
                                                                        timeout=self.timeout)["value"])
            except Exception as exc:
                self._error = exc
        if self._error is not None: raise self._error
        return self._value

    def known(self):
        return self._value


def quotation(spec):
    """(factor, None), or (None, why): the number the framework's value is
    multiplied by to be quoted as the workbook quotes its output - 1 where the
    two agree, -1 from the other side, 0.001 in thousands - or why no number
    converts one into the other (another currency, per contract, a text the
    framework does not read)."""
    from pricing_engine import family_of
    from workbook_conventions import NATIVE_MEASURE, quotation_factor
    native = NATIVE_MEASURE.get(family_of(spec.get("adapter")))
    if not native: return 1.0, None
    measure = spec.get("output_measure") or {}
    own = {**native, "currency": (spec.get("inputs") or {}).get("currency") or measure.get("currency")}
    factor = quotation_factor(measure, own)
    if factor is not None: return factor, None
    apart = [f"{k} {measure.get(k)!r} where the framework's is {own.get(k)!r}" for k in ("currency", "unit", "quotation_basis", "sign_convention")
             if measure.get(k) != own.get(k)]
    return None, ("The workbook's output is quoted differently from the framework's (" + "; ".join(apart)
                  + "), and no number converts one into the other, so a copy priced on the framework's quotation cannot be compared with it")


def _tolerance(value):
    from model_validation import POLICY
    return max(POLICY["absolute"], POLICY["relative"] * abs(value))


def _compare(copy_value, workbook_value):
    from model_validation import POLICY
    from pricing_engine import MATERIALITY_ABSOLUTE_BANDS, MATERIALITY_BANDS, band_for
    difference = copy_value - workbook_value
    same = math.isclose(copy_value, workbook_value, abs_tol=POLICY["absolute"], rel_tol=POLICY["relative"])
    size = abs(difference) / abs(workbook_value) if workbook_value else abs(difference)
    band = band_for(size, MATERIALITY_BANDS if workbook_value else MATERIALITY_ABSOLUTE_BANDS)[0]
    return same, difference, band


def _evaluate(submission, spec, original, target):
    """Rebuild one reading and compare it with the workbook (base value only)."""
    import workbook_execution
    from audit_workbook import build_from_reading, verify
    from pricing_engine import price
    issues = list(spec.get("input_issues") or [])
    if issues:
        return {"state": "incomplete", "issues": issues}
    factor, apart = quotation(spec)
    if factor is None:
        return {"state": "not_checkable", "reason": apart}
    try:
        priced = price({"adapter": spec["adapter"], "inputs": spec["inputs"]})
    except ValueError as exc:
        return {"state": "incomplete", "issues": [f"QuantLib could not price this reading: {exc}"]}
    built = build_from_reading(submission, spec, priced, target, workbook_value=original.known(), quotation_factor=factor)
    if not built.get("replica"):
        return {"state": "not_checkable", "reason": built.get("note"), "quantlib_value": priced["value"]}
    check = verify(built)                      # Excel calculates the copy and saves its values
    out = {"quantlib_value": priced["value"], "copy_path": built["path"]}
    if check["state"] == "not_verified":
        return {**out, "state": "not_checked", "reason": check.get("reason")}
    if check["state"] == "differs":
        return {**out, "state": "error", "copy_value": check.get("replica"),
                "reason": "The copy and QuantLib disagree on the same reading - a framework fault, reported as such"}
    copy_value = check["replica"]
    try:
        workbook_value = original.value()
    except workbook_execution.ExcelUnavailable as exc:
        return {**out, "state": "not_checked", "copy_value": copy_value, "reason": f"Excel was not available: {exc}"}
    except Exception as exc:
        return {**out, "state": "error", "copy_value": copy_value,
                "reason": f"The submitted workbook could not be recalculated: {exc}"[:500]}
    # On the framework's own scale, the workbook's figure converted back: the
    # same policy whatever the workbook's quotation (thousands, the other side).
    same, difference, band = _compare(copy_value, workbook_value / factor)
    if not same and factor != 1 and _compare(copy_value, workbook_value)[0] and abs(copy_value) > 2 * _tolerance(copy_value):
        # The copy reproduces the figure as the framework quotes it: what
        # disagrees is the quotation stated for it, which the validation
        # reports once; the reading itself stands.
        same, difference, band = _compare(copy_value, workbook_value)
        return {**out, "state": "matches", "copy_value": copy_value, "workbook_value": workbook_value,
                "difference": difference, "band": band, "quotation_contradicted": factor}
    return {**out, "state": "matches" if same else "differs", "copy_value": copy_value,
            "workbook_value": workbook_value, "difference": difference, "band": band,
            **({"quotation_factor": factor} if factor != 1 else {})}


def _perturbation(submission, spec, original, factor=None):
    """Change one stored input in both and compare again: notional x2, or spot +5%."""
    import workbook_execution
    from pricing_engine import family_of, price
    inputs = copy.deepcopy(spec["inputs"])
    binding = original.binding()
    # Writable exactly as the Excel worker will judge it: never a formula cell,
    # which it leaves alone - the workbook would then not move with the copy.
    marked = workbook_execution.read_only_marked(binding, submission)
    saved = {k for k, s in (spec.get("provenance") or {}).items() if s.get("basis") == "saved"}
    writable = ({m["path"] for m in marked["structured_cells"] if not m.get("read_only")}
                | set(binding["input_cells"])) - saved
    family = family_of(spec["adapter"])
    if family == "interest_rate_swap":
        paths = [f"legs[{i}].notional" for i in range(len(inputs.get("legs") or []))]
        if not paths or not all(p in writable for p in paths):
            return {"state": "skipped", "reason": "The notional is not a stored cell the framework may change"}
        for leg in inputs["legs"]:
            leg["notional"] = [2 * n for n in leg["notional"]] if isinstance(leg["notional"], list) else 2 * leg["notional"]
        label = "Notional doubled"
    else:
        key = "spot" if "spot" in inputs else "forward"
        if key not in binding["input_cells"] or key not in writable:
            return {"state": "skipped", "reason": f"The {key} is not a stored cell the framework may change"}
        inputs[key] = inputs[key] * 1.05
        label = f"{key.capitalize()} up 5%"
    factor = factor or quotation(spec)[0] or 1.0
    try:
        framework = price({"adapter": spec["adapter"], "inputs": inputs})["value"]
        workbook = float(workbook_execution.execute_workbook(submission["path"], binding, inputs,
                                                             timeout=original.timeout)["value"])
    except workbook_execution.ExcelUnavailable as exc:
        return {"state": "not_checked", "label": label, "reason": f"Excel was not available: {exc}"}
    except Exception as exc:
        return {"state": "error", "label": label, "reason": str(exc)[:500]}
    # copy_value is on the framework's own quotation, as everywhere; the
    # comparison is on the workbook's.
    same, difference, band = _compare(framework, workbook / factor)
    return {"state": "matches" if same else "differs", "label": label, "copy_value": framework,
            "workbook_value": workbook, "difference": difference, "band": band,
            **({"quotation_factor": factor} if factor != 1 else {})}


# ---------------------------------------------------------------------------
# Alternative readings: the agent's own decision, minus a choice it should not
# have made twice, or with a convention the workbook does not state set the
# other way. Re-applied deterministically; no agent is asked.
# ---------------------------------------------------------------------------

def _ref(mapping):
    return f"{mapping['sheet']}!{mapping['range']}"


MAX_VARIANTS = 8


def _pair(by_path, curves, keep, drop, words):
    """The two ways out of one curve mapped twice: keep `keep`, or keep `drop`."""
    hit = [c for c in curves if f"{c}.{keep}" in by_path and f"{c}.{drop}" in by_path]
    if not hit: return []
    one, other = by_path[f"{hit[0]}.{keep}"], by_path[f"{hit[0]}.{drop}"]
    return [{"id": keep.replace("_", "-"), "use": f"the {words[0]} in {_ref(one)}", "ignore": f"the {words[1]} in {_ref(other)}",
             "drop": [f"{c}.{drop}" for c in hit]},
            {"id": drop.replace("_", "-"), "use": f"the {words[1]} in {_ref(other)}", "ignore": f"the {words[0]} in {_ref(one)}",
             "drop": [f"{c}.{keep}" for c in hit]}]


NODE_FIELDS = ("discount_factors", "zero_rates", "dates", "times")
CURVE_CONVENTIONS = ("compounding", "day_count", "interpolation")


def _curve_name(curve):
    return curve.replace("legs[", "leg ").replace("].", " ").replace("_", " ")


def shared_conventions(decision):
    """Conventions one curve can take from another that reads the same cells.

    Two curves mapped to the very same node cells hold one set of numbers,
    and those numbers have one meaning: when the workbook states the
    compounding or interpolation for one of them, it has stated it for both.
    Returns (conventions to add, one line saying so) - nothing when every
    curve already has its own."""
    by_path = {m["path"]: m for m in decision.get("structured_mappings") or []}
    stated = {c["path"]: c for c in decision.get("inferred_conventions") or []}
    nodes = {}
    for path, m in by_path.items():
        curve, field = path.rsplit(".", 1) if "." in path else (None, None)
        if field in NODE_FIELDS: nodes.setdefault(curve, {})[field] = (m["sheet"], m["range"])
    added, lines = [], []
    for curve, held in sorted(nodes.items()):
        for donor, other in sorted(nodes.items()):
            if donor == curve or not held or held.items() - other.items(): continue
            taken = [f for f in CURVE_CONVENTIONS if f"{donor}.{f}" in stated
                     and f"{curve}.{f}" not in stated and f"{curve}.{f}" not in by_path]
            for f in taken:
                source = stated[f"{donor}.{f}"]
                added.append({**source, "path": f"{curve}.{f}",
                              "reason": f"Reads the same cells as {donor}, whose {f.replace('_', ' ')} the workbook states: "
                                        + str(source.get("reason") or "")[:300]})
            if taken:
                words = [f.replace("_", " ") for f in taken]
                lines.append(f"the {_curve_name(curve)} takes the {_curve_name(donor)}'s stated "
                             f"{', '.join(words[:-1]) + ' and ' + words[-1] if len(words) > 1 else words[0]} "
                             "(it reads the same cells)")
                break
    return added, "; ".join(lines)


def variants(submission):
    """Every other reading of the agent's own decision worth rebuilding.

    One choice per thing read twice (a curve as both rates and discount
    factors; its nodes as both dates and times), and each interpolation the
    workbook does not state, taken in every combination - a reading fixed in
    one place and still doubled in another prices no better than before.
    A curve reading the same cells as one whose conventions the workbook
    states takes them in every alternative (`shared_conventions`)."""
    from itertools import product
    from workbook_conventions import CURVE_DESCRIPTIONS
    decision = ((submission.get("inference") or {}).get("decision") or {})
    by_path = {m["path"]: m for m in decision.get("structured_mappings") or []}
    curves = sorted({p.rsplit(".", 1)[0] for p in by_path if p.rsplit(".", 1)[-1] in NODE_FIELDS})
    groups = [g for g in (_pair(by_path, curves, "zero_rates", "discount_factors", ("zero rates", "discount factors")),
                          _pair(by_path, curves, "dates", "times", ("node dates", "node times"))) if g]
    shared, sharing = shared_conventions(decision)
    taken = {c["path"] for c in shared}
    for item in (submission.get("specification") or {}).get("assumptions") or []:
        path = str(item.get("path") or "")
        if path in taken: continue
        if path.endswith(".interpolation") and item.get("status") == "assumed" and item.get("value") in CURVE_DESCRIPTIONS:
            other = "linear_zero" if item["value"] == "log_linear_discount" else "log_linear_discount"
            groups.append([None, {"id": f"{other.replace('_', '-')}-{len(groups)}",
                                  "use": f"the {_curve_name(path.rsplit('.', 1)[0])} interpolated {CURVE_DESCRIPTIONS[other]}",
                                  "conventions": [{"path": path, "value": other, "sheet": None, "cell": None,
                                                   "reason": "Tried by the reading check: the workbook does not state its interpolation"}]}])
    out = []
    for combination in product(*groups):
        parts = [p for p in combination if p]
        if not parts and not shared: continue      # the reading as it stands
        ignored = [p["ignore"] for p in parts if p.get("ignore")]
        notes = (["ignore " + " and ".join(ignored)] if ignored else []) + ([sharing] if shared else [])
        label = ("Use " + " and ".join(p["use"] for p in parts) if parts else
                 "Read every curve with the conventions the workbook states for its cells")
        out.append({"id": "--".join([p["id"] for p in parts] + (["shared"] if shared else [])),
                    "label": label, "detail": "; ".join(notes),
                    "drop": [d for p in parts for d in p.get("drop") or []],
                    "conventions": [c for p in parts for c in p.get("conventions") or []] + shared})
    return out[:MAX_VARIANTS]


def variant_record(submission, variant):
    record = copy.deepcopy(submission["inference"])
    decision = record["decision"]
    drop = set(variant.get("drop") or [])
    decision["structured_mappings"] = [m for m in decision.get("structured_mappings") or [] if m["path"] not in drop]
    if variant.get("conventions"):
        replaced = {c["path"] for c in variant["conventions"]}
        decision["inferred_conventions"] = ([c for c in decision.get("inferred_conventions") or []
                                             if c["path"] not in replaced] + variant["conventions"])
    record["reading_variant"] = {"id": variant["id"], "label": variant["label"], "detail": variant.get("detail")}
    return record


def apply_variant(submission, variant):
    """The submission as it would read under `variant`: re-applied, no agent asked."""
    import workbook_inference
    return workbook_inference.apply_inference(submission, variant_record(submission, variant))


def computed_cells(submission, mappings):
    """The mapped ranges that hold formulas: the workbook's own intermediate results."""
    from workbook_execution import dependency_cells
    formulas = {(f["sheet"], f["cell"]): f.get("formula") for f in submission.get("formulas") or []}
    out = {}
    for m in mappings or []:
        if _ref(m) in out: out[_ref(m)]["paths"].append(m["path"]); continue
        hits = [c for c in dependency_cells(m["range"], m["sheet"]) if c in formulas]
        if hits:
            out[_ref(m)] = {"range": _ref(m), "path": m["path"], "paths": [m["path"]],
                            "example": f"{hits[0][1]} {formulas[hits[0]]}"}
    return list(out.values())


# ---------------------------------------------------------------------------
# The check.
# ---------------------------------------------------------------------------

def run_check(submission, artifacts, *, timeout=180):
    """Steps 1-3: can it be rebuilt; rebuild and compare; the free alternatives."""
    decision = ((submission.get("inference") or {}).get("decision") or {})
    base = {"version": VERSION, "at": _now(), "inspected_at": submission.get("inspected_at")}
    ok, why = applicable(submission)
    if not ok:
        return {**base, "state": "not_checkable", "reason": why}
    artifacts = Path(artifacts)
    spec = submission["specification"]
    original = _Original(submission, timeout)
    current = _evaluate(submission, spec, original, artifacts / f"{submission['id']}-reading.xlsx")
    result = {**base, **current, "output": spec["outputs"]["value"],
              "uses_computed_cells": computed_cells(submission, decision.get("structured_mappings"))}
    if current["state"] == "matches":
        # Only a perturbation that ran and disagreed undoes the base match;
        # one that could not run is reported beside the confirmation.
        result["perturbation"] = _perturbation(submission, spec, original, 1.0 if current.get("quotation_contradicted") else None)
        if result["perturbation"]["state"] != "differs":
            result["state"] = "confirmed"
            return result
        result["state"] = "differs"
    elif current["state"] in ("not_checked", "not_checkable"):
        return result
    # Held for the reviewer: every alternative, already rebuilt and compared.
    alternatives = []
    for variant in variants(submission):
        try:
            applied = apply_variant(submission, variant)
        except Exception as exc:
            alternatives.append({**variant, "state": "error", "reason": str(exc)[:300]})
            continue
        trial = {**submission, **applied}
        evaluated = _evaluate(trial, applied.get("specification") or {}, original,
                              artifacts / f"{submission['id']}-reading-{variant['id']}.xlsx")
        record = variant_record(submission, variant)
        alternatives.append({**{k: v for k, v in variant.items() if k not in ("conventions",)}, **evaluated,
                             "uses_computed_cells": computed_cells(submission, record["decision"].get("structured_mappings"))})
    result["alternatives"] = best_first(alternatives)
    if result.get("workbook_value") is None and original.known() is not None:
        result["workbook_value"] = original.known()
    return result


def best_first(alternatives):
    """Readings that reproduce the workbook first; between two that do, the one
    leaning on fewer of the workbook's computed cells (a match built from
    what the workbook derives can be a match by construction), then the order
    they were tried. Readings that do not, by how far they missed."""
    return sorted(alternatives, key=lambda a: (RANK.get(a["state"], 9), len(a.get("uses_computed_cells") or []),
                                               0 if a["state"] == "matches" else abs(a.get("difference") or 0)))


def feedback(check, refused=()):
    """What an agent retry is told: measured facts about its last reading, not guidance from a person.

    `refused` are the last reading's refused mappings: a missing input is said
    with the refusal that caused it, so the retry does not map the same cell
    again and can look for a reading that does not need it."""
    import explanations
    lines = ["Framework rebuild check of the previous reading (measured by the framework, not a reviewer's statement):"]
    if check.get("state") == "incomplete":
        lines.append("- The reading could not be priced: " + "; ".join(check.get("issues") or [])[:700])
        missing = {str(i)[len("Missing input: "):] for i in check.get("issues") or [] if str(i).startswith("Missing input: ")}
        for r in explanations.rejections(refused):
            if r["param"] in missing:
                lines.append(f"- {r['cell']} as {r['param']} was refused: {r['reason'][:300]}. Mapping it again fails the same way.")
    elif check.get("state") == "differs":
        factor = check.get("quotation_factor")
        lines.append(f"- A copy built from the reading gives {check.get('copy_value')!r}; the workbook's own output, "
                     f"recalculated in Excel, is {check.get('workbook_value')!r} (difference {check.get('difference')!r}"
                     + (f" on the framework's own quotation: the output is stated to be the framework's value times {factor:g}, "
                        "so the workbook's figure was divided by that" if factor else "")
                     + ").")
        p = check.get("perturbation") or {}
        if p.get("state") == "differs":
            pf = p.get("quotation_factor")
            lines.append(f"- After '{p.get('label')}' in both, the copy gives {p.get('copy_value')!r} and the workbook "
                         f"{p.get('workbook_value')!r}" + (f" (its output stated to be the framework's value times {pf:g})" if pf else "")
                         + ": the reading responds differently to that input.")
    for c in check.get("uses_computed_cells") or []:
        lines.append(f"- {c['range']} (mapped as {', '.join(c.get('paths') or [c['path']])}) is computed by the workbook, "
                     f"e.g. {c['example']}.")
    for a in (check.get("alternatives") or [])[:4]:
        result = {"matches": "reproduces the workbook", "differs": f"differs by {a.get('difference')!r}",
                  "incomplete": "cannot be priced"}.get(a["state"], a["state"])
        lines.append(f"- Tried: {a['label']} {a.get('detail') or ''} -> {result}.")
    return "\n".join(lines)[:2000]
