"""The system-test evidence report: QuantLib beside Murex beside the tester.

One section per test case: what the instructions planned, what Murex booked,
the framework's QuantLib value (or why there is none), Murex's confirmed
figures with the screenshot each came from, the tester's own check, every
comparison with its materiality band, and any booking mismatch.
"""
from __future__ import annotations

import html

from report_templates import CSS

HEADINGS = ["Summary", "1 Scope and method", "2 Results by test case", "3 Booking checks", "4 Limitations"]
STATUS = {"compared": "Compared", "no_adapter": "No QuantLib adapter", "blocked": "Blocked", "failed": "Pricing failed",
          "settlement": "Settlement test", "not_confirmed": "Not confirmed", "no_comparison": "Nothing to compare"}
EXTRA_CSS = """
.status{font-weight:bold} .band-severe{color:#a33a2c;font-weight:bold} .band-material{color:#9a6a00;font-weight:bold}
.band-minor,.band-negligible{color:#2c6e49} .num{text-align:right;font-variant-numeric:tabular-nums}
.small{font-size:8.5pt;color:#444} .mismatch{color:#a33a2c} .case{break-inside:avoid-page;margin-bottom:14pt}
"""


def esc(value):
    return html.escape(str(value if value is not None else ""), quote=True)


def num(value):
    if not isinstance(value, (int, float)): return esc(value if value is not None else "-")
    return f"{value:,.2f}" if abs(value) >= 1 else f"{value:.6g}"


def band(comparison):
    m = comparison.get("materiality") or {}
    if not m: return esc(comparison.get("reason") or comparison.get("status") or "-")
    return f'<span class="band-{esc(m["band"])}">{esc(m["band"])}</span>'


def table(heads, rows, widths=None):
    cols = "".join(f'<col style="width:{w}">' for w in widths) if widths else ""
    return (f'<table><colgroup>{cols}</colgroup><thead><tr>' + "".join(f"<th>{esc(h)}</th>" for h in heads)
            + "</tr></thead><tbody>" + "".join("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in rows)
            + "</tbody></table>")


def framework_text(f):
    if not f: return "-"
    state = f.get("state")
    if state == "priced":
        text = f"{num(f['value'])} (QuantLib NPV via {esc(f.get('adapter'))})"
        if f.get("undiscounted") is not None: text += f"; undiscounted {num(f['undiscounted'])}"
        return text
    reason = esc(f.get("reason") or f.get("error") or state)
    if f.get("why"): reason += f'<div class="small">{esc(f["why"])}</div>'
    return reason


def case_section(case, feed_source=None):
    rows = [["Product", esc(case["product_label"])], ["Contract", esc(case.get("contract") or "-")],
            ["Status", f'<span class="status">{esc(STATUS.get(case["status"], case["status"]))}</span>'],
            ["Planned ticket", esc(", ".join(f"{k}: {v}" for k, v in case["planned"].items()) or "-")],
            ["Booked (confirmed)", esc(", ".join(f"{k}: {v}" for k, v in (case.get("booked") or {}).items()) or "-")],
            ["Framework (QuantLib)", framework_text(case.get("framework"))],
            ["Confirmed by", esc(case.get("confirmed_by") or "-")]]
    if feed_source:
        rows.append(["Market-data provenance", f'<span class="small">{esc(feed_source)}</span>'])
    for flag in case.get("flags") or []:
        rows.append(["Note", f"{esc(flag['meaning'])} <span class=small>({esc(flag['cell'])})</span>"])
    out = f'<div class="case"><h2>{esc(case["case_id"])}: {esc(case["title"])}</h2>' + table(["", ""], rows, ["24%", "76%"])
    if case.get("murex"):
        out += table(["Murex figure", "Value", "Currency", "Screenshot", "Tab"],
                     [[esc(m["origin"].replace("murex_", "").replace("_", " ")), f'<span class="num">{num(m["value"])}</span>',
                       esc(m.get("currency")), esc(m.get("image")), esc(m.get("tab"))] for m in case["murex"]],
                     ["34%", "20%", "12%", "18%", "16%"])
    for check in case.get("tester") or []:
        out += (f'<p class="small">Tester\'s check {esc(check["cell"])} <code>{esc(check["formula"])}</code> '
                f'({esc(check["label"])}): recalculated {num(check.get("recalculated"))}, saved {num(check.get("cached_value"))}'
                + (f'; {esc(check["error"])}' if check.get("error") else "") + "</p>")
    if case.get("comparisons"):
        out += table(["Comparison", "Framework / tester", "Murex / reference", "Difference", "Relative", "Size"],
                     [[esc(c["label"]), f'<span class="num">{num(c.get("actual_value"))}</span>',
                       f'<span class="num">{num(c.get("reference_value"))}</span>',
                       f'<span class="num">{num(c.get("signed_difference"))}</span>',
                       f'<span class="num">{num(c.get("relative_difference"))}</span>', band(c)] for c in case["comparisons"]],
                     ["30%", "15%", "15%", "14%", "12%", "14%"])
    for issue in case.get("issues") or []:
        out += f'<p class="small">{esc(issue)}</p>'
    return out + "</div>"


def render(snapshot, toc_pages=None, logo_uri=None):
    results = snapshot.get("results") or {}
    summary = results.get("summary") or {}
    cases = results.get("cases") or []
    sub = snapshot.get("submission") or {}
    market = snapshot.get("market_data") or {}
    title = f"System test evidence: {sub.get('original_name') or 'workbook'}"
    statuses = summary.get("statuses") or {}
    overview = table(["Test case", "Product", "Status", "Framework (QuantLib)", "Largest difference", "Booking"],
                     [[esc(c["case_id"]), esc(c["product_label"]), esc(STATUS.get(c["status"], c["status"])),
                       framework_text(c.get("framework")), esc(c.get("worst_band") or "-"),
                       f'<span class="mismatch">{len(c["booking_findings"])} mismatch(es)</span>' if c.get("booking_findings") else "matches"]
                      for c in cases], ["14%", "14%", "13%", "33%", "13%", "13%"])
    summary_html = (f"<h1>{HEADINGS[0]}</h1><p>{summary.get('cases', 0)} test case(s): "
                    + ", ".join(f"{n} {esc(STATUS.get(s, s)).lower()}" for s, n in statuses.items())
                    + f". {summary.get('priced', 0)} priced with QuantLib; {summary.get('no_adapter', 0)} with no QuantLib "
                      f"adapter applicable; {summary.get('booking_mismatches', 0)} booking mismatch(es). Largest difference: "
                      f"{esc(summary.get('worst_band') or 'none compared')}. Numerical agreement does not approve a system.</p>"
                    + overview)
    scope = (f'<h1>{HEADINGS[1]}</h1><p>The workbook records system tests: Murex did the calculation, and the workbook '
             "holds the booking instructions and screenshots of Murex's screens. Each test case's planned ticket is read "
             "from its cells; Murex's booked ticket and P&amp;L figures are read from its screenshots and confirmed by a "
             "named reviewer before they are compared with anything.</p>"
             "<p>Where QuantLib can price the product, the framework values it from the reviewer's market data with a "
             "reviewer-approved QuantLib recipe. An equity forward is a European call minus a European put at the trade "
             "price (put-call parity), priced in closed form and cross-checked by finite differences; its value is proven "
             "not to depend on the volatility the options are built with. The undiscounted figure is the QuantLib NPV "
             "divided by the discount factor to settlement. Futures and spot trades have no QuantLib instrument and are "
             "recorded as needing manual coding; nothing else prices them.</p>"
             f"<p class=small>Market data: uploaded by {esc(market.get('uploaded_by') or 'nobody')} "
             f"{esc((market.get('uploaded_at') or '')[:19])}, sha256 {esc((market.get('sha256') or '')[:16])}. Run by "
             f"{esc(snapshot.get('run_by'))}; workbook sha256 {esc((sub.get('workbook_sha256') or '')[:16])}.</p>"
             + "".join(f'<p class="small">Live market-data snapshot {esc(s.get("sha256"))}: taken '
                       f'{esc((s.get("taken_at") or "")[:19])} for valuation date {esc(s.get("valuation_date"))} by '
                       f'{esc(s.get("requested_by"))} ({esc(s.get("version") or "market feed")}). The values it filled are '
                       "cited in each case's market-data provenance; the reviewer confirmed every value before upload.</p>"
                       for s in market.get("feed_snapshot_details") or []))
    feed_sources = market.get("feed_sources") or {}
    body = (f'<div class="section"><h1>{HEADINGS[2]}</h1>'
            + "".join(case_section(c, feed_sources.get(c["case_id"])) for c in cases) + "</div>")
    findings = [f for c in cases for f in c.get("booking_findings") or []]
    booking = (f'<div class="section"><h1>{HEADINGS[3]}</h1>' +
               (table(["Test case", "Field", "Instructions", "Murex booked", "Where"],
                      [[esc(f["case_id"]), esc(f["field"]), esc(f["planned"]), f'<span class="mismatch">{esc(f["booked"])}</span>',
                        esc(f"{f['planned_cell']} / {f.get('booked_image') or '-'}")] for f in findings],
                      ["18%", "14%", "20%", "20%", "28%"])
                if findings else "<p>Every confirmed booking matches its instructions.</p>") + "</div>")
    limits = (f'<div class="section"><h1>{HEADINGS[4]}</h1><ul>'
              "<li>Murex's figures are read from screenshots by an agent and confirmed by a reviewer; a figure not on a "
              "screenshot is absent, never inferred.</li>"
              "<li>Discounting uses the one discount factor the market data gives to the settlement date; QuantLib "
              "interpolates log-linearly before it, which affects only the present value of cash dividends.</li>"
              "<li>A basket forward is the sum of its constituents' forwards, the basket's strike split by spot weight.</li>"
              "<li>Settlement-day (backdated) tests have no QuantLib mark-to-market; their settlement amounts are compared "
              "with the tester's check only.</li>"
              "<li>Differences are sized with the framework's materiality bands; none is a pass or a fail without a "
              "named tolerance policy.</li>"
              + ("<li>Some market data came from delayed or derived free-feed quotes; see each case's market-data "
                 "provenance and the snapshot cited in section 1.</li>"
                 if any("(delayed)" in t or "[derived:" in t for t in (market.get("feed_sources") or {}).values()) else "")
              + "</ul></div>")
    head = (f'<!doctype html><html><head><meta charset="utf-8"><title>{esc(title)}</title><style>{CSS}{EXTRA_CSS}</style></head>'
            f'<body><main class="document"><div class="front"><h1>{esc(title)}</h1>'
            f'<p class="small">Report {esc(snapshot.get("id"))} · {esc((snapshot.get("created_at") or "")[:19])} · '
            f'{esc(snapshot.get("review_status"))}</p></div>')
    return head + summary_html + scope + body + booking + limits + "</main></body></html>"
