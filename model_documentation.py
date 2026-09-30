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


def _tree_content():
    equations=[{'name':'Lattice moves','expression':'u = exp(sigma sqrt(dt)); d = 1/u; dt = T/N',
                'interpretation':'Recombining Cox-Ross-Rubinstein moves sized by the constant volatility. The tree is built on the futures price, which carries no drift under the pricing measure.'},
               {'name':'Up-move probability','expression':'p = (1 - d) / (u - d)',
                'interpretation':'The martingale condition p u + (1 - p) d = 1 for a driftless futures price. QuantLib\'s CRR engine uses 1/2 + drift dt / (2 sigma sqrt(dt)) instead, which is why its value is recorded as a cross-check rather than the reference.'},
               {'name':'Backward induction with early exercise','expression':'V_i,j = max( D [p V_i+1,j + (1 - p) V_i+1,j+1], phi (F_i,j - K)^+ )',
                'interpretation':'D = exp(-r dt) for an up-front premium and D = 1 for a futures-style premium that is margined daily. The exercise comparison applies at every node for American exercise and is omitted for European.'},
               {'name':'Terminal smoothing','expression':'V_N-1,j = Black76(F_N-1,j, K, sigma sqrt(dt), D)',
                'interpretation':'Where the submission declares black76_step_n_minus_1 the last induction step is replaced by the closed-form value one step before expiry, as the validated Murex implementation does. Otherwise the terminal layer is the exercise payoff phi (F_N,j - K)^+.'}]
    methodology=['Read the futures price, strike, volatility, risk-free rate, valuation and expiry dates, day count, option type, exercise style, step count, premium style and terminal smoothing from the cited workbook cells. Nothing is defaulted; a futures price derived from spot and dividends is an input to this adapter, not a calculation of it.',
                 'Compute T with the named day count and dt = T/N; size the moves u = exp(sigma sqrt(dt)), d = 1/u and the up-probability p = (1 - d)/(u - d).',
                 'Set the per-step discount factor: exp(-r dt) for an up-front premium, 1 for a futures-style premium that is settled through margining rather than paid.',
                 'Populate the terminal layer with the exercise payoff, or - when terminal smoothing is declared - the layer one step before expiry with the Black-76 closed form over the final step.',
                 'Roll back through the lattice; at each node take the greater of continuation and immediate exercise for American exercise.',
                 'Price the same contract through QuantLib\'s BinomialVanillaEngine on a Black process in the same worker call and record the difference as a cross-check of the lattice implementation.',
                 'Recalculate the workbook independently in native Excel, reprice with the independent lattice arithmetic, and execute the recorded convergence, parity, early-exercise, boundary and sensitivity tests using frozen inputs.']
    assumptions=['The underlying is a listed futures price that is a martingale under the pricing measure; any discrete dividends are folded into the futures price upstream of this adapter.',
                 'Volatility is constant over the life of the option and the tree recombines.',
                 'A futures-style premium is settled through daily margining and is therefore undiscounted; an up-front premium is discounted at the supplied continuously compounded rate.',
                 'Inputs describe consistent currency, units and settlement conventions.']
    limitations=['CRR convergence to the closed form is first order and oscillatory in the step count; the convergence test records the values at N, 2N and 4N steps and judges only the finest against its band.',
                 'No discrete dividends, smile dynamics, stochastic rates, barriers or path dependence are implemented.',
                 'QuantLib 1.43 has no terminal-smoothing engine and no futures-style margining flag, and its CRR up-probability differs from (1 - d)/(u - d) at order (sigma sqrt(dt))^3; its value is a cross-check of this implementation, not the reference.',
                 'Calibration and market-data suitability require separate evidence.']
    engine_sources=[{'id':'quantlib-tree','title':'QuantLib 1.43 Cox-Ross-Rubinstein binomial tree (cross-check engine)',
                     'url':'https://github.com/lballabio/QuantLib/blob/v1.43/ql/methods/lattices/binomialtree.cpp','kind':'Engine source'},
                    {'id':'quantlib-binomial-engine','title':'QuantLib 1.43 binomial vanilla engine (cross-check engine)',
                     'url':'https://github.com/lballabio/QuantLib/blob/v1.43/ql/pricingengines/vanilla/binomialengine.hpp','kind':'Engine source'},
                    {'id':'quantlib','title':'QuantLib 1.43 Black calculator (terminal smoothing)',
                     'url':'https://github.com/lballabio/QuantLib/blob/v1.43/ql/pricingengines/blackcalculator.cpp','kind':'Engine source'}]
    return {'equations':equations,'methodology':methodology,'assumptions':assumptions,
            'limitations':limitations,'engine_sources':engine_sources}


# Implemented documentation content by family. A registered adapter whose
# family has no entry gets an explicit coverage gap - never another family's
# equations presented as its own.
FAMILY_CONTENT = {'interest_rate_swap': _swap_content, 'black_scholes': _option_content, 'binomial_tree': _tree_content}


def _argument_text(arg):
    if isinstance(arg, dict) and 'input' in arg: return f"input {arg['input']}"
    if isinstance(arg, dict) and 'ref' in arg: return f"'{arg['ref']}'"
    return repr(arg)


def _recipe_content(entry, card):
    """Documentation for a reviewer-approved QuantLib recipe.

    The methodology is the recipe itself, object by object, so the reader
    sees exactly what QuantLib was asked to build. Equations come from the
    linked knowledge card, cited as research; the recipe states no
    mathematics of its own and none is invented for it.
    """
    from pricing_recipes import QUANTLIB_VERSION, SHAPES
    recipe = entry['recipe']
    engine = next(o['shape'] for o in recipe['objects'] if o['id'] == recipe['price']['engine'])
    cross = recipe['cross_check']['object']['shape']
    methodology = ['Read every declared input from the cited workbook cells: '
                   + ', '.join(f"{name} ({spec['kind']})" for name, spec in recipe['inputs'].items()) + '. Nothing is defaulted.']
    methodology += [f"Build QuantLib {o['shape']} as '{o['id']}' from " + ', '.join(_argument_text(a) for a in o['args']) + '.'
                    for o in recipe['objects']]
    methodology.append(f"Price '{recipe['price']['instrument']}' with {engine} ({SHAPES[engine].numerical_class}) and report its NPV, "
                       f"quoted {recipe['quotation']['quotation_basis']} ({recipe['quotation']['sign_convention']}).")
    methodology.append(f"Cross-check the same instrument with {cross} ({recipe['cross_check']['numerical_class']}) in the same worker call; "
                       'the difference is banded and recorded.')
    methodology.append('Recalculate the workbook independently in native Excel and execute the recorded kind-based scenarios using frozen inputs.')
    body = card_content(card) if card else card_content({})
    approved = entry.get('approved_by') or 'no reviewer yet'
    limitations = list(recipe.get('limitations') or []) + [
        f"This adapter is a reviewer-approved declarative QuantLib recipe (sha256 {entry['recipe_sha256'][:12]}, approved by {approved}) "
        'built from an allow-list of QuantLib constructors; no code proposed by an agent is executed.',
        'The cross-check runs inside the same QuantLib library with a different numerical method: it is an implementation check, '
        'not an independent valuation' + ('.' if recipe.get('pure_python') else ', and no pure-Python method is registered for this recipe.'),
        *[l['text'] for l in body['limitations']]]
    assumptions = [a['text'] for a in body['assumptions']] or ['Only the declared inputs and the QuantLib objects listed in the methodology are used.']
    engine_sources = [{'id': f'quantlib-{name.lower()}', 'title': f'QuantLib {QUANTLIB_VERSION} {name}',
                       'url': f'https://github.com/lballabio/QuantLib/tree/v{QUANTLIB_VERSION}/ql/pricingengines', 'kind': 'Engine source'}
                      for name in dict.fromkeys((engine, cross))]
    return {'equations': body['equations'], 'methodology': methodology, 'assumptions': assumptions,
            'limitations': limitations, 'engine_sources': engine_sources}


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
        # The v2 contract carries `evidence_refs`; a freshly researched record
        # carries a singular `evidence_ref` id; a record read back from the
        # graph names its evidence nodes by URI under `evidence`. Any of them
        # names the source; none is invented. A URI is cut to the evidence id
        # a reviewer can find in the sources section.
        found = (entry.get('evidence_refs') or ([entry['evidence_ref']] if entry.get('evidence_ref') else [])
                 or entry.get('evidence') or [])
        return [str(r).rsplit('#', 1)[-1].split('_Ev_', 1)[-1] for r in found]
    def researched(entry, text):
        return {'text': text, 'basis': 'researched', 'evidence_refs': refs(entry)}
    def described(field):
        # "Label: definition" where both exist; a step or a limitation read
        # without its name loses what it is about.
        out = []
        for item in items(field):
            label, text = item.get('label') or '', item.get('definition') or ''
            out.append(researched(item, f"{label}: {text}" if label and text and label.lower() not in text.lower()
                                  else text or label))
        return out
    equations = [{'name': e.get('label') or e.get('local_name', ''),
                  'expression': e.get('latex') or e.get('definition', ''),
                  'interpretation': e.get('definition', ''), 'latex': e.get('latex'),
                  'basis': 'researched', 'evidence_refs': refs(e)}
                 for e in items('equations')]
    methodology = [researched(m, m.get('definition') or m.get('label', '')) for m in items('methodology')]
    assumptions = [researched(a, a.get('definition') or a.get('label', '')) for a in items('assumptions')]
    limitations = [researched(l, l.get('definition') or l.get('label', '')) for l in items('limitations')]
    return {'equations': equations, 'methodology': methodology,
            'assumptions': assumptions, 'limitations': limitations, 'engine_sources': [],
            'calibration': described('calibration_parameters') + described('calibration_methodology'),
            'conventions': described('conventions')}


LINK_DESCRIPTIONS = {
    'linked': 'explicitly linked to this pricing adapter',
    'name_match': 'matched to this pricing adapter by its registered name',
    'provisional': 'a provisional placeholder; no researched card is linked to this pricing adapter',
    'model_name': 'found in the knowledge graph by the model name the identification gave',
}


def knowledge_section(card, link):
    """The linked card's research, kept apart from the implemented template.

    For a priced model the template states what the engine computes, and it
    stays the authority. What the knowledge graph researched about the model
    - its equations in their own notation, its assumptions, limitations,
    calibration and conventions - is added beside it, cited, and labelled as
    reference material rather than as the implementation.
    """
    body = card_content(card)
    note = 'reference material from the knowledge graph, not the implemented calculation stated first.'
    for key in ('equations', 'methodology', 'assumptions', 'limitations', 'calibration', 'conventions'):
        for entry in body[key]:
            entry['note'] = note
    has_content = any(body[k] for k in ('equations', 'methodology', 'assumptions', 'limitations',
                                         'calibration', 'conventions'))
    return {'label': (card or {}).get('label'), 'uri': (card or {}).get('model_uri'),
            'basis': (link or {}).get('basis'),
            'basis_description': LINK_DESCRIPTIONS.get((link or {}).get('basis'), 'no knowledge-graph card'),
            'linked_by': (link or {}).get('linked_by'), 'linked_at': (link or {}).get('linked_at'),
            'has_content': has_content,
            **{k: body[k] for k in ('equations', 'methodology', 'assumptions', 'limitations',
                                    'calibration', 'conventions')}}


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
    link=submission.get('card_link') or {}
    knowledge=knowledge_section(card, link) if card else None
    researched_unsupported=False
    if ADAPTERS.get(adapter,{}).get('recipe'):
        body=_recipe_content(ADAPTERS[adapter], card)
        content_basis='recipe'
    elif content:
        body=content()
        content_basis='implemented'
    elif not known and knowledge and knowledge['has_content']:
        # No adapter implements this model, but the knowledge graph has
        # researched it: the document is written from that research, and says
        # plainly that nothing here was priced.
        body=card_content(card)
        body['limitations']=list(body['limitations'])+[
            f"No registered pricing adapter implements {submission.get('inferred_model_name') or 'this model'}; the sections above are source-backed research from the knowledge graph, and numerical pricing tests remain blocked."]
        content_basis='researched'
        researched_unsupported=True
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
    if not known and not researched_unsupported: gaps.append('Model methodology and equations require source-backed research')
    elif content_basis=='coverage_gap':
        gaps.append(f"No implemented methodology for model family '{family}'; equations require source-backed research")
    if submission.get('identity_basis')!='established': gaps.append('Model identity remains unconfirmed')
    documentation={'version':VERSION,'title':submission.get('inferred_model_name') or 'Workbook model assessment',
        'purpose':'Document the mathematical model implemented in the submitted workbook and evaluate its implementation using reproducible tests.',
        'scope':ADAPTERS.get(adapter,{}).get('label','Unsupported or unconfirmed model'),
        'identity':{'basis':submission.get('identity_basis'),'explanation':decision.get('explanation'), 'evidence':decision.get('evidence',[]),
                    'notes':list(submission.get('agent_notes') or []),
                    # Which approved lessons the identification agent was following.
                    'lessons_version':(submission.get('inference') or {}).get('lessons_version')},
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
        'knowledge_card':{'label':(card or {}).get('label'),'uri':(card or {}).get('model_uri'),
                          'link':link or None,
                          'revision':(card or {}).get('revision'),'field_status':(card or {}).get('field_status',{}),
                          'research_gaps':[k for k,v in (card or {}).get('field_status',{}).items() if v.get('status') in ('not_determined','partial','conflicted')]},
        # Only where the body is the implemented template: when the body IS
        # the research, repeating it here would print every entry twice.
        'knowledge':knowledge if content_basis=='implemented' and knowledge else None}
    return documentation
