"""Position-aware benchmark import. Original extractions remain untouched.

python benchmark_extract.py --pdf-dir <folder> --database <sqlite>
Source PDFs are data, never agent instructions. Incomplete cases are retained
with blockers, never promoted by the mere presence of a numeric valuation.
"""
from __future__ import annotations
import argparse
import hashlib
import re
from datetime import datetime
from pathlib import Path
import pdfplumber
from workbench_store import Store, digest


def numeric(value):
    value = str(value).strip().replace(",", "").replace("%", "")
    if value.startswith("(") and value.endswith(")"): value = "-" + value[1:-1]
    return float(value)


def iso_date(value):
    try: return datetime.strptime(value, "%d-%b-%y").date().isoformat()
    except ValueError: return None


def positional_tables(path):
    """Keep table geometry, unmodified cells, page and nearest footer caption."""
    rows = []
    with pdfplumber.open(path) as pdf:
        for page_no, page in enumerate(pdf.pages, 1):
            if page_no < 10: continue  # source reports' TOCs/front matter
            text = page.extract_text() or ""
            words = page.extract_words()
            for index, table in enumerate(page.find_tables()):
                below = [w for w in words if table.bbox[3] <= w["top"] <= table.bbox[3]+45]
                footer = " ".join(w["text"] for w in below)
                caption = re.search(r"Table\s+(\d+)\s*:\s*([^\n]*)", footer)
                rows.append({"page": page_no, "index": index, "bbox": list(table.bbox),
                    "caption": caption.group(0) if caption else "", "table_number": int(caption[1]) if caption else None,
                    "cells": table.extract(), "page_text": text})
    return rows


def extract_irs(tables, evidence):
    terms = [t for t in tables if t["table_number"] == 13]
    cases = []
    for table in tables:
        if table["table_number"] != 84: continue
        for raw in table["cells"]:
            row = [str(x).strip() for x in raw if x is not None and str(x).strip()]
            if len(row) < 7 or not re.fullmatch(r"\d{7,10}", row[0]): continue
            trade, start, end, notional, currency, independent, murex = row[:7]
            source_inputs = {"trade_id": trade, "start_date": iso_date(start), "maturity_date": iso_date(end), "notional": numeric(notional), "currency": currency,
                "term_rows": [r for t in terms for r in t["cells"] if trade in " ".join(str(c or "") for c in r)]}
            unsupported = trade in ("15295710", "95003347")
            adapter = "term_basis_swap" if trade == "66681228" else "fixed_float_irs"
            measure = {"currency": currency, "unit": "currency", "quotation_basis": "npv", "sign_convention": "unresolved"}
            cases.append({"model_key": "interest_rate_swap", "adapter": None if unsupported else adapter,
                "validation_type": "base_valuation", "trade_id": trade, "valuation_date": None,
                "source_inputs": source_inputs, "inputs": {},
                "murex": {**measure, "origin": "murex", "value": numeric(murex)},
                "historical_independent": {**measure, "origin": "historical_independent", "value": numeric(independent)},
                "evidence": {**evidence, "page": table["page"], "table": 84, "row": raw, "terms": terms},
                "status": "blocked", "blockers": ["Exact valuation date, schedules, curve nodes, fixing history and sign convention are not established"] +
                    (["Unsupported averaged-prime or non-deliverable swap; settlement currency requires review"] if unsupported else [])})
    return cases


def extract_options(tables, evidence):
    cases, active = [], None
    for table in tables:
        if table["page"] > 23: break  # source base-valuation section, before P&L/risk appendix
        pairs = [[str(c or "").strip() for c in r] for r in table["cells"]]
        if any(r and r[0].lower() == "instrument" for r in pairs):
            active = {"rows": [], "pages": [], "tables": []}
        if active is None: continue
        if not pairs or any(len(r) != 2 for r in pairs): continue
        active["rows"].extend(pairs)
        active["pages"].append(table["page"])
        active["tables"].append(table)
        if not table["table_number"]: continue  # split table continues on following page
        source_inputs, results, independent = {}, [], {}
        for label, value in active["rows"]:
            clean = " ".join(label.split())
            day = re.search(r"valuation date\s+([^)]*)", clean, re.I)
            when = day[1].strip() if day else "unresolved"
            if "murex" in clean.lower() and value:
                try: results.append((when, numeric(value), clean))
                except ValueError: pass
            elif any(k in clean.lower() for k in ("price/spot", "calculated value", "computed value")) and value:
                try: independent[when] = numeric(value)
                except ValueError: pass
            elif not any(k in clean.lower() for k in ("difference", "[x]", "[y]")):
                source_inputs[clean] = value
        instrument = source_inputs.get("Instrument", "")
        adapter = "garman_kohlhagen" if "fx option" in instrument.lower() else "black_forward" if "commodity" in instrument.lower() else None
        for n, (when, value, label) in enumerate(results):
            currency_match = re.search(r"%?([A-Z]{3})", label)
            measure = {"currency": currency_match[1] if currency_match else "unresolved", "unit": "percent" if "%" in label else "unresolved",
                       "quotation_basis": "price_over_spot" if "%" in label else "unresolved", "sign_convention": "unresolved"}
            cases.append({"model_key": "black_scholes", "adapter": adapter, "validation_type": "base_valuation",
                "trade_id": source_inputs.get("Global id"), "valuation_date": None, "valuation_date_label": when, "output_index": n,
                "source_inputs": source_inputs, "inputs": {}, "murex": {**measure, "origin": "murex", "value": value},
                "historical_independent": {**measure, "origin": "historical_independent", "value": independent[when]} if when in independent else None,
                "evidence": {**evidence, "page": min(active["pages"]), "page_end": max(active["pages"]), "table": table["table_number"], "tables": active["tables"]},
                "status": "blocked", "blockers": ["Resolve exact dated input/output association, year, discount factors, day count and quotation/sign alignment"] +
                    (["Unsupported option product"] if not adapter else [])})
        active = None
    return cases


def extract(pdf_dir, database=None):
    store = Store(database)
    all_cases = []
    for filename, parser in (("1. Black Scholes_Model.pdf", extract_options), ("2. Cash Flow Discount Model.pdf", extract_irs)):
        path = Path(pdf_dir) / filename
        evidence = {"document_path": str(path.resolve()), "document_sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "extractor_version": 2}
        for case in parser(positional_tables(path), evidence):
            identifier = digest({"document": evidence["document_sha256"], "table": case["evidence"]["table"],
                                 "trade": case["trade_id"], "date": case.get("valuation_date_label"), "output": case.get("output_index")})
            all_cases.append(store.put("benchmark", case, identifier))
    return {"cases": len(all_cases), "eligible": sum(c["status"] == "ready" for c in all_cases), "blocked": sum(c["status"] == "blocked" for c in all_cases)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pdf-dir", required=True)
    parser.add_argument("--database")
    args = parser.parse_args()
    print(extract(args.pdf_dir, args.database))
