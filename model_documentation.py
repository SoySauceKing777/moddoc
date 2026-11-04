"""Submission-specific documentation assembled from calculation evidence and model knowledge."""
from __future__ import annotations
import hashlib
from pathlib import Path
from model_validation import NOT_RECALCULATED
from pricing_engine import ADAPTERS, family_of
from workbook_specification import flatten_inputs
from workbench_store import digest, now

ROOT=Path(__file__).parent
VERSION='model-documentation.v1'


def _swap_content(adapter=None):
    # `latex` is what the report typesets; `expression` is the plain-text
    # form kept for anywhere MathML cannot be drawn.
    equations=[
        {'name':'Fixed coupon','expression':'C_fixed,i = N_i K alpha_i',
         'latex':r'C^{\mathrm{fix}}_{i} = N_{i}\,K\,\alpha_{i}',
         'interpretation':'Notional times the fixed rate times the accrual year fraction.'},
        {'name':'Projected term rate','expression':'F_i = (P_f(t,S_i) / P_f(t,E_i) - 1) / tau_i',
         'latex':r'F_{i} = \frac{1}{\tau_{i}}\left(\frac{P_{f}(t,S_{i})}{P_{f}(t,E_{i})} - 1\right)',
         'interpretation':r'Forward rate from projection discount factors over the index value period \([S_i, E_i]\), of year fraction \(\tau_i\). A stored fixing replaces the projection for a rate set before the valuation date; a rate set on the valuation date is projected unless a fixing for it is stored.'},
        {'name':'Floating coupon','expression':'C_float,i = N_i (g_i L_i + s_i) alpha_i',
         'latex':r'C^{\mathrm{flt}}_{i} = N_{i}\left(g_{i}\,L_{i} + s_{i}\right)\alpha_{i}',
         'interpretation':r'\(L_i\) is the observed or projected reference-index rate; \(g_i\) is gearing and \(s_i\) the spread.'},
        {'name':'Leg and net present value','expression':'V = sum_legs sign_leg sum_included_i C_i P_d(t,T_i)',
         'latex':r'V = \sum_{\ell} \epsilon_{\ell} \sum_{i \in I_{\ell}} C_{\ell,i}\,P_{d}(t,T_{\ell,i}), \qquad \epsilon_{\ell} = \begin{cases} +1 & \text{receive leg} \\ -1 & \text{pay leg} \end{cases}',
         'interpretation':r'Receive flows are positive and pay flows negative. \(I_\ell\) holds the leg’s included payments: payments before settlement are excluded, and a payment on the settlement date itself is included or excluded by the settlement flag in the specification.'},
        {'name':'Flat continuous curve','expression':'P(t,T) = exp(-r yearFraction(t,T))',
         'latex':r'P(t,T) = e^{-r\,\tau(t,T)}',
         'interpretation':r'\(\tau(t,T)\) is the year fraction under the curve day count. Used only where the specification holds a flat continuous curve.'},
        {'name':'Dated curve interpolation','expression':'ln P(T) = (1-w) ln P(T_a) + w ln P(T_b)',
         'latex':r'\ln P(T) = (1-w)\ln P(T_{a}) + w\ln P(T_{b}), \qquad w = \frac{\tau(T_{a},T)}{\tau(T_{a},T_{b})}',
         'interpretation':r'\(w\) is the fractional position in curve day-count time between adjacent nodes \(T_a\) and \(T_b\). Used only where the specification holds dated discount factors and a date the valuation needs falls between two of them. No extrapolation is enabled.'},
    ]
    methodology=[
        'Read the contractual terms, curve, accrual schedules, conventions and fixings from the workbook as it is built: a stored cell first, then what its formulas establish, then a neutral convention where it states nothing. Section 4 gives the basis of every input. The valuation and settlement dates are kept separate.',
        'Build the discount curve and any projection curve from the representation the specification holds. This valuation consumes curves; it does not bootstrap market quotes.',
        'Use the leg calendar and payment convention to adjust payment dates. Calculate accrual fractions with the named day-count convention. Determine term-index fixing dates using the fixing lag in the specification.',
        'For included floating coupons, use the stored fixing for a rate set before valuation, and for one set on the valuation date where a fixing is stored; otherwise project the index rate. Apply gearing and spread. Compute fixed coupons from the fixed rate.',
        'Apply settlement-date eligibility, discount each included coupon to valuation and aggregate with the leg pay/receive sign. No principal exchange, option exercise, credit or funding adjustment is added by this adapter.',
        'Recalculate the workbook in native Excel at its own inputs, and under each scenario whose changed inputs it holds in cells the framework can write, and compare its mapped output with the framework result. Execute the recorded numerical tests using frozen inputs.',
    ]
    assumptions=['The schedules and curve representations read from the workbook are authoritative inputs.',
                 'The implementation values deterministic fixed coupons and term-index coupons in arrears with reset in advance.',
                 'All legs use the specified common currency and discount curve; projection curves may differ by leg.',
                 'A fixing is required for every rate set before the valuation date; a missing one is never replaced with a forecast.']
    limitations=['No overnight compounding, optionality, non-deliverable settlement, principal exchanges or XVA are implemented.',
                 'Curve calibration and market-data quality are upstream responsibilities; numerical agreement does not establish market suitability.',
                 'The independent DCF implementation shares date calendars with QuantLib but uses separate curve interpolation and valuation arithmetic. Irregular index/accrual mismatches are reported as unsupported independent checks.',
                 r'Sensitivity results are local \(\pm 1\) bp zero-rate or spread perturbations, not an economic risk limit or approval.']
    engine_sources=[{'id':'quantlib','title':'QuantLib 1.43 term-index coupon implementation',
                     'url':'https://github.com/lballabio/QuantLib/blob/v1.43/ql/cashflows/iborcoupon.cpp','kind':'Engine source'}]
    return {'equations':equations,'methodology':methodology,'assumptions':assumptions,
            'limitations':limitations,'engine_sources':engine_sources}


# How each option adapter forms the forward and the discount factor.
OPTION_FORWARD={'black_scholes_merton':r'Use \(F = S\,e^{(r-q)T}\) and \(D = e^{-rT}\).',
                'garman_kohlhagen':r'Use \(F = S\,P_{\mathrm{foreign}}/P_{\mathrm{domestic}}\) and \(D = P_{\mathrm{domestic}}\).',
                'black_forward':'Use the forward and the discount factor in the specification.'}


def _option_content(adapter=None):
    equations=[{'name':'Forward Black value','expression':'V = D phi [F Phi(phi d1) - K Phi(phi d2)]',
                'latex':r'V = D\,\phi\left[F\,\Phi(\phi\,d_{1}) - K\,\Phi(\phi\,d_{2})\right]',
                'interpretation':r'\(\phi\) is \(+1\) for a call and \(-1\) for a put; \(\Phi\) is the standard normal distribution function; \(D\) discounts to payment.'},
               {'name':'Standardised variables','expression':'d1 = [ln(F/K) + sigma^2 T/2] / (sigma sqrt(T)); d2 = d1 - sigma sqrt(T)',
                'latex':r'd_{1} = \frac{\ln(F/K) + \frac{1}{2}\sigma^{2}T}{\sigma\sqrt{T}}, \qquad d_{2} = d_{1} - \sigma\sqrt{T}',
                'interpretation':'At zero time or volatility the framework\'s pricer uses the discounted intrinsic payoff. What the workbook does there is a separate question, answered by recalculating it at those points (section 8).'},
               {'name':'Sensitivities in the model\'s own variables',
                'expression':'dV/dF = D phi Phi(phi d1); d2V/dF2 = D n(d1)/(F sigma sqrt(T)); dV/dsigma = D F n(d1) sqrt(T)',
                'latex':r'\frac{\partial V}{\partial F} = D\,\phi\,\Phi(\phi\,d_{1}), \qquad '
                        r'\frac{\partial^{2} V}{\partial F^{2}} = \frac{D\,n(d_{1})}{F\,\sigma\sqrt{T}}, \qquad '
                        r'\frac{\partial V}{\partial \sigma} = D\,F\,n(d_{1})\,\sqrt{T}',
                'interpretation':r'\(n\) is the standard normal density. Every sensitivity in section 5 is one of these '
                                 r'composed with the derivative of \(F\), \(D\) or \(\sigma\sqrt{T}\) in the input the '
                                 r'model actually holds, so the lognormal algebra is stated once: for Black-Scholes-Merton '
                                 r'the spot carries \(\partial F/\partial S = F/S\), while the rate enters both \(F\) and '
                                 r'\(D\) and their \(F\,\Phi(\phi\,d_{1})\) terms cancel, leaving '
                                 r'\(\rho = \phi\,K\,T\,D\,\Phi(\phi\,d_{2})\). An FX option carries two times: \(T\) to '
                                 r'expiry inside \(\sigma\sqrt{T}\), and the time to delivery inside both discount factors.'}]
    methodology=['Read the cited inputs, named day count, expiry and payment conventions.',
                 OPTION_FORWARD.get(adapter) or (r'For BSM use \(F = S\,e^{(r-q)T}\) and \(D = e^{-rT}\). For FX use \(F = S\,P_{\mathrm{foreign}}/P_{\mathrm{domestic}}\) and \(D = P_{\mathrm{domestic}}\). For forward Black use the forward and discount factor in the specification.'),
                 'Evaluate the European payoff under the lognormal model and return the quoted per-unit price.',
                 'Take each sensitivity as a central finite difference of this same pricer on the input it is the derivative in, at a step and at twice it, and hold the extrapolated figure against the closed form above; the two estimates\' disagreement is that measure\'s own uncertainty and widens the band rather than counting against the pricer.',
                 'Recalculate the workbook in native Excel at its own inputs and under each scenario the framework prices whose inputs it holds in writable cells, including the other option type; reprice every scenario with independently implemented normal-CDF arithmetic; and record the parity, boundary, monotonicity and sensitivity tests.']
    assumptions=['European exercise and lognormal dynamics with one constant volatility.','Inputs describe consistent currency, units and settlement conventions.']
    limitations=['No early exercise, smile dynamics, stochastic rates, transaction costs or XVA.',
                 'Sensitivities are local derivatives at the submitted inputs, not a scenario loss, a stressed revaluation or a risk limit. A measure this model has no input for is reported as not applicable rather than as zero, and a sensitivity the workbook does not itself report is computed here but compared with nothing.',
                 'Calibration and market-data suitability require separate evidence.']
    engine_sources=[{'id':'quantlib','title':'QuantLib 1.43 analytic European engine and Black calculator',
                     'url':'https://github.com/lballabio/QuantLib/blob/v1.43/ql/pricingengines/blackcalculator.cpp','kind':'Engine source'}]
    return {'equations':equations,'methodology':methodology,'assumptions':assumptions,
            'limitations':limitations,'engine_sources':engine_sources}


def _tree_content(adapter=None):
    equations=[{'name':'Lattice moves','expression':'u = exp(sigma sqrt(dt)); d = 1/u; dt = T/N',
                'latex':r'u = e^{\sigma\sqrt{\Delta t}}, \qquad d = \frac{1}{u}, \qquad \Delta t = \frac{T}{N}',
                'interpretation':'Recombining Cox-Ross-Rubinstein moves sized by the constant volatility. The tree is built on the futures price, which carries no drift under the pricing measure.'},
               {'name':'Up-move probability','expression':'p = (1 - d) / (u - d)',
                'latex':r'p = \frac{1-d}{u-d}',
                'interpretation':r'The martingale condition \(p\,u + (1 - p)\,d = 1\) for a driftless futures price. QuantLib’s CRR engine uses \(\tfrac{1}{2} + \mu\,\Delta t / (2\sigma\sqrt{\Delta t})\) instead, which is why its value is recorded as a cross-check rather than the reference.'},
               {'name':'Backward induction with early exercise','expression':'V_i,j = max( D [p V_i+1,j + (1 - p) V_i+1,j+1], phi (F_i,j - K)^+ )',
                'latex':r'V_{i,j} = \max\left(D\left[p\,V_{i+1,j} + (1-p)\,V_{i+1,j+1}\right],\ \left(\phi\,(F_{i,j} - K)\right)^{+}\right)',
                'interpretation':r'\(D = e^{-r\,\Delta t}\) for an up-front premium and \(D = 1\) for a futures-style premium that is margined daily. The exercise comparison applies at every node for American exercise and is omitted for European.'},
               {'name':'Terminal smoothing','expression':'V_N-1,j = Black76(F_N-1,j, K, sigma sqrt(dt), D)',
                'latex':r'V_{N-1,j} = \mathrm{Black76}\left(F_{N-1,j},\ K,\ \sigma\sqrt{\Delta t},\ D\right)',
                'interpretation':r'Where the submission declares black76_step_n_minus_1 the last induction step is replaced by the closed-form value one step before expiry, as the validated Murex implementation does. Otherwise the terminal layer is the exercise payoff \(\left(\phi\,(F_{N,j} - K)\right)^{+}\).'}]
    methodology=['Read the futures price, strike, volatility, risk-free rate, valuation and expiry dates, day count, option type, exercise style, step count, premium style and terminal smoothing from the cited workbook cells. Nothing is defaulted; a futures price derived from spot and dividends is an input to this adapter, not a calculation of it.',
                 r'Compute \(T\) with the named day count and \(\Delta t = T/N\); size the moves \(u = e^{\sigma\sqrt{\Delta t}}\), \(d = 1/u\) and the up-probability \(p = (1 - d)/(u - d)\).',
                 r'Set the per-step discount factor: \(e^{-r\,\Delta t}\) for an up-front premium, \(1\) for a futures-style premium that is settled through margining rather than paid.',
                 'Populate the terminal layer with the exercise payoff, or - when terminal smoothing is declared - the layer one step before expiry with the Black-76 closed form over the final step.',
                 'Roll back through the lattice; at each node take the greater of continuation and immediate exercise for American exercise.',
                 'Price the same contract through QuantLib\'s BinomialVanillaEngine on a Black process in the same worker call and record the difference as a cross-check of the lattice implementation.',
                 'Recalculate the workbook in native Excel at its own inputs and under each scenario whose inputs it holds in writable cells, reprice with the independent lattice arithmetic, and execute the recorded convergence, parity, early-exercise, boundary and sensitivity tests using frozen inputs.']
    assumptions=['The underlying is a listed futures price that is a martingale under the pricing measure; any discrete dividends are folded into the futures price upstream of this adapter.',
                 'Volatility is constant over the life of the option and the tree recombines.',
                 'A futures-style premium is settled through daily margining and is therefore undiscounted; an up-front premium is discounted at the continuously compounded rate in the specification.',
                 'Inputs describe consistent currency, units and settlement conventions.']
    limitations=['CRR convergence to the closed form is first order and oscillatory in the step count; the convergence test records the values at N, 2N and 4N steps and judges only the finest against its band.',
                 'The lattice\'s sensitivities are recorded against their Black-76 continuous limit for scale, never judged against it: a bump of a discretised American value departs from any closed form by exactly the discretisation the convergence test already measures, so a verdict there would be a verdict on the step count rather than on the pricer. A futures-style premium is undiscounted, so its rate sensitivity is identically zero.',
                 'No discrete dividends, smile dynamics, stochastic rates, barriers or path dependence are implemented.',
                 r'QuantLib 1.43 has no terminal-smoothing engine and no futures-style margining flag, and its CRR up-probability differs from \((1 - d)/(u - d)\) at order \((\sigma\sqrt{\Delta t})^3\); its value is a cross-check of this implementation, not the reference.',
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


# What a run's reading, pricing, testing and documentation rest on. Their
# local imports are followed, so a module added behind one of them is hashed
# in the report without anyone remembering to list it here.
IMPLEMENTATION_ROOTS=('workbook_execution','workbook_inference','workbook_specification','pricing_engine',
                      'independent_valuation','model_validation','reading_check','model_documentation','documentation_review','analysis_report',
                      'live_market')


# The orchestrator imports everything; it calls the modules above and no
# figure in a report rests on it, so the walk does not pass through it.
IMPLEMENTATION_STOPS=frozenset({'workflow_service'})


def implementation_files(roots=IMPLEMENTATION_ROOTS, folder=ROOT):
    """The roots and every module in this folder they import, directly or not."""
    import ast
    seen, queue = [], list(roots)
    while queue:
        name = queue.pop(0)
        path = folder/(name+'.py')
        if name in seen or name in IMPLEMENTATION_STOPS or not path.is_file(): continue
        seen.append(name)
        try: tree = ast.parse(path.read_bytes())
        except SyntaxError: continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import): queue += [a.name.split('.')[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level: queue.append(node.module.split('.')[0])
    ordered = [n for n in roots if n in seen] + sorted(n for n in seen if n not in roots)
    return [{'file': n+'.py', 'sha256': hashlib.sha256((folder/(n+'.py')).read_bytes()).hexdigest()} for n in ordered]


def input_unit(path, value, currency='currency'):
    """What an input is measured in, by what kind of input it is - the same
    for every model family, since the names say it."""
    leaf=path.rsplit('.',1)[-1].split('[')[0]
    if leaf.endswith('_date') or leaf in ('schedule','dates'): return 'date'
    if leaf=='notional': return currency
    if leaf in ('rate','spread') or leaf.endswith(('_rate','_yield','_spread')): return 'decimal annual rate'
    if leaf=='volatility' or leaf.endswith('_volatility'): return 'decimal annual volatility'
    if leaf in ('spot','strike','forward','barrier','price') or leaf.endswith('_price'): return f'{currency} per unit'
    if 'discount_factor' in leaf or leaf=='gearing': return 'dimensionless'
    if leaf=='fixing_days': return 'business days'
    if leaf=='steps': return 'count'
    if isinstance(value,bool) or isinstance(value,str): return 'choice'
    if isinstance(value,dict): return 'table'
    return 'number'


# What each test category is, for a validation method written from the tests that ran.
CATEGORY_WORDS={'static':('static check','static checks'),'numerical':('valuation check','valuation checks'),
                'independent_pricing':('independent repricing','independent repricings'),
                'implementation':("check of the workbook's own calculation in Excel","checks of the workbook's own calculation in Excel"),
                'reconciliation':('reconciliation','reconciliations'),'cashflow':('cash-flow comparison','cash-flow comparisons'),
                'invariant':('invariant','invariants'),'sensitivity':('sensitivity','sensitivities'),
                'boundary':('boundary test','boundary tests'),'convergence':('convergence test','convergence tests'),
                'case_table':('case-table comparison','case-table comparisons'),
                'live_market':("check at the live market","checks at the live market")}
# A status as prose, where its name is not already a word.
STATUS_WORDS={'not_calculated':'not calculated by the workbook'}


def validation_method(validation):
    """What this run actually executed, by kind, rather than a list of every
    kind the framework knows."""
    from collections import Counter
    tests=validation.get('tests') or []
    if not tests: return 'No tests were executed.'
    counts=Counter(t['category'] for t in tests)
    executed=Counter(t['category'] for t in tests if t['status'] not in ('blocked','not_applicable'))
    parts=[]
    for category,words in CATEGORY_WORDS.items():
        if not counts.get(category): continue
        names=[t['id'] for t in tests if t['category']==category and t['status'] not in ('blocked','not_applicable')]
        # Named in full to six, then counted: a family with more sensitivities
        # than that used to drop the whole list silently, which read as though
        # the category had nothing worth naming.
        listed_ids=', '.join(names) if len(names)<=6 else ', '.join(names[:6])+f' and {len(names)-6} more'
        detail=f' ({listed_ids})' if names and category in ('invariant','boundary','convergence','sensitivity') else ''
        idle=[t for t in tests if t['category']==category and t['status'] in ('blocked','not_applicable')]
        held=(f", and {len(idle)} blocked or not applicable ({', '.join(t['id']+': '+t['status'].replace('_',' ') for t in idle)})"
              if 0<len(idle)<=3 else f", and {len(idle)} blocked or not applicable" if idle else '')
        parts.append(f"{executed[category]} {words[0] if executed[category]==1 else words[1]}{detail}{held}")
    for category in sorted(set(counts)-set(CATEGORY_WORDS)):
        parts.append(f"{counts[category]} {category.replace('_',' ')} tests")
    text=f"This run executed {len(tests)} tests: " + '; '.join(parts) + '.'
    said=workbook_evidence(validation)
    if said: text+=' '+said
    return text+' Every test retains its expected result, observation and outcome.'


def figure(value):
    """A number as a sentence carries it: money to the cent, a small quantity to its figures."""
    if not isinstance(value,(int,float)) or isinstance(value,bool): return str(value)
    if value==0: return '0'
    if abs(value)>=1000: return f'{value:,.2f}'
    if abs(value)>=1e-4: return f'{value:.6g}'
    return f'{value:.2e}'


# How a value is quoted, in words a reader takes in at once.
BASIS_WORDS={'per_unit':'per unit of the underlying','npv':'net present value','per_contract':'per contract',
             'position':'for the whole position','percent_of_notional':'in percent of notional',
             'clean_price':'clean price','dirty_price':'dirty price'}
SIGN_WORDS={'long':'held long','short':'held short','receive_minus_pay':'received less paid','pay_minus_receive':'paid less received'}
UNIT_WORDS={'currency_thousands':'in thousands','currency_millions':'in millions','currency_billions':'in billions',
            'percent':'in percent','basis_points':'in basis points','points':'in points','price_per_100':'per 100 nominal'}


def quotation_words(measure):
    """'per unit of the underlying, held long' for a measure's unit, basis and
    sign; a quotation the framework does not read is quoted as written; ''
    when none is known."""
    import re
    measure=measure or {}
    def word(table, key, name):
        held=measure.get(key)
        if held in (None,''): return None
        return table.get(held) or f"{name} '{held}'"
    unit=measure.get('unit')
    if unit in (None,'','currency'): unit_word=None
    elif unit in UNIT_WORDS: unit_word=UNIT_WORDS[unit]
    elif isinstance(unit,str) and re.fullmatch(r'[A-Z]{3}(?:_[a-z]+)?',unit): unit_word='in '+unit.replace('_',' ')
    else: unit_word=f"unit '{unit}'"
    words=[word(BASIS_WORDS,'quotation_basis','basis'),unit_word,word(SIGN_WORDS,'sign_convention','sign')]
    return ', '.join(w for w in words if w)


def _lower_first(text):
    """A reason inside a sentence: 'The workbook ...' becomes 'the workbook ...';
    'QuantLib ...' and 'Excel ...' keep their capitals."""
    first=text.split(' ',1)[0] if text else ''
    return text[:1].lower()+text[1:] if first in ('The','A','An','No','None','Not','It','This','That','One','Each','Every') else text


def scenario_count(actual):
    """'9 of 12' as "9 of the framework's 12 scenarios"."""
    import re
    found=re.fullmatch(r'\s*(\d+) of (\d+)\s*',str(actual or ''))
    return f"{found.group(1)} of the framework's {found.group(2)} scenarios" if found else f"{actual} of the framework's scenarios"


def listed(items):
    """'a', 'a and b', 'a, b and c'."""
    items=[str(i) for i in items]
    return items[0] if len(items)==1 else ', '.join(items[:-1])+' and '+items[-1] if items else ''


def _number(value):
    return isinstance(value,(int,float)) and not isinstance(value,bool)


def _first_sentence(text, limit=200):
    text=' '.join(str(text or '').split())
    cut=text.find('. ')
    text=text if cut<0 else text[:cut]
    return text if len(text)<=limit else text[:limit].rsplit(' ',1)[0]+' ...'


def workbook_evidence(validation):
    """What this run did with the workbook itself, in one sentence; '' when nothing.

    Read from the tests: the native recalculation at the workbook's own
    inputs, the framework's scenarios recalculated in it, the formula-driven
    inputs read back, the Greeks compared, and the rebuild of the reading."""
    tests={t['id']:t for t in (validation or {}).get('tests') or []}
    parts=[]
    recalculation=tests.get('workbook_recalculation')
    if recalculation:
        figure_=(recalculation.get('evidence') or {}).get('workbook_value')
        factor=(recalculation.get('evidence') or {}).get('quotation_factor')
        if recalculation['status']=='passed':
            parts.append('recalculated in Excel at its own inputs, agreeing with the framework'
                         +(f" (its output quoted as the framework's value times {factor:g})" if isinstance(factor,(int,float)) else ''))
        elif recalculation['status']=='failed' and isinstance(recalculation.get('actual'),(int,float)):
            parts.append('recalculated in Excel at its own inputs, disagreeing with the framework')
        elif recalculation['status']=='failed': parts.append('not recalculated: '+_first_sentence(recalculation.get('reason'),160))
        elif isinstance(figure_,(int,float)) and (recalculation.get('evidence') or {}).get('contradicted'):
            parts.append("recalculated in Excel at its own inputs, giving the framework's value as the framework quotes it, "
                         'which contradicts the quotation stated for it, so the two were not compared')
        elif isinstance(figure_,(int,float)):
            parts.append('recalculated in Excel at its own inputs, but its output is quoted differently, so the two values were not compared')
        else: parts.append('not recalculated: '+_first_sentence(recalculation.get('reason'),160))
    coverage=tests.get('workbook_scenario_coverage')
    if coverage and coverage.get('actual'):
        ran=[k for k in (coverage.get('evidence') or {}).get('ran') or []]
        failed=[k for k in ran if (tests.get('workbook_'+k) or {}).get('status')=='failed']
        limits=[k for k in ran if (tests.get('workbook_'+k) or {}).get('status')=='not_calculated']
        if ran:
            parts.append(f"recalculated under {scenario_count(coverage['actual'])}"
                         + (f" ({len(failed)} gave a different value or no value: {listed(failed)})" if failed else '')
                         + (f" ({len(limits)} at a limit of the model it could not calculate: {listed(limits)})" if limits else ''))
        else:
            not_run=(coverage.get('evidence') or {}).get('not_run') or {}
            why=next(iter(not_run)) if len(not_run)==1 else ''
            parts.append("not recalculated under any of the framework's scenarios"
                         + (', for the same reason' if why.startswith(('the output is quoted differently',"the workbook's figure is the framework's"))
                            and recalculation and recalculation['status']=='blocked' else f" ({_first_sentence(why,200)})" if why else ''))
    derived=tests.get('derived_inputs')
    if derived and derived['status'] in ('passed','failed'):
        parts.append('its formula-driven inputs read back from the recalculation'+(' and found stale' if derived['status']=='failed' else ''))
    greeks=[t for k,t in tests.items() if t.get('category')=='sensitivity' and k.startswith('workbook_') and t['status'] in ('passed','failed')]
    compared=[t for t in greeks if _number(t.get('actual'))]
    uncalculated=sorted(t['id'][9:] for t in greeks if not _number(t.get('actual')))
    if compared:
        disagree=sorted(t['id'][9:] for t in compared if t['status']=='failed')
        parts.append(f"{listed(sorted(t['id'][9:] for t in compared))} compared with the framework's"
                     + (f" ({listed(disagree)} disagreeing)" if disagree else ''))
    if uncalculated:
        parts.append(f"its {listed(uncalculated)} found not to calculate")
    coverage=tests.get('sensitivity_coverage')
    if coverage and coverage['status']=='not_applicable' and not compared and not uncalculated:
        # Said rather than left silent: a reader cannot otherwise tell a
        # workbook whose sensitivities agreed from one that reported none.
        parts.append("found to map no sensitivity output of its own, so there was nothing of its own to hold against "
                     "the framework's")
    rebuild=tests.get('reading_rebuild')
    if rebuild and rebuild['status'] in ('passed','failed'):
        parts.append('a copy built from the reading '+('reproduced' if rebuild['status']=='passed' else 'did not reproduce')+' its value in Excel')
    live=tests.get('workbook_live_market') or tests.get('live_market_inputs')
    if live:
        on=f" of {(validation.get('live_market') or {}).get('market_date')}" if (validation.get('live_market') or {}).get('market_date') else ''
        if live['status'] in ('passed','failed') and live['id']=='workbook_live_market':
            parts.append(f"recalculated on the market{on}, "+('agreeing' if live['status']=='passed' else 'disagreeing')+' with the framework at the same inputs')
        else:
            from live_market import PREFIX                # one spelling of it, so this cannot drift
            why=str(live.get('reason') or live['status']).removeprefix(NOT_RECALCULATED).removeprefix(PREFIX)
            parts.append(f"not recalculated on the market{on}: "+_first_sentence(why,160))
    return ('The workbook was '+'; '.join(parts)+'.') if parts else ''


def live_market_limitation(live):
    """What testing on the live market does and does not establish, from what the run used."""
    if not live: return None
    snapshot=live.get('snapshot') or {}
    moved=[i['input'].replace('_',' ') for i in live.get('inputs') or [] if i.get('live')!=i.get('booked')]
    kept=[k['input'].replace('_',' ') for k in live.get('kept_as_booked') or []]
    who=f" (series named by {live['chosen_by']})" if live.get('chosen_by') else ''
    # Prose is typeset, so a timestamp is written as words read it, not as ISO.
    taken=str(snapshot.get('taken_at') or '')[:16].replace('T',' ')+' UTC' if snapshot.get('taken_at') else 'at the run'
    if live.get('state')!='ready':
        from live_market import PREFIX                    # one spelling of it, so this cannot drift
        return (f"Testing on the live market was asked for{who} but not run in this validation: "
                +_first_sentence(str(live.get('reason') or live.get('state')).removeprefix(PREFIX),200)+'.')
    behind=live.get('market_date_lag_business_days')
    asked=live.get('asked_for_date')
    # The market date is the newest date any reading used is quoted for, which
    # on a holiday or before an open is earlier than the day the snapshot was
    # taken for.
    older=(f", the newest any reading is quoted for and {behind} business day{'s' if behind != 1 else ''} before the "
           f"{asked} the snapshot was taken for" if behind and asked else '')
    # The lag is always said: the most recent data is used whatever its age, so
    # how old it is is the reader's to weigh rather than the run's to withhold.
    lags=[(i.get('lag_business_days') or 0,i['input'].replace('_',' ')) for i in live.get('inputs') or []]
    worst=max(lags,default=(0,''))
    lagged=(f" The oldest reading used is the {worst[1]}, {worst[0]} business day{'s' if worst[0] != 1 else ''} before "
            'that date; the free sources publish at different times, and each input carries its own date in the '
            'audit workbook.' if worst[0] else '')
    return (f"The live market{who}: the trade was valued again on a snapshot of free, delayed and unofficial sources taken "
            f"{taken} for the market date {live.get('market_date')}{older}"
            +(f" (SHA-256 {snapshot['sha256'][:16]}...)" if snapshot.get('sha256') else '')+'. '
            +(f"Only what those sources quote was moved ({listed(moved)})" if moved else 'Nothing the sources quote differed from the booking')
            +(f"; {listed(kept)} kept as booked" if kept else '')
            +'.'+lagged+' Where a 3-month rate stands for the rate it is held flat over the whole term. This tests that the workbook '
            "reproduces the framework at the market's inputs; it does not show that either agrees with prices quoted in the market.")


def downstream_outputs(submission, spec, limit=12):
    """Formula cells computed from a mapped output and not mapped themselves:
    a position value scaled from a per-unit price, a total in thousands, a
    difference from a quote. Each is computed from what was validated and is
    not itself tested. [{sheet, cell, label, saved}] in sheet order."""
    from openpyxl.utils.cell import column_index_from_string, coordinate_from_string, get_column_letter, range_boundaries
    formulas=submission.get('formulas') or []
    named=submission.get('named_ranges') or {}
    def bounds(reference, sheet, depth=0):
        """[(sheet, left, top, right, bottom)] a reference covers, without
        expanding it cell by cell: a running total over 5,000 rows is one box."""
        if reference in named and depth<3:
            return [b for item in named[reference] for b in bounds(item.get('range',''),item.get('sheet'),depth+1)]
        if '!' in reference:
            sheet,reference=reference.rsplit('!',1)
            sheet=sheet.strip("'").replace("''","'")
        reference=reference.replace('$','').upper()
        try: left,top,right,bottom=range_boundaries(reference)
        except (ValueError,TypeError): return []
        if None in (left,top,right,bottom): return []
        return [(sheet,left,top,right,bottom)]
    boxes=[((f['sheet'],f['cell']),[b for r in f.get('dependencies') or [] for b in bounds(r,f['sheet'])]) for f in formulas]
    def position(sheet,cell):
        column,row=coordinate_from_string(cell)
        return sheet,column_index_from_string(column),row
    mapped={(c.get('sheet'),c.get('cell')) for c in (spec.get('outputs') or {}).values() if isinstance(c,dict) and c.get('cell')}
    seen,queue=set(),[position(s,c) for s,c in mapped if s]
    while queue and len(seen)<=200:
        sheet,column,row=queue.pop()
        for reader,covers in boxes:
            if reader in seen or reader in mapped: continue
            if any(s==sheet and l<=column<=r and t<=row<=b for s,l,t,r,b in covers):
                seen.add(reader); queue.append(position(*reader))
    if not seen: return []
    saved={(f['sheet'],f['cell']):f.get('saved') for f in formulas}
    import re
    text,figures={},set()
    for c in (submission.get('workbook_evidence') or {}).get('cells') or []:
        value=c.get('value')
        if isinstance(value,str) and not value.startswith('=') and not re.fullmatch(r'\d{4}-\d{2}-\d{2}(T.*)?',value.strip()):
            text[(c.get('sheet'),c.get('cell'))]=value
        elif isinstance(value,(int,float)) and not isinstance(value,bool) or c.get('type')=='f':
            figures.add((c.get('sheet'),c.get('cell')))
    def label(sheet,cell):
        """The words naming a cell: in a row of figures (a table), its column's
        heading; otherwise the nearest text to its left."""
        column,row=coordinate_from_string(cell)
        index=column_index_from_string(column)
        if any((sheet,f'{get_column_letter(c)}{row}') in figures for c in range(1,index)):
            for r in range(row-1,max(0,row-40),-1):
                found=text.get((sheet,f'{column}{r}'))
                if found: return ' '.join(str(found).split())[:80]
        for c in range(index-1,0,-1):
            found=text.get((sheet,f'{get_column_letter(c)}{row}'))
            if found: return ' '.join(str(found).split())[:80]
        return None
    order={l.get('sheet'):i for i,l in enumerate(submission.get('layout') or [])}
    def key(item):
        column,row=coordinate_from_string(item[1])
        return (order.get(item[0],len(order)),column_index_from_string(column),row)
    return [{'sheet':s,'cell':c,'label':label(s,c),'saved':saved.get((s,c))} for s,c in sorted(seen,key=key)[:limit]]


def conclusion(title, scope, identity_basis, validation, unstated, original_name=None, downstream=None):
    """The executive conclusion, from the record alone: what was read, what
    came out, how the two valuations compare, what was tested, what is open."""
    outputs=validation.get('outputs') or {}
    base, workbook = outputs.get('base') or {}, outputs.get('workbook') or {}
    tests=validation.get('tests') or []
    by_id={t['id']:t for t in tests}
    by_status={}
    for t in tests: by_status.setdefault(t['status'],[]).append(t['id'])
    out=[f"{original_name or 'The workbook'} was read as {title} and priced with the {scope} adapter"
         + ('.' if identity_basis=='established' else f'; that identity is {identity_basis or "not established"}, not confirmed.')]
    if 'value' in base:
        quoted=quotation_words(base)
        text=f"The framework values it at {figure(base['value'])}" + (f" {base['currency']}" if base.get('currency') else '') + (f" {quoted}" if quoted else '')
        recalculation=by_id.get('workbook_recalculation')
        factor=workbook.get('quotation_factor') if _number(workbook.get('quotation_factor')) else 1.0
        if 'value' in workbook and workbook.get('compared') is not False:
            verdict=(', within the numerical policy' if recalculation and recalculation['status']=='passed' else
                     ', outside the numerical policy' if recalculation and recalculation['status']=='failed' else '')
            quoted_as=quotation_words(workbook)
            text+=(f"; the workbook's own formulas, recalculated in Excel, give {figure(workbook['value'])}"
                   + (f", quoted {quoted_as}, which is the framework's value times {factor:g}, {figure(factor*base['value'])}"
                      if factor!=1 else '')
                   + (f" (difference {figure(workbook['value']/factor-base['value'])} on the framework's own quotation{verdict})"
                      if factor!=1 else f" (difference {figure(workbook['value']-base['value'])}{verdict})"))
        elif 'value' in workbook and ((recalculation or {}).get('evidence') or {}).get('contradicted'):
            text+=(f"; the workbook's own formulas, recalculated in Excel, give {figure(workbook['value'])}, the framework's value as "
                   f"the framework quotes it, although the workbook states its output is quoted otherwise "
                   f"({recalculation['evidence']['contradicted']}); the two are not compared until that is settled")
        elif 'value' in workbook:
            apart=str((recalculation or {}).get('reason') or '').split('so they were not compared. ')[-1]
            text+=(f"; the workbook's own formulas, recalculated in Excel, give {figure(workbook['value'])}, but its output is "
                   f"quoted differently ({apart.rstrip('.')}), so the two were not compared")
        else:
            why=_first_sentence((recalculation or {}).get('reason'),160) if recalculation else ''
            rebuild=by_id.get('reading_rebuild') or {}
            held=(rebuild.get('evidence') or {}).get('workbook_value')
            copied=(rebuild.get('evidence') or {}).get('copy_value')
            from model_validation import POLICY
            tolerance=2*max(POLICY['absolute'],POLICY['relative']*abs(base['value']))
            # The rebuild stands in for a recalculation that could not run,
            # never for one that ran and failed, and only for the figure this
            # run priced.
            if (rebuild.get('status')=='passed' and isinstance(held,(int,float)) and (recalculation or {}).get('status')!='failed'
                    and _number(copied) and abs(copied-base['value'])<=tolerance):
                text+=(f"; this run did not recalculate the workbook{' ('+why+')' if why else ''}, but when its reading was checked the "
                       f"workbook recalculated in Excel to {figure(held)}, which a copy built by the framework from the reading reproduced")
            else:
                text+=f"; the workbook's own formulas were not recalculated{' ('+why+')' if why else ''}, so the two were not compared"
        out.append(text+'.')
    else:
        out.append('No valuation was produced.')
    coverage=by_id.get('workbook_scenario_coverage')
    if coverage and coverage.get('actual'):
        if (coverage.get('evidence') or {}).get('ran'):
            out.append(f"The workbook itself was recalculated under {scenario_count(coverage['actual'])}.")
        else:
            not_run=(coverage.get('evidence') or {}).get('not_run') or {}
            why=next(iter(not_run)) if len(not_run)==1 else ''
            out.append("The workbook was not recalculated under any of the framework's scenarios"
                       + (', for the same reason.' if why.startswith(('the output is quoted differently',"the workbook's figure is the framework's"))
                          and workbook.get('compared') is False
                          else f": {_first_sentence(why,200)}." if why else '.'))
    if tests:
        order=['passed','failed','not_calculated','blocked','unassessed']
        counts=', '.join(f"{len(by_status[s])} {STATUS_WORDS.get(s,s)}" for s in order+sorted(set(by_status)-set(order)) if s in by_status)
        text=f"Of {len(tests)} tests: {counts}."
        for status in ('failed','not_calculated','blocked','unassessed'):
            ids=by_status.get(status) or []
            if not ids: continue
            if status in ('failed','not_calculated') and len(ids)<=4:
                # A failure is the finding: what it was, not only its name,
                # and the same finding under several tests said once.
                why={}
                for i in ids:
                    reason=_first_sentence(by_id[i].get('reason'),140)
                    why.setdefault(_lower_first(reason) if reason else 'see section 8',[]).append(i)
                # A case the workbook could not calculate is said as that, never as a failure.
                lead=(' Failed: ' if status=='failed' else
                      f" The workbook could not calculate {len(ids)} scenario{'s' if len(ids)>1 else ''} at a limit of the model: ")
                text+=lead+'; '.join(f"{listed(names)} ({reason})" for reason,names in why.items())+'.'
            else:
                text+=f" {STATUS_WORDS.get(status,status).capitalize()}: {', '.join(ids[:4])}"+(f' and {len(ids)-4} more' if len(ids)>4 else '')+'.'
        out.append(text)
    unstated=[u for u in unstated or [] if u.get('status') in ('inferred','assumed')]
    if unstated:
        formula=sum(u['status']=='inferred' and u.get('source_kind')=='formula' for u in unstated)
        noted=sum(u['status']=='inferred' and u.get('source_kind')=='text' for u in unstated)
        other=sum(u['status']=='inferred' for u in unstated)-formula-noted
        neutral=len(unstated)-formula-noted-other
        parts=([f"{formula} read from its formulas"] if formula else [])+([f"{noted} read from its labels or notes"] if noted else [])+\
              ([f"{other} read from the workbook"] if other else [])+([f"{neutral} the neutral default where it says nothing"] if neutral else [])
        check=by_id.get('unstated_conventions') or {}
        confirmed=((check.get('evidence') or {}).get('confirmation') or {}).get('confirmed') or []
        if check.get('status')=='passed':
            tail=("each is confirmed by the workbook's own value, which none of the alternatives tried would have reproduced" if len(unstated)>1
                  else "it is confirmed by the workbook's own value, which none of the alternatives tried would have reproduced")
        elif confirmed:
            tail=(f"{len(confirmed)} {'is' if len(confirmed)==1 else 'are'} confirmed by the workbook's own value; section 4 lists "
                  f"the other {len(unstated)-len(confirmed)} for the reviewer to confirm")
        else:
            tail='section 4 lists '+('them' if len(unstated)>1 else 'it')+' for the reviewer to confirm'
        out.append(f"{len(unstated)} of the conventions the valuation ran on {'is' if len(unstated)==1 else 'are'} not stated as a value "
                   f"in any cell ({listed(parts)}); {tail}.")
    if downstream:
        def named(d):
            return (f"{d['sheet']}!{d['cell']}"+(f" \u201c{d['label']}\u201d" if d.get('label') else '')
                    +(f" ({figure(d['saved'])})" if isinstance(d.get('saved'),(int,float)) else ''))
        shown=[named(d) for d in downstream[:3]]
        more=len(downstream)-len(shown)
        out.append(f"Computed from the mapped outputs but not tested themselves: {listed(shown+([f'{more} more'] if more else []))} (section 5).")
    out.append('This is a numerical-consistency assessment; it grants no model approval.')
    return ' '.join(out)


def recommendations(findings, unstated, governance):
    """What to do next about THIS run: one line per open finding, nothing generic
    that would read the same on any report."""
    out=[]
    def first_sentence(text):
        text=' '.join(str(text or '').split())
        cut=text.find('. ')
        return (text if cut<0 else text[:cut+1])[:320]
    grouped={}
    for f in findings: grouped.setdefault((f['status'],first_sentence(f['reason'])),[]).append(f['test'])
    verb={'failed':'Investigate','not_calculated':'Guard the formula for','blocked':'Unblock','unassessed':'Settle'}
    order=['failed','not_calculated','blocked','unassessed']
    for (status,reason),tests in sorted(grouped.items(),key=lambda kv: order.index(kv[0][0]) if kv[0][0] in verb else len(order)):
        names=', '.join(tests[:3])+(f' and {len(tests)-3} more' if len(tests)>3 else '')
        out.append(f"{verb.get(status,'Review')} {names} ({STATUS_WORDS.get(status,status)}): {reason}")
        if len(out)>=8: break
    open_conventions=[u for u in unstated or [] if u.get('status') in ('inferred','assumed')]
    if open_conventions and not any(f['test']=='unstated_conventions' for f in findings):
        out.append(f"Confirm the {len(open_conventions)} conventions the workbook does not hold in a cell (section 4).")
    if (governance or {}).get('owner') in (None,'','Not supplied'):
        out.append('Name the model owner and the reviewer; neither is recorded for this run.')
    out.append('Review the numerical tolerances and the fitness of the market data before any model approval; this report tests '
               'arithmetic and implementation consistency only.')
    return out


def reading_check_summary(submission):
    """The reading check of the reading this report documents, or None when none applied."""
    check=submission.get('reading_check') or {}
    if check.get('state') in (None,'not_checkable','running') or check.get('inspected_at')!=submission.get('inspected_at'):
        return None
    p=check.get('perturbation') or {}
    choice=submission.get('reading_choice') or {}
    return {'state':check['state'],'copy_value':check.get('copy_value'),'workbook_value':check.get('workbook_value'),
            'difference':check.get('difference'),'reason':check.get('reason'),'issues':list(check.get('issues') or [])[:4],
            'quotation_factor':check.get('quotation_factor'),'quotation_contradicted':check.get('quotation_contradicted'),
            'perturbation':{'label':p.get('label'),'state':p.get('state')} if p else None,
            'choice':{k:choice.get(k) for k in ('by','label','detail','at')} if choice.get('by') else None}


def cited_cells(submission, evidence):
    """Each cited cell with what it holds, from the frozen inspection.

    The agent's observation is its reading of a cell; the report should show
    the cell itself beside that reading - the formula as written, or the
    stored value - so a reviewer checks the reading against the evidence
    rather than taking it on trust.
    """
    formulas = {(f.get('sheet'), f.get('cell')): f.get('formula') for f in submission.get('formulas') or []}
    values = {(c.get('sheet'), c.get('cell')): c.get('value')
              for c in (submission.get('workbook_evidence') or {}).get('cells') or []}
    out = []
    for entry in evidence or []:
        entry = dict(entry)
        key = (entry.get('sheet'), entry.get('cell'))
        if formulas.get(key): entry['formula'] = formulas[key]
        elif key in values: entry['value'] = values[key]
        out.append(entry)
    return out


def template_latex(expression):
    """The LaTeX for one of the templates' own plain-text expressions, or None.

    Reports written before the templates carried LaTeX froze the plain text
    alone. An exact match is the same formula, so typesetting it changes the
    presentation of a stored report, never its content.
    """
    if not expression: return None
    for build in FAMILY_CONTENT.values():
        for equation in build()['equations']:
            if equation['expression'] == expression: return equation.get('latex')
    return None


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


def input_dictionary(submission, cells=None):
    """Every input the pricer consumed: its value and unit, the cell (or the
    reason) it came from, and what the cell held when that is not the value."""
    from model_validation import source_kind, submission_cells
    spec=submission['specification']; p=spec['inputs']
    provenance=spec.get('provenance',{})
    def origin(path):
        """Where an input came from. A curve the framework evaluated, or one
        leg's curve taken from another, is described once for all its fields."""
        probe=path
        while probe:
            if provenance.get(probe,{}).get('covers_children'): return provenance[probe]
            probe=probe.rpartition('.')[0]
        return provenance.get(path,{})
    def cell_source(path):
        s=origin(path)
        return f"{s['sheet']}!{s.get('range',s.get('cell'))}" if s.get('sheet') else s.get('reason','Not mapped')
    cells=cells or submission_cells(submission)
    dictionary=[]
    for path,value in flatten_inputs(p).items():
        source=origin(path)
        row={'parameter':path,'value':value,'unit':input_unit(path,value,p.get('currency','currency')),'source':cell_source(path),
             'status':source.get('status','supplied'),
             # Why a value that is not a stored cell is what it is.
             'reason':source.get('reason','') if source.get('status','supplied')!='supplied' else ''}
        if row['status']=='inferred' and source_kind(source,*cells): row['source_kind']=source_kind(source,*cells)
        # A cell holding 21.5 for 21.5% is named with what it holds, so the
        # reader sees the conversion, not only its result.
        stored=source.get('stored_value')
        if source.get('unit') in ('percent','basis_points') and isinstance(stored,(int,float)) and stored!=value:
            row['held_as']=f"{stored:g} in {'percent' if source['unit']=='percent' else 'basis points'}"
        if source.get('basis')=='saved' and source.get('formula'): row['formula']=source['formula']
        dictionary.append(row)
    return dictionary


def workbook_derivations(submission, spec):
    """How the workbook computed what the market does not quote: the inputs it
    derived with its own formulas, and the methods its own calculation uses
    behind the mapped output - which is where an interpolation lives, since
    the framework reads a curve's nodes as an input and interpolates between
    them itself.

    `stated` is what the workbook SAYS its curve interpolation is, so the two
    sit side by side. Nothing here concludes whether they agree: an
    unrecognised shape is common and naming one wrongly would be a statement
    about someone's model that the framework cannot stand behind.
    """
    import derivations
    inputs=derivations.describe(submission,spec)
    behind=derivations.methods_behind(submission,spec)
    if not inputs and not behind: return None
    return {'version':derivations.VERSION,'inputs':inputs,'behind_output':behind,
            'stated':derivations.stated_interpolation(spec)}


def build_documentation(submission, validation, card=None):
    spec=submission['specification']; adapter=spec.get('adapter'); p=spec['inputs']
    family=family_of(adapter)
    known=adapter in ADAPTERS
    decision=(submission.get('inference') or {}).get('decision',{})
    from model_validation import source_kind, submission_cells
    cells=submission_cells(submission)
    dictionary=input_dictionary(submission, cells)
    content=FAMILY_CONTENT.get(family)
    link=submission.get('card_link') or {}
    knowledge=knowledge_section(card, link) if card else None
    researched_unsupported=False
    if ADAPTERS.get(adapter,{}).get('recipe'):
        body=_recipe_content(ADAPTERS[adapter], card)
        content_basis='recipe'
    elif content:
        body=content(adapter)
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
    if submission.get('macro_project'):
        limitations=list(limitations)+[
            f"The workbook carries a VBA project ({submission['macro_project']['bytes']:,} bytes) that was never executed. "
            'Identification, the Excel recalculation and every test use the cell formulas alone, with macros disabled; '
            'a formula that calls a macro function blocks the validation wherever a mapped output reads it. What the '
            'macros do to the inputs before a valuation is outside this assessment and requires its own review.']
    scope=submission.get('unsupported_scope') or {}
    if scope.get('scoped') and scope.get('set_aside'):
        names=sorted({f for c in scope['set_aside'] for f in c.get('functions') or []}) or ['unsupported references']
        limitations=list(limitations)+[
            f"{len(scope['set_aside'])} workbook cell(s) call {', '.join(names)}, which cannot be evaluated with macros "
            'disabled. No mapped valuation output reads them, so they were set aside and are not validated.'
            + (' Outputs that read them were removed from the validation: '
               + '; '.join(f"{u['measure']} at {u['cell']}" for u in scope.get('unvalidated') or []) + '.'
               if scope.get('unvalidated') else '')]
    custom=submission.get('custom_xml') or {}
    if custom and (not custom.get('recognised', True) or custom.get('xml_maps')):
        limitations=list(limitations)+[
            'The package carries custom XML that is not recognised as Office or SharePoint document metadata, or an XML '
            'map binding cells to a schema. Neither can compute; what the XML is for was not assessed.']
    live=validation.get('live_market')
    if live_market_limitation(live): limitations=list(limitations)+[live_market_limitation(live)]
    implementations=implementation_files()
    sources=[{'id':'workbook','title':submission.get('original_name','Submitted workbook'),'sha256':submission['workbook_sha256'],'kind':'Workbook'},
             {'id':'implementation','title':'Versioned framework implementation and independent test arithmetic','kind':'Local source code','files':implementations},
             *body['engine_sources']]
    snapshot=(live or {}).get('snapshot') or {}
    if snapshot.get('sha256'):
        sources.append({'id':'market_snapshot','title':f"Market snapshot for {live.get('market_date')}, taken {snapshot.get('taken_at')} "
                                                       f"({snapshot.get('version')})",
                        'sha256':snapshot['sha256'],'kind':'Market snapshot'})
    for source in (card or {}).get('sources',[]):
        # Marked as the card's, so a report that prints none of the card's
        # statements does not list the sources behind them.
        tagged={**source,'origin':'card'} if isinstance(source,dict) else source
        if tagged not in sources: sources.append(tagged)
    gaps=list(spec['input_issues'])
    # A quotation the workbook does not state, but its own recalculated value
    # settled (unstated_conventions), is no longer an open question.
    settled=set(next((((t.get('evidence') or {}).get('confirmation') or {}).get('confirmed') or []
                      for t in validation.get('tests') or [] if t['id']=='unstated_conventions'),[]))
    assumed_output={a['path'].split('.',1)[1] for a in spec.get('assumptions') or []
                    if str(a.get('path','')).startswith('output.') and a.get('status')=='assumed' and a['path'] not in settled}
    for field in ('currency','unit','quotation_basis','sign_convention'):
        if not spec.get('output_measure',{}).get(field): gaps.append('Output '+field+' is not explicitly mapped')
        elif field in assumed_output: gaps.append('Output '+field+" is not stated in the workbook; the model's own basis is assumed")
    if not spec.get('outputs',{}).get('value'): gaps.append('Numeric valuation output has not been mapped')
    if not known and not researched_unsupported: gaps.append('Model methodology and equations require source-backed research')
    elif content_basis=='coverage_gap':
        gaps.append(f"No implemented methodology for model family '{family}'; equations require source-backed research")
    if submission.get('identity_basis')!='established': gaps.append('Model identity remains unconfirmed')
    title=submission.get('inferred_model_name') or 'Workbook model assessment'
    scope_label=ADAPTERS.get(adapter,{}).get('label','Unsupported or unconfirmed model')
    findings=[{'test':t['id'],'status':t['status'],'reason':t['reason'] or str(t['actual'])} for t in validation['tests']
              if t['status'] in ('failed','not_calculated','blocked','unassessed')]
    governance={'review_status':'Draft','approval':'Not granted','owner':'Not supplied','reviewed_by':'Not supplied'}
    # Each convention says what it was read from: a formula, or a label or note.
    unstated=[{**a,'source_kind':source_kind(a,*cells)} if a.get('status')=='inferred' and source_kind(a,*cells) else a
              for a in spec.get('assumptions') or []]
    next_steps=recommendations(findings,[u for u in unstated if u.get('path') not in settled],governance)
    downstream=downstream_outputs(submission,spec)
    documentation={'version':VERSION,'title':title,
        'purpose':'Document the mathematical model implemented in the submitted workbook and evaluate its implementation using reproducible tests.',
        'scope':scope_label,
        'identity':{'basis':submission.get('identity_basis'),'explanation':decision.get('explanation'),
                    'evidence':cited_cells(submission, decision.get('evidence',[])),
                    'notes':list(submission.get('agent_notes') or []),
                    # What people told the agent - with the workbook or in a later
                    # correction. A report never hides that a person steered the reading.
                    'guidance':[{'by':g.get('by'),'text':g.get('text'),'at':g.get('at'),
                                 'source':g.get('source') or 'correction'}
                                for g in submission.get('reviewer_guidance') or [] if g.get('text')],
                    # Which approved lessons the identification agent was following.
                    'lessons_version':(submission.get('inference') or {}).get('lessons_version'),
                    # Whether a copy the framework built from this reading reproduced the workbook.
                    'reading_check':reading_check_summary(submission)},
        'content_basis':content_basis,
        'equations':equations,'methodology':methodology,'inputs':dictionary,
        # Everything the valuation ran on that no stored cell holds: read from
        # the formulas, worked out from mapped cells, or the neutral default.
        'unstated_inputs':unstated,
        # What the workbook's own formulas did to produce what the market does
        # not quote, and - where the shape is one the framework names - which
        # method that was. Disclosure beside the inputs, never a test: it
        # carries no status and cannot change what this run concludes.
        'derivations':workbook_derivations(submission,spec),
        'resolved_curves':dict(spec.get('resolved_curves') or {}),
        'outputs':spec.get('outputs',{}),'output_measure':spec.get('output_measure',{}),
        'assumptions':assumptions,'limitations':limitations,
        'calibration':'No calibration is performed by this valuation adapter. Curves and model parameters are taken as inputs; their construction and market provenance must be assessed separately.',
        'validation_method':validation_method(validation),
        'findings':findings,
        # Both are written from this run's record. The documentation agent may
        # replace them with its own, checked against the same record; these
        # are what stands when it does not run.
        'conclusion':conclusion(title,scope_label,submission.get('identity_basis'),validation,unstated,submission.get('original_name'),downstream),
        # Computed from a validated output and not tested themselves.
        'untested_outputs':downstream,
        # What this run did with the workbook itself, for section 3.
        'workbook_evidence':workbook_evidence(validation),
        'recommendations':next_steps,'default_recommendations':next_steps,
        'monitoring':'Proposed monitoring: rerun the numerical checks after any change to the workbook, the adapter or the way a curve is held; investigate every failed reconciliation. Operational owner, frequency and escalation thresholds require organisational input.',
        'governance':governance,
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
