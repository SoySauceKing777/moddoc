"""Executed, reproducible model tests with explicit prerequisites and outcomes."""
from __future__ import annotations
import copy
import math
from collections import Counter
from datetime import date, timedelta

from independent_valuation import independent_value, year_fraction
from pricing_engine import PRICED_FAMILIES, family_of, price_many
from workbook_execution import ExcelUnavailable
from workbook_specification import validate_inputs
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
        scenario('missing_fixing',trial)


def _option_scenarios(p, scenario):
    if 'volatility' not in p: return
    for direction,bump in [('up',.0001),('down',-.0001)]:
        trial=copy.deepcopy(p); trial['volatility']=max(0,trial['volatility']+bump); scenario('volatility_'+direction,trial)
    trial=copy.deepcopy(p); trial['volatility']=0; scenario('zero_volatility',trial)


# Scenario catalogue by family. A priced family without scenarios still runs
# its base valuation and repricing; an unpriced family never reaches here.
SCENARIO_BUILDERS = {'interest_rate_swap': _swap_scenarios, 'black_scholes': _option_scenarios}


def run_validation(submission, *, execute_excel=None, reviewed_by=None, timeout=240):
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
        for test_id in NUMERICAL_TESTS:
            tests.append(result(test_id,'numerical','blocked','Required model inputs and execution prerequisites',reason=reason))
        return summary(tests,{}, {})
    if family not in PRICED_FAMILIES:
        # Fail closed: without registered pricing coverage no numerical test
        # can run, and the gap is one named finding rather than a wrong-branch
        # execution or a failed job.
        reason=f"No pricing implementation is registered for model family '{family}'"
        tests.append(result('scenario_coverage','static','blocked',
                            'A registered pricing and scenario catalogue for the model family',family,reason=reason))
        for test_id in NUMERICAL_TESTS:
            tests.append(result(test_id,'numerical','blocked','Registered pricing coverage for the model family',reason=reason))
        return summary(tests,{}, {})
    scenarios={}
    def scenario(key, values): scenarios[key]=copy.deepcopy(values)
    scenario('base',p)
    builder=SCENARIO_BUILDERS.get(family)
    if builder: builder(p, scenario)
    priced=price_many([{'adapter':adapter,'inputs':s} for s in scenarios.values()],timeout=timeout)
    outputs=dict(zip(scenarios,priced))
    base=outputs['base']
    if 'error' in base:
        tests.append(result('base_valuation','numerical','failed','Finite model valuation',reason=base['error']))
    else:
        tests.append(result('base_valuation','numerical','passed','Finite model valuation',base['value'],engine=base['engine_version']))
    independent={}
    for key,inputs in scenarios.items():
        output=outputs[key]
        if key=='missing_fixing':
            tests.append(result(key,'boundary','passed' if 'fixing' in output.get('error','').lower() else 'failed',
                                'Reject unavailable historical fixing',output.get('error',output.get('value')),input_sha256=digest(inputs)))
            continue
        if 'error' in output:
            if key!='base': tests.append(result(key,'numerical','failed','Finite scenario valuation',reason=output['error']))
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
    return summary(tests,outputs,scenarios)


def summary(tests,outputs,scenarios):
    counts=dict(Counter(t['status'] for t in tests))
    state='failed' if counts.get('failed') else 'partial' if counts.get('blocked') or counts.get('unassessed') else 'completed'
    return {'version':'model-validation.v1','state':state,'tests':tests,'counts':counts,'numerical_policy':POLICY,
            'outputs':outputs,'scenarios':{k:{'inputs':p,'sha256':digest(p)} for k,p in scenarios.items()},
            'approval_status':'Not approved; numerical consistency is not model governance approval'}
