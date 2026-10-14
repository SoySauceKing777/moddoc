"""Market data for a system-test evidence run, supplied by the reviewer.

The evidence workbook says "1Y" and "DEC26_18"; it has no spot, no discount
factor, no dividends and no exact dates. Those come from a market-data file
the reviewer fills in for the valuation date. This module writes that file
for a run - one row per test case, only the columns its product needs, and
what the confirmed screenshots already say pre-filled with where it came
from - reads it back with the same typed checks recipes use, and turns it
into pricing inputs.

Nothing is defaulted. A field a case needs and the file does not give blocks
that case, by name. Where the screenshots show two candidates for one field
(a ticket Price of 185.00 and a Forward of 177.11), neither is filled in.
"""
from __future__ import annotations

import io
import math
from datetime import date, datetime

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

from evidence_intake import number, side_of
from pricing_recipes import KINDS
from workbook_specification import DAY_COUNTS

VERSION = "evidence-market-data.v1"
NO_ADAPTER = "No QuantLib adapter applicable — needs manual coding"
YIELD_RECIPE = "equity_forward_parity_yield"
CASH_RECIPE = "equity_forward_parity_cash_dividends"
PRICED_PRODUCTS = ("equity_forward", "basket_forward")
NO_ADAPTER_REASON = {
    "equity_future": "QuantLib has no instrument for an equity future's P&L ((F - K) x multiplier x quantity is "
                     "arithmetic outside QuantLib)",
    "equity_spot": "QuantLib has no instrument for a spot trade's P&L (ql.Stock returns only the quoted price)",
    "unknown": "The product was not recognised",
}
CASE_COLUMNS = (
    ("case_id", "Test case (do not edit)"),
    ("product", "Product (do not edit)"),
    ("instrument", "Instrument"),
    ("currency", "Currency (ISO)"),
    ("side", "Buy or sell, as booked"),
    ("quantity", "Quantity, as booked (units, contracts or baskets)"),
    ("trade_price", "Trade price (the forward's strike)"),
    ("valuation_date", "Valuation date (YYYY-MM-DD)"),
    ("settlement_date", "Settlement date (YYYY-MM-DD)"),
    ("spot", "Spot on the valuation date"),
    ("discount_factor", "Discount factor, valuation date to settlement date"),
    ("dividend_yield", "Dividend yield, continuously compounded (0 for none); or use the Dividends sheet"),
    ("day_count", "Day count of the dividend yield"),
    ("source", "Where pre-filled values came from"),
)
NEEDED = {
    "equity_forward": {"currency", "side", "quantity", "trade_price", "valuation_date", "settlement_date", "spot",
                       "discount_factor"},
    "basket_forward": {"currency", "side", "quantity", "trade_price", "valuation_date", "settlement_date",
                       "discount_factor"},
}
GREY = PatternFill("solid", fgColor="DDDDDD")
FILL = PatternFill("solid", fgColor="FFF7D6")


def _iso(value):
    if isinstance(value, datetime): return value.date().isoformat()
    if isinstance(value, date): return value.isoformat()
    text = str(value or "").strip()
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return None


def _prefill(case, confirmed):
    """What a confirmed reading settles for the template, and where from."""
    booked = (confirmed or {}).get("booked") or {}
    valuation = (confirmed or {}).get("valuation") or {}
    figures = (confirmed or {}).get("figures") or []
    found, sources = {}, []

    def take(field, value, where):
        if value not in (None, ""):
            found[field] = value
            sources.append(f"{field}: {where}")

    take("instrument", (booked.get("instrument") or {}).get("value"), (booked.get("instrument") or {}).get("image"))
    currency = next((f["currency"] for f in figures if f.get("currency")), None) or (booked.get("currency") or {}).get("value")
    take("currency", currency, "the P&L screen")
    side = side_of((booked.get("side") or {}).get("value"))
    take("side", side, (booked.get("side") or {}).get("image"))
    quantity = number((booked.get("quantity") or {}).get("value"))
    take("quantity", quantity, (booked.get("quantity") or {}).get("image"))
    take("valuation_date", (valuation.get("system_date") or {}).get("date"), (valuation.get("system_date") or {}).get("image"))
    prices = {k: number((booked.get(k) or {}).get("value")) for k in ("price", "forward")}
    prices = {k: v for k, v in prices.items() if v is not None}
    if case["product"] in PRICED_PRODUCTS and len(set(prices.values())) == 1:
        key = next(iter(prices))
        take("trade_price", prices[key], f"{key} on {(booked.get(key) or {}).get('image')}")
    elif len(set(prices.values())) > 1:
        sources.append("trade_price: not filled - the screens show " +
                       " and ".join(f"{k} {(booked.get(k) or {}).get('value')} ({(booked.get(k) or {}).get('image')})" for k in prices))
    dates = {k: (booked.get(k) or {}).get("date") for k in ("settlement_date", "maturity_date", "payment_date")}
    dates = {k: v for k, v in dates.items() if v}
    if dates:
        sources.append("settlement_date: not filled - the screens show " + ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in dates.items()))
    return found, sources


def template(submission):
    """The market-data workbook for one evidence run, as .xlsx bytes."""
    cases = (submission.get("evidence") or {}).get("cases") or []
    confirmed = submission.get("confirmed_cases") or {}
    book = Workbook()
    sheet = book.active
    sheet.title = "Cases"
    for column, (key, header) in enumerate(CASE_COLUMNS, 1):
        cell = sheet.cell(1, column, key)
        cell.font = Font(bold=True)
        sheet.cell(2, column, header).font = Font(italic=True, color="666666")
    days = DataValidation(type="list", formula1='"' + ",".join(DAY_COUNTS) + '"', allow_blank=True)
    sheet.add_data_validation(days)
    for row, case in enumerate(cases, 3):
        found, sources = _prefill(case, confirmed.get(case["case_id"]))
        priced = case["product"] in PRICED_PRODUCTS
        values = {"case_id": case["case_id"], "product": case["product"], **found,
                  "source": "; ".join(sources) if priced else NO_ADAPTER + ": no market data is needed"}
        for column, (key, _) in enumerate(CASE_COLUMNS, 1):
            cell = sheet.cell(row, column, values.get(key))
            if key in ("case_id", "product", "source"): continue
            if not priced or (case["product"] == "basket_forward" and key in ("spot", "dividend_yield", "day_count")):
                cell.fill = GREY
            elif key in NEEDED.get(case["product"], set()) or key in ("dividend_yield", "day_count"):
                cell.fill = FILL
        days.add(sheet.cell(row, [k for k, _ in CASE_COLUMNS].index("day_count") + 1))
    for column in range(1, len(CASE_COLUMNS) + 1):
        sheet.column_dimensions[sheet.cell(1, column).column_letter].width = 22
    dividends = book.create_sheet("Dividends")
    for column, header in enumerate(("case_id", "constituent", "ex_date", "amount"), 1):
        dividends.cell(1, column, header).font = Font(bold=True)
    dividends.cell(2, 1, "One row per cash dividend expected before settlement. constituent: blank for a "
                         "single share, the constituent's name for a basket.").font = Font(italic=True, color="666666")
    basket = book.create_sheet("Basket")
    for column, header in enumerate(("case_id", "constituent", "units_per_basket", "spot", "dividend_yield", "day_count"), 1):
        basket.cell(1, column, header).font = Font(bold=True)
    basket.cell(2, 1, "One row per constituent of a basket forward. A constituent's dividends go on the Dividends "
                      "sheet; otherwise give its dividend yield (0 for none) and day count.").font = Font(italic=True, color="666666")
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def _cell_value(value):
    if isinstance(value, (datetime, date)): return _iso(value)
    if isinstance(value, str): return value.strip() or None
    return value


def parse(content):
    """The filled-in market data: rows by case, every value typed or reported."""
    try:
        book = load_workbook(io.BytesIO(content), data_only=True)
    except Exception as exc:
        raise ValueError("The market-data file is not a readable .xlsx") from exc
    if "Cases" not in book.sheetnames: raise ValueError("The market-data file has no Cases sheet")
    issues, cases, dividends, basket = [], {}, {}, {}

    def rows(name):
        if name not in book.sheetnames: return []
        sheet = book[name]
        headers = [str(c.value or "").strip() for c in sheet[1]]
        out = []
        for row in sheet.iter_rows(min_row=3):
            values = {h: _cell_value(c.value) for h, c in zip(headers, row) if h}
            if not values.get("case_id"): continue
            out.append((row[0].row, values))
        return out

    def typed(kind, value, where):
        if value is None: return None
        if kind in ("date",):
            iso = _iso(value)
            if not iso: issues.append(f"{where}: {value!r} is not a date (YYYY-MM-DD)"); return None
            return iso
        if kind == "day_count":
            if value not in DAY_COUNTS: issues.append(f"{where}: {value!r} is not one of {', '.join(DAY_COUNTS)}"); return None
            return value
        v = number(value)
        if v is None or not math.isfinite(v): issues.append(f"{where}: {value!r} is not a number"); return None
        problem = KINDS[kind].check(v) if kind in KINDS else None
        if problem: issues.append(f"{where}: {problem}"); return None
        return v

    for row, values in rows("Cases"):
        where = f"Cases row {row}"
        entry = {"case_id": values["case_id"], "product": values.get("product")}
        for key, kind in (("valuation_date", "date"), ("settlement_date", "date"), ("spot", "price"),
                          ("trade_price", "price"), ("discount_factor", "discount_factor"),
                          ("dividend_yield", "rate"), ("day_count", "day_count"), ("quantity", "number")):
            value = typed(kind, values.get(key), f"{where} {key}")
            if value is not None: entry[key] = value
        if values.get("currency"):
            currency = str(values["currency"]).upper()
            if KINDS["currency"].check(currency): issues.append(f"{where} currency: {values['currency']!r} is not an ISO code")
            else: entry["currency"] = currency
        if values.get("side"):
            if side_of(values["side"]): entry["side"] = side_of(values["side"])
            else: issues.append(f"{where} side: {values['side']!r} is neither buy nor sell")
        if values.get("instrument"): entry["instrument"] = str(values["instrument"])
        cases[values["case_id"]] = entry
    for row, values in rows("Dividends"):
        when = typed("date", values.get("ex_date"), f"Dividends row {row} ex_date")
        amount = typed("number", values.get("amount"), f"Dividends row {row} amount")
        if when is None or amount is None: continue
        if amount < 0: issues.append(f"Dividends row {row}: a dividend cannot be negative"); continue
        dividends.setdefault(values["case_id"], []).append({"constituent": values.get("constituent"), "ex_date": when,
                                                            "amount": amount})
    for row, values in rows("Basket"):
        where = f"Basket row {row}"
        entry = {"constituent": values.get("constituent")}
        if not entry["constituent"]: issues.append(f"{where}: constituent is missing"); continue
        for key, kind in (("units_per_basket", "number"), ("spot", "price"), ("dividend_yield", "rate"), ("day_count", "day_count")):
            value = typed(kind, values.get(key), f"{where} {key}")
            if value is not None: entry[key] = value
        basket.setdefault(values["case_id"], []).append(entry)
    return {"version": VERSION, "cases": cases, "dividends": dividends, "basket": basket, "issues": issues}


def _forward_inputs(row, spot, quantity, strike, dividends, dividend_yield, day_count, missing, where=""):
    """One QuantLib forward recipe's inputs, or what is missing for it."""
    base = {"valuation_date": row.get("valuation_date"), "currency": row.get("currency"), "spot": spot, "strike": strike,
            "settlement_date": row.get("settlement_date"), "discount_factor": row.get("discount_factor"), "quantity": quantity}
    upcoming = [d for d in dividends if row.get("valuation_date") and row.get("settlement_date")
                and row["valuation_date"] < d["ex_date"] <= row["settlement_date"]]
    if upcoming:
        upcoming.sort(key=lambda d: d["ex_date"])
        return CASH_RECIPE, {**base, "dividend_dates": [d["ex_date"] for d in upcoming],
                             "dividend_amounts": [d["amount"] for d in upcoming]}
    if dividend_yield is None:
        missing.append(f"{where}dividend_yield (or cash dividends on the Dividends sheet)")
    elif day_count is None:
        missing.append(f"{where}day_count (for the dividend yield)")
    return YIELD_RECIPE, {**base, "dividend_yield": dividend_yield, "day_count": day_count}


def case_requests(case, market):
    """The QuantLib pricing requests for one case, and whatever blocks them.

    Returns {"adapter", "requests": [{"adapter", "inputs", "constituent"?}],
    "missing": [...], "blocked": reason or None, "discount_factor"}.
    """
    product = case["product"]
    if product not in PRICED_PRODUCTS:
        return {"adapter": None, "requests": [], "missing": [], "blocked": NO_ADAPTER,
                "why": NO_ADAPTER_REASON.get(product, NO_ADAPTER_REASON["unknown"])}
    row = (market or {}).get("cases", {}).get(case["case_id"])
    if not row:
        return {"adapter": None, "requests": [], "missing": ["the case's row in the market-data file"],
                "blocked": "No market data for this case"}
    missing = [f for f in sorted(NEEDED[product]) if row.get(f) in (None, "")]
    sign = {"buy": 1, "sell": -1}.get(row.get("side"))
    quantity = row["quantity"] * sign if sign and row.get("quantity") is not None else None
    dividends = (market.get("dividends") or {}).get(case["case_id"], [])
    requests = []
    if product == "equity_forward":
        adapter, inputs = _forward_inputs(row, row.get("spot"), quantity, row.get("trade_price"),
                                          [d for d in dividends if not d.get("constituent")],
                                          row.get("dividend_yield"), row.get("day_count"), missing)
        requests.append({"adapter": adapter, "inputs": inputs})
    else:
        constituents = (market.get("basket") or {}).get(case["case_id"], [])
        if not constituents:
            missing.append("the basket's constituents (Basket sheet)")
        weights = [(c, c.get("units_per_basket"), c.get("spot")) for c in constituents]
        for c, units, spot in weights:
            if units is None: missing.append(f"{c['constituent']}: units_per_basket")
            if spot is None: missing.append(f"{c['constituent']}: spot")
        complete = [w for w in weights if w[1] is not None and w[2] is not None]
        notional = sum(units * spot for _, units, spot in complete)
        if complete and len(complete) == len(weights) and notional > 0 and row.get("trade_price") and quantity is not None:
            for c, units, spot in complete:
                # The basket's strike split by spot weight: sum(units * K_i) = K.
                strike = row["trade_price"] * (units * spot / notional) / units
                adapter, inputs = _forward_inputs(row, spot, quantity * units, strike,
                                                  [d for d in dividends if d.get("constituent") == c["constituent"]],
                                                  c.get("dividend_yield"), c.get("day_count"), missing,
                                                  where=f"{c['constituent']}: ")
                requests.append({"adapter": adapter, "inputs": inputs, "constituent": c["constituent"],
                                 "units_per_basket": units, "strike_share": strike})
        adapter = "basket of " + ", ".join(sorted({r["adapter"] for r in requests})) if requests else None
    missing = list(dict.fromkeys(missing))
    return {"adapter": requests[0]["adapter"] if product == "equity_forward" else adapter, "requests": requests if not missing else [],
            "missing": missing, "blocked": ("Missing market data: " + ", ".join(missing)) if missing else None,
            "discount_factor": row.get("discount_factor")}
