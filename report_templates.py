"""Source-report templates: knowledge fills sections, never invents governance."""
from __future__ import annotations
import html
import json
import re
from pathlib import Path
from pricing_engine import MATERIALITY_BANDS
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
.section {break-before:page;} .equation {text-align:center;margin:10pt 0;overflow-wrap:anywhere;overflow-x:auto;}
.equation math {font-family:math,'Cambria Math','STIX Two Math',serif;font-size:12.5pt;}
.equation.unrendered,.equation.plain {font-family:Consolas,monospace;font-size:8.5pt;white-space:pre-wrap;}
.equation.unrendered {border-left:3pt solid #bd8c2e;padding-left:6pt;text-align:left;} .unrendered-note {font-size:8pt;color:#825507;}
p math,td math,li math {font-family:math,'Cambria Math','STIX Two Math',serif;font-size:11pt;}
.math-wide {display:block;max-width:100%;overflow-x:auto;margin:4pt 0;font-size:10pt;} .math-wide math {font-size:1em;}
span.unrendered {font-family:Consolas,monospace;font-size:9pt;border-bottom:1pt dotted #bd8c2e;}
.toc a {text-decoration:none;color:black;display:flex;justify-content:space-between;border-bottom:1px dotted #aaa;margin:5pt 0;}
.monospace {font-family:Consolas,monospace;font-size:8pt;white-space:pre-wrap;overflow-wrap:anywhere;}
@media screen {body {background:#eee;padding:24px;} .document{width:816px;background:white;padding:72px 72px 60px 96px;margin:auto;box-shadow:0 1px 8px #bbb;} .section,.front{padding-top:20px;margin-bottom:40px;} .cover{height:890px;} }
'''


def escape(value): return html.escape(str(value if value is not None else ""), quote=True)
def placeholder(text="Not supplied / not performed for this submission."): return f'<p class="placeholder">{escape(text)}</p>'


def render_report(snapshot, *, toc_pages=None, logo_uri=None):
    if snapshot.get('template') == 'model_validation':
        from analysis_report import render
        return render(snapshot,toc_pages)
    if snapshot.get('template') == 'system_test_evidence':
        from evidence_report import render
        return render(snapshot, toc_pages)
    card, run, submission = snapshot.get("card_snapshot", {}), snapshot.get("run", {}), snapshot.get("submission", {})
    is_irs = snapshot["template"] == "cash_flow_discount"
    headings = list(HEADINGS)
    if is_irs: headings[1] = "1 Introduction"
    # The generic template belongs to any family without a bespoke layout: the
    # knowledge-driven sections render whatever the card establishes, under the
    # model's own name rather than another family's title.
    title = ("Cash Flow Discount Model" if is_irs
             else "Black Scholes Merton Model" if snapshot["template"] == "black_scholes"
             else card.get("label") or "Model Validation Report")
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
        from math_render import equation_block, prose, shorthand_to_latex
        if not entries: return content or placeholder()
        # Card prose quotes formulas - in LaTeX between delimiters, or in the
        # researchers' shorthand - and is typeset rather than printed as source.
        if isinstance(entries, str): return content + f'<p>{prose(entries)}</p>'
        for entry in sorted(entries, key=lambda i: i.get("order", 0)):
            content += f'<p><b>{escape(str(entry["order"])+". " if "order" in entry else "")}{escape(entry.get("label", entry.get("title", "")))}</b> {prose(entry.get("definition", ""))}</p>'
            # An equation without LaTeX is still drawn in display, from its
            # definition, when the whole of that parses as one formula.
            latex = entry.get("latex") or (field == "equations" and shorthand_to_latex(entry.get("definition")))
            if latex:
                content += equation_block(latex)
            details = {k:v for k,v in entry.items() if k in ("unit", "data_type", "shape", "role", "required_when", "quotation_basis", "sign_convention", "input_refs", "equation_refs", "output_refs", "evidence_refs")}
            if details: content += table(["Attribute", "Specification"], [[k,json.dumps(v,ensure_ascii=False) if isinstance(v,(dict,list)) else v] for k,v in details.items()])
        return content
    sections = {}
    # An identity the workbook's mathematics settled and one an agent presumed
    # are not the same evidence, and a validation report that renders them
    # identically is the single most misleading thing it could do.
    # A record that never stated a basis does not get "established" by default:
    # a report asserting an evidential standing it was not given is the failure
    # this whole layer exists to prevent.
    basis = submission.get("identity_basis") or "unrecorded"
    basis_label = {"established": "Established from the workbook",
                   "presumed": "PRESUMED - inferred, not established",
                   "none": "Not established"}.get(basis, "Not recorded")
    summary_rows = [["Identified model", card.get("label", "Unidentified")],
                    ["Identity basis", basis_label],
                    ["Card revision", card.get("revision", "Not supplied")],
                    ["Validation status", run.get("state", "Not performed")], ["Review status", snapshot.get("review_status", "Draft")]]
    if basis == "presumed":
        summary_rows.insert(2, ["Inferred model", submission.get("inferred_model_name") or "Not supplied"])
        summary_rows.append(["Mapping reviewed by", (snapshot.get("binding") or {}).get("reviewed_by")
                             or run.get("reviewed_by") or "Not supplied"])
    sections[0] = table(["Parameter", "Summary"], summary_rows, "Executive Summary")
    if basis == "presumed":
        unresolved = submission.get("unresolved") or []
        sections[0] += placeholder(
            "The model identity in this report was inferred by the inference agent and is "
            "NOT established by the workbook alone. Every figure below is conditional on it "
            "being correct." + (" Outstanding against the identity: "
            + " ".join(str(u) for u in unresolved) if unresolved else ""))
    sections[1] = knowledge("definition") + knowledge("applicability")
    sections[2] = knowledge("instruments") + placeholder("Submission scope only; portfolio usage and materiality have not been supplied.")
    sections[3] = table(["Implementation", "Details"], [["Pricing adapter", run.get("adapter", "Not selected")],
        ["Adapter selection", basis_label], ["Pricing engine", "QuantLib " + run.get("framework", {}).get("engine_version", "not run")], ["Workbook", submission.get("original_name", "Not supplied")], ["Workbook SHA-256", submission.get("workbook_sha256", "Not supplied")]], "Model Implementation")
    sections[4] = table(["Version", "Change", "Date"], [[card.get("revision", ""), "Model-card revision pinned to this submission", snapshot.get("created_at", "Not supplied")]], "Model Version Control")
    sections[5] = placeholder("Committee approval, ownership, governance dates and named reviewers have not been supplied. This report is a draft.")
    sections[6] = '<h2>6.1 Introduction and explanation of Model</h2>' + knowledge("methodology") + knowledge("equations") + knowledge("outputs") + knowledge("calibration_parameters") + knowledge("calibration_methodology") + '<h2>6.2 Conceptual soundness check</h2>' + knowledge("assumptions")
    inputs_content = knowledge("inputs") + knowledge("conventions")
    if is_irs:
        sections[7] = ''.join(f'<h2>7.{i} {escape(p)}</h2>' + (inputs_content if i==8 else placeholder("Outside the current IRS submission scope.")) for i,p in enumerate(PRODUCTS,1))
    else: sections[7] = inputs_content
    # One shim, and every report written before cases existed still renders:
    # a run with no `cases` IS one case, described by its flat fields.
    cases = run.get("cases") or [{"case_id": "case-1", "label": None, "state": run.get("state"),
        "inputs": run.get("inputs", {}), "comparisons": run.get("comparisons", []), "blockers": [],
        "measures": {k: run[k] for k in ("framework", "workbook", "murex", "historical_independent", "declared") if run.get(k)}}]
    single = len(cases) == 1

    def materiality_rows(comparison):
        band = comparison.get("materiality")
        if not band: return []
        edge = ("above " if band["upper_bound"] is None else "") + escape(
            band["upper_bound"] if band["upper_bound"] is not None else band.get("measure"))
        unit = (comparison.get("unit") or "").strip()
        basis = (f"{band['basis']} difference {band['measure']:.6g}"
                 + (f" {unit}" if band["basis"] == "absolute" and unit else "")
                 + (" (reference is zero; relative difference undefined)" if band["basis"] == "absolute" else "")
                 + f", band upper bound {edge} ({band['scale']})")
        return [["Materiality", band["band"]], ["Materiality basis", basis]]

    def comparison_block(comparison, label):
        rows = ([["Case", label]] if label else []) + [
            ["Comparison", f"{comparison.get('actual_origin')} versus {comparison.get('reference_origin')}"],
            ["Signed difference", comparison.get("signed_difference", "Not comparable")],
            ["Absolute difference", comparison.get("absolute_difference", "Not comparable")],
            ["Relative difference", comparison.get("relative_difference") if comparison.get("relative_difference") is not None else "Undefined / not comparable"],
        ] + materiality_rows(comparison) + [
            ["Assessment", comparison.get("status")], ["Reason", comparison.get("reason", "")]]
        caption = "Valuation Results" if single else f"Valuation Results - {label}"
        return table(["Measure", "Result"], rows, caption)

    compare_html = ''
    for case in cases:
        # Grouped by case, because a report holding twenty blocks all captioned
        # "Valuation Results" and headed "framework versus murex" cannot tell a
        # reader which trade any of them is about.
        if not single: compare_html += f'<h4>Case {escape(case.get("position", ""))} - {escape(case["label"])}</h4>'
        for comparison in case["comparisons"]:
            compare_html += comparison_block(comparison, case["label"])
        # Only when there are several: with one case the run-level wording
        # below is the report's own, and two placeholders would say it twice.
        if not case["comparisons"] and not single:
            compare_html += placeholder("Not compared. " + '; '.join(case.get("blockers", [])))
    if not compare_html:
        compare_html = placeholder("Base valuation comparison not performed. " + '; '.join(run.get("blockers", [])))

    def value_of(case, origin):
        # Summary columns, not evidence: full double precision wraps the column
        # and reads as noise. Appendix A keeps every digit.
        value = case.get("measures", {}).get(origin, {}).get("value")
        return "-" if value is None else f"{value:,.6f}" if isinstance(value, (int, float)) else value

    def worst(case):
        order = [name for name, _ in MATERIALITY_BANDS]
        bands = [c["materiality"]["band"] for c in case["comparisons"] if c.get("materiality")]
        return max(bands, key=order.index) if bands else "-"

    input_review = knowledge("validation_specification")
    if single:
        input_review += table(["Input", "Value used"],
            [[k, json.dumps(v, ensure_ascii=False)] for k, v in cases[0]["inputs"].items()], "Input data review")
    else:
        input_review += table(["Case", "State", "Framework", "Declared", "Largest materiality", "Blockers"],
            [[c["label"], c["state"], value_of(c, "framework"), value_of(c, "declared"),
              worst(c), "; ".join(c.get("blockers", [])) or "-"] for c in cases], "Case summary")
        shared = {k: v for k, v in cases[0]["inputs"].items()
                  if all(other["inputs"].get(k) == v for other in cases)}
        varying = sorted({k for c in cases for k in c["inputs"] if k not in shared})
        input_review += table(["Input", "Value used"],
            [[k, json.dumps(v, ensure_ascii=False)] for k, v in shared.items()], "Input data review")
        if varying and len(varying) <= 8:
            input_review += table(["Case"] + [t.replace("_", " ") for t in varying],
                [[c["label"]] + [json.dumps(c["inputs"].get(k), ensure_ascii=False) for k in varying] for c in cases],
                "Input data review - per case")
        elif varying:
            # Letter-sized pages with a fixed table layout cannot hold a column
            # per parameter past about eight; one small table per case is wide,
            # but wide beats unreadable.
            for case in cases:
                input_review += f'<h4>{escape(case["label"])}</h4>' + table(["Input", "Value used"],
                    [[k, json.dumps(case["inputs"].get(k), ensure_ascii=False)] for k in varying], f"Inputs - {case['label']}")
        unmapped = submission.get("unmapped_columns") or []
        if unmapped:
            input_review += table(["Column", "Heading"], [[u["column"], u["header"]] for u in unmapped],
                                  "Workbook columns not used as model inputs")
    if is_irs:
        sections[8] = ''.join(f'<h2>8.{i} {escape(p)}</h2>' + (('<h3>8.8.1 Input data review/analysis</h3>'+ input_review + '<h3>8.8.2 Valuation Model</h3>' + compare_html + '<h3>8.8.3 Risk sensitivities</h3>' + placeholder()) if i==8 else placeholder("Not performed: outside the current IRS submission scope.")) for i,p in enumerate(PRODUCTS,1))
    else:
        sections[8] = '<h2>8.1 Input data review/analysis</h2>' + input_review + '<h2>8.2 Model Validation</h2><h3>8.2.1 Valuation Model</h3>' + compare_html + '<h3>8.2.2 Economic Pnl</h3>' + placeholder() + '<h3>8.2.3 Risk sensitivities/Stressed Output</h3>' + placeholder()
    sections[9] = knowledge("limitations")
    findings = [[i+1, b, "Resolve before validation approval", "Yes"] for i,b in enumerate(run.get("blockers", []))]
    for case in cases:
        prefix = "" if single else f"{case['label']}: "
        if not single:
            findings += [[len(findings)+1, prefix + b, "Resolve before validation approval", "Yes"]
                         for b in case.get("blockers", [])]
        for comparison in case["comparisons"]:
            pair = f"{comparison['actual_origin']} versus {comparison['reference_origin']}"
            if comparison["status"] == "failed":
                findings.append([len(findings)+1, f"{prefix}{pair}: failed",
                                 "Investigate input alignment and implementation", "Yes"])
            # A difference nobody has a policy for is still a difference. Saying
            # how big it is costs nothing; calling it a failure would be a
            # verdict the framework has no standing to deliver.
            elif comparison["status"] == "unassessed" and (comparison.get("materiality") or {}).get("band") in ("material", "severe"):
                band = comparison["materiality"]
                size = (f"relative {band['measure']:.4g}" if band["basis"] == "relative"
                        else f"absolute {band['measure']:.4g}")
                findings.append([len(findings)+1, f"{prefix}{pair}: {band['band']} difference ({size})",
                                 "Investigate; no approved tolerance policy exists to assess this.", "Yes"])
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


# The code a PDF's appearance depends on. A report snapshot is immutable, but
# its rendering is not: when any of these changes, a PDF exported before the
# change no longer shows what a re-render would, and is re-exported on open.
RENDER_SOURCES = tuple(Path(__file__).parent / name for name in
                       ("report_templates.py", "analysis_report.py", "math_render.py", "model_documentation.py",
                        "evidence_report.py", "assessment.py"))


def pdf_is_current(target):
    """True if `target` exists and was exported after the rendering code last changed."""
    target = Path(target)
    if not target.exists(): return False
    rendered = target.stat().st_mtime
    return all(not source.exists() or source.stat().st_mtime <= rendered for source in RENDER_SOURCES)


def export_pdf(snapshot, target, logo_uri=None):
    import os
    import uuid
    from playwright.sync_api import sync_playwright
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    # Rendered to a staging name and moved into place atomically: a crash or a
    # concurrent export never leaves a half-written PDF at the served path.
    staging = target.with_name(f"{target.stem}.{uuid.uuid4().hex}.tmp")
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge", headless=True)
            try:
                page = browser.new_page()
                page.set_default_timeout(120_000)
                page.set_content(render_report(snapshot,logo_uri=logo_uri), wait_until="load")
                page.emulate_media(media="print")
                options = dict(path=str(staging), format="Letter", print_background=True, prefer_css_page_size=True,
                    display_header_footer=True, header_template="<span></span>",
                    footer_template='<div style="font:9pt Calibri;width:100%;text-align:right;margin-right:54pt"><span class="pageNumber"></span></div>')
                page.pdf(**options)
                reader = PdfReader(staging)
                headings = list(HEADINGS)
                if snapshot['template'] == 'model_validation':
                    from analysis_report import HEADINGS as analysis_headings
                    headings=list(analysis_headings)
                if snapshot['template'] == 'system_test_evidence':
                    from evidence_report import HEADINGS as evidence_headings
                    headings=list(evidence_headings)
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
        os.replace(staging, target)
    finally:
        staging.unlink(missing_ok=True)
    return target
