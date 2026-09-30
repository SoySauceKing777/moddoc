"""Executed, reproducible model tests with explicit prerequisites and outcomes."""
from __future__ import annotations
import copy
import math
from collections import Counter
from datetime import date, timedelta

from independent_valuation import black76, independent_value, year_fraction
from pricing_engine import ADAPTERS, MATERIALITY_BANDS, PRICED_FAMILIES, band_for, family_of, price_many
from pricing_recipes import SHAPES
from workbook_execution import ExcelUnavailable
from workbook_specification import STEP_RANGE, case_inputs, validate_inputs
from workbench_store import digest

POLICY = {'id':'numerical-consistency.v1','absolute':1e-6,'relative':1e-10,
          'scope':'Arithmetic and implementation consistency only; not economic model approval'}
# Every numerical/boundary test the catalogue can execute. Both blocked paths -
# missing prerequisites and missing family coverage - report the same list, so
# a reader sees exactly which checks did not run and why.
NUMERICAL_TESTS = ('base_valuation','independent_repricing','workbook_recalculation','cashflow_reconciliation',
                   'notional_scaling','direction_reversal','par_rate','discount_sensitivity',
                   'projection_sensitivity','spread_sensitivity','settlement_inclusion','zero_rates',
                   'negative_rates','matured_flows','missing_fixing')
# A lattice option has its own catalogue; the swap list stays the default so
# a family without one blocks the same ids it always has.
TREE_TESTS = ('base_valuation','independent_repricing','workbook_recalculation','volatility_up_repricing',
              'volatility_down_repricing','zero_volatility_rejected','step_convergence','put_call_parity',
              'american_ge_european','futures_style_early_exercise','intrinsic_at_expiry','negative_rates',
              'expired_option','steps_below_minimum','delta_central','gamma_central','quantlib_crr_cross_check')
# A recipe's scenarios are keyed by the kinds of its inputs, so only the
# tests every recipe produces are promised here.
RECIPE_TESTS = ('base_valuation','cross_check_repricing','independent_repricing','workbook_recalculation','expired_option')
FAMILY_NUMERICAL_TESTS = {'binomial_tree': TREE_TESTS, 'recipe': RECIPE_TESTS}
# Two QuantLib engines of different numerical class on one recipe: an
# implementation check inside one library, never an independent valuation.
RECIPE_CROSS_CHECK_BAND = {'id':'recipe-cross-check.v1','relative':1e-2,
                           'scope':'Agreement between the pricing engine and a QuantLib cross-check engine of a different numerical class'}
# Scenarios whose correct outcome is a refusal: the test passes when the slot
# error names the expected cause, and fails if the scenario priced instead.
EXPECTED_REJECTIONS = {
    'missing_fixing': ('Reject unavailable historical fixing', ('fixing',)),
    'zero_volatility_rejected': ('Refuse a zero-volatility lattice instead of dividing by zero', ('negative probability', 'zero volatility')),
    'expired_option': ('Refuse an expiry before the valuation date', ('precedes valuation_date',)),
    'steps_below_minimum': ('Refuse fewer than two lattice steps', ('steps',)),
}
# CRR convergence is first order and oscillatory, so the band is judged at the
# finest step count only; the whole ladder is recorded for the reader.
CONVERGENCE_POLICY = {'id':'tree-convergence.v1','relative_at_4n':1e-2,
                      'scope':'European lattice value against its Black-76 limit at four times the submitted step count'}


def result(test_id, category, status, expected, actual=None, reason='', **evidence):
    return {'id':test_id,'category':category,'status':status,'expected':expected,'actual':actual,
            'reason':reason,'evidence':evidence}


def close_test(test_id, category, actual, expected, **evidence):
    ok=math.isfinite(actual) and math.isfinite(expected) and math.isclose(actual,expected,abs_tol=POLICY['absolute'],rel_tol=POLICY['relative'])
    return result(test_id,category,'passed' if ok else 'failed',expected,actual,
                  absolute_difference=abs(actual-expected),policy=POLICY,**evidence)


def shift_curve(curve, asof, bump):
    if curve.get('type')=='flat_continuous': curve['rate']+=bump
    else:
        curve['discount_factors']=[df*math.exp(-bump*year_fraction(asof,d,curve['day_count']))
                                  for d,df in zip(curve['dates'],curve['discount_factors'])]


def _swap_scenarios(p, scenario):
    doubled=copy.deepcopy(p); reversed_=copy.deepcopy(p)
    for leg in doubled['legs']:
        leg['notional']=[n*2 for n in leg['notional']] if isinstance(leg['notional'],list) else 2*leg['notional']
    for leg in reversed_['legs']: leg['payer']=not leg['payer']
    scenario('notional_scaling',doubled); scenario('direction_reversal',reversed_)
    for curve_kind in ('discount','projection'):
        for direction,bump in [('up',.0001),('down',-.0001)]:
            trial=copy.deepcopy(p)
            curves=[trial['discount_curve']] if curve_kind=='discount' else [l['forward_curve'] for l in trial['legs'] if l['type']=='floating']
            if curves:
                for curve in curves: shift_curve(curve,p['valuation_date'],bump)
                scenario(f'{curve_kind}_{direction}',trial)
    for key,rate in [('zero_rates',0),('negative_rates',-.01)]:
        trial=copy.deepcopy(p)
        curves=[trial['discount_curve']]+[l['forward_curve'] for l in trial['legs'] if l['type']=='floating']
        for curve in curves:
            if curve.get('type')=='flat_continuous': curve['rate']=rate
            else: curve['discount_factors']=[math.exp(-rate*year_fraction(p['valuation_date'],d,curve['day_count'])) for d in curve['dates']]
        scenario(key,trial)
    if any(l['type']=='floating' for l in p['legs']):
        trial=copy.deepcopy(p)
        for leg in trial['legs']:
            if leg['type']=='floating': leg['spread']+=.0001
        scenario('spread_sensitivity',trial)
        trial=copy.deepcopy(p)
        leg=next(l for l in trial['legs'] if l['type']=='floating')
        asof=date.fromisoformat(p['valuation_date'])
        leg['schedule']=[(asof-timedelta(days=30)).isoformat(),(asof+timedelta(days=60)).isoformat()]
        leg['notional']=leg['notional'][0] if isinstance(leg['notional'],list) else leg['notional']
        leg['fixings']={}
        # The constructed coupon must be live: on a forward-starting swap the
        # trade's own settlement date lies after it, the coupon is excluded as
        # matured, no fixing is needed, and the refusal never comes.
        trial['settlement_date']=p['valuation_date']
        scenario('missing_fixing',trial)


def _option_scenarios(p, scenario):
    if 'volatility' not in p: return
    for direction,bump in [('up',.0001),('down',-.0001)]:
        trial=copy.deepcopy(p); trial['volatility']=max(0,trial['volatility']+bump); scenario('volatility_'+direction,trial)
    trial=copy.deepcopy(p); trial['volatility']=0; scenario('zero_volatility',trial)


def _tree_scenarios(p, scenario):
    for direction,bump in [('up',.0001),('down',-.0001)]:
        trial=copy.deepcopy(p); trial['volatility']=max(0,trial['volatility']+bump); scenario('volatility_'+direction,trial)
    trial=copy.deepcopy(p); trial['volatility']=0; scenario('zero_volatility_rejected',trial)
    # European twins carry the base premium style and smoothing, so the ladder
    # measures the discretisation alone. Capped at the validator's ceiling.
    trial=copy.deepcopy(p); trial['exercise_style']='european'; scenario('european_twin',trial)
    for factor in (2,4):
        trial=copy.deepcopy(p); trial['exercise_style']='european'; trial['steps']=min(p['steps']*factor,STEP_RANGE[1])
        scenario(f'european_steps_{factor}n',trial)
    for kind in ('call','put'):
        trial=copy.deepcopy(p); trial['exercise_style']='european'; trial['option_type']=kind; scenario('parity_'+kind,trial)
    for style in ('american','european'):
        trial=copy.deepcopy(p); trial['premium_style']='futures_style'; trial['exercise_style']=style; scenario('futures_'+style,trial)
    trial=copy.deepcopy(p); trial['expiry_date']=p['valuation_date']; scenario('intrinsic_at_expiry',trial)
    trial=copy.deepcopy(p); trial['risk_free_rate']=-.01; scenario('negative_rates',trial)
    asof=date.fromisoformat(p['valuation_date'])
    trial=copy.deepcopy(p); trial['expiry_date']=(asof-timedelta(days=1)).isoformat(); scenario('expired_option',trial)
    trial=copy.deepcopy(p); trial['steps']=1; scenario('steps_below_minimum',trial)
    for direction,factor in [('up',1.01),('down',0.99)]:
        trial=copy.deepcopy(p); trial['forward']=p['forward']*factor; scenario('forward_'+direction,trial)


def _recipe_scenarios(recipe, p, scenario):
    """Scenarios by the KIND of each declared input, since a recipe has no
    family: bumps for volatilities, rates and prices; a doubled and
    quadrupled step count for lattice and grid engines; an expired and an
    at-expiry date. Zero volatility is an expected refusal only for engines
    that declare they refuse it."""
    engine=next(o['shape'] for o in recipe['objects'] if o['id']==recipe['price']['engine'])
    rejects_zero_vol=SHAPES[engine].rejects_zero_vol
    asof=date.fromisoformat(p['valuation_date'])
    dated=False
    for name,spec in recipe['inputs'].items():
        kind=spec['kind']
        if kind=='volatility':
            for direction,bump in [('up',.0001),('down',-.0001)]:
                trial=copy.deepcopy(p); trial[name]=max(0,p[name]+bump); scenario(f'{name}_{direction}',trial)
            trial=copy.deepcopy(p); trial[name]=0
            scenario('zero_volatility_rejected' if rejects_zero_vol else f'{name}_zero',trial)
        elif kind=='rate':
            for direction,bump in [('up',.0001),('down',-.0001)]:
                trial=copy.deepcopy(p); trial[name]=p[name]+bump; scenario(f'{name}_{direction}',trial)
            trial=copy.deepcopy(p); trial[name]=-.01; scenario(f'{name}_negative',trial)
        elif kind=='price':
            for direction,factor in [('up',1.01),('down',0.99)]:
                trial=copy.deepcopy(p); trial[name]=p[name]*factor; scenario(f'{name}_{direction}',trial)
        elif kind=='steps':
            for factor in (2,4):
                trial=copy.deepcopy(p); trial[name]=min(p[name]*factor,STEP_RANGE[1]); scenario(f'{name}_{factor}n',trial)
        elif kind=='date' and not dated:
            dated=True
            trial=copy.deepcopy(p); trial[name]=(asof-timedelta(days=1)).isoformat(); scenario('expired_option',trial)
            trial=copy.deepcopy(p); trial[name]=p['valuation_date']; scenario('at_expiry',trial)


# Scenario catalogue by family. A priced family without scenarios still runs
# its base valuation and repricing; an unpriced family never reaches here.
SCENARIO_BUILDERS = {'interest_rate_swap': _swap_scenarios, 'black_scholes': _option_scenarios,
                     'binomial_tree': _tree_scenarios}


def _recipe_invariants(recipe, p, base, outputs, scenarios, tests):
    cross=base.get('cross_check') or {}
    if 'value' in cross:
        difference=base['value']-cross['value']
        size=abs(difference)/abs(cross['value']) if cross['value'] else abs(difference)
        band,_=band_for(size,MATERIALITY_BANDS)
        status='passed' if size<=RECIPE_CROSS_CHECK_BAND['relative'] else 'failed'
        tests.append(result('cross_check_repricing','independent_pricing',status,
                            'Agreement within the recipe cross-check band between two QuantLib engines of different numerical class',
                            cross['value'],reason='' if status=='passed' else f"Relative difference {size:.3e} exceeds {RECIPE_CROSS_CHECK_BAND['relative']:.0e}",
                            engine=cross.get('engine'),numerical_class=cross.get('numerical_class'),difference=difference,
                            materiality_band=band,measure=size,policy=RECIPE_CROSS_CHECK_BAND,
                            note='Same library, different numerics: an implementation cross-check, not an independent valuation'))
    else:
        tests.append(result('cross_check_repricing','independent_pricing','blocked','A finite value from the recipe cross-check engine',
                            reason=cross.get('error') or 'No cross-check was computed'))
    steps=[name for name,spec in recipe['inputs'].items() if spec['kind']=='steps']
    if steps and cross.get('numerical_class')=='analytic' and 'value' in cross:
        name=steps[0]
        ladder=[k for k in (f'{name}_2n',f'{name}_4n') if k in outputs and 'error' not in outputs[k]]
        if len(ladder)==2:
            finest=abs(outputs[ladder[-1]]['value']-cross['value'])
            measure=finest/abs(cross['value']) if cross['value'] else finest
            status='passed' if measure<=CONVERGENCE_POLICY['relative_at_4n'] else 'failed'
            tests.append(result('step_convergence','convergence',status,
                                'Lattice or grid value within the policy band of the analytic cross-check at four times the submitted step count',
                                {k:outputs[k]['value'] for k in ladder},
                                reason='' if status=='passed' else f"Relative difference {measure:.3e} at the finest step count exceeds {CONVERGENCE_POLICY['relative_at_4n']:.0e}",
                                analytic=cross['value'],steps={k:scenarios[k][name] for k in ladder},measure=measure,policy=CONVERGENCE_POLICY))


def _tree_invariants(p, base, outputs, scenarios, tests):
    """What a CRR lattice on a driftless futures price must satisfy exactly,
    and the convergence, sensitivity and cross-check findings a reviewer reads
    as evidence rather than as verdicts."""
    def value(key):
        output=outputs.get(key)
        return output['value'] if output and 'error' not in output else None
    phi=1 if p['option_type']=='call' else -1
    t=year_fraction(p['valuation_date'],p['expiry_date'],p['day_count'])
    forward,strike=p['forward'],p['strike']
    discount=1.0 if p['premium_style']=='futures_style' else math.exp(-p['risk_free_rate']*t)
    stdev=p['volatility']*math.sqrt(t)
    limit=black76(phi,forward,strike,stdev,discount)
    ladder=[key for key in ('european_twin','european_steps_2n','european_steps_4n') if value(key) is not None]
    if len(ladder)==3:
        finest=abs(value(ladder[-1])-limit)
        measure=finest/abs(limit) if limit else finest
        status='passed' if measure<=CONVERGENCE_POLICY['relative_at_4n'] else 'failed'
        tests.append(result('step_convergence','convergence',status,
                            'European lattice value within the policy band of its Black-76 closed form at four times the submitted step count',
                            {key:value(key) for key in ladder},
                            reason='' if status=='passed' else f"Relative difference {measure:.3e} at the finest step count exceeds {CONVERGENCE_POLICY['relative_at_4n']:.0e}",
                            closed_form=limit,signed_differences={key:value(key)-limit for key in ladder},
                            steps={key:scenarios[key]['steps'] for key in ladder},measure=measure,policy=CONVERGENCE_POLICY))
    else:
        missing=[k for k in ('european_twin','european_steps_2n','european_steps_4n') if value(k) is None]
        tests.append(result('step_convergence','convergence','blocked','European lattice values at N, 2N and 4N steps',
                            reason='; '.join(f"{k}: {outputs.get(k,{}).get('error','not priced')}" for k in missing)))
    call,put=value('parity_call'),value('parity_put')
    if call is not None and put is not None:
        tests.append(close_test('put_call_parity','invariant',call-put,discount*(forward-strike),
                                basis='C - P = D (F - K) with D = 1 for a futures-style premium'))
    else: tests.append(result('put_call_parity','invariant','blocked','European call and put priced under identical inputs',reason='Parity twins did not price'))
    european=value('european_twin')
    if p['exercise_style']!='american':
        tests.append(result('american_ge_european','invariant','not_applicable','An American option to compare',reason='European exercise submitted'))
    elif european is None:
        tests.append(result('american_ge_european','invariant','blocked','A priced European twin',reason=outputs.get('european_twin',{}).get('error','not priced')))
    else:
        tests.append(result('american_ge_european','invariant','passed' if base['value']>=european-1e-12 else 'failed',
                            'American value at least the European value',base['value'],european_value=european))
    american_f,european_f=value('futures_american'),value('futures_european')
    if american_f is not None and european_f is not None:
        tests.append(close_test('futures_style_early_exercise','invariant',american_f,european_f,
                                basis='Undiscounted continuation never falls below intrinsic on a martingale, so early exercise adds nothing'))
    else: tests.append(result('futures_style_early_exercise','invariant','blocked','American and European futures-style values',reason='Futures-style twins did not price'))
    at_expiry=value('intrinsic_at_expiry')
    if at_expiry is not None:
        tests.append(close_test('intrinsic_at_expiry','boundary',at_expiry,max(phi*(forward-strike),0.0)))
    negative=value('negative_rates')
    if negative is not None:
        tests.append(result('negative_rates','boundary','passed','Finite valuation under a negative risk-free rate',negative))
    up,down=value('forward_up'),value('forward_down')
    if up is not None and down is not None and stdev>0:
        h=0.01*forward
        d1=(math.log(forward/strike)+stdev*stdev/2)/stdev
        cdf=lambda x: (1+math.erf(x/math.sqrt(2)))/2
        density=math.exp(-d1*d1/2)/math.sqrt(2*math.pi)
        analytic={'delta':discount*(cdf(d1) if phi==1 else cdf(d1)-1),'gamma':discount*density/(forward*stdev)}
        for key,measured in (('delta',(up-down)/(2*h)),('gamma',(up-2*base['value']+down)/(h*h))):
            difference=measured-analytic[key]
            size=abs(difference)/abs(analytic[key]) if analytic[key] else abs(difference)
            band,_=band_for(size,MATERIALITY_BANDS)
            tests.append(result(key+'_central','sensitivity','passed' if math.isfinite(measured) else 'failed',
                                f'Finite central-difference {key} for a +/-1% futures-price shift',measured,
                                bump=h,black76_analytic=analytic[key],difference=difference,materiality_band=band,
                                note='The Black-76 figure is the continuous limit, recorded for scale; the band is a description of size, not a verdict'))
    cross=base.get('quantlib_cross_check') or {}
    if 'value' in cross:
        difference=base['value']-cross['value']
        size=abs(difference)/abs(cross['value']) if cross['value'] else abs(difference)
        band,_=band_for(size,MATERIALITY_BANDS)
        tests.append(result('quantlib_crr_cross_check','sensitivity','passed' if math.isfinite(cross['value']) else 'failed',
                            "Finite QuantLib BinomialVanillaEngine value for the same contract",cross['value'],
                            engine=cross.get('engine'),probability_rule=cross.get('probability_rule'),difference=difference,materiality_band=band,
                            note="QuantLib's CRR uses the log-drift up-probability and no terminal smoothing; the difference measures those choices, not an error"))
    else:
        tests.append(result('quantlib_crr_cross_check','sensitivity','blocked','A QuantLib BinomialVanillaEngine value for the same contract',
                            reason=cross.get('error') or 'No cross-check was computed'))


# ---------------------------------------------------------------------------
# Case tables. A developer's book of trades is validated as one model: the
# whole catalogue runs on a representative case, and every case is priced and
# held against the value the developer declared and the value the workbook
# itself computes for that row.
# ---------------------------------------------------------------------------

CASE_EXPECTATION = ("Framework value agrees with the declared value to the precision it is stated to, and with the "
                    "workbook's own computed value to the numerical policy")


def case_table_plan(submission):
    """The representative case and every case with its merged inputs, or None
    for a workbook without a case table.

    The representative is the first case whose inputs validate, so one broken
    row never costs the rest their full catalogue. A declared output a row
    lacks does not stop it being priced: it only has one comparison fewer.
    """
    spec = submission['specification']; adapter = spec.get('adapter'); table = submission.get('case_table') or {}
    if not adapter or not table.get('rows'): return None
    cases = []
    for row in table['rows']:
        inputs = case_inputs(adapter, spec['inputs'], row['values'])
        issues = [b for b in row['blockers'] if 'declared output' not in b] + validate_inputs(adapter, inputs)
        cases.append({'row': row['row'], 'label': row['label'], 'inputs': inputs, 'declared': row['declared'],
                      'issues': list(dict.fromkeys(issues))})
    representative = next((c for c in cases if not c['issues']), cases[0])
    computed = (table.get('computed_columns') or [None])[0]
    cells = {p: {'sheet': table['sheet'], 'cell': f"{column}{representative['row']}", 'scale': 1}
             for p, column in table['columns'].items() if p in representative['inputs']}
    provenance = {**spec.get('provenance', {}),
                  **{p: {**cell, 'status': 'supplied', 'case': representative['label']} for p, cell in cells.items()}}
    outputs = dict(spec.get('outputs') or {})
    if computed: outputs['value'] = {'sheet': table['sheet'], 'cell': f"{computed}{representative['row']}", 'scale': 1}
    rep_spec = {**spec, 'inputs': representative['inputs'], 'input_issues': representative['issues'],
                'provenance': provenance, 'outputs': outputs}
    return {'submission': {**submission, 'specification': rep_spec}, 'cases': cases, 'representative': representative,
            'case_cells': cells, 'sheet': table['sheet'], 'header_row': table['header_row'], 'columns': table['columns'],
            'declared_column': table.get('declared_column'), 'computed_column': computed}


def declared_tolerance(value):
    """Half a unit in the last decimal place the developer wrote: 12.599982 is
    a claim to six places, 4.76 to two. Never tighter than the numerical policy."""
    mantissa, _, exponent = repr(float(value)).lower().partition('e')
    decimals = (len(mantissa.split('.')[1]) if '.' in mantissa else 0) - int(exponent or 0)
    return max(POLICY['absolute'], 0.5 * 10 ** -max(decimals, 0)) + 1e-12


def _case_tests(adapter, plan, read_workbook_cases, timeout):
    tests = []
    runnable = [c for c in plan['cases'] if not c['issues']]
    priced = dict(zip([c['row'] for c in runnable],
                      price_many([{'adapter': adapter, 'inputs': c['inputs']} for c in runnable], timeout=timeout)))
    workbook, errors, note = {}, {}, None
    if read_workbook_cases and plan['computed_column']:
        # One native recalculation reads every case's own computed value; the
        # representative's cell is `value`, which the binding requires.
        rep = plan['representative']['row']
        cells = {('value' if c['row'] == rep else f"case_{c['row']}"):
                 {'sheet': plan['sheet'], 'cell': f"{plan['computed_column']}{c['row']}", 'scale': 1} for c in plan['cases']}
        try:
            read = read_workbook_cases(cells)
            errors = read.pop('errors', {}) or {}
            workbook = {(rep if key == 'value' else int(key.split('_')[1])): v for key, v in read.items()
                        if key == 'value' or key.startswith('case_')}
            errors = {(rep if key == 'value' else int(key.split('_')[1])): v for key, v in errors.items()}
        except ExcelUnavailable as exc:
            note = f'Environment: {exc}'
        except Exception as exc:
            note = str(exc)
    for case in plan['cases']:
        test_id, evidence = f"case_row_{case['row']}", {'case': case['label']}
        if case['issues']:
            tests.append(result(test_id, 'case_table', 'blocked', CASE_EXPECTATION, reason='; '.join(case['issues']), **evidence))
            continue
        output = priced[case['row']]
        if 'error' in output:
            tests.append(result(test_id, 'case_table', 'failed', CASE_EXPECTATION, reason=output['error'], **evidence))
            continue
        value, problems, compared = output['value'], [], 0
        if case['declared'] is not None:
            compared += 1
            tolerance, difference = declared_tolerance(case['declared']), value - case['declared']
            size = abs(difference) / abs(case['declared']) if case['declared'] else abs(difference)
            evidence.update(declared=case['declared'], declared_difference=difference, declared_tolerance=tolerance,
                            declared_band=band_for(size, MATERIALITY_BANDS)[0])
            if abs(difference) > tolerance:
                problems.append(f"differs from the declared {case['declared']:g} by {difference:.3g}, beyond the "
                                f"{tolerance:.1g} its stated precision allows")
        if case['row'] in workbook:
            compared += 1
            difference = value - workbook[case['row']]
            evidence.update(workbook=workbook[case['row']], workbook_difference=difference)
            if not math.isclose(value, workbook[case['row']], abs_tol=POLICY['absolute'], rel_tol=POLICY['relative']):
                problems.append(f"differs from the workbook's own computed value {workbook[case['row']]:g} by {difference:.3g}")
        elif case['row'] in errors:
            compared += 1
            problems.append(f"the workbook's own value for this case is an Excel error: {errors[case['row']]}")
        elif note:
            evidence['workbook'] = f'not compared: {note}'
        status = 'failed' if problems else 'passed' if compared else 'unassessed'
        tests.append(result(test_id, 'case_table', status, CASE_EXPECTATION, value,
                            reason='; '.join(problems) or ('' if compared else 'Nothing to compare the framework value with'),
                            policy=POLICY, **evidence))
    return tests


def run_validation(submission, *, execute_excel=None, reviewed_by=None, timeout=240, case_plan=None,
                   read_workbook_cases=None):
    if case_plan: submission = case_plan['submission']
    spec=submission['specification']; adapter=spec.get('adapter'); p=spec['inputs']
    family=family_of(adapter)
    tests=[]
    tests.append(result('workbook_structure','static','failed' if submission.get('blocked') else 'passed',
                        'Supported deterministic formulas and no unsafe workbook features',submission.get('blocked',[]),
                        workbook_sha256=submission['workbook_sha256']))
    gaps=validate_inputs(adapter,p)
    tests.append(result('input_completeness','static','failed' if gaps else 'passed','Complete typed pricing inputs',gaps,
                        source_paths=list(spec.get('provenance',{}))))
    evidence=(submission.get('inference') or {}).get('decision',{}).get('evidence',[])
    tests.append(result('model_identity','static','passed' if submission.get('identity_basis')=='established' else 'unassessed',
                        'Calculation evidence supports the selected model',submission.get('inferred_model_name'),
                        source_cells=evidence))
    can_run=not gaps and not submission.get('blocked') and not submission.get('ambiguous_inputs')
    if submission.get('identity_basis') != 'established' and not reviewed_by: can_run=False
    if not can_run:
        reason='; '.join(gaps or submission.get('pricing_blockers') or ['Model identity requires review'])
        for test_id in FAMILY_NUMERICAL_TESTS.get(family,NUMERICAL_TESTS):
            tests.append(result(test_id,'numerical','blocked','Required model inputs and execution prerequisites',reason=reason))
        return summary(tests,{}, {})
    if family not in PRICED_FAMILIES:
        # Fail closed: without registered pricing coverage no numerical test
        # can run, and the gap is one named finding rather than a wrong-branch
        # execution or a failed job.
        reason=f"No pricing implementation is registered for model family '{family}'"
        tests.append(result('scenario_coverage','static','blocked',
                            'A registered pricing and scenario catalogue for the model family',family,reason=reason))
        for test_id in FAMILY_NUMERICAL_TESTS.get(family,NUMERICAL_TESTS):
            tests.append(result(test_id,'numerical','blocked','Registered pricing coverage for the model family',reason=reason))
        return summary(tests,{}, {})
    scenarios={}
    def scenario(key, values): scenarios[key]=copy.deepcopy(values)
    scenario('base',p)
    recipe=ADAPTERS.get(adapter,{}).get('recipe')
    builder=SCENARIO_BUILDERS.get(family)
    if recipe: _recipe_scenarios(recipe,p,scenario)
    elif builder: builder(p, scenario)
    priced=price_many([{'adapter':adapter,'inputs':s} for s in scenarios.values()],timeout=timeout)
    outputs=dict(zip(scenarios,priced))
    base=outputs['base']
    if 'error' in base:
        tests.append(result('base_valuation','numerical','failed','Finite model valuation',reason=base['error']))
    else:
        tests.append(result('base_valuation','numerical','passed','Finite model valuation',base['value'],engine=base['engine_version']))
    # A recipe without a pure-Python method has no independent arithmetic to
    # reprice each scenario against; its scenarios are recorded as finite
    # valuations and the one gap is stated once, on the base case.
    independent_available=not recipe or bool(recipe.get('pure_python'))
    independent={}
    for key,inputs in scenarios.items():
        output=outputs[key]
        if key in EXPECTED_REJECTIONS:
            expected,markers=EXPECTED_REJECTIONS[key]
            error=str(output.get('error','')).lower()
            tests.append(result(key,'boundary','passed' if any(m in error for m in markers) else 'failed',
                                expected,output.get('error',output.get('value')),input_sha256=digest(inputs)))
            continue
        if 'error' in output:
            if key!='base': tests.append(result(key,'numerical','failed','Finite scenario valuation',reason=output['error']))
            continue
        if not independent_available and key!='base':
            tests.append(result(key,'numerical','passed','Finite scenario valuation',output['value'],input_sha256=digest(inputs)))
            continue
        try:
            independent[key]=independent_value(adapter,inputs)
            tests.append(close_test('independent_repricing' if key=='base' else key+'_repricing','independent_pricing',
                                    output['value'],independent[key]['value'],input_sha256=digest(inputs),method=independent[key]['method']))
        except Exception as exc:
            tests.append(result('independent_repricing' if key=='base' else key+'_repricing','independent_pricing','blocked',
                                'Independent valuation under identical conventions',reason=str(exc)))
    if 'error' not in base:
        if execute_excel and spec.get('outputs',{}).get('value'):
            measure=spec.get('output_measure',{})
            aligned=all(measure.get(k)==base.get(k) for k in ('currency','unit','quotation_basis','sign_convention'))
            if not aligned:
                tests.append(result('workbook_recalculation','implementation','blocked','Explicit aligned output currency, unit, basis and sign',actual=measure))
            else:
                try:
                    workbook=execute_excel(p)
                    outputs['workbook']={**measure,**workbook,'origin':'workbook'}
                    tests.append(close_test('workbook_recalculation','implementation',workbook['value'],base['value'],method='Native Excel CalculateFullRebuild; no cached fallback'))
                    if 'notional_scaling' in scenarios:
                        changed=execute_excel(scenarios['notional_scaling'])
                        tests.append(close_test('workbook_notional_scaling','implementation',changed['value'],2*workbook['value'],method='Recalculate disposable workbook with doubled notionals'))
                except ExcelUnavailable as exc:
                    # The environment broke, not the workbook: rerunnable, and
                    # never allowed to masquerade as an implementation failure.
                    tests.append(result('workbook_recalculation','implementation','blocked','Successful native recalculation',
                                        reason=f'Environment: {exc}',fault='environment'))
                except Exception as exc:
                    tests.append(result('workbook_recalculation','implementation','failed','Successful native recalculation',reason=str(exc)))
        else: tests.append(result('workbook_recalculation','implementation','blocked','Mapped numeric workbook valuation formula',reason='No recalculable mapped output'))
        if family=='interest_rate_swap':
            tests.append(close_test('net_pv_reconciliation','reconciliation',base['value'],sum(l['signed_pv'] for l in base['legs'])))
            for i,leg in enumerate(base['legs']):
                tests.append(close_test(f'leg_{i}_cashflow_reconciliation','reconciliation',leg['signed_pv'],sum(f['signed_pv'] for f in leg['cashflows'])))
                if 'base' in independent:
                    for j,flow in enumerate(leg['cashflows']):
                        ref=independent['base']['legs'][i]['cashflows'][j]
                        tests.append(close_test(f'leg_{i}_coupon_{j}','cashflow',flow['signed_pv'],ref['signed_pv'],payment_date=flow['payment_date']))
            for key,expected in [('notional_scaling',2*base['value']),('direction_reversal',-base['value'])]:
                if 'error' not in outputs[key]: tests.append(close_test(key,'invariant',outputs[key]['value'],expected))
            for kind in ('discount','projection'):
                up,down=outputs.get(kind+'_up'),outputs.get(kind+'_down')
                if up and down and 'error' not in up and 'error' not in down:
                    dv01=(up['value']-down['value'])/2
                    tests.append(result(kind+'_sensitivity','sensitivity','passed','Finite central PV change for +/-1bp zero-rate shift',dv01,
                                        unit=p['currency']+'/bp',up=up['value'],down=down['value'],bump=.0001))
                elif not up: tests.append(result(kind+'_sensitivity','sensitivity','not_applicable','A projection curve',reason='No floating leg'))
            if 'base' in independent:
                annuities=independent['base']['annuities']
                if 'spread_sensitivity' in outputs and 'error' not in outputs['spread_sensitivity']:
                    expected=.0001*sum((-1 if l['payer'] else 1)*a for l,a in zip(p['legs'],annuities) if l['type']=='floating')
                    tests.append(close_test('spread_sensitivity','invariant',outputs['spread_sensitivity']['value']-base['value'],expected))
                extra={}
                if adapter=='fixed_float_irs':
                    i=next(i for i,l in enumerate(p['legs']) if l['type']=='fixed')
                    if annuities[i]>0:
                        trial=copy.deepcopy(p)
                        par=p['legs'][i]['rate']-base['value']/((-1 if p['legs'][i]['payer'] else 1)*annuities[i])
                        trial['legs'][i]['rate']=par; extra['par_rate']=trial
                last=max(f['payment_date'] for l in base['legs'] for f in l['cashflows'])
                for key,include,settle in [('settlement_exclude',False,last),('settlement_include',True,last),
                                          ('matured_flows',False,(date.fromisoformat(last)+timedelta(days=1)).isoformat())]:
                    trial=copy.deepcopy(p); trial['settlement_date']=max(settle,p['valuation_date']); trial['include_settlement_date_flows']=include
                    extra[key]=trial
                values=price_many([{'adapter':adapter,'inputs':v} for v in extra.values()],timeout=timeout)
                for (key,trial),output in zip(extra.items(),values):
                    outputs[key]=output; scenarios[key]=trial
                    if 'error' in output: tests.append(result(key,'boundary','failed','Scenario executes',reason=output['error'])); continue
                    expected=0.0 if key in ('par_rate','matured_flows','settlement_exclude') else independent_value(adapter,trial)['value']
                    tests.append(close_test(key,'boundary',output['value'],expected,input_sha256=digest(trial)))
                if 'par_rate' not in extra: tests.append(result('par_rate','invariant','not_applicable','Live fixed/floating legs',reason='No nonzero fixed-leg annuity'))
        elif family=='binomial_tree': _tree_invariants(p,base,outputs,scenarios,tests)
        elif recipe: _recipe_invariants(recipe,p,base,outputs,scenarios,tests)
    if case_plan: tests += _case_tests(adapter, case_plan, read_workbook_cases, timeout)
    return summary(tests,outputs,scenarios)


def summary(tests,outputs,scenarios):
    counts=dict(Counter(t['status'] for t in tests))
    state='failed' if counts.get('failed') else 'partial' if counts.get('blocked') or counts.get('unassessed') else 'completed'
    return {'version':'model-validation.v1','state':state,'tests':tests,'counts':counts,'numerical_policy':POLICY,
            'outputs':outputs,'scenarios':{k:{'inputs':p,'sha256':digest(p)} for k,p in scenarios.items()},
            'approval_status':'Not approved; numerical consistency is not model governance approval'}
