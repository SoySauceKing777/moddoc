"""Source-report templates: knowledge fills sections, never invents governance."""
from __future__ import annotations
import html
import json
import re
from pathlib import Path
from pypdf import PdfReader

HEADINGS = ["Executive Summary", "1 Background and Introduction to the Model", "2 Portfolio Overview", "3 Model Implementation and Usage", "4 Model Version Control", "5 Governance", "6 Model Overview", "7 Inputs to the Model", "8 Types of validations performed", "9 Model Weakness", "10 Findings", "11 Recommendations", "12 On-going Monitoring", "Appendix A"]
PRODUCTS = ["Accounts", "Call Deposits", "Fixed Deposits", "Forward Rate Agreements", "Interest Rate Futures", "Money Market Instruments", "Bonds", "Interest Rate Swaps", "Repo"]
CSS = '''
@page { size: Letter; margin: 54pt 54pt 44pt 72pt; }
* { box-sizing:border-box; } body { color:#000; font:11pt/1.35 Calibri,Arial,sans-serif; margin:0; }
h1,h2,h3 { color:#4f81bd; font-family:Cambria,Georgia,serif; break-after:avoid; }
h1 {font-size:14pt;margin:18pt 0 7pt;} h2 {font-size:13pt;margin:16pt 0 5pt;} h3{font-size:12pt;margin:12pt 0 4pt;}
p {margin:4pt 0 9pt;} table {border-collapse:collapse;width:100%;font-size:9pt;line-height:1.15;margin:10pt 0 4pt;table-layout:fixed;}
th,td {border:0.65pt solid black;padding:2pt 4pt;vertical-align:top;overflow-wrap:anywhere;}
th {background:#17365d;color:white;font-weight:bold;text-align:center;} tr{break-inside:avoid;} thead{display:table-header-group;}
.caption {font-size:10pt;font-style:italic;text-align:center;margin:3pt 0 12pt;}
.cover {height:680pt;text-align:center;break-after:page;padding-top:60pt;position:relative;}
.cover:before {content:'';position:absolute;border:.7pt solid black;left:-48pt;right:-30pt;top:-30pt;bottom:-40pt;}
.brand {height:110pt;max-width:250pt;object-fit:contain;margin-bottom:48pt;}
.brand-placeholder {height:110pt;margin:0 0 48pt;color:#777;padding-top:42pt;}
.cover h1 {font: bold 24pt Calibri,Arial,sans-serif;color:black;border-top:1pt solid #b6db00;padding-top:3pt;margin:0 0 14pt;}
.cover h2 {font:bold 24pt Calibri,Arial,sans-serif;color:black;margin:0 0 16pt;}
.cover .review {border-bottom:1pt solid #b6db00;padding-bottom:3pt;}
.front {break-after:page;} .front h1 {text-align:center;color:#365f91;}
.placeholder {color:#555;font-style:italic;} .notice {border:1pt solid #bbb;padding:6pt;font-size:10pt;}
.section {break-before:page;} .equation {text-align:center;margin:10pt 0;overflow-wrap:anywhere;}
.toc a {text-decoration:none;color:black;display:flex;justify-content:space-between;border-bottom:1px dotted #aaa;margin:5pt 0;}
.monospace {font-family:Consolas,monospace;font-size:8pt;white-space:pre-wrap;overflow-wrap:anywhere;}
@media screen {body {background:#eee;padding:24px;} .document{width:816px;background:white;padding:72px 72px 60px 96px;margin:auto;box-shadow:0 1px 8px #bbb;} .section,.front{padding-top:20px;margin-bottom:40px;} .cover{height:890px;} }
'''


def escape(value): return html.escape(str(value if value is not None else ""), quote=True)
def placeholder(text="Not supplied / not performed for this submission."): return f'<p class="placeholder">{escape(text)}</p>'


def render_report(snapshot, *, toc_pages=None, logo_uri=None):
    card, run, submission = snapshot.get("card_snapshot", {}), snapshot.get("run", {}), snapshot.get("submission", {})
    is_irs = snapshot["template"] == "cash_flow_discount"
    headings = list(HEADINGS)
    if is_irs: headings[1] = "1 Introduction"
    title = "Cash Flow Discount Model" if is_irs else "Black Scholes Merton Model"
    toc_pages = toc_pages or {}
    # Captions are numbered in READING order, which is not the order the
    # sections happen to be built in: section 8's comparison tables are
    # assembled before its input-data table but printed after it, so numbering
    # at call time produced "Table 7" above "Table 4" and an index of tables
    # that matched neither. Each caption gets a marker here and the markers are
    # resolved against the finished document at the end.
    tables = []
    def table(headers, rows, caption=None):
        content = '<table><thead><tr>' + ''.join(f'<th>{escape(h)}</th>' for h in headers) + '</tr></thead><tbody>'
        content += ''.join('<tr>' + ''.join(f'<td>{escape(c)}</td>' for c in row) + '</tr>' for row in rows) + '</tbody></table>'
        if caption:
            tables.append(caption)
            content += f'<p class="caption">Table @@T{len(tables) - 1}@@: {escape(caption)}</p>'
        return content
    def knowledge(field):
        entries = card.get(field)
        meta = card.get("field_status", {}).get(field, {})
        status = meta.get("status", "not_determined")
        content = '' if status == "complete" else placeholder(f"{status.replace('_',' ').capitalize()}: {meta.get('reason','Not established.')}")
        if not entries: return content or placeholder()
        if isinstance(entries, str): return content + f'<p>{escape(entries)}</p>'
        for entry in sorted(entries, key=lambda i: i.get("order", 0)):
            content += f'<p><b>{escape(str(entry["order"])+". " if "order" in entry else "")}{escape(entry.get("label", entry.get("title", "")))}</b> {escape(entry.get("definition", ""))}</p>'
            if entry.get("latex"):
                try:
                    from latex2mathml.converter import convert
                    content += '<div class="equation">' + convert(entry["latex"]) + '</div>'
                except Exception:
                    content += '<div class="equation monospace">' + escape(entry["latex"]) + '</div>'
            details = {k:v for k,v in entry.items() if k in ("unit", "data_type", "shape", "role", "required_when", "quotation_basis", "sign_convention", "input_refs", "equation_refs", "output_refs", "evidence_refs")}
            if details: content += table(["Attribute", "Specification"], [[k,json.dumps(v,ensure_ascii=False) if isinstance(v,(dict,list)) else v] for k,v in details.items()])
        return content
    sections = {}
    summary_rows = [["Identified model", card.get("label", "Unidentified")], ["Card revision", card.get("revision", "Not supplied")],
                    ["Validation status", run.get("state", "Not performed")], ["Review status", snapshot.get("review_status", "Draft")]]
    sections[0] = table(["Parameter", "Summary"], summary_rows, "Executive Summary")
    sections[1] = knowledge("definition") + knowledge("applicability")
    sections[2] = knowledge("instruments") + placeholder("Submission scope only; portfolio usage and materiality have not been supplied.")
    sections[3] = table(["Implementation", "Details"], [["Pricing adapter", run.get("adapter", "Not selected")], ["Pricing engine", "QuantLib " + run.get("framework", {}).get("engine_version", "not run")], ["Workbook", submission.get("original_name", "Not supplied")], ["Workbook SHA-256", submission.get("workbook_sha256", "Not supplied")]], "Model Implementation")
    sections[4] = table(["Version", "Change", "Date"], [[card.get("revision", ""), "Model-card revision pinned to this submission", snapshot.get("created_at", "Not supplied")]], "Model Version Control")
    sections[5] = placeholder("Committee approval, ownership, governance dates and named reviewers have not been supplied. This report is a draft.")
    sections[6] = '<h2>6.1 Introduction and explanation of Model</h2>' + knowledge("methodology") + knowledge("equations") + knowledge("outputs") + knowledge("calibration_parameters") + knowledge("calibration_methodology") + '<h2>6.2 Conceptual soundness check</h2>' + knowledge("assumptions")
    inputs_content = knowledge("inputs") + knowledge("conventions")
    if is_irs:
        sections[7] = ''.join(f'<h2>7.{i} {escape(p)}</h2>' + (inputs_content if i==8 else placeholder("Outside the current IRS submission scope.")) for i,p in enumerate(PRODUCTS,1))
    else: sections[7] = inputs_content
    comparisons = run.get("comparisons", [])
    compare_html = ''
    for comparison in comparisons:
        # Preserve the source's compact comparison block, one pairing per block.
        compare_html += table(["Measure", "Result"], [["Comparison", f"{comparison.get('actual_origin')} versus {comparison.get('reference_origin')}"],
            ["Signed difference", comparison.get("signed_difference", "Not comparable")], ["Absolute difference", comparison.get("absolute_difference", "Not comparable")],
            ["Relative difference", comparison.get("relative_difference") if comparison.get("relative_difference") is not None else "Undefined / not comparable"],
            ["Assessment", comparison.get("status")], ["Reason", comparison.get("reason", "")]], "Valuation Results")
    if not compare_html: compare_html = placeholder("Base valuation comparison not performed. " + '; '.join(run.get("blockers", [])))
    input_review = knowledge("validation_specification") + table(["Input", "Value used"], [[k, json.dumps(v,ensure_ascii=False)] for k,v in run.get("inputs", {}).items()], "Input data review")
    if is_irs:
        sections[8] = ''.join(f'<h2>8.{i} {escape(p)}</h2>' + (('<h3>8.8.1 Input data review/analysis</h3>'+ input_review + '<h3>8.8.2 Valuation Model</h3>' + compare_html + '<h3>8.8.3 Risk sensitivities</h3>' + placeholder()) if i==8 else placeholder("Not performed: outside the current IRS submission scope.")) for i,p in enumerate(PRODUCTS,1))
    else:
        sections[8] = '<h2>8.1 Input data review/analysis</h2>' + input_review + '<h2>8.2 Model Validation</h2><h3>8.2.1 Valuation Model</h3>' + compare_html + '<h3>8.2.2 Economic Pnl</h3>' + placeholder() + '<h3>8.2.3 Risk sensitivities/Stressed Output</h3>' + placeholder()
    sections[9] = knowledge("limitations")
    findings = [[i+1, b, "Resolve before validation approval", "Yes"] for i,b in enumerate(run.get("blockers", []))]
    findings += [[len(findings)+i+1, f"{c['actual_origin']} versus {c['reference_origin']}: failed", "Investigate input alignment and implementation", "Yes"] for i,c in enumerate(comparisons) if c["status"]=="failed"]
    sections[10] = table(["Sr No", "Findings", "Recommendations", "Actionable"], findings or [["-", "No reviewed findings supplied", "Review this draft", "Not assessed"]], "Findings")
    sections[11] = placeholder("Recommendations require reviewer assessment of the evidence above.")
    sections[12] = placeholder("Monitoring owner, frequency, thresholds and escalation process have not been supplied.")
    sections[13] = '<p>Frozen calculation evidence; historical independent results are not framework outputs.</p><div class="monospace">' + escape(json.dumps(run,indent=2,ensure_ascii=False)) + '</div>'
    brand = f'<img class="brand" src="{escape(logo_uri)}" alt="Source report organisation logo">' if logo_uri else '<div class="brand-placeholder">Organisation branding not configured</div>'
    cover = f'<div class="cover">{brand}<h1>Independent Validation Report</h1><h2>{title}</h2><p>Version {escape(card.get("revision",1))} - Draft</p><p>Committee Date: Not supplied</p><p><u>Validated By: Not supplied</u></p><p class="review"><u>Reviewed By: Not supplied</u></p></div>'
    score_rows = [[i+1, parameter, dimension, "Not supplied", "Not assessed"] for i,(parameter,dimension) in enumerate([
        ("Model Materiality","Exposure"), ("Data and system quality","Data and system quality"), ("Data and system quality","Data availability / assumptions / calibration"),
        ("Model development","Model complexity"), ("Model development","Model documentation"), ("Model development","Alternatives"), ("Model development","Model maturity"), ("Monitoring/Back testing","Monitoring / Back testing"), ("Monitoring/Back testing","Stability"), ("Other considerations","")])]
    front = '<div class="front"><h1>' + ('Model Score Summary' if is_irs else 'Model Intrinsic Score Summary') + '</h1>'
    front += table(["S.No.","Parameter","Scorecard Dimension","Weight","Considerations/Score 1-5 (Very Low to Very High risk)"],score_rows)
    front += '<p><b>Overall Model risk summary:</b></p>' + table(["Average of Risk Severity Score","Overall model risk","Review cycle (years)"],[["Not assessed","Not assessed","Not supplied"]])
    front += '<p><b>Models used as an input</b></p>' + table(["Input model","Model risk","Comments"],[["Not supplied","Not assessed","Not reviewed"]]) + '</div>'
    front += '<div class="front"><h1>Abbreviations</h1>' + table(["Abbreviation","Description"],[["PV","Present value"],["IRS","Interest rate swap"]])
    front += '<h1>External Documents Referenced</h1>' + table(["Reference","Document","Location"],[[f"ED{i}",s.get("title"),s.get("url") or s.get("document_path","")] for i,s in enumerate(card.get("sources",[]),1)])
    front += '<h1>Working Files</h1>' + table(["Reference","File","Location"],[["WF1",submission.get("original_name","Not supplied"),submission.get("workbook_sha256","Not supplied")]]) + '</div>'
    front += '<div class="front toc"><h1>Contents</h1>' + ''.join(f'<a href="#section-{i}"><span>{escape(h)}</span><span>{toc_pages.get(i,"-")}</span></a>' for i,h in enumerate(headings))
    front += '<h1>Index Tables</h1>@@INDEX_TABLES@@<h1>Index Figures</h1>' + placeholder("No figures generated for this submission.") + '</div>'
    body = ''.join(f'<section class="section" id="section-{i}"><h1>{escape(h)}</h1>{sections[i]}</section>' for i,h in enumerate(headings))
    document = cover + front + body
    # Resolve the caption markers against the assembled document. The order the
    # markers appear in IS the reading order, so it is also the numbering and
    # the index of tables; the two can no longer disagree.
    order = [int(m.group(1)) for m in re.finditer(r"@@T(\d+)@@", document)]
    index = '' .join(f'<p>Table {n}: {escape(tables[k])}</p>' for n, k in enumerate(order, 1))
    document = document.replace("@@INDEX_TABLES@@", index)
    numbers = {k: n for n, k in enumerate(order, 1)}
    document = re.sub(r"@@T(\d+)@@", lambda m: str(numbers[int(m.group(1))]), document)
    return '<!doctype html><html><head><meta charset="utf-8"><title>'+escape(title)+'</title><style>'+CSS+'</style></head><body><main class="document">'+document+'</main></body></html>'


def export_pdf(snapshot, target, logo_uri=None):
    from playwright.sync_api import sync_playwright
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        try:
            page = browser.new_page()
            page.set_content(render_report(snapshot,logo_uri=logo_uri), wait_until="load")
            page.emulate_media(media="print")
            options = dict(path=str(target), format="Letter", print_background=True, prefer_css_page_size=True,
                display_header_footer=True, header_template="<span></span>",
                footer_template='<div style="font:9pt Calibri;width:100%;text-align:right;margin-right:54pt"><span class="pageNumber"></span></div>')
            page.pdf(**options)
            reader = PdfReader(target)
            headings = list(HEADINGS)
            if snapshot["template"] == "cash_flow_discount": headings[1] = "1 Introduction"
            # Whitespace is normalised on both sides: PDF text extraction puts
            # tabs between the words of a justified heading, so "1 Background
            # and Introduction to the Model" came back as "1\tBackground\tand
            # \tIntroduction..." and matched nothing. Every contents entry was
            # printed as "-".
            def flatten(text): return " ".join(str(text).split())
            pages = [flatten(p.extract_text() or "") for p in reader.pages]
            locations = {}
            for i, heading in enumerate(headings):
                wanted = flatten(heading)
                for n, text in enumerate(pages):
                    if text.startswith(wanted): locations[i] = n+1; break
            page.set_content(render_report(snapshot,toc_pages=locations,logo_uri=logo_uri), wait_until="load")
            page.pdf(**options)
        finally: browser.close()
    return target
