"""Readable model documentation and executed-test report for the analysis workflow."""
from __future__ import annotations
import html
import json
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
.equation{background:#f0f5f8;padding:10pt;font:10pt/1.5 Consolas,monospace;overflow-wrap:anywhere;}
.notice{padding:10pt;background:#fff4da;border-left:3pt solid #bd8c2e;}
.failed{color:#a12727;font-weight:bold;} .blocked,.partial,.unassessed{color:#825507;font-weight:bold;}
.passed,.completed{color:#25445b;} .small{font-size:8pt;} .source{font-size:8pt;color:#4d6070;}
@media screen {body{background:#e9eef2;padding:24px;} main{max-width:900px;margin:auto;background:white;padding:60px;} .section{margin-top:48px;}}
'''


def esc(value): return html.escape(str(value if value is not None else 'Not available'))


def display(value):
    if isinstance(value,float): return f'{value:,.8f}'
    if isinstance(value,(dict,list)): return json.dumps(value,ensure_ascii=False)
    return str(value if value is not None else 'Not available')


def table(headers,rows,widths=None):
    cols='<colgroup>'+''.join(f'<col style="width:{w}%">' for w in widths)+'</colgroup>' if widths else ''
    return '<table>'+cols+'<thead><tr>'+''.join('<th>'+esc(h)+'</th>' for h in headers)+'</tr></thead><tbody>'+''.join(
        '<tr>'+''.join('<td>'+esc(display(c))+'</td>' for c in row)+'</tr>' for row in rows)+'</tbody></table>'


def entry_text(entry): return entry['text'] if isinstance(entry,dict) else entry


def citation(entry):
    """Researched content is printed as exactly that, with its sources."""
    if not isinstance(entry,dict) or entry.get('basis')!='researched': return ''
    refs=', '.join(str(r) for r in entry.get('evidence_refs') or [])
    tail=entry.get('note') or 'not an implemented pricing path in this framework.'
    return ('<p class="source">Source-backed research'+((' ('+esc(refs)+')') if refs else '')
            +'; '+esc(tail)+'</p>')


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
        out+='<h3>'+esc(equation['name'])+'</h3>'+equation_html(equation)+f'<p>{esc(equation["interpretation"])}</p>'+citation(equation)
    return out


def paras(items): return ''.join('<p>'+esc(entry_text(item))+'</p>'+citation(item) for item in items)


def equation_html(equation):
    if equation.get('latex'):
        try:
            from latex2mathml.converter import convert
            return '<div class="equation">'+convert(equation['latex'])+'</div>'
        except Exception: pass
    return '<div class="equation">'+esc(equation['expression'])+'</div>'


def render(snapshot,toc_pages=None):
    d=snapshot['documentation']; run=snapshot['run']; v=run['validation']; spec=snapshot['submission']['specification']
    sections={}
    title=d['title']; counts=v['counts']
    summary=[['Implemented model',d['scope']],['Identity evidence',d['identity']['basis']],
             ['Technical documentation',d['completeness']['technical']],
             ['Documentation basis',{'implemented':'Implemented pricing path','researched':'Source-backed research; no pricing implementation','coverage_gap':'Coverage gap; no established methodology',
                                     'recipe':'Reviewer-approved QuantLib recipe; cross-checked within QuantLib'}.get(d.get('content_basis'),'Implemented pricing path')],
             ['Validation execution',v['state']],
             ['Test results',', '.join(f'{n} {s}' for s,n in counts.items())],['Review status','Draft; no model approval granted']]
    base=v['outputs'].get('base',{})
    if 'value' in base: summary.append(['Base valuation',f"{base['value']:,.8f} {base['currency']} ({base['sign_convention']})"])
    lessons=(d.get('identity') or {}).get('lessons_version')
    if lessons: summary.append(['Identification agent lessons',
                                'none approved at the time' if lessons=='none' else f'version {lessons} (reviewer-approved)'])
    sections[0]=table(['Assessment','Result'],summary,[35,65])+'<p>'+esc(d['purpose'])+'</p>'
    if d['completeness']['gaps']:
        sections[0]+='<div class="notice">Documentation remains partial because the following information is unresolved: '+esc('; '.join(d['completeness']['gaps']))+'</div>'
    sections[1]=paras([d['purpose'],d['scope'],d['identity']['explanation'] or 'No model decision available.'])
    if d['identity']['evidence']:
        sections[1]+=table(['Workbook evidence','Observation'],[[f"{e['sheet']}!{e['cell']}",e['observation']] for e in d['identity']['evidence']],[27,73])
    if d['identity'].get('notes'):
        sections[1]+=paras(['Notes recorded at identification, for the reviewer: '+' '.join(d['identity']['notes'])])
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
    for i,equation in enumerate(d['equations'],1):
        sections[2]+=f'<h2>{i}. {esc(equation["name"])}</h2>'+equation_html(equation)+f'<p>{esc(equation["interpretation"])}</p>'+citation(equation)
    if not d['equations']: sections[2]='<p>Equations have not been established for this model. The formula evidence is retained in the submission snapshot.</p>'
    if d.get('content_basis')!='researched':
        sections[2]+='<p class="source">Basis: cited workbook calculations, the versioned pricing and independent-valuation implementations, and the engine source listed in section 11.</p>'
    sections[2]+=knowledge_equations(k)
    sections[3]='<ol>'+''.join('<li>'+esc(entry_text(s))+citation(s)+'</li>' for s in d['methodology'])+'</ol>'
    sections[3]+=knowledge_block(k,'methodology','Methodology described in the knowledge graph')
    sections[3]+='<h2>Calibration and curve construction</h2><p>'+esc(d['calibration'])+'</p>'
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
    sections[4]+=table(['Parameter','Value','Unit / convention','Workbook source'],[[r['parameter'],r['value'],r['unit'],r['source']] for r in scalars],[29,24,22,25]) if scalars else '<p>No complete numeric specification is available.</p>'
    for row in d['inputs']:
        value=row['value']
        if not isinstance(value,(list,dict)): continue
        sections[4]+='<h2>'+esc(row['parameter'])+'</h2><p class="source">'+esc(row['source'])+'</p>'
        entries=list(value.items()) if isinstance(value,dict) else list(enumerate(value,1))
        sections[4]+=table(['Entry','Value'],entries or [['Empty object','Explicitly supplied; no fixing records']],[25,75])
    # A lattice priced in the worker names itself, with the QuantLib it leaned on.
    engine=('not run' if 'engine_version' not in base else 'QuantLib '+base['engine_version'] if base.get('engine','quantlib')=='quantlib'
            else f"{base['engine']} (QuantLib {base['engine_version']})")
    sections[5]=table(['Implementation','Recorded value'],[['Workbook',snapshot['submission'].get('original_name')],
                     ['Adapter',spec['adapter']],['Engine',engine],
                     ['Output quotation',d['output_measure']],['Mapped output cells',d['outputs']]], [32,68])
    outputs=[]
    for label in ('base','workbook'):
        output=v['outputs'].get(label,{})
        if 'value' in output: outputs.append([label,output['value'],output.get('currency'),output.get('sign_convention')])
    if outputs: sections[5]+=table(['Origin','Value','Currency','Sign convention'],outputs,[20,30,15,35])
    for i,leg in enumerate(base.get('legs',[])):
        sections[5]+=f'<h2>Leg {i+1}: {esc(leg["type"])} ({"pay" if leg["payer"] else "receive"})</h2>'
        sections[5]+=table(['Payment date','Included','Cash flow','Discount factor','Signed PV'],
                          [[f['payment_date'],f['included'],f.get('amount'),f.get('discount_factor'),f['signed_pv']] for f in leg['cashflows']],[20,12,23,20,25])
    sections[6]='<h2>Assumptions</h2>'+paras(d['assumptions'])+'<h2>Limitations</h2>'+paras(d['limitations'])
    sections[6]+=knowledge_block(k,'assumptions','Assumptions researched in the knowledge graph')
    sections[6]+=knowledge_block(k,'limitations','Limitations researched in the knowledge graph')
    sections[7]=paras([d['validation_method'],v['approval_status']])+table(['Consistency policy','Definition'],[
        ['Policy identifier',v['numerical_policy']['id']],['Absolute tolerance',v['numerical_policy']['absolute']],
        ['Relative tolerance',v['numerical_policy']['relative']],['Scope',v['numerical_policy']['scope']],
        ['Independent arithmetic','Separate Python curve and pricing calculations; common date calendars explicitly disclosed.'],
        ['Workbook evidence','Fresh Excel recalculation on a disposable copy. Saved/cached values are not accepted as a fallback.'],
        ['Scenario provenance','Base specification plus complete scenario inputs and hashes are retained in the validation record.']],[30,70])
    sections[8]=table(['Outcome','Number of tests'],sorted(counts.items()),[50,50])
    groups=defaultdict(list)
    for t in v['tests']: groups[t['category']].append(t)
    for category,tests in groups.items():
        sections[8]+='<h2>'+esc(category.replace('_',' ').capitalize())+'</h2>'
        for t in tests:
            sections[8]+='<h3>'+esc(t['id'])+' - <span class="'+esc(t['status'])+'">'+esc(t['status'].upper())+'</span></h3>'
            sections[8]+=table(['Expected','Observed'],[[t['expected'],t['actual']]],[50,50])
            if t['reason']: sections[8]+='<p>'+esc(t['reason'])+'</p>'
            details={k:x for k,x in t['evidence'].items() if k not in ('source_paths','source_cells','policy')}
            if details: sections[8]+='<p class="source">'+esc('; '.join(k+': '+display(x) for k,x in details.items()))+'</p>'
    sections[9]=table(['Test','Outcome','Finding'],[[f['test'],f['status'],f['reason']] for f in d['findings']],[25,15,60]) if d['findings'] else '<p>No failed or blocked checks were recorded within the executed test scope.</p>'
    sections[9]+='<h2>Recommendations</h2>'+paras(d['recommendations'])
    sections[10]=paras([d['monitoring']])+table(['Governance item','Status'],list(d['governance'].items()),[35,65])
    sections[11]='<h2>Sources</h2>'
    for source in d['sources']:
        sections[11]+='<p>'+esc(source.get('title',source.get('id','Source')))+'<br><span class="source">'+esc(source.get('url',source.get('sha256',source.get('kind',''))))+'</span></p>'
    sections[11]+='<h2>Reproducibility</h2>'+table(['Record','SHA-256 or identifier'],[
        ['Workbook',d['workbook_sha256']],['Model specification',d['specification_sha256']],['Validation',d['validation_sha256']],
        ['Validation record',run.get('id')],['Documentation version',d['version']],['Created',d['created_at']]], [30,70])
    sections[11]+=table(['Implementation file','SHA-256'],[[f['file'],f['sha256']] for f in d['implementation']],[35,65])
    sections[11]+='<h2>Scenario inventory</h2>'+table(['Scenario','Input SHA-256'],[[k,r['sha256']] for k,r in v['scenarios'].items()],[32,68])
    cover='<div class="cover"><p class="label">MODEL DOCUMENTATION AND VALIDATION</p><h1>'+esc(title)+'</h1><div class="rule"></div><p>'+esc(snapshot['submission'].get('original_name'))+'</p><p>Draft technical report</p><p class="muted">'+esc(d['created_at'])+'</p></div>'
    toc='<div class="toc"><h1>Contents</h1>'+''.join('<a href="#section-'+str(i)+'"><span>'+esc(h)+'</span><span>'+str((toc_pages or {}).get(i,'-'))+'</span></a>' for i,h in enumerate(HEADINGS))+'</div>'
    body=''.join('<section class="section" id="section-'+str(i)+'"><h1>'+esc(h)+'</h1>'+sections[i]+'</section>' for i,h in enumerate(HEADINGS))
    return '<!doctype html><html><head><meta charset="utf-8"><title>'+esc(title)+'</title><style>'+CSS+'</style></head><body><main>'+cover+toc+body+'</main></body></html>'
