"""A small system-test evidence workbook, built the way the desk's are."""
from __future__ import annotations

import base64

from openpyxl import Workbook
from openpyxl.drawing.image import Image as XLImage
from PIL import Image as PILImage


def _png(tmp_path, name, colour):
    path = tmp_path / f"{name}.png"
    PILImage.new("RGB", (40, 24), colour).save(path)
    return XLImage(str(path))


def evidence_workbook(tmp_path, *, name="evidence.xlsx", trade_nrs_contract=202300615):
    book = Workbook()
    nrs = book.active
    nrs.title = "TradeNrs"
    nrs.append(["Use Case", "Testcase", "Contract Nb", "Portfolio"])
    nrs.append(["Use Case 10\n(Equity Forwards)", "Testcase 1", trade_nrs_contract, "LGL"])
    nrs.append([None, "Testcase 2", 202300616, "LGL"])
    nrs.append([])
    nrs.append(["Use Case", "Testcase", "Contract Nb", "Portfolio"])
    nrs.append(["Use Case 10 (Equity Future)", "Testcase 1", 202300597, "LGL"])

    forward = book.create_sheet("UC10_FORW")
    forward["A1"] = "USE CASE 10: EQD FORWARD"
    forward["A6"] = "TEST CASE 1 - SINGLE TOP40 EQUITY FOR PHYSICAL SETTLEMENT"
    for row, (label, value) in enumerate([("Instrument", "ABG"), ("Settlement date", "2Y"), ("Buy/Sell", "Buy"),
                                          ("Settlement type", "Delivery"), ("Quantity", 10000), ("Price", 185),
                                          ("Portfolio", "LGL"), ("Counterpart", "SAFEX")], 7):
        forward.cell(row, 1, label)
        forward.cell(row, 2, value)
    forward["C10"] = "Can change field for single equity using drop down"
    forward.add_image(_png(tmp_path, "abg_ticket", "white"), "A16")
    forward["A30"] = 'Contract booked (Contract number: "202300615").'
    forward.add_image(_png(tmp_path, "abg_pnl", "grey"), "A32")
    forward["A40"] = "TEST CASE 2 - MSCI INDEX"
    forward["H40"] = "Need to book backdated with Settlement date today to be able to do exe"
    for row, (label, value) in enumerate([("Instrument", "MSCI WORLD INDX"), ("Settlement date", "3Y"), ("Buy/Sell", "Buy"),
                                          ("Quantity", 15000)], 41):
        forward.cell(row, 1, label)
        forward.cell(row, 2, value)
    forward["B45"] = 625                                   # no label: the price, perhaps - never assumed
    forward["A46"] = "Portfolio"
    forward["B46"] = "LGL"
    forward["A50"] = 'Contract booked (Contract number: "202300616").'
    forward.add_image(_png(tmp_path, "msci_pnl", "black"), "A52")

    future = book.create_sheet("UC10_FUT")
    future["A1"] = "USE CASE 10: EQD FUTURE"
    future["A6"] = "TEST CASE 1 - MSCI INDEX"
    for row, (label, value) in enumerate([("Instrument", "MSCI WLD IDX FT"), ("Maturity period", "DEC26_18"),
                                          ("Buy/Sell", "Buy"), ("Quantity", 1000)], 7):
        future.cell(row, 1, label)
        future.cell(row, 2, value)
    future["O9"] = "NB"
    future["P9"] = 201574036
    future["AK8"] = "no closing price saved for today (US market)"
    future["AK9"] = "theo price (fwd price of index)"
    future["AL9"] = 14392.5783705232
    future["AK10"] = "MV (non disc)"
    future["AL10"] = "=(AL9-10490)*10*1000"
    future.add_image(_png(tmp_path, "msci_future", "blue"), "A12")
    path = tmp_path / name
    book.save(path)
    return path


def encoded(path):
    return base64.b64encode(path.read_bytes()).decode()


def abg_reading(**overrides):
    """What the reader returns for the ABG forward: the figures on its screens."""
    booked = {f: {"value": "", "image": ""} for f in (
        "instrument", "side", "quantity", "price", "forward", "underlying_spot", "settlement_type", "settlement_date",
        "maturity_date", "payment_date", "contract_number", "transaction_number", "portfolio", "counterparty", "currency")}
    booked.update(instrument={"value": "ABG", "image": "image1"}, side={"value": "Buy", "image": "image1"},
                  quantity={"value": "1,000", "image": "image1"}, price={"value": "185.00", "image": "image1"},
                  forward={"value": "177.11", "image": "image1"}, settlement_type={"value": "Delivery", "image": "image1"},
                  maturity_date={"value": "08 Nov 2027", "image": "image1"},
                  contract_number={"value": "202300615", "image": "image1"})
    response = {"booked": booked,
                "valuation": {"system_date": {"value": "07 Nov 2025", "image": "image2"},
                              "horizon_date": {"value": "07 Nov 2025", "image": "image2"},
                              "pnl_view": {"value": "Buyer Side", "image": "image2"}},
                "figures": [{"measure": "market_value", "tab": "theoretical", "value": "13,506", "currency": "ZAR", "image": "image2", "label": "Market value"},
                            {"measure": "accounting_pnl", "tab": "theoretical", "value": "13,506", "currency": "ZAR", "image": "image2", "label": "Accounting P&L"},
                            {"measure": "present_value_effect", "tab": "theoretical", "value": "-1,787", "currency": "ZAR", "image": "image2", "label": "Present value effect"},
                            {"measure": "economic_pnl", "tab": "theoretical", "value": "11,719", "currency": "ZAR", "image": "image2", "label": "Economic P&L"}],
                "price_basis": "theoretical", "notes": []}
    response.update(overrides)
    return response


def future_reading():
    response = abg_reading()
    response["booked"].update(instrument={"value": "MSCI WLD IDX FT", "image": "image4"}, quantity={"value": "1,000", "image": "image4"},
                              price={"value": "", "image": ""}, forward={"value": "14,392.58", "image": "image4"},
                              contract_number={"value": "", "image": ""}, settlement_type={"value": "Cash", "image": "image4"},
                              maturity_date={"value": "", "image": ""})
    for field in response["booked"].values():
        if field["value"]: field["image"] = "image4"           # this case's own screenshot
    response["valuation"] = {k: {"value": "", "image": ""} for k in ("system_date", "horizon_date", "pnl_view")}
    response["figures"] = [{"measure": "market_value", "tab": "none", "value": "39,025,783.71", "currency": "ZAR",
                            "image": "image4", "label": "MV"}]
    return response
