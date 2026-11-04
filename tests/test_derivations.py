"""What the workbook's own formulas did, and which method that was.

Disclosure, never a verdict. These tests hold both halves of that: the shapes
the framework names, named correctly; and everything else abstaining with a
reason that says what stopped it. The last test is the one that matters most -
none of this is a test of the model, so it cannot change what a run concludes.
"""

from __future__ import annotations

import derivations as dv
import pytest

# Real formulas, taken from workbooks in the store. The interpolation is the
# one 28 of 124 stored workbooks use, exact-node guard and all.
INTERPOLATION = "=IF(G3=F3,H3,EXP(LN(H3)+(LN(I3)-LN(H3))*(C3-F3)/(G3-F3)))"

NAMED = [
    (INTERPOLATION, "log-linear in the discount factor", "log_linear_discount"),
    ("=EXP(LN(H3)+(C3-F3)/(G3-F3)*(LN(I3)-LN(H3)))", "log-linear in the discount factor", "log_linear_discount"),
    ("=H3*(I3/H3)^((C3-F3)/(G3-F3))", "log-linear in the discount factor", "log_linear_discount"),
    ("=H3+(I3-H3)*(C3-F3)/(G3-F3)", "linear between the two nodes", None),
    ("=(1+C6)^(-D6)", "a discount factor from an annually compounded rate", None),
    ("=EXP(-B5*C5)", "a discount factor from a continuously compounded rate", None),
    ("=1/(1+B19/100*B25/365)", "a discount factor from a simple rate", None),
    ("=LN(1+B17/100)", "the continuous equivalent of an annually compounded rate", None),
    ("=(B6-ValDate)/365", "a year fraction on Actual/365", None),
    ("=(B6-ValDate)/360", "a year fraction on Actual/360", None),
]


@pytest.mark.parametrize("formula,expected,convention", NAMED)
def test_the_shapes_the_framework_names(formula, expected, convention):
    method, found, why = dv.classify(formula)
    assert method == expected, (formula, dv.shape(formula), why)
    assert found == convention
    assert why is None


def test_the_interpolation_is_tied_to_the_frameworks_own_vocabulary():
    """The point of naming it: `log_linear_discount` is the value the pricer
    accepts and the workbook states, so the reader can set what the cells do
    beside what the workbook claims."""
    from workbook_conventions import CURVE_DESCRIPTIONS
    _, convention, _ = dv.classify(INTERPOLATION)
    assert convention in CURVE_DESCRIPTIONS
    assert CURVE_DESCRIPTIONS[convention] == "log-linear in the discount factor"


@pytest.mark.parametrize("formula,expected", [
    ("=OFFSET(Curves!A1,MATCH(C3,Curves!A:A,1),3)", "builds its reference with OFFSET"),
    ("=INDIRECT(\"Curves!B\"&C3)", "builds its reference with INDIRECT"),
    ("=[Book2]Sheet1!A1*2", "reads a workbook that was not submitted"),
    ("=myInterp(C3,F3,G3)", "calls a function of the workbook's own"),
    ("=INDEX(VolSurface!$B$3:$F$6,MATCH($E$3,VolSurface!$A$3:$A$6,1),1)", "not one the framework names"),
    ("=B5*C5/D5", "not one the framework names"),
    ("", "holds no formula"),
])
def test_what_it_cannot_name_says_what_stopped_it(formula, expected):
    """An unrecognised shape is not a finding - workbooks are built in ways
    this list does not cover. But it is never silent either: the reason says
    whether the shape was simply unknown, or whether the file could not be
    followed at all."""
    method, convention, why = dv.classify(formula)
    assert method is None and convention is None
    assert expected in why, why


def test_a_method_is_named_from_the_whole_formula_not_a_fragment_of_one():
    """The shape match is anchored at both ends, which is what lets it stand
    without being recomputed to confirm it. A formula that merely CONTAINS a
    log-linear interpolation is not one, and is not named as one."""
    assert dv.classify(INTERPOLATION)[0] == "log-linear in the discount factor"
    bigger = "=IF(G3=F3,H3,EXP(LN(H3)+(LN(I3)-LN(H3))*(C3-F3)/(G3-F3)))*K3+L3"
    method, _, why = dv.classify(bigger)
    assert method is None
    assert "not one the framework names" in why


def test_reads_and_saved_are_accepted_but_change_no_name():
    """Recomputing a method to confirm it would need to know which of the
    cells it reads is which, and a dependency list is in formula-token order
    and deduplicated, so it cannot say. The arguments are accepted so a caller
    need not care; they are deliberately not used to second-guess the shape."""
    plain = dv.classify(INTERPOLATION)
    with_reads = dv.classify(INTERPOLATION, reads=[{"value": 1.0}], saved=-99.0)
    assert plain == with_reads


def test_the_normaliser_keeps_what_tells_methods_apart():
    assert dv.shape("=EXP(-$B$5*$C$5)") == "EXP(-R*R)"
    assert dv.shape("='Term Sheet'!C8+Curve!B2") == "R+R"
    # Percent is a unit, not a shape; a day count is not.
    assert dv.shape("=1/(1+B19/100*B25/365)") == "1/(1+R*R/365)"
    assert dv.shape("=(B6-ValDate)/365") == "(R-R)/365"
    assert dv.shape("=(B6-ValDate)/360") != dv.shape("=(B6-ValDate)/365")


# ---------------------------------------------------------------------------
# Walking it back on a workbook.
# ---------------------------------------------------------------------------

def interpolating_submission():
    """A fixed leg whose coupons interpolate between two curve nodes, the way
    the stored workbooks do it, with the labels a reader needs."""
    from conftest import make_swap_submission
    formulas = [
        {"sheet": "Leg", "cell": "E3", "formula": "=SUM(Leg!D3:D4)", "dependencies": ["Leg!D3:D4"], "saved": 181.0},
        {"sheet": "Leg", "cell": "D3", "formula": "=C3*J3", "dependencies": ["C3", "J3"], "saved": 95.0},
        {"sheet": "Leg", "cell": "D4", "formula": "=C4*J4", "dependencies": ["C4", "J4"], "saved": 86.0},
        {"sheet": "Leg", "cell": "J3", "formula": INTERPOLATION.replace("3", "3"),
         "dependencies": ["G3", "F3", "H3", "I3", "C3"], "saved": 0.95},
        {"sheet": "Leg", "cell": "J4", "formula": INTERPOLATION.replace("3", "4"),
         "dependencies": ["G4", "F4", "H4", "I4", "C4"], "saved": 0.90},
        # The derived input itself: a factor built from an annual zero rate.
        {"sheet": "Leg", "cell": "B4", "formula": "=(1+C6)^(-D6)",
         "dependencies": ["C6", "D6"], "saved": 0.94},
    ]
    cells = [{"sheet": "Leg", "cell": "H2", "value": "Factor at the lower node"},
             {"sheet": "Leg", "cell": "I2", "value": "Factor at the upper node"},
             # A figure further left in the same row is what makes this a table
             # row, so the column's heading above is what names the cell.
             {"sheet": "Leg", "cell": "C3", "value": 100.0, "type": "n"},
             {"sheet": "Leg", "cell": "H3", "value": 0.96, "type": "n"},
             {"sheet": "Leg", "cell": "I3", "value": 0.94, "type": "n"}]
    return make_swap_submission(
        specification={"adapter": "fixed_leg_pv", "outputs": {"value": {"sheet": "Leg", "cell": "E3", "scale": 1}},
                       "provenance": {"legs[0].rate": {"sheet": "Leg", "cell": "B4", "basis": "saved",
                                                       "status": "derived", "formula": "=(1+C6)^(-D6)"}}},
        formulas=formulas, workbook_evidence={"cells": cells})


def test_an_interpolation_behind_the_output_is_found_and_counted():
    """Where an interpolation actually lives. The framework reads a curve's
    nodes as an input and interpolates between them itself, so a workbook
    interpolating between the same nodes does it in its OWN arithmetic -
    behind the output, in no input at all."""
    found = dv.methods_behind(interpolating_submission())
    by_method = {e["method"]: e for e in found}
    assert "log-linear in the discount factor" in by_method
    entry = by_method["log-linear in the discount factor"]
    assert entry["convention"] == "log_linear_discount"
    assert entry["count"] == 2 and entry["cells"] == ["Leg!J3", "Leg!J4"]
    assert entry["examined"] >= 5


def test_a_derived_input_is_traced_to_the_cells_it_reads():
    described = dv.describe(interpolating_submission())
    entry = described["legs[0].rate"]
    assert entry["method"] == "a discount factor from an annually compounded rate"
    assert entry["cells"] == 1
    own = [s for s in entry["steps"] if s["depth"] == 0][0]
    assert [r["cell"] for r in own["reads"]] == ["Leg!C6", "Leg!D6"]


def test_a_label_is_read_for_the_cells_a_derivation_uses():
    """The words beside a cell are what make a precedent legible - 'Factor at
    the lower node', not just 'Leg!H3'."""
    label = dv.label_reader(interpolating_submission())
    assert label("Leg", "H3") == "Factor at the lower node"
    assert label("Leg", "I3") == "Factor at the upper node"


def test_the_stated_interpolation_is_offered_beside_what_the_cells_do():
    from conftest import make_swap_inputs, make_swap_submission
    inputs = make_swap_inputs()
    inputs["discount_curve"]["interpolation"] = "log_linear_discount"
    stated = dv.stated_interpolation(make_swap_submission(inputs=inputs)["specification"])
    # Every curve the specification holds, not only the discount one: a
    # floating leg's projection curve states its own.
    assert stated["discount_curve.interpolation"] == "log_linear_discount"
    assert all(path.endswith(".interpolation") for path in stated)
    assert len(stated) >= 1


# ---------------------------------------------------------------------------
# The safety property the whole design rests on.
# ---------------------------------------------------------------------------

def test_disclosure_is_not_a_test_and_changes_nothing_a_run_concludes():
    """It carries no status, so it cannot flip a run to partial, cannot open a
    gap and cannot withhold a report. A derivation the framework could not
    name is the common case, and it must stay free of consequence."""
    import model_documentation as md
    import model_validation as mv
    from assessment import assess, register
    from conftest import make_swap_submission

    rich = interpolating_submission()
    plain = {k: v for k, v in rich.items() if k not in ("formulas", "workbook_evidence")}
    before, after = mv.run_validation(plain), mv.run_validation(rich)
    assert before["counts"] == after["counts"]
    assert before["state"] == after["state"]
    assert [t["id"] for t in before["tests"]] == [t["id"] for t in after["tests"]]
    # The disclosure IS carried, and reaches the register not at all: the
    # same gaps, the same verdict, whether the formula records are there or
    # not. (The `derived_inputs` gap below is the pre-existing test of whether
    # a formula-driven input is stale - it is raised either way.)
    with_it = md.build_documentation(rich, after)
    without = md.build_documentation(plain, before)
    assert with_it["derivations"]["inputs"]["legs[0].rate"]["method"] == (
        "a discount factor from an annually compounded rate")
    # Without the formula records the same input is still reported as derived,
    # and says what it could not find rather than going quiet.
    bare = without["derivations"]["inputs"]["legs[0].rate"]
    assert bare["method"] is None and "no formula was found" in bare["unnamed"]
    assert register(rich, after, with_it) == register(plain, before, without)
    assert assess(rich, after, with_it)["state"] == assess(plain, before, without)["state"]
