"""A system-test evidence workbook: trades booked in Murex, and what Murex showed.

Such a workbook computes nothing. It records booking instructions - one block
per test case, a ticket of labelled values - the contract each booking
produced, and screenshots of Murex's screens. Looking for a model in it finds
nothing to cite. This reads it for what it is: a list of test cases, each
with its planned ticket (every value citing its cell), its contract number,
the screenshots anchored inside its rows, the notes that change how it must
be checked, and any formula the tester wrote beside it.

Deterministic, no agent. What it cannot place it reports as an issue rather
than guessing: a value with no label beside it is never assumed to be the
price.
"""
from __future__ import annotations

import posixpath
import re
import zipfile
from datetime import date, datetime
from pathlib import Path

from openpyxl import load_workbook

TICKET_LABELS = {
    "instrument": ("instrument",),
    "side": ("buy/sell", "buy / sell", "direction"),
    "quantity": ("quantity", "qty", "nominal"),
    "price": ("price", "trade price"),
    "settlement_date": ("settlement date",),
    "settlement_type": ("settlement type",),
    "maturity_period": ("maturity period", "maturity"),
    "basket": ("basket",),
    "portfolio": ("portfolio",),
    "counterparty": ("counterpart", "counterparty"),
}
LABEL_INDEX = {alias: field for field, aliases in TICKET_LABELS.items() for alias in aliases}
PRODUCTS = (("FUTURE", "equity_future"), ("FORWARD", "equity_forward"), ("EQUIT", "equity_spot"))
PRODUCT_LABELS = {"equity_spot": "Spot equity / index trade", "equity_forward": "Equity forward",
                  "basket_forward": "Basket forward", "equity_future": "Equity future", "unknown": "Unrecognised product"}
FLAGS = (
    ("settlement_test", re.compile(r"backdat|settlement date today|to be able to do ex", re.I),
     "Booked backdated so it expires or exercises overnight: check the settlement amount, not a mark-to-market value"),
    ("theoretical_price", re.compile(r"no closing price|theo(retical)? price", re.I),
     "No closing price was saved: Murex valued it on a theoretical price"),
    ("maturity_substituted", re.compile(r"no price when using|new maturity label", re.I),
     "The maturity the ticket names had no price; the tester used another one"),
)
_BLOCK = re.compile(r"^\s*TEST\s*CASE\s*(\d+)\s*[-–:]?\s*(.*)$", re.I)
_CONTRACT = re.compile(r"contract\s*(?:number|nb|no)?[^0-9]{0,20}(\d{6,})", re.I)
_USE_CASE = re.compile(r"use\s*case\s*(\d+)", re.I)


def _text(value):
    if value is None: return ""
    if isinstance(value, (datetime, date)): return value.date().isoformat() if isinstance(value, datetime) else value.isoformat()
    return str(value).strip()


def _plain(value):
    """A cell's value as data: dates as ISO strings, everything else as stored."""
    if isinstance(value, datetime):
        return value.date().isoformat() if (value.hour, value.minute, value.second) == (0, 0, 0) else value.isoformat()
    if isinstance(value, date): return value.isoformat()
    return value


def number(value):
    """A number from a cell or a screen field ('1,000.00', '-101,451,326'), else None."""
    if isinstance(value, bool): return None
    if isinstance(value, (int, float)): return float(value)
    text = str(value or "").strip().replace(",", "").replace(" ", "").replace(" ", "")
    if text in ("-0", "+0"): return 0.0
    try: return float(text)
    except ValueError: return None


def side_of(value):
    text = _text(value).lower()
    if text.startswith("buy"): return "buy"
    if text.startswith("sell"): return "sell"
    return None


# ---------------------------------------------------------------------------
# Screenshots: which image sits on which sheet rows.
# ---------------------------------------------------------------------------

def _attr(tag, name):
    found = re.search(r'(?:^|\s)' + re.escape(name) + r'\s*=\s*"([^"]*)"', tag)
    return found.group(1) if found else None


def _rels(archive, part):
    """A part's relationships, Id -> part name. Attributes in any order; a
    Target is relative to the part's folder, or absolute from the package root
    (Excel writes the one, openpyxl the other)."""
    folder, name = posixpath.split(part)
    path = posixpath.join(folder, "_rels", name + ".rels")
    if path not in archive.namelist(): return {}
    text = archive.read(path).decode("utf-8", "ignore")
    out = {}
    for tag in re.findall(r"<Relationship\b[^>]*>", text):
        rid, target = _attr(tag, "Id"), _attr(tag, "Target")
        if not rid or not target or _attr(tag, "TargetMode") == "External": continue
        out[rid] = posixpath.normpath(target.lstrip("/") if target.startswith("/") else posixpath.join(folder, target))
    return out


_P = r"(?:\w+:)?"     # any namespace prefix, or none


def anchored_images(path):
    """Every picture with the sheet and rows it is anchored to (1-based rows)."""
    with zipfile.ZipFile(path) as archive:
        workbook = archive.read("xl/workbook.xml").decode("utf-8", "ignore")
        sheets = _rels(archive, "xl/workbook.xml")
        found = []
        for tag in re.findall(r"<(?:\w+:)?sheet\b[^>]*>", workbook):
            name, rid = _attr(tag, "name"), _attr(tag, "r:id")
            part = sheets.get(rid)
            if not name or not part: continue
            for drawing in (t for t in _rels(archive, part).values() if "/drawings/" in t and t.endswith(".xml")):
                if drawing not in archive.namelist(): continue
                xml = archive.read(drawing).decode("utf-8", "ignore")
                targets = _rels(archive, drawing)
                for anchor in re.findall(rf"<{_P}(?:twoCellAnchor|oneCellAnchor)\b.*?</{_P}(?:twoCellAnchor|oneCellAnchor)>", xml, re.S):
                    start = re.search(rf"<{_P}from>\s*<{_P}col>(\d+)</{_P}col>.*?<{_P}row>(\d+)</{_P}row>", anchor, re.S)
                    end = re.search(rf"<{_P}to>\s*<{_P}col>(\d+)</{_P}col>.*?<{_P}row>(\d+)</{_P}row>", anchor, re.S)
                    embed = re.search(r'r:embed="([^"]+)"', anchor)
                    media = targets.get(embed.group(1)) if embed else None
                    if not start or not media or media not in archive.namelist(): continue
                    info = archive.getinfo(media)
                    found.append({"image": posixpath.splitext(posixpath.basename(media))[0], "part": media,
                                  "sheet": html_unescape(name), "row": int(start.group(2)) + 1,
                                  "to_row": int(end.group(2)) + 1 if end else int(start.group(2)) + 1,
                                  "column": int(start.group(1)) + 1, "bytes": info.file_size,
                                  "media_type": "image/png" if media.lower().endswith(".png") else
                                                "image/jpeg" if media.lower().endswith((".jpg", ".jpeg")) else None})
    return found


def html_unescape(text):
    return text.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"').replace("&apos;", "'")


def read_image(path, part):
    """The bytes of one picture, by its part name; only names `anchored_images` lists."""
    if not re.fullmatch(r"xl/media/[A-Za-z0-9_.-]+", part or ""): raise ValueError("Not an image part")
    with zipfile.ZipFile(path) as archive:
        return archive.read(part)


# ---------------------------------------------------------------------------
# Contract numbers.
# ---------------------------------------------------------------------------

def trade_numbers(wb):
    """Rows of a 'Use Case | Testcase | Contract Nb' table, with the use case carried down."""
    rows = []
    for ws in wb:
        header = None
        current = None
        for row in ws.iter_rows():
            cells = {c.column: c for c in row if c.value is not None}
            texts = {col: _text(c.value).lower() for col, c in cells.items()}
            if any("contract" in t for t in texts.values()) and any("testcase" in t.replace(" ", "") for t in texts.values()):
                header = {key: next((col for col, t in texts.items() if probe(t)), None) for key, probe in
                          (("use_case", lambda t: t.startswith("use case")),
                           ("test", lambda t: "testcase" in t.replace(" ", "")),
                           ("contract", lambda t: "contract" in t))}
                current = None
                continue
            if not header or not header["test"] or not header["contract"]: continue
            if header["use_case"] and header["use_case"] in cells:
                current = (_text(cells[header["use_case"]].value), cells[header["use_case"]].coordinate)
            test = cells.get(header["test"]); contract = cells.get(header["contract"])
            if not test or not contract: continue
            number_match = re.search(r"(\d+)", _text(test.value))
            if not number_match: continue
            label = current[0] if current else ""
            rows.append({"sheet": ws.title, "use_case": label, "use_case_number": int(_USE_CASE.search(label).group(1))
                         if _USE_CASE.search(label) else None,
                         "product": product_of(label) if label else None,
                         "test": int(number_match.group(1)), "contract": re.sub(r"\D", "", _text(contract.value)),
                         "cell": contract.coordinate})
    return rows


def product_of(text):
    upper = str(text or "").upper()
    return next((product for key, product in PRODUCTS if key in upper), None)


# ---------------------------------------------------------------------------
# Test-case blocks.
# ---------------------------------------------------------------------------

def parse(path):
    """Every test case in the workbook, as data a reviewer can check cell by cell."""
    path = Path(path)
    wb = load_workbook(path, data_only=False)
    values = load_workbook(path, data_only=True)
    images = anchored_images(path)
    contracts = trade_numbers(wb)
    cases, issues = [], []
    for ws in wb:
        heading = next((_text(ws.cell(r, 1).value) for r in range(1, min(ws.max_row, 5) + 1) if _text(ws.cell(r, 1).value)), "")
        use_case = _USE_CASE.search(heading)
        starts = [(c.row, c) for c in ws["A"] if _BLOCK.match(_text(c.value))]
        if not starts: continue
        sheet_product = product_of(heading)
        # Pictures can sit below the last used row; the last block runs to them.
        last_row = max([ws.max_row] + [i["to_row"] for i in images if i["sheet"] == ws.title])
        for index, (start, title_cell) in enumerate(starts):
            end = starts[index + 1][0] - 1 if index + 1 < len(starts) else last_row
            number_, title = _BLOCK.match(_text(title_cell.value)).groups()
            case = {"case_id": f"{ws.title}-TC{number_}", "sheet": ws.title, "heading": heading,
                    "use_case_number": int(use_case.group(1)) if use_case else None, "test": int(number_),
                    "title": _text(title_cell.value), "title_cell": title_cell.coordinate, "rows": [start, end],
                    "ticket": {}, "unlabelled": [], "notes": [], "flags": [], "contract": None,
                    "booked_references": [], "tester_checks": [], "images": [], "issues": []}
            in_ticket = False
            for row in ws.iter_rows(min_row=start, max_row=end):
                for cell in row:
                    text = _text(cell.value)
                    if not text: continue
                    for flag, pattern, meaning in FLAGS:
                        if pattern.search(text) and not any(f["flag"] == flag for f in case["flags"]):
                            case["flags"].append({"flag": flag, "cell": cell.coordinate, "text": text[:300], "meaning": meaning})
                    contract = _CONTRACT.search(text) if "contract" in text.lower() and "booked" in text.lower() else None
                    if contract and not case["contract"]:
                        case["contract"] = {"value": contract.group(1), "cell": cell.coordinate}
                    if text.upper() == "NB":
                        # Murex's own transaction number for the booking, beside its label.
                        neighbour = ws.cell(cell.row, cell.column + 1)
                        if neighbour.value is not None:
                            case["booked_references"].append({"label": text, "value": _text(neighbour.value),
                                                              "cell": neighbour.coordinate})
                    if cell.data_type == "f":
                        label = ws.cell(cell.row, cell.column - 1) if cell.column > 1 else None
                        cached = values[ws.title][cell.coordinate].value
                        context = []
                        for r in range(max(start, cell.row - 4), cell.row):
                            l, v = ws.cell(r, cell.column - 1), ws.cell(r, cell.column)
                            if l.value is not None or v.value is not None:
                                context.append({"label": _text(l.value), "label_cell": l.coordinate,
                                                "value": _plain(v.value), "cell": v.coordinate})
                        case["tester_checks"].append({"cell": f"{ws.title}!{cell.coordinate}", "sheet": ws.title,
                                                      "coordinate": cell.coordinate, "formula": cell.value,
                                                      "label": _text(label.value) if label is not None else "",
                                                      "label_cell": label.coordinate if label is not None else None,
                                                      "cached_value": cached, "context": context})
                # The ticket: label in A, value in B, a note in C.
                label = _text(ws.cell(row[0].row, 1).value)
                value_cell = ws.cell(row[0].row, 2)
                field = LABEL_INDEX.get(label.lower().rstrip(":")) if label else None
                if field and field not in case["ticket"]:
                    in_ticket = True
                    note = ws.cell(row[0].row, 3)
                    case["ticket"][field] = {"value": _plain(value_cell.value), "cell": value_cell.coordinate,
                                             "label_cell": f"A{row[0].row}",
                                             **({"note": _text(note.value), "note_cell": note.coordinate} if note.value is not None else {})}
                elif in_ticket and not label and value_cell.value is not None and row[0].row > start:
                    # A value with no label inside the ticket: reported, never assumed.
                    case["unlabelled"].append({"value": _plain(value_cell.value), "cell": value_cell.coordinate})
                elif in_ticket and label and not field and not _BLOCK.match(label):
                    in_ticket = False if case["ticket"] else in_ticket
            basket = _text((case["ticket"].get("basket") or {}).get("value")).lower() in ("yes", "y", "true")
            product = "basket_forward" if basket and sheet_product == "equity_forward" else (sheet_product or product_of(title) or "unknown")
            case["product"], case["product_label"] = product, PRODUCT_LABELS[product]
            case["images"] = [{k: i[k] for k in ("image", "part", "row", "to_row", "column", "bytes", "media_type")}
                              for i in images if i["sheet"] == ws.title and start <= i["row"] <= end]
            listed = [c for c in contracts if c["test"] == case["test"] and c["use_case_number"] == case["use_case_number"]
                      and (c["product"] is None or c["product"] == sheet_product)]
            if len(listed) == 1:
                case["trade_numbers"] = listed[0]
                if case["contract"] and case["contract"]["value"] != listed[0]["contract"]:
                    case["issues"].append(f"Contract {case['contract']['value']} at {case['contract']['cell']} differs from "
                                          f"{listed[0]['contract']} in {listed[0]['sheet']}!{listed[0]['cell']}")
                elif not case["contract"]:
                    case["contract"] = {"value": listed[0]["contract"], "cell": f"{listed[0]['sheet']}!{listed[0]['cell']}"}
            elif len(listed) > 1:
                case["issues"].append("More than one contract-number row matches this test case")
            if not case["contract"]: case["issues"].append("No contract number is recorded for this test case")
            for item in case["unlabelled"]:
                case["issues"].append(f"{ws.title}!{item['cell']} holds {item['value']!r} with no label beside it; "
                                      "it is not used until a reviewer says what it is")
            if not case["images"]: case["issues"].append("No screenshot is anchored inside this test case's rows")
            cases.append(case)
    if not cases:
        issues.append("No 'TEST CASE n' blocks were found; this does not read as system-test evidence")
    counts = {}
    for case in cases: counts[case["product"]] = counts.get(case["product"], 0) + 1
    return {"version": "evidence-intake.v1", "cases": cases, "trade_numbers": contracts, "issues": issues,
            "images": len(images), "products": counts}


# ---------------------------------------------------------------------------
# Booking check: the planned ticket against what was booked.
# ---------------------------------------------------------------------------

BOOKING_FIELDS = ("instrument", "side", "quantity", "price", "settlement_type")


def booking_findings(case, booked):
    """Every field the ticket planned that the booking shows differently.

    `booked` is {field: {"value", "image"}} as read from the screenshots (and
    confirmed by a reviewer). Numbers are compared exactly at the precision
    shown - 185 and 185.00 agree, 10,000 and 1,000 do not - and text without
    regard to case or surrounding space.
    """
    findings = []
    for field in BOOKING_FIELDS:
        planned, shown = case["ticket"].get(field), (booked or {}).get(field)
        if not planned or not shown or shown.get("value") in (None, ""): continue
        if field in ("quantity", "price"):
            a, b = number(planned["value"]), number(shown["value"])
            same = a is not None and b is not None and a == b
        elif field == "side":
            same = side_of(planned["value"]) == side_of(shown["value"])
        else:
            same = _text(planned["value"]).lower().replace(" ", "") == _text(shown["value"]).lower().replace(" ", "")
        if not same:
            findings.append({"case_id": case["case_id"], "field": field,
                             "planned": planned["value"], "planned_cell": f"{case['sheet']}!{planned['cell']}",
                             "booked": shown["value"], "booked_image": shown.get("image"),
                             "message": f"{field.replace('_', ' ')}: the instructions say {_shown(planned['value'])} "
                                        f"({case['sheet']}!{planned['cell']}); Murex shows {_shown(shown['value'])}"
                                        + (f" ({shown['image']})" if shown.get("image") else "")})
    return findings


def _shown(value):
    """A value as a reviewer reads it: 10,000 rather than 10000."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"{value:,.0f}" if float(value).is_integer() else f"{value:,}"
    return str(value)
