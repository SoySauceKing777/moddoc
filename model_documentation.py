"""Submission-specific documentation assembled from calculation evidence and model knowledge."""
from __future__ import annotations
import hashlib
from pathlib import Path
from pricing_engine import ADAPTERS, family_of
from workbook_specification import flatten_inputs
from workbench_store import digest, now

ROOT=Path(__file__).parent
VERSION='model-documentation.v1'


def _swap_content():
    equations=[
        {'name':'Fixed coupon','expression':'C_fixed,i = N_i K alpha_i','interpretation':'Notional times contractual fixed rate times accrual year fraction.'},
        {'name':'Projected term rate','expression':'F_i = (P_f(t,S_i) / P_f(t,E_i) - 1) / tau_i','interpretation':'Forward rate from projection discount factors over the index value period. Historical fixings replace projections when the fixing date is on or before valuation.'},
        {'name':'Floating coupon','expression':'C_float,i = N_i (g_i L_i + s_i) alpha_i','interpretation':'L_i is the observed or projected reference-index rate; g_i is gearing and s_i the spread.'},
        {'name':'Leg and net present value','expression':'V = sum_legs sign_leg sum_included_i C_i P_d(t,T_i)','interpretation':'Receive flows are positive and pay flows negative. Payments before settlement are excluded; same-day inclusion follows the explicit Boolean.'},
        {'name':'Flat continuous curve','expression':'P(t,T) = exp(-r yearFraction(t,T))','interpretation':'Used only where the workbook explicitly supplies a flat continuous curve.'},
        {'name':'Dated curve interpolation','expression':'ln P(T) = (1-w) ln P(T_a) + w ln P(T_b)','interpretation':'w is the fractional position in curve day-count time between adjacent nodes. No extrapolation is enabled.'},
    ]
    methodology=[
        'Read contractual terms, curve nodes, exact accrual schedules, conventions and fixings from the cited workbook cells. Preserve the valuation and settlement dates separately.',
        'Build the discount curve and any projection curves from the supplied representations. This valuation consumes curves; it does not bootstrap market quotes.',
        'Use the leg calendar and payment convention to adjust payment dates. Calculate accrual fractions with the named day-count convention. Determine term-index fixing dates using the supplied lag.',
        'For included floating coupons, use observed fixings on or before valuation; otherwise project the index rate. Apply gearing and spread. Compute fixed coupons from their contractual rates.',
        'Apply settlement-date eligibility, discount each included coupon to valuation and aggregate with the leg pay/receive sign. No principal exchange, option exercise, credit or funding adjustment is added by this adapter.',
        'Recalculate the workbook independently in native Excel and compare its explicitly quoted output with the framework result. Execute the recorded numerical tests using frozen inputs.',
    ]
    assumptions=['Contractual schedules and supplied curve representations are authoritative inputs.',
                 'The implementation values deterministic fixed coupons and term-index coupons in arrears with reset in advance.',
                 'All legs use the specified common currency and discount curve; projection curves may differ by leg.',
                 'Historical fixing observations are required when relevant. Missing observations are never replaced with forecasts.']
    limitations=['No overnight compounding, optionality, non-deliverable settlement, principal exchanges or XVA are implemented.',
                 'Curve calibration and market-data quality are upstream responsibilities; numerical agreement does not establish market suitability.',
                 'The independent DCF implementation shares date calendars with QuantLib but uses separate curve interpolation and valuation arithmetic. Irregular index/accrual mismatches are reported as unsupported independent checks.',
                 'Sensitivity results are local +/-1bp zero-rate or spread perturbations, not an economic risk limit or approval.']
    engine_sources=[{'id':'quantlib','title':'QuantLib 1.43 term-index coupon implementation',
                     'url':'https://github.com/lballabio/QuantLib/blob/v1.43/ql/cashflows/iborcoupon.cpp','kind':'Engine source'}]
    return {'equations':equations,'methodology':methodology,'assumptions':assumptions,
            'limitations':limitations,'engine_sources':engine_sources}


def _option_content():
    equations=[{'name':'Forward Black value','expression':'V = D phi [F Phi(phi d1) - K Phi(phi d2)]',
                'interpretation':'phi is +1 for a call and -1 for a put; D discounts to payment.'},
               {'name':'Standardised variables','expression':'d1 = [ln(F/K) + sigma^2 T/2] / (sigma sqrt(T)); d2 = d1 - sigma sqrt(T)',
                'interpretation':'At zero time or volatility the implementation uses the discounted intrinsic payoff.'}]
    methodology=['Read the cited inputs, named day count, expiry and payment conventions.',
                 'For BSM use F=S exp((r-q)T) and D=exp(-rT). For FX use F=S P_foreign/P_domestic and D=P_domestic. For forward Black use the supplied forward and discount factor.',
                 'Evaluate the European payoff under the lognormal model and return the quoted per-unit price.',
                 'Compare native Excel and independently implemented normal-CDF arithmetic; record zero-volatility and volatility-shift tests.']
    assumptions=['European exercise and lognormal dynamics with the supplied constant volatility.','Inputs describe consistent currency, units and settlement conventions.']
    limitations=['No early exercise, smile dynamics, stochastic rates, transaction costs or XVA.', 'Calibration and market-data suitability require separate evidence.']
    engine_sources=[{'id':'quantlib','title':'QuantLib 1.43 analytic European engine and Black calculator',
                     'url':'https://github.com/lballabio/QuantLib/blob/v1.43/ql/pricingengines/blackcalculator.cpp','kind':'Engine source'}]
    return {'equations':equations,'methodology':methodology,'assumptions':assumptions,
            'limitations':limitations,'engine_sources':engine_sources}


# Implemented documentation content by family. A registered adapter whose
# family has no entry gets an explicit coverage gap - never another family's
# equations presented as its own.
FAMILY_CONTENT = {'interest_rate_swap': _swap_content, 'black_scholes': _option_content}


def card_content(card):
    """Documentation content drawn from an enriched knowledge card.

    Only fields whose research `field_status` is complete contribute. Every
    entry carries `basis: researched` and its `evidence_refs`, so the report
    cites its sources and says plainly that this is source-backed research,
    not an implemented pricing path. Card quality never unblocks numerics.
    """
    card = card or {}
    status = card.get('field_status', {})
    def items(field):
        if status.get(field, {}).get('status') != 'complete': return []
        return sorted(card.get(field) or [], key=lambda i: i.get('order', 0))
    def refs(entry):
        # The v2 contract carries `evidence_refs`; graph-native records carry
        # a singular `evidence_ref` id. Either names the source; neither is invented.
        found = entry.get('evidence_refs') or ([entry['evidence_ref']] if entry.get('evidence_ref') else [])
        return [str(r) for r in found]
    def researched(entry, text):
        return {'text': text, 'basis': 'researched', 'evidence_refs': refs(entry)}
    equations = [{'name': e.get('label') or e.get('local_name', ''),
                  'expression': e.get('latex') or e.get('definition', ''),
                  'interpretation': e.get('definition', ''), 'latex': e.get('latex'),
                  'basis': 'researched', 'evidence_refs': refs(e)}
                 for e in items('equations')]
    methodology = [researched(m, m.get('definition') or m.get('label', '')) for m in items('methodology')]
    assumptions = [researched(a, a.get('definition') or a.get('label', '')) for a in items('assumptions')]
    limitations = [researched(l, l.get('definition') or l.get('label', '')) for l in items('limitations')]
    return {'equations': equations, 'methodology': methodology,
            'assumptions': assumptions, 'limitations': limitations, 'engine_sources': []}


def build_documentation(submission, validation, card=None):
    spec=submission['specification']; adapter=spec.get('adapter'); p=spec['inputs']
    family=family_of(adapter)
    known=adapter in ADAPTERS
    decision=(submission.get('inference') or {}).get('decision',{})
    def cell_source(path):
        s=spec.get('provenance',{}).get(path,{})
        return f"{s['sheet']}!{s.get('range',s.get('cell'))}" if s.get('sheet') else s.get('reason','Not mapped')
    dictionary=[]
    for path,value in flatten_inputs(p).items():
        leaf=path.rsplit('.',1)[-1]
        unit=('decimal annual rate' if leaf in ('rate','spread') else p.get('currency','currency') if leaf=='notional'
              else 'date' if leaf.endswith('_date') or leaf in ('schedule','dates') else 'business days' if leaf=='fixing_days'
              else 'dimensionless' if leaf in ('discount_factors','gearing') else 'contract convention')
        dictionary.append({'parameter':path,'value':value,'unit':unit,'source':cell_source(path),
                           'status':spec.get('provenance',{}).get(path,{}).get('status','supplied')})
    content=FAMILY_CONTENT.get(family)
    if content:
        body=content()
        content_basis='implemented'
    elif known:
        body=card_content(card)
        if body['equations'] or body['methodology']:
            # Researched content documents the model; it never unblocks
            # numerics, and the reader is told which of the two this is.
            content_basis='researched'
            body['limitations']=list(body['limitations'])+[
                f"No pricing implementation is registered for model family '{family}'; the sections above are source-backed research, and numerical pricing tests remain blocked."]
        else:
            body={'equations':[],
                  'methodology':[decision.get('explanation') or 'The registered adapter has no implemented methodology documentation.'],
                  'assumptions':['Only directly observed workbook data are established.'],
                  'limitations':[f"No implemented methodology or pricing coverage exists for model family '{family}'. Numerical pricing tests remain blocked."],
                  'engine_sources':[]}
            content_basis='coverage_gap'
    else:
        body={'equations':[],
              'methodology':[decision.get('explanation','The workbook does not yet establish a supported model.')],
              'assumptions':['Only directly observed workbook data are established.'],
              'limitations':['No registered pricing adapter has been established. Numerical pricing tests remain blocked.'],
              'engine_sources':[]}
        content_basis='coverage_gap'
    equations,methodology=body['equations'],body['methodology']
    assumptions,limitations=body['assumptions'],body['limitations']
    implementations=[]
    for filename in ('workbook_execution.py','workbook_inference.py','workbook_specification.py','pricing_engine.py','independent_valuation.py','model_validation.py','model_documentation.py'):
        implementations.append({'file':filename,'sha256':hashlib.sha256((ROOT/filename).read_bytes()).hexdigest()})
    sources=[{'id':'workbook','title':submission.get('original_name','Submitted workbook'),'sha256':submission['workbook_sha256'],'kind':'Workbook'},
             {'id':'implementation','title':'Versioned framework implementation and independent test arithmetic','kind':'Local source code','files':implementations},
             *body['engine_sources']]
    for source in (card or {}).get('sources',[]):
        if source not in sources: sources.append(source)
    gaps=list(spec['input_issues'])
    for field in ('currency','unit','quotation_basis','sign_convention'):
        if not spec.get('output_measure',{}).get(field): gaps.append('Output '+field+' is not explicitly mapped')
    if not spec.get('outputs',{}).get('value'): gaps.append('Numeric valuation output has not been mapped')
    if not known: gaps.append('Model methodology and equations require source-backed research')
    elif content_basis=='coverage_gap':
        gaps.append(f"No implemented methodology for model family '{family}'; equations require source-backed research")
    if submission.get('identity_basis')!='established': gaps.append('Model identity remains unconfirmed')
    documentation={'version':VERSION,'title':submission.get('inferred_model_name') or 'Workbook model assessment',
        'purpose':'Document the mathematical model implemented in the submitted workbook and evaluate its implementation using reproducible tests.',
        'scope':ADAPTERS.get(adapter,{}).get('label','Unsupported or unconfirmed model'),
        'identity':{'basis':submission.get('identity_basis'),'explanation':decision.get('explanation'), 'evidence':decision.get('evidence',[])},
        'content_basis':content_basis,
        'equations':equations,'methodology':methodology,'inputs':dictionary,
        'outputs':spec.get('outputs',{}),'output_measure':spec.get('output_measure',{}),
        'assumptions':assumptions,'limitations':limitations,
        'calibration':'No calibration is performed by this valuation adapter. Supplied curves or model parameters are used as inputs; their construction and market provenance must be assessed separately.',
        'validation_method':'Static checks, independent arithmetic, native workbook recalculation, applicable invariants, sensitivities and boundary tests. Every test retains its expected result, observation and outcome.',
        'findings':[{'test':t['id'],'status':t['status'],'reason':t['reason'] or str(t['actual'])} for t in validation['tests'] if t['status'] in ('failed','blocked','unassessed')],
        'recommendations':['Resolve each failed or blocked test and repeat the affected checks against the same documented conventions.',
                           'Review numerical tolerances and market-data fitness before granting model approval.'],
        'monitoring':'Proposed monitoring: rerun numerical checks after workbook, adapter or curve-method changes; investigate failed reconciliations and missing fixings. Operational owner, frequency and escalation thresholds require organisational input.',
        'governance':{'review_status':'Draft','approval':'Not granted','owner':'Not supplied','reviewed_by':'Not supplied'},
        'sources':sources,'implementation':implementations,'workbook_sha256':submission['workbook_sha256'],
        'specification_sha256':digest(spec),'validation_sha256':digest(validation),'created_at':now(),
        'completeness':{'technical':'partial' if gaps else 'complete','gaps':gaps,'governance':'not_supplied'},
        'knowledge_card':{'revision':(card or {}).get('revision'),'field_status':(card or {}).get('field_status',{}),
                          'research_gaps':[k for k,v in (card or {}).get('field_status',{}).items() if v.get('status') in ('not_determined','partial','conflicted')]}}
    return documentation
