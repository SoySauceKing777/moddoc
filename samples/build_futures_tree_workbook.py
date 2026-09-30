"""Build the listed-futures option test workbook: a thirty-step CRR tree.

    python samples\\build_futures_tree_workbook.py [--out PATH]

The workbook names no model. Its Inputs sheet carries the deal an independent
validation report prices in Murex (deal 24789173: futures 61.774, strike 69,
30% volatility, 19-Oct-2018 to 20-Dec-2018, thirty steps, a futures-style
premium and Black-76 in place of the last induction step; Murex 0.8189). The
Tree sheet holds one option value per node - backward induction with early
exercise, and the closed-form layer one step before expiry - so the framework
has to recognise the model from the lattice itself.

Only functions the inspector allows are used, every node price is computed
inline so the workbook stays under the evidence caps, and no defined name is
an Excel reserved name (R and C are, which is why nothing here is called R).
"""

from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.utils import get_column_letter
from openpyxl.workbook.defined_name import DefinedName

HERE = Path(__file__).resolve().parent
DEFAULT_OUT = HERE.parent / "outputs" / "workbook-tests-20260925" / "base-valuation" / "03_futures_option_tree.xlsx"
STEPS = 30

INPUTS = [
    ("Valuation date", datetime(2018, 10, 19)), ("Expiry date", datetime(2018, 12, 20)),
    ("Futures price", 61.774), ("Strike", 69), ("Volatility", 0.30), ("Risk free rate", 0.06867),
    ("Option type", "call"), ("Exercise style", "american"), ("Steps", STEPS),
    ("Premium style", "futures_style"), ("Terminal smoothing", "black76_step_n_minus_1"),
    ("Day count", "Actual365Fixed"), ("Currency", "ZAR"), ("Unit", "currency"),
    ("Quotation basis", "per_unit_futures_style"), ("Sign convention", "long"),
]
# Workings on the Inputs sheet, referenced from the tree by name.
WORKINGS = [
    ("Term", "=(B6-B5)/365", None), ("Step", "=E5/B13", None), ("Vol step", "=B9*SQRT(E6)", "VOLX"),
    ("Up", "=EXP(E7)", None), ("Down", "=1/E8", None), ("Up probability", "=(1-E9)/(E8-E9)", "PUP"),
    ("Step discount", '=IF(B14="futures_style",1,EXP(-B10*E6))', "DFS"), ("Sign", '=IF(B11="call",1,-1)', "PHI"),
    ("Early exercise", '=IF(B12="american",1,0)', "AMER"), ("Smooth last step", '=IF(B15="black76_step_n_minus_1",1,0)', "SMOOTH"),
]


def node(i, j):
    """The futures price after i steps and j down-moves, written inline."""
    k = i - 2 * j
    return "FUT" if k == 0 else f"FUT*EXP({k}*VOLX)"


def build(out: Path) -> Path:
    wb = Workbook()
    inputs = wb.active
    inputs.title = "Inputs"
    inputs["A1"] = "Listed futures option"
    inputs["A2"] = "Illustrative deal; not market data."
    inputs["A4"], inputs["D4"] = "Inputs", "Workings"
    for row, (label, value) in enumerate(INPUTS, 5):
        inputs.cell(row=row, column=1, value=label)
        cell = inputs.cell(row=row, column=2, value=value)
        if isinstance(value, datetime): cell.number_format = "yyyy-mm-dd"
    for row, (label, formula, name) in enumerate(WORKINGS, 5):
        inputs.cell(row=row, column=4, value=label)
        inputs.cell(row=row, column=5, value=formula)
        if name: wb.defined_names[name] = DefinedName(name, attr_text=f"Inputs!$E${row}")
    wb.defined_names["FUT"] = DefinedName("FUT", attr_text="Inputs!$B$7")
    wb.defined_names["STRK"] = DefinedName("STRK", attr_text="Inputs!$B$8")
    inputs["A22"] = "Premium"
    inputs["B22"] = "=Tree!B2"
    inputs.column_dimensions["A"].width = 22
    inputs.column_dimensions["D"].width = 18

    tree = wb.create_sheet("Tree")
    tree["A1"] = "Step"
    for j in range(STEPS + 1): tree.cell(row=1, column=j + 2, value=j)
    # Rows 35-37: the layer one step before expiry, priced in closed form.
    tree["A35"], tree["A36"], tree["A37"] = "Node price at step N-1", "d1", "Black-76 continuation"
    for j in range(STEPS):
        col = get_column_letter(j + 2)
        tree[f"{col}35"] = f"={node(STEPS - 1, j)}"
        tree[f"{col}36"] = f"=(LN({col}35/STRK)+VOLX^2/2)/VOLX"
        tree[f"{col}37"] = (f"=DFS*PHI*({col}35*_xlfn.NORM.S.DIST(PHI*{col}36,TRUE)"
                            f"-STRK*_xlfn.NORM.S.DIST(PHI*({col}36-VOLX),TRUE))")
    for i in range(STEPS, -1, -1):
        tree.cell(row=i + 2, column=1, value=i)
        for j in range(i + 1):
            col = get_column_letter(j + 2)
            below, below_right = f"{col}{i + 3}", f"{get_column_letter(j + 3)}{i + 3}"
            continuation = f"DFS*(PUP*{below}+(1-PUP)*{below_right})"
            if i == STEPS:
                formula = f"=MAX(PHI*({node(i, j)}-STRK),0)"
            else:
                if i == STEPS - 1: continuation = f"IF(SMOOTH=1,{col}37,{continuation})"
                # Continuation is never negative, so AMER=0 leaves it untouched.
                formula = f"=MAX({continuation},AMER*PHI*({node(i, j)}-STRK))"
            tree[f"{col}{i + 2}"] = formula
    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()
    print(build(args.out))


if __name__ == "__main__":
    main()
