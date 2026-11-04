"""Readable model documentation and executed-test report for the analysis workflow."""
from __future__ import annotations
import contextvars
import html
import re
from collections import defaultdict

HEADINGS=['Executive summary','1 Model purpose and scope','2 Mathematical specification',
          '3 Calculation methodology','4 Inputs and conventions','5 Implementation and outputs',
          '6 Assumptions and limitations','7 Validation methodology','8 Validation results',
          '9 Findings and recommendations','10 Monitoring and governance','11 Sources and reproducibility']

CSS='''
@page { size: A4; margin: 19mm 17mm 20mm; }
* {box-sizing:border-box;} body {font:10pt/1.42 Arial,sans-serif;color:#1b2938;margin:0;}
h1,h2,h3 {color:#173d60;break-after:avoid;} h1{font-size:17pt;margin:0 0 13pt;}
h2{font-size:12pt;margin:16pt 0 7pt;} h3{font-size:10pt;margin:12pt 0 5pt;}
p{margin:5pt 0 9pt;} li{margin:4pt 0;} table{border-collapse:collapse;width:100%;table-layout:fixed;font-size:8.5pt;line-height:1.35;margin:9pt 0 13pt;}
th{background:#173d60;color:white;text-align:left;font-weight:bold;padding:7pt 6pt;}
td{border-bottom:.5pt solid #d9e1e8;vertical-align:top;padding:6pt;overflow-wrap:anywhere;}
tr{break-inside:avoid;} thead{display:table-header-group;} th,td{word-break:normal;}
.cover{break-after:page;padding-top:55mm;} .cover h1{font-size:28pt;line-height:1.25;}
.cover .label{font-size:10pt;letter-spacing:2pt;color:#536a7b;}
.cover .rule{border-top:3pt solid #2f789c;margin:22pt 0;}
.muted{color:#536575;} .section{break-before:page;} .toc{break-after:page;}
.toc a{display:flex;justify-content:space-between;text-decoration:none;color:#173d60;border-bottom:.5pt dotted #adbcc7;padding:6pt 0;}
.equation{background:#f0f5f8;padding:10pt;font:10pt/1.5 Consolas,monospace;overflow-wrap:anywhere;overflow-x:auto;}
.equation math{font-family:math,'Cambria Math','STIX Two Math',serif;font-size:12.5pt;}
.equation.unrendered{border-left:3pt solid #bd8c2e;} .unrendered-note{font-size:8pt;color:#825507;margin-top:-5pt;}
code.cell-formula{font:8.5pt/1.4 Consolas,monospace;background:#f0f5f8;padding:1pt 4pt;border-radius:3pt;overflow-wrap:anywhere;}
p math,td math,li math{font-family:math,'Cambria Math','STIX Two Math',serif;font-size:10.5pt;}
.math-wide{display:block;max-width:100%;overflow-x:auto;margin:4pt 0;font-size:9.5pt;} .math-wide math{font-size:1em;}
span.unrendered{font-family:Consolas,monospace;font-size:8.5pt;border-bottom:1pt dotted #bd8c2e;}
.notice{padding:10pt;background:#fff4da;border-left:3pt solid #bd8c2e;}
.failed{color:#a12727;font-weight:bold;} .blocked,.partial,.unassessed,.not_calculated,.uncalculated{color:#825507;font-weight:bold;}
.passed,.completed{color:#25445b;} .small{font-size:8pt;} .source{font-size:8pt;color:#4d6070;}
/* Not applicable is neither an outcome nor a gap: muted, never the amber a blocked test carries. */
.not_applicable{color:#536575;}
@media screen {body{background:#e9eef2;padding:24px;} main{max-width:900px;margin:auto;background:white;padding:60px;} .section{margin-top:48px;}}
'''


def esc(value): return html.escape(str(value if value is not None else 'Not available'))


def number(value):
    """A float as a table carries it. A tolerance or a rounding difference
    keeps its significant figures instead of printing as 0.00000000."""
    if value!=0 and abs(value)<5e-5: return f'{value:.4g}'
    # A rate worked out by a formula (LN(1.074) = 0.0713899961) would print
    # as the round 0.07139000 it is not: below 1, its figures are kept.
    if abs(value)<1 and abs(value-round(value,8))>1e-12: return f'{value:.10g}'
    return f'{value:,.8f}'


def display(value):
    """Any recorded value as a reader's text - never a JSON dump."""
    if isinstance(value,float): return number(value)
    if isinstance(value,dict):
        return '; '.join(f'{k}: {display(v)}' for k,v in value.items()) if value else 'Not recorded'
    if isinstance(value,(list,tuple)):
        if not value: return 'None found'
        if len(value)>8 and not any(isinstance(v,(dict,list)) for v in value):
            return f'{len(value)} values, from {display(value[0])} to {display(value[-1])}'
        return (', ' if not any(isinstance(v,(dict,list)) for v in value) else ' | ').join(display(v) for v in value)
    return str(value if value is not None else 'Not available')


class Html(str):
    """A cell already rendered as HTML; `table` escapes everything else."""


# What a test with nothing observed shows, by why nothing was.
NOT_OBSERVED={'blocked':'Not run','unassessed':'Not settled','not_applicable':'Not applicable',
              'not_calculated':'No value from the workbook'}


def assessment_block(verdict):
    """At the top of the report: what the run found, and everything it did not establish."""
    if not verdict: return ''
    out=''
    found=verdict.get('findings') or []
    if found:
        out+=('<h2>Findings</h2>'+table(['Test','What failed'],[[f['test'],f['reason']] for f in found],[28,72]))
    gaps=verdict.get('gaps') or []
    out+='<h2>What this assessment did not establish</h2>'
    if not [g for g in gaps if g['area']!='Governance']:
        out+='<p>Nothing is open within the executed test scope.</p>'
    out+=('<p class="source">Every gap below is a limit of this assessment, not a finding about the workbook: something not looked '
          'at, not settled, or taken on trust. Each says what would close it.</p>' if gaps else '')
    if gaps: out+=table(['Area','Not established','To close it'],[[g['area'],g['gap'],g['action']] for g in gaps],[16,56,28])
    return out


def render_note(snapshot, verdict):
    """The short note that stands where a report was not produced: why, and what to do."""
    sub=snapshot.get('submission') or {}
    v=(snapshot.get('run') or {}).get('validation') or {}
    held=verdict.get('state')=='held'
    title='Validated - the report is held' if held else 'Not assessed - no report was produced'
    body=('<p>'+esc(('The validation of this workbook finished, but its report is held, because the documentation was not written '
                     'for this workbook. The validation is kept; writing the documentation again needs no new validation.')
                    if held else
                    'The framework could not say anything about this workbook’s numbers, so it produced no report, no '
                    'PDF and no audit workbook. Nothing below is a finding about the workbook.')+'</p>')
    body+=table(['Why','What to do'],[[r['text'],r['action']] for r in verdict.get('reasons') or []],[62,38])
    if held:
        counts=', '.join(f'{n} {s}' for s,n in (v.get('counts') or {}).items())
        base=(v.get('outputs') or {}).get('base') or {}
        rows=[['Tests',counts or 'none']]+([['Framework value',f"{base['value']:,.8f} {base.get('currency') or ''}".rstrip()]]
                                           if isinstance(base.get('value'),(int,float)) else [])
        body+='<h2>What the validation recorded</h2>'+table(['Item','Recorded'],rows,[30,70])+assessment_block(verdict)
    if verdict.get('legacy'):
        body+=('<p class="source">This report was written before the framework withheld reports it cannot stand behind; '
               'the same rule has been applied to its record.</p>')
    body+=table(['Record','Identifier'],[['Workbook',sub.get('original_name')],['Workbook SHA-256',sub.get('workbook_sha256')],
                                         ['Report record',snapshot.get('id')],['Validation record',(snapshot.get('run') or {}).get('id')]],[30,70])
    return ('<!doctype html><html><head><meta charset="utf-8"><title>'+esc(title)+'</title><style>'+CSS+'</style></head><body><main>'
            '<p class="label muted">MODEL DOCUMENTATION AND VALIDATION</p><h1>'+esc(title)+'</h1><p>'+esc(sub.get('original_name'))
            +'</p>'+body+'</main></body></html>')


def table(headers,rows,widths=None):
    cols='<colgroup>'+''.join(f'<col style="width:{w}%">' for w in widths)+'</colgroup>' if widths else ''
    cell=lambda c: c if isinstance(c,Html) else esc(display(c))
    return '<table>'+cols+'<thead><tr>'+''.join('<th>'+esc(h)+'</th>' for h in headers)+'</tr></thead><tbody>'+''.join(
        '<tr>'+''.join('<td>'+cell(c)+'</td>' for c in row)+'</tr>' for row in rows)+'</tbody></table>'


def prose(text):
    """Agent prose that quotes formulas: cell formulas as code, maths typeset."""
    from math_render import prose as render
    return Html(render(text))


# How the narrative of the report being rendered is typeset: None for the
# family template as written (formulas are found by reading the prose), or
# the workbook's sheet names for a document the documentation agent settled.
_WRITTEN=contextvars.ContextVar('written_for_workbook',default=None)


def written(text,sheets=()):
    """Prose written or settled for this workbook, typeset as marked.

    The documentation agent marks its mathematics as \\( ... \\) and writes a
    cell as Sheet!A1, so nothing else is guessed to be a formula: a day
    count such as 30/360 stays a name, and a sheet called "Term Sheet"
    stays whole.
    """
    from math_render import _delimited
    names='|'.join(re.escape(s) for s in sorted({str(s) for s in sheets if s},key=len,reverse=True))
    cell=re.compile(r"(?:'[^'!]+'|"+(names+'|' if names else '')+r"[A-Za-z_][\w.]*)!\$?[A-Z]{1,3}\$?\d+(?::\$?[A-Z]{1,3}\$?\d+)?")
    out=[]
    for part in re.split(r"(\\\(.+?\\\))",str(text or '')):
        if part.startswith('\\(') and part.endswith('\\)'):
            out.append(_delimited(part)); continue
        last=0
        for m in cell.finditer(part):
            out.append(html.escape(part[last:m.start()])+'<code class="cell-formula">'+html.escape(m.group(0))+'</code>')
            last=m.end()
        out.append(html.escape(part[last:]))
    return Html(''.join(out))


def narrative(text):
    """A statement of the report's narrative, typeset the way it was written."""
    sheets=_WRITTEN.get()
    return prose(text) if sheets is None else written(text,sheets)


def cell_content(entry):
    """What the cited cell holds: its formula as code, or its stored value."""
    if entry.get('formula'): return Html('<code class="cell-formula">'+esc(entry['formula'])+'</code>')
    if 'value' in entry: return display(entry['value'])
    return '-'


def entry_text(entry): return entry['text'] if isinstance(entry,dict) else entry


def citation(entry):
    """Researched content is printed as exactly that, with its sources."""
    if not isinstance(entry,dict) or entry.get('basis')!='researched': return ''
    refs=', '.join(str(r) for r in entry.get('evidence_refs') or [])
    tail=entry.get('note') or 'not an implemented pricing path in this framework.'
    return ('<p class="source">Source-backed research'+((' ('+esc(refs)+')') if refs else '')
            +'; '+esc(tail)+'</p>')


def statement_note(entry):
    """Whose words a statement is, where the reader needs telling.

    A tailored statement (it carries `statement`) from the framework's own
    template or from the run record prints clean. One taken from the
    knowledge card names its sources and says whether it stands as the card
    has it or was rewritten for this workbook. One the documentation agent
    did not settle says so.
    """
    if not isinstance(entry,dict): return ''
    if 'statement' not in entry: return citation(entry)
    if entry.get('unreviewed'):
        return '<p class="source">Template text as written; it was not settled against this run&rsquo;s record.</p>'
    if entry.get('restated') and entry.get('basis')!='researched':
        return '<p class="source">The template&rsquo;s general formula, restated for the case this workbook uses.</p>'
    if entry.get('basis')=='researched':
        refs=', '.join(str(r) for r in entry.get('evidence_refs') or [])
        how='rewritten for this workbook' if entry.get('disposition')=='adapt' else 'it holds for this workbook as the card states it'
        weak=('; its only source is a search summary, not a primary reference' if entry.get('secondary_only') else '')
        return '<p class="source">From the knowledge card'+((' ('+esc(refs)+')') if refs else '')+'; '+how+weak+'.</p>'
    return ''


def knowledge_block(k, key, heading):
    """One researched subsection from the linked card, or nothing."""
    entries=(k or {}).get(key) or []
    if not entries: return ''
    return ('<h2>'+esc(heading)+'</h2><p class="source">From the knowledge-graph card '
            +esc(k.get('label'))+' ('+esc(k.get('basis_description'))+').</p>'+paras(entries))


def knowledge_equations(k):
    entries=(k or {}).get('equations') or []
    if not entries: return ''
    out=('<h2>Model equations from the knowledge graph</h2><p class="source">From the knowledge-graph card '
         +esc(k.get('label'))+' ('+esc(k.get('basis_description'))+'). Reference material; the implemented calculation is stated above.</p>')
    for equation in entries:
        out+='<h3>'+esc(equation['name'])+'</h3>'+equation_html(equation)+'<p>'+prose(equation["interpretation"])+'</p>'+citation(equation)
    return out


def paras(items):
    """Paragraphs of documentation prose; a formula quoted in one is typeset."""
    return ''.join('<p>'+narrative(entry_text(item))+'</p>'+statement_note(item) for item in items)


def equation_html(equation):
    from math_render import equation_block
    from model_documentation import template_latex
    latex = equation.get('latex') or template_latex(equation.get('expression'))
    return equation_block(latex, equation.get('expression'))


def reading_check_paragraph(check):
    """One paragraph: did a copy the framework built from this reading reproduce the workbook?"""
    if not check: return ''
    def n(value): return f'{value:,.8g}' if isinstance(value,(int,float)) else 'not available'
    choice=check.get('choice') or {}
    chosen=(' The reading was chosen by '+esc(choice['by'])+' from the alternatives the check tried: '
            +esc(choice.get('label'))+('; '+esc(choice['detail']) if choice.get('detail') else '')+'.') if choice else ''
    state=check['state']
    if state=='confirmed':
        p=check.get('perturbation') or {}
        after=(' After &ldquo;'+esc(p.get('label'))+'&rdquo; in both, they agreed again.') if p.get('state')=='matches' else ''
        factor=check.get('quotation_factor')
        contradicted=check.get('quotation_contradicted')
        quoted=(f" The workbook quotes its output as the framework&rsquo;s value times {factor:g}, and the two were compared so."
                if isinstance(factor,(int,float)) else
                f" The workbook&rsquo;s figure is the framework&rsquo;s value as the framework quotes it, not times {contradicted:g} as "
                'the quotation stated for it would make it; section 8 reports that once (workbook_recalculation).'
                if isinstance(contradicted,(int,float)) else '')
        text=('The reading was confirmed by an independent rebuild: a copy of the workbook built by the framework from it '
              f"gives {n(check.get('copy_value'))}, and the workbook recalculates to {n(check.get('workbook_value'))} "
              f"(difference {n(check.get('difference'))}).{quoted}{after}")
    elif state=='differs':
        text=('The reading did not reproduce the workbook: a copy built by the framework from it gives '
              f"{n(check.get('copy_value'))} where the workbook recalculates to {n(check.get('workbook_value'))}. "
              'It was validated regardless, under a named reviewer.')
    elif state=='incomplete':
        text=('The reading could not be priced when it was checked ('+esc('; '.join(check.get('issues') or []) or 'inputs incomplete')
              +'). It was validated regardless, under a named reviewer.')
    else:
        text='The reading was not checked against a rebuild of the workbook: '+esc(check.get('reason') or state)+'.'
    return '<p>'+text+chosen+'</p>'


TAILORING_ROWS=(('template_statements','Statements in the family template and the linked card'),
                ('kept','Kept as written'),('adapted','Rewritten for this workbook'),
                ('dropped','Removed: not about this workbook'),('added','Added from the run record'),
                ('refused','Rewrites refused: they cited no recorded fact, or a number or cell the record does not hold'),
                ('unreviewed','Left as template text, not settled'),
                ('contradictions_found','Contradictions found by the independent review'),
                ('contradictions_settled','Settled by rewriting or removing the statement'),
                ('contradictions_open','Left open'))
PROBLEMS={'contradicts_record':'Contradicts the run record','contradicts_statement':'Contradicts another statement',
          'unsupported':'Not supported by the run record','not_about_this_workbook':'Not about this workbook'}


def tailoring_notice(t):
    """Said at the top when the template was printed as written, in whole or in part."""
    failed=((t or {}).get('parts') or {}).get('failed') or []
    if t and t.get('state')=='tailored' and failed:
        words={'equations':'equations','methodology':'methodology','assumptions':'assumptions','limitations':'limitations',
               'calibration':'calibration','conventions':'conventions'}
        which=sorted({s for f in failed for s in f.get('sections') or []},key=lambda s: list(words).index(s) if s in words else 99)
        # As printed: the failed parts' statements the review did not settle since.
        theirs={i for f in failed for i in f.get('ids') or []}
        count=(len(theirs & set(t.get('unreviewed') or [])) if theirs else sum(int(f.get('statements') or 0) for f in failed))
        if not count: return ''        # every one of them was settled since
        return ('<div class="notice">The documentation agent did not complete for the '+esc(', '.join(words.get(s,s) for s in which))
                +' statements ('+esc('; '.join(str(f.get('reason') or 'no reason recorded') for f in failed)[:300])+'). Those '
                +str(count)+' statement(s) are printed as the family template and the linked card wrote them, each marked as not '
                'settled against this run&rsquo;s record; the rest of sections 2, 3 and 6 was written for this workbook.</div>')
    if not t or t.get('state') not in ('unavailable','disabled'): return ''
    why=('the documentation agent is switched off' if t['state']=='disabled'
         else 'the documentation agent did not complete ('+str(t.get('reason') or 'no reason recorded')+')')
    return ('<div class="notice">Sections 2, 3 and 6 are the model family&rsquo;s template and the linked knowledge card as written: '
            +esc(why)+'. They were not written for this workbook or checked against its record, and may describe things it does not do. '
            'Every table, figure and test result in this report is from the run itself.</div>')


def tailoring_record(t):
    """How sections 2, 3 and 6 came to say what they say."""
    if not t or t.get('state')!='tailored': return ''
    counts=t.get('counts') or {}
    out=('<h2>How this documentation was written</h2><p>The model family&rsquo;s template and the linked knowledge card are written for '
         'every workbook of the family. For this report each of their statements was held against the run&rsquo;s own record and kept, '
         'rewritten or removed; what the record establishes and no statement covered was added. A second, independent pass then '
         'checked the result for statements that contradict the record or one another. A rewritten or added statement had to cite '
         'recorded facts and could state no number and name no cell the record does not hold.</p>')
    out+=table(['Step','Statements'],[[label,counts.get(key,0)] for key,label in TAILORING_ROWS if key in counts
                                      and (counts[key] or key in ('template_statements','kept','adapted','dropped','contradictions_found'))],[75,25])
    def where(f):
        # "Equations: Floating coupon" or "Methodology: Use the leg calendar ..." rather than an internal id.
        parts=str(f.get('statement') or '').split(':')
        section=(parts[1] if len(parts)>2 else parts[0]).replace('_',' ').capitalize()
        if f.get('name'): return section+': '+str(f['name'])
        words=' '.join(re.sub(r'\\\(.*?\\\)','',str(f.get('was') or '')).split()).split(' ')
        return section+(': '+' '.join(words[:8])+(' ...' if len(words)>8 else '') if f.get('was') else '')
    if t.get('review_error'):
        out+='<p>The independent review did not complete ('+esc(t['review_error'])+'); the statements stand as first written.</p>'
    if t.get('review'):
        out+=table(['Statement','Fault found','What was wrong','Outcome'],
                   [[where(f),PROBLEMS.get(f.get('problem'),f.get('problem')),narrative(f.get('explanation') or ''),
                     f.get('outcome') or ('settled' if f.get('settled') else 'open')] for f in t['review']],[18,18,44,20])
    if t.get('dropped'):
        # By reason, each statement named in a few words: the removed text
        # itself stays in the report record, not reprinted here.
        origin={'implemented':'Template','card':'Knowledge card'}
        def label(s):
            text=' '.join(str(s.get('text') or '').split())
            head=text.split(': ',1)[0]
            if len(head)<=70 and head!=text: return head
            words=text.split()
            return ' '.join(words[:9])+(' ...' if len(words)>9 else '')
        groups={}
        for s in t['dropped']: groups.setdefault((s.get('origin'),s.get('reason')),[]).append(label(s))
        out+='<h3>Removed statements</h3>'+table(['From','Statements','Why they were removed'],
                   [[origin.get(o,o),Html('<br>'.join(esc(n) for n in names)),narrative(reason or '')] for (o,reason),names in groups.items()],[14,43,43])
    out+=('<p class="source">Documentation agent '+esc(t.get('model'))+', '
          +('no approved lessons' if t.get('lessons_version') in (None,'none') else 'lessons version '+esc(t['lessons_version']))+'.</p>')
    return out


def evidence_line(test):
    """The test's evidence a reader does not already have: no structured
    records (they are in the run record and the audit workbook), and nothing
    the observed value or the reason already says."""
    said=' '.join(str(x) for x in (test.get('actual'),test.get('reason'),test.get('expected')) if x is not None)
    def shown(value):
        if isinstance(value,(int,float)) and not isinstance(value,bool):
            return any(text in said for text in {repr(value),f'{value:.10g}',f'{value:.6g}',display(value)})
        return str(value) in said
    parts=[]
    for key,value in (test.get('evidence') or {}).items():
        if key in ('source_paths','source_cells','policy','inputs'): continue
        if isinstance(value,(dict,list,tuple)): continue
        if value in (None,'',[]) or shown(value): continue
        parts.append(key.replace('_',' ')+': '+display(value))
    return '; '.join(parts)


def workbook_said(v, methods):
    """What this run did with the workbook itself, and how: the recalculation
    of the validation and the rebuild of the reading alike."""
    from model_documentation import workbook_evidence
    said=workbook_evidence(v)
    if not said: return 'None executed in this run.'
    how=methods if methods!='None executed in this run.' else ''
    return said+(' Method: '+how+'.' if how else '')


# Tests that run on the framework's own pricer, beside which the workbook's
# outcome under the same scenario is shown where it was recalculated.
FRAMEWORK_GROUPS=('invariant','boundary','convergence')
# What a category's tests are, where the heading alone does not say it.
# Sensitivity is not in FRAMEWORK_GROUPS because that group's preamble says
# the tests do not run on the workbook, and a workbook_ sensitivity does.
CATEGORY_PREAMBLE={'sensitivity':
    "The sensitivities below are the framework's own: each is a central finite difference of its pricer, held against "
    'the closed-form derivative of the same model where one exists and reported as a size where it does not. A test '
    "whose name begins workbook_ is the workbook's own figure for that measure, compared with the framework's."}


def sensitivity_profile(v):
    """Section 5's risk profile: the framework's own sensitivities, each as it
    is quoted, beside the closed form it was held against where the model has
    one.

    Read from the tests, so nothing here can disagree with section 8. The
    workbook's own figures are excluded - they are the workbook's, not the
    model's - and they carry the same evidence key, which is why the prefix is
    tested rather than the category alone.
    """
    rows=[t for t in v['tests']
          if t['category']=='sensitivity' and not t['id'].startswith('workbook_')
          and 'framework_per_unit' in (t.get('evidence') or {})]
    if not rows: return ''
    out=[]
    for t in rows:
        e=t['evidence']
        reference=e.get('closed_form',e.get('exact_reference',e.get('cross_check_per_unit')))
        out.append([e.get('measure') or t['id'].removesuffix('_central').removesuffix('_sensitivity').replace('_',' '),
                    str(e.get('input','')).replace('_',' '),e['framework_per_unit'],
                    reference if reference is not None else '—',
                    e.get('difference','—'),e.get('quotation') or '',
                    Html('<span class="'+esc(t['status'])+'">'+esc(t['status'].replace('_',' ').upper())+'</span>')])
    return ('<h2>Sensitivities</h2><p>'+esc(
        "These are the framework's own sensitivities: each is a central finite difference of the framework's pricer "
        'at the submitted inputs, taken at two step sizes and extrapolated, with the difference’s own uncertainty '
        'allowed for. Where the model has a closed-form derivative the two are held against each other under the '
        'sensitivity policy (section 7); where it does not, the figure is reported with the size of its own '
        'disagreement and no verdict. They are local derivatives at one set of inputs, not a scenario loss and not a '
        'risk limit.')+'</p>'
        +table(['Measure','Input moved','Framework','Closed form','Difference','Quoted','Outcome'],out,
               [15,14,18,17,12,14,10]))


def derivations_html(derived):
    """Section 4's account of what the workbook's own formulas did to produce
    what the market does not quote, and which method that was where the
    framework names one.

    Disclosure: no status, no verdict. Where a shape is not named that is said
    in the row, so an unrecognised derivation reads as unrecognised rather
    than as absent."""
    if not derived: return ''
    out=('<h2>How the workbook derives what the market does not quote</h2><p>'+esc(
        'A workbook computes some of what it prices from: a discount factor from a zero rate, a factor between two '
        'curve nodes, a time from two dates. The framework prices from the numbers those formulas produced, so what '
        'the formulas did is set out here with the cells each one reads. Where the arithmetic matches a method the '
        'framework names, it is named; where it does not, that is said and the formula stands on its own. Naming a '
        'method is a description of the workbook, not a test of it - nothing here passes or fails.')+'</p>')
    stated=derived.get('stated') or {}
    if stated:
        from workbook_conventions import CURVE_DESCRIPTIONS
        out+='<p>'+esc('The workbook states its interpolation: '+'; '.join(
            f"{path.rsplit('.',1)[0].replace('_',' ')} {CURVE_DESCRIPTIONS.get(value,value)}"
            for path,value in sorted(stated.items()))+'. What its own cells do is below.')+'</p>'
    rows=[]
    for path,entry in sorted((derived.get('inputs') or {}).items()):
        own=[s for s in entry.get('steps') or [] if s.get('depth')==0]
        rows.append([path,f"{entry.get('sheet')}!{entry.get('reference')}",
                     entry.get('method') or Html('<span class="not_applicable">'
                                                 +esc('not named: '+str(entry.get('unnamed') or ''))+'</span>'),
                     Html('<code class="cell-formula">'+esc(str((own[0] if own else {}).get('formula') or ''))+'</code>'),
                     reads_of(own[0] if own else {})])
    if rows:
        out+='<h3>Inputs the workbook computed</h3>'
        out+=table(['Input','Cells','Method','Formula','Reads'],rows,[20,14,22,24,20])
    behind=derived.get('behind_output') or []
    if behind:
        out+='<h3>Methods its own calculation uses</h3>'
        out+=table(['Method','Convention','Cells','Formula'],
                   [[e['method'],e.get('convention') or '—',
                     f"{e['count']} cell(s): "+', '.join(e['cells']),
                     Html('<code class="cell-formula">'+esc(str(e.get('formula') or ''))+'</code>')]
                    for e in behind],[26,18,22,34])
        out+=('<p class="source">'+esc(f"Followed back from the mapped output over {behind[0].get('examined')} formula "
              'cells. A reference built when Excel calculates, a link into a workbook that was not submitted, and a '
              "call into the workbook's own macro project cannot be followed from the file.")+'</p>')
    return out


def reads_of(step):
    """The cells one derivation reads, with the words naming them."""
    reads=step.get('reads') or []
    if not reads: return ''
    return Html('<br>'.join(esc(f"{r['cell']}{' ' + r['label'] if r.get('label') else ''}") for r in reads[:6]))

def live_market_html(live):
    """Section 5's account of the valuation on the most recent market: which
    inputs moved and from where, what each side gave, and the snapshot it rests
    on. The market date is the date the spot belongs to, not the date the
    snapshot was taken."""
    snapshot=live.get('snapshot') or {}
    behind,asked=live.get('market_date_lag_business_days'),live.get('asked_for_date')
    older=(f" - the newest date any reading used is quoted for, {behind} business day{'s' if behind != 1 else ''} before "
           f"the {asked} the snapshot was taken for" if behind and asked else '')
    out=('<h2>At the most recent market</h2><p>'+esc(
        f"The trade valued again on the market of {live.get('market_date')}{older}: the inputs the reviewer's live series "
        "quote are moved and the rest kept as booked. The workbook is recalculated at the same inputs only once it has "
        "reproduced the framework on its own. This tests reproduction at those inputs, not agreement with prices quoted "
        "in the market.")+'</p>')
    if live.get('state')!='ready':
        out+='<p>'+esc(str(live.get('reason') or 'Not run.'))+'</p>'
    else:
        def quoted_for(i):
            lag=i.get('lag_business_days') or 0
            return (str(i.get('as_of_date') or '')
                    + (f" ({lag} business day{'s' if lag != 1 else ''} behind)" if lag else ''))
        rows=[[i['input'],i.get('booked'),i.get('live'),quoted_for(i),
               '; '.join(str(x) for x in (i.get('source'),i.get('derived')) if x)]
              for i in live.get('inputs') or []]
        rows+=[[k['input'],k.get('value'),'As booked','',k.get('why')] for k in live.get('kept_as_booked') or []]
        out+=table(['Input','As booked','At the market','Quoted for','Source and method'],rows,[15,13,13,16,43])
        outcome=lambda status: Html('<span class="'+esc(status)+'">'+esc(status.upper())+'</span>') if status else ''
        framework,independent,workbook=live.get('framework') or {},live.get('independent') or {},live.get('workbook') or {}
        values=([['Framework (QuantLib)',framework['value'],'']] if 'value' in framework else
                [['Framework (QuantLib)',framework.get('error') or 'Not valued','']])
        if independent.get('value') is not None: values.append(['Independent arithmetic',independent['value'],outcome(independent.get('status'))])
        if workbook: values.append(['Workbook, recalculated in Excel',workbook.get('value') if workbook.get('value') is not None
                                    else 'Not recalculated',outcome(workbook.get('status'))])
        if live.get('booked_value') is not None: values.append(['Framework at the booked inputs, for comparison',live['booked_value'],''])
        out+=table(['Valuation','Value','Outcome'],values,[44,32,24])
        if workbook.get('reason'): out+='<p class="source">'+esc(workbook['reason'])+'</p>'
    if snapshot.get('sha256'):
        out+=('<p class="source">'+esc(f"Snapshot {snapshot['sha256']}, taken {snapshot.get('taken_at')} ({snapshot.get('version')}). "
                                       "The sources are free, delayed and unofficial; every value names its provider and time.")+'</p>')
    return out


def workbook_counterpart(test, by_id):
    """'In the workbook: ...' for a framework test whose scenarios were also
    recalculated in the workbook; '' when none was."""
    said,unrun=[],[]
    not_run=((by_id.get('workbook_scenario_coverage') or {}).get('evidence') or {}).get('not_run') or {}
    # The scenarios the test used; failing a record of them, the scenario of
    # its own name (a swap's notional_scaling, direction_reversal, ...).
    for key in (test.get('evidence') or {}).get('scenarios') or [test.get('id')]:
        if not key: continue
        twin=by_id.get('workbook_'+key)
        if twin:
            status={'not_calculated':'could not be calculated'}.get(twin['status'],twin['status'])
            what=status+(': '+str(twin['reason']).split('. ')[0] if twin.get('reason') and twin['status']!='passed' else '')
            said.append(f"{key} {what}")
            continue
        why=next((reason for reason,keys in not_run.items() if key in keys),None)
        if why: unrun.append(f"{key} ({why})")
    out=('In the workbook: '+'; '.join(said)+'.') if said else ''
    if unrun: out+=(' ' if out else '')+'Not recalculated in the workbook: '+'; '.join(unrun)+'.'
    return out


def grouped_tests(tests):
    """A category's tests in order, with its plain numeric comparisons - one
    figure against another, nothing to explain - gathered into one table
    where there are three or more, in place of one heading each. How each
    was computed is in section 7, and each scenario's inputs in section 11."""
    plain=lambda t: (all(isinstance(t.get(k),(int,float)) and not isinstance(t.get(k),bool) for k in ('expected','actual'))
                     and not t.get('reason'))
    together=[t for t in tests if plain(t)]
    if len(together)<3: return list(tests)
    out,placed=[],False
    for t in tests:
        if not plain(t): out.append(t)
        elif not placed: out.append(together); placed=True
    return out


def render(snapshot,toc_pages=None):
    # A document the agent settled is typeset as marked; the template as
    # written is still read for formulas, as it always was.
    tailored=(snapshot['documentation'].get('tailoring') or {}).get('state')=='tailored'
    token=_WRITTEN.set([l.get('sheet') for l in snapshot['submission'].get('layout') or [] if l.get('sheet')] if tailored else None)
    try: return _render(snapshot,toc_pages)
    finally: _WRITTEN.reset(token)


def _render(snapshot,toc_pages=None):
    d=snapshot['documentation']; run=snapshot['run']; v=run['validation']; spec=snapshot['submission']['specification']
    sections={}
    title=d['title']; counts=v['counts']
    tailoring=d.get('tailoring') or {}
    technical=d['completeness']['technical']
    if tailoring.get('state') in ('unavailable','disabled'):
        technical+='; sections 2, 3 and 6 are the family template, not written for this workbook'
    elif (tailoring.get('parts') or {}).get('failed'):
        technical+='; some statements are the family template, not written for this workbook (see the notice above)'
    from assessment import of_report
    verdict=of_report(snapshot)
    summary=([['Assessment','Draft for review: '+verdict['summary']+('' if verdict.get('complete') else ' (listed below)')]]
             if verdict and verdict['state']=='issued' else [])
    summary+=[['Implemented model',d['scope']],['Identity evidence',d['identity']['basis']],
             ['Technical documentation',technical],
             ['Documentation basis',{'implemented':'Implemented pricing path','researched':'Source-backed research; no pricing implementation','coverage_gap':'Coverage gap; no established methodology',
                                     'recipe':'Reviewer-approved QuantLib recipe; cross-checked within QuantLib'}.get(d.get('content_basis'),'Implemented pricing path')],
             ['Validation execution',v['state']],
             ['Test results',', '.join(f'{n} {s}' for s,n in counts.items())],['Review status','Draft; no model approval granted']]
    base=v['outputs'].get('base',{})
    if 'value' in base:
        from model_documentation import quotation_words
        quoted=quotation_words(base) or base.get('sign_convention')
        summary.append(['Base valuation',f"{base['value']:,.8f} {base.get('currency') or ''}".rstrip()+(f" ({quoted})" if quoted else '')])
    lessons=(d.get('identity') or {}).get('lessons_version')
    if lessons: summary.append(['Identification agent lessons',
                                'none approved at the time' if lessons=='none' else f'version {lessons} (reviewer-approved)'])
    sections[0]=(('<p>'+narrative(d['conclusion'])+'</p>') if d.get('conclusion') else '')+tailoring_notice(tailoring)
    sections[0]+=table(['Assessment','Result'],summary,[35,65])
    if verdict and verdict['state']=='issued':
        sections[0]+=assessment_block(verdict)
    elif d['completeness']['gaps']:
        sections[0]+='<div class="notice">Documentation remains partial because the following information is unresolved: '+esc('; '.join(d['completeness']['gaps']))+'</div>'
    scope=str(d.get('scope') or '')
    sections[1]=paras([d['purpose']])+('<p>'+esc('Implemented model: '+scope+('' if scope.endswith('.') else '.'))+'</p>' if scope else '')
    sections[1]+='<p>'+prose(d['identity']['explanation'] or 'No model decision available.')+'</p>'
    evidence=d['identity']['evidence']
    if evidence:
        # The cited cell's own content sits beside the agent's reading of it,
        # where the documentation carries it (reports written before it did
        # show the two original columns).
        if any('formula' in e or 'value' in e for e in evidence):
            sections[1]+=table(['Workbook evidence','Cell content','Observation'],
                               [[f"{e['sheet']}!{e['cell']}",cell_content(e),prose(e['observation'])] for e in evidence],[16,34,50])
        else:
            sections[1]+=table(['Workbook evidence','Observation'],[[f"{e['sheet']}!{e['cell']}",prose(e['observation'])] for e in evidence],[27,73])
    for g in d['identity'].get('guidance') or []:
        if g.get('source')=='reading_check':
            sections[1]+=('<p>Identification was asked again by '+esc(g.get('by') or 'a reviewer')
                          +', with what the framework measured of the previous reading: &ldquo;'+prose(g.get('text'))+'&rdquo;</p>')
            continue
        when='with the workbook' if g.get('source')=='submission' else 'in a correction'
        sections[1]+=('<p>Identification was guided by '+esc(g.get('by') or 'a reviewer')+', '+when+': &ldquo;'
                      +prose(g.get('text'))+'&rdquo;</p>')
    sections[1]+=reading_check_paragraph(d['identity'].get('reading_check'))
    if d['identity'].get('notes'):
        sections[1]+='<p>'+prose('Notes recorded at identification, for the reviewer: '+' '.join(d['identity']['notes']))+'</p>'
    kc=d.get('knowledge_card') or {}
    link=kc.get('link') or {}
    if kc.get('label'):
        from model_documentation import LINK_DESCRIPTIONS
        rows=[['Card',kc['label']],['How it was found',LINK_DESCRIPTIONS.get(link.get('basis'),'recorded at submission')],
              ['Card revision',kc.get('revision')]]
        if link.get('linked_by'): rows.append(['Linked by',f"{link['linked_by']} on {str(link.get('linked_at') or '')[:10]}"])
        if kc.get('research_gaps'): rows.append(['Fields research has not established',', '.join(kc['research_gaps'])])
        sections[1]+='<h2>Knowledge-graph card</h2>'+table(['Item','Value'],rows,[32,68])
    else:
        sections[1]+='<h2>Knowledge-graph card</h2><p>No knowledge-graph card documents this model.</p>'
    k=d.get('knowledge')
    sections[2]=''
    if tailoring.get('state')=='tailored':
        partial=bool((tailoring.get('parts') or {}).get('failed'))
        sections[2]=('<p class="source">Sections 2, 3 and 6 are written for this workbook'+(', except the statements marked as template text' if partial else '')
                     +': the model family&rsquo;s template and the linked '
                     'knowledge card were held, statement by statement, against this run&rsquo;s record and then checked for contradictions. '
                     'Section 11 records what was kept, rewritten and removed. A statement taken from the knowledge card names its sources.</p>')
    for i,equation in enumerate(d['equations'],1):
        sections[2]+=f'<h2>{i}. {esc(equation["name"])}</h2>'+equation_html(equation)+'<p>'+narrative(equation["interpretation"])+'</p>'+statement_note(equation)
    if not d['equations']:
        sections[2]+=('<p>No equation of the family template describes what this workbook calculates; section 11 lists what was removed and why.</p>'
                      if tailoring.get('state')=='tailored' else
                      '<p>Equations have not been established for this model. The formula evidence is retained in the submission snapshot.</p>')
    if d.get('content_basis')!='researched':
        sections[2]+='<p class="source">Basis: cited workbook calculations, the versioned pricing and independent-valuation implementations, and the engine source listed in section 11.</p>'
    sections[2]+=knowledge_equations(k)
    sections[3]='<ol>'+''.join('<li>'+narrative(entry_text(s))+statement_note(s)+'</li>' for s in d['methodology'])+'</ol>'
    if d.get('workbook_evidence'):
        said=d['workbook_evidence']
        sections[3]+='<p class="source">'+esc('In this run, '+said[:1].lower()+said[1:])+'</p>'
    sections[3]+=knowledge_block(k,'methodology','Methodology described in the knowledge graph')
    if d.get('calibration_statements') is None:
        sections[3]+='<h2>Calibration and curve construction</h2><p>'+prose(d['calibration'])+'</p>'
    else:
        sections[3]+='<h2>Calibration and curve construction</h2>'+(paras(d['calibration_statements'])
                     or '<p>No statement about calibration applies to this workbook.</p>')
    if d.get('conventions_statements'):
        sections[3]+='<h2>Conventions</h2>'+paras(d['conventions_statements'])
    sections[3]+=knowledge_block(k,'calibration','Calibration described in the knowledge graph')
    sections[3]+=knowledge_block(k,'conventions','Conventions described in the knowledge graph')
    # Long vectors belong in their own row tables, not one over-height cell.
    scalars=[r for r in d['inputs'] if not isinstance(r['value'],(list,dict))]
    cases=d.get('case_table')
    if cases:
        outcomes=', '.join(f'{n} {s}' for s,n in sorted(cases['outcomes'].items())) or 'none executed'
        sections[4]=('<p>'+esc(f"This workbook carries {cases['cases']} cases in a table on {cases['sheet']} "
                     f"(header row {cases['header_row']}). The full test catalogue, including the native Excel recalculation, "
                     f"ran on the representative case {cases['representative']}, whose inputs are listed below. Every case "
                     f"was then priced and compared with its declared value (column {cases['declared_column']})"
                     + (f" and with the workbook's own computed value (column {cases['computed_column']})" if cases['computed_column'] else '')
                     + f": {outcomes}. Each case is its own test in the case table group of the test results.")+'</p>')
    else:
        sections[4]=''
    BASIS={'supplied':'Stored in the workbook','derived':'Worked out from the workbook','inferred':'Read from the workbook',
           'assumed':'Neutral default'}
    KIND={'formula':'Read from a formula','text':'Read from a label or note','value':'Read from a stored value'}
    def held(row):
        # A stored cell is named, with what it holds where the pricer took it
        # converted (21.5 in percent); anything else says what it is and why.
        status=row.get('status','supplied')
        if status=='supplied': return row['source']+(f" (holds {row['held_as']})" if row.get('held_as') else '')
        if row.get('formula') and row['source']!=row.get('reason'):
            return f"Computed by the workbook: {row['source']} {row['formula']}"
        cells=row['source'] if row['source']!=row.get('reason') else ''
        label=KIND.get(row.get('source_kind')) or BASIS.get(status,status)
        return label+(': '+cells if cells else '')
    unstated=[u for u in d.get('unstated_inputs') or []]
    as_held={u.get('path'):u.get('value') for u in unstated if not isinstance(u.get('value'),(list,dict))}
    def value_of(row):
        # Where the workbook holds one thing and the pricer consumed another
        # (the workbook's interpolation behind a curve the framework had
        # already evaluated), the table says both, never just one of them.
        path,value=row['parameter'],row['value']
        if path in as_held and as_held[path]!=value:
            return f"{display(as_held[path])} in the workbook; the pricer consumed {display(value)}"
        return value
    sections[4]+=table(['Parameter','Value','Unit / convention','Where it comes from'],[[r['parameter'],value_of(r),r['unit'],held(r)] for r in scalars],[29,24,22,25]) if scalars else '<p>No complete numeric specification is available.</p>'
    if unstated:
        check=next((t for t in v['tests'] if t['id']=='unstated_conventions'),{})
        confirmation=(check.get('evidence') or {}).get('confirmation') or {}
        settled=set(confirmation.get('confirmed') or [])
        still=confirmation.get('open') or {}
        sections[4]+=('<h2>Inputs not held in a stored cell</h2><p>'+esc(
            'The workbook was read as it is built. Each entry below is something the valuation ran on that no stored cell '
            'holds: read from the workbook\u2019s formulas by the identification agent, worked out from cells that were mapped, '
            'or set to the neutral convention because the workbook says nothing. None of them blocks the run. '
            + ('The last column says whether the workbook\u2019s own value confirmed it: it agreed with the framework\u2019s, and '
               'every other value of the convention would have moved the framework\u2019s beyond the policy. One it did not '
               'confirm is for the reviewer.' if confirmation else
               'Each is for the reviewer to confirm, and one the workbook does not share shows as a difference in the workbook recalculation.'))+'</p>')
        reasons=confirmation.get('why') or {}
        def confirmed(u):
            if confirmation.get('not_attempted'): return 'Not attempted: '+confirmation['not_attempted']
            if u['path'] in settled: return 'Yes'+(': '+reasons[u['path']] if reasons.get(u['path']) else '')
            if u['path'] in still: return 'No: '+still[u['path']]
            return 'Not needed: worked out from mapped cells' if u.get('status')=='derived' else 'No'
        rows=[[u['path'],(f"{len(u['value'])} values" if isinstance(u['value'],list) else u['value']),
               KIND.get(u.get('source_kind')) or BASIS.get(u['status'],u['status']),u['reason']]
              +([confirmed(u)] if confirmation else []) for u in unstated]
        sections[4]+=(table(['Parameter','Value','Basis','Why','Confirmed by the run'],rows,[19,14,13,34,20]) if confirmation else
                      table(['Parameter','Value','Basis','Why'],rows,[26,18,16,40]))
    printed=[]
    for row in d['inputs']:
        value=row['value']
        if not isinstance(value,(list,dict)): continue
        sections[4]+='<h2>'+esc(row['parameter'])+'</h2><p class="source">'+esc(held(row))+'</p>'
        if not value:
            sections[4]+='<p>No entries.'+(' '+esc(row['reason'])+'.' if row.get('reason') else '')+'</p>'
            continue
        # The same vector under two parameters (one curve used twice) is printed once.
        same=next((name for name,earlier in printed if earlier==value),None)
        if same:
            sections[4]+='<p>The same '+str(len(value))+' entries as '+esc(same)+', above.</p>'
            continue
        printed.append((row['parameter'],value))
        entries=list(value.items()) if isinstance(value,dict) else list(enumerate(value,1))
        sections[4]+=table(['Entry','Value'],entries,[25,75])
    # A lattice priced in the worker names itself, with the QuantLib it leaned on.
    engine=('not run' if 'engine_version' not in base else 'QuantLib '+base['engine_version'] if base.get('engine','quantlib')=='quantlib'
            else f"{base['engine']} (QuantLib {base['engine_version']})")
    sections[5]=table(['Implementation','Recorded value'],[['Workbook',snapshot['submission'].get('original_name')],
                     ['Adapter',spec['adapter']],['Engine',engine],
                     ['Output quotation',d['output_measure']],
                     ['Mapped output cells',', '.join(f"{name}: {c.get('sheet')}!{c.get('cell')}" if isinstance(c,dict) else f'{name}: {c}'
                                                      for name,c in (d['outputs'] or {}).items()) or 'None']], [32,68])
    from model_documentation import quotation_words
    outputs=[]
    for label,origin in (('base','Framework'),('workbook','Workbook, recalculated in Excel')):
        output=v['outputs'].get(label,{})
        if 'value' not in output: continue
        quoted=quotation_words(output) or output.get('sign_convention')
        if label=='workbook' and output.get('compared') is False and output.get('contradicted'):
            quoted='the framework\u2019s own quotation, though '+str(output['contradicted'])+' is stated; not compared'
        elif label=='workbook' and output.get('compared') is False: quoted=(quoted+'; ' if quoted else '')+'quoted differently, not compared'
        factor=output.get('quotation_factor')
        if label=='workbook' and isinstance(factor,(int,float)) and factor!=1:
            quoted=(quoted+'; ' if quoted else '')+f"compared with the framework\u2019s value times {factor:g}"
        outputs.append([origin,output['value'],output.get('currency'),quoted])
    if outputs: sections[5]+=table(['Origin','Value','Currency','Quotation'],outputs,[24,26,12,38])
    # The risk profile belongs beside the price, not mined out of the test log.
    sections[5]+=sensitivity_profile(v)
    coverage=next((t for t in v['tests'] if t['id']=='sensitivity_coverage'),None)
    if coverage and coverage['status']=='not_applicable':
        sections[5]+='<p class="source">'+esc('The workbook mapped no sensitivity output of its own, so there was '
                                              'nothing to compare these with.')+'</p>'
    if d.get('untested_outputs'):
        sections[5]+=('<h2>Computed from the outputs, not tested</h2><p>'+esc(
            'These cells take a mapped output further - scaled to a position, converted, compared with a quote. '
            'Each is computed from what the run compared, but none of them was itself compared with anything; the value '
            'is as the file saved it.')+'</p>')
        sections[5]+=table(['Cell','Label beside it','Saved value'],
                           [[f"{u['sheet']}!{u['cell']}",u.get('label') or '',u.get('saved')] for u in d['untested_outputs']],[20,55,25])
    sections[4]+=derivations_html(d.get('derivations'))
    if v.get('live_market'): sections[5]+=live_market_html(v['live_market'])
    for i,leg in enumerate(base.get('legs',[])):
        sections[5]+=f'<h2>Leg {i+1}: {esc(leg["type"])} ({"pay" if leg["payer"] else "receive"})</h2>'
        sections[5]+=table(['Payment date','Included','Cash flow','Discount factor','Signed PV'],
                          [[f['payment_date'],f['included'],f.get('amount'),f.get('discount_factor'),f['signed_pv']] for f in leg['cashflows']],[20,12,23,20,25])
    sections[6]='<h2>Assumptions</h2>'+paras(d['assumptions'])+'<h2>Limitations</h2>'+paras(d['limitations'])
    sections[6]+=knowledge_block(k,'assumptions','Assumptions researched in the knowledge graph')
    sections[6]+=knowledge_block(k,'limitations','Limitations researched in the knowledge graph')
    # What was used, read from the tests that ran rather than stated for every model.
    def methods(category):
        found=list(dict.fromkeys(str(t['evidence'].get('method')) for t in v['tests']
                                 if t['category']==category and (t.get('evidence') or {}).get('method')))
        return '; '.join(found) or 'None executed in this run.'
    policies={(t.get('evidence') or {}).get('policy',{}).get('id'):(t.get('evidence') or {}).get('policy') for t in v['tests']
              if isinstance((t.get('evidence') or {}).get('policy'),dict)}
    rows=[['Policy identifier',v['numerical_policy']['id']],['Absolute tolerance',v['numerical_policy']['absolute']],
          ['Relative tolerance',v['numerical_policy']['relative']],['Scope',v['numerical_policy']['scope']],
          ['Independent arithmetic',methods('independent_pricing')],['Workbook evidence',workbook_said(v,methods('implementation'))]]
    for pid,policy in policies.items():
        if pid and pid!=v['numerical_policy']['id']:
            rows.append([f"Also applied: {pid}",'; '.join(f"{k} {display(x)}" for k,x in policy.items() if k!='id')])
    rows.append(['Scenario provenance','Base specification plus complete scenario inputs and hashes are retained in the validation record.'])
    sections[7]='<p>'+esc(d['validation_method'])+'</p><p>'+esc(v['approval_status'])+'</p>'+table(['Consistency policy','Definition'],rows,[30,70])
    sections[8]=table(['Outcome','Number of tests'],sorted(counts.items()),[50,50])
    groups=defaultdict(list)
    for t in v['tests']: groups[t['category']].append(t)
    by_id={t['id']:t for t in v['tests']}
    for category,tests in groups.items():
        sections[8]+='<h2>'+esc(category.replace('_',' ').capitalize())+'</h2>'
        if category in FRAMEWORK_GROUPS:
            sections[8]+=('<p class="source">'+esc('These tests run on the framework\u2019s own pricer, not on the workbook. Where the '
                          'same scenario was recalculated in the workbook, its outcome is given beside the test.')+'</p>')
        elif category in CATEGORY_PREAMBLE:
            sections[8]+='<p class="source">'+esc(CATEGORY_PREAMBLE[category])+'</p>'
        for t in (tests if category in FRAMEWORK_GROUPS else grouped_tests(tests)):
            if isinstance(t,list):
                sections[8]+=table(['Test','Expected','Observed','Difference','Outcome'],
                                   [[m['id'],m['expected'],m['actual'],float(m['actual']-m['expected']),
                                     Html('<span class="'+esc(m['status'])+'">'+esc(m['status'].upper())+'</span>')] for m in t],[28,22,22,14,14])
                continue
            sections[8]+='<h3>'+esc(t['id'])+' - <span class="'+esc(t['status'])+'">'+esc(t['status'].upper())+'</span></h3>'
            observed=t['actual'] if t['actual'] is not None else NOT_OBSERVED.get(t['status'],'Not recorded')
            sections[8]+=table(['Expected','Observed'],[[t['expected'],observed]],[50,50])
            if t['reason']: sections[8]+='<p>'+esc(t['reason'])+'</p>'
            details=evidence_line(t)
            if details: sections[8]+='<p class="source">'+esc(details)+'</p>'
            twin=workbook_counterpart(t,by_id) if category in FRAMEWORK_GROUPS else ''
            if twin: sections[8]+='<p class="'+('failed' if 'failed' in twin else 'source')+'">'+esc(twin)+'</p>'
    # A contradiction the documentation review found and could not settle is a
    # finding about this report, beside the findings about the model.
    open_items=[['documentation review','open',f"{f.get('statement')}: {f.get('explanation')} ({f.get('outcome') or 'not settled'})"]
                for f in tailoring.get('review') or [] if not f.get('settled')]
    findings=[[f['test'],f['status'],f['reason']] for f in d['findings']]+open_items
    sections[9]=table(['Test','Outcome','Finding'],findings,[25,15,60]) if findings else '<p>No failed or blocked checks were recorded within the executed test scope.</p>'
    # The agent's recommendations are typeset as it marked them; the ones
    # written from the findings quote test reasons, which are not formulas.
    sections[9]+='<h2>Recommendations</h2>'+(paras(d['recommendations']) if tailoring.get('state')=='tailored' or 'default_recommendations' not in d
                                             else ''.join('<p>'+esc(r)+'</p>' for r in d['recommendations']))
    sections[10]=paras([d['monitoring']])+table(['Governance item','Status'],list(d['governance'].items()),[35,65])
    sections[11]='<h2>Sources</h2>'
    for source in d['sources']:
        sections[11]+='<p>'+esc(source.get('title',source.get('id','Source')))+'<br><span class="source">'+esc(source.get('url',source.get('sha256',source.get('kind',''))))+'</span></p>'
    if d.get('sources_not_cited'):
        summaries=d.get('search_summaries_not_cited') or 0
        sections[11]+=('<p class="source">'+str(len(d['sources_not_cited']))+' source(s) of the knowledge card'
                       +((' '+esc(kc['label'])) if kc.get('label') else '')+' are not listed: '
                       +(f'{summaries} are search summaries, which are never cited as evidence; ' if summaries else '')
                       +'no statement that rests on the others is printed in this report.</p>')
    sections[11]+=tailoring_record(tailoring)
    sections[11]+='<h2>Reproducibility</h2>'+table(['Record','SHA-256 or identifier'],[
        ['Workbook',d['workbook_sha256']],['Model specification',d['specification_sha256']],['Validation',d['validation_sha256']],
        *([['Market snapshot',v['live_market']['snapshot']['sha256']]] if ((v.get('live_market') or {}).get('snapshot') or {}).get('sha256') else []),
        ['Validation record',run.get('id')],['Documentation version',d['version']],['Created',d['created_at']]], [30,70])
    sections[11]+=table(['Implementation file','SHA-256'],[[f['file'],f['sha256']] for f in d['implementation']],[35,65])
    sections[11]+='<h2>Scenario inventory</h2>'+table(['Scenario','Input SHA-256'],[[k,r['sha256']] for k,r in v['scenarios'].items()],[32,68])
    cover='<div class="cover"><p class="label">MODEL DOCUMENTATION AND VALIDATION</p><h1>'+esc(title)+'</h1><div class="rule"></div><p>'+esc(snapshot['submission'].get('original_name'))+'</p><p>Draft technical report</p><p class="muted">'+esc(d['created_at'])+'</p></div>'
    toc='<div class="toc"><h1>Contents</h1>'+''.join('<a href="#section-'+str(i)+'"><span>'+esc(h)+'</span><span>'+str((toc_pages or {}).get(i,'-'))+'</span></a>' for i,h in enumerate(HEADINGS))+'</div>'
    body=''.join('<section class="section" id="section-'+str(i)+'"><h1>'+esc(h)+'</h1>'+sections[i]+'</section>' for i,h in enumerate(HEADINGS))
    return '<!doctype html><html><head><meta charset="utf-8"><title>'+esc(title)+'</title><style>'+CSS+'</style></head><body><main>'+cover+toc+body+'</main></body></html>'
