"""Executed, reproducible model tests with explicit prerequisites and outcomes."""
from __future__ import annotations
import copy
import math
import os
import re
from collections import Counter
from datetime import date, timedelta

from independent_valuation import (black76, black_partials, independent_value, option_greeks, option_terms,
                                   year_fraction)
from pricing_engine import (ADAPTERS, MATERIALITY_ABSOLUTE_BANDS, MATERIALITY_BANDS, PRICED_FAMILIES, band_for,
                            family_of, price_many)
from pricing_recipes import SHAPES
from workbook_execution import ExcelUnavailable, NotWritable, WorkbookNoValue
from workbook_specification import STEP_RANGE, case_inputs, decode_value, validate_inputs
from workbench_store import digest

POLICY = {'id':'numerical-consistency.v1','absolute':1e-6,'relative':1e-10,
          'scope':'Arithmetic and implementation consistency only; not economic model approval'}
# Every numerical/boundary test the catalogue can execute. Both blocked paths -
# missing prerequisites and missing family coverage - report the same list, so
# a reader sees exactly which checks did not run and why.
NUMERICAL_TESTS = ('base_valuation','independent_repricing','workbook_recalculation','cashflow_reconciliation',
                   'notional_scaling','direction_reversal','par_rate','discount_sensitivity',
                   'discount_convexity','projection_convexity',
                   'projection_sensitivity','spread_sensitivity','settlement_inclusion','zero_rates',
                   'negative_rates','matured_flows','missing_fixing')
# A lattice option has its own catalogue; the swap list stays the default so
# a family without one blocks the same ids it always has.
TREE_TESTS = ('base_valuation','independent_repricing','workbook_recalculation','volatility_up_repricing',
              'volatility_down_repricing','zero_volatility_rejected','step_convergence','put_call_parity',
              'american_ge_european','futures_style_early_exercise','intrinsic_at_expiry','negative_rates',
              'expired_option','steps_below_minimum','delta_central','gamma_central','vega_central','rho_central',
              'theta_central','quantlib_crr_cross_check')
# A recipe's scenarios are keyed by the kinds of its inputs, so only the
# tests every recipe produces are promised here.
RECIPE_TESTS = ('base_valuation','cross_check_repricing','independent_repricing','workbook_recalculation','expired_option')
# A closed-form option: its own catalogue rather than the swap list.
# Only the three sensitivities every adapter of the family has: the catalogue
# is promised wholesale on the blocked paths, and a blocked black_forward run
# claiming its rho "was not run" would be a lie. The adapter-specific rest
# appear when they run, or as not applicable with the reason.
OPTION_TESTS = ('base_valuation','independent_repricing','workbook_recalculation','volatility_up_repricing',
                'volatility_down_repricing','zero_volatility_repricing','zero_volatility_limit','put_call_parity',
                'intrinsic_at_expiry','volatility_monotonic','underlying_monotonic','workbook_scenario_coverage',
                'delta_central','gamma_central','vega_central')
FAMILY_NUMERICAL_TESTS = {'binomial_tree': TREE_TESTS, 'recipe': RECIPE_TESTS, 'black_scholes': OPTION_TESTS}
# The category a catalogue id carries when it actually runs, so a blocked
# catalogue reports each id as the kind of test it is rather than reporting
# them all as valuation checks. Keyed by family because one id is two kinds:
# a negative rate is a boundary of a closed form and an ordinary scenario
# repricing of a curve. An id absent here is a scenario valuation.
_CATALOGUE_SHARED = {'base_valuation':'numerical','independent_repricing':'independent_pricing',
                     'workbook_recalculation':'implementation'}
CATALOGUE_CATEGORY = {
    # par_rate, the settlement cases and matured flows are priced and held
    # together as boundaries of the schedule, which is the category they carry
    # when they run; spread_sensitivity is an invariant because it is held
    # against an exact annuity rather than recorded as a size.
    'interest_rate_swap': {**_CATALOGUE_SHARED,'cashflow_reconciliation':'reconciliation',
                           'notional_scaling':'invariant','direction_reversal':'invariant','par_rate':'boundary',
                           'discount_sensitivity':'sensitivity','projection_sensitivity':'sensitivity',
                           'spread_sensitivity':'invariant','missing_fixing':'boundary',
                           'settlement_inclusion':'boundary','matured_flows':'boundary',
                           'discount_convexity':'sensitivity','projection_convexity':'sensitivity'},
    'binomial_tree': {**_CATALOGUE_SHARED,'volatility_up_repricing':'independent_pricing',
                      'volatility_down_repricing':'independent_pricing','zero_volatility_rejected':'boundary',
                      'step_convergence':'convergence','put_call_parity':'invariant',
                      'american_ge_european':'invariant','futures_style_early_exercise':'invariant',
                      'intrinsic_at_expiry':'boundary','negative_rates':'boundary','expired_option':'boundary',
                      'steps_below_minimum':'boundary','delta_central':'sensitivity','gamma_central':'sensitivity',
                      'vega_central':'sensitivity','rho_central':'sensitivity','theta_central':'sensitivity',
                      'quantlib_crr_cross_check':'sensitivity'},
    'recipe': {**_CATALOGUE_SHARED,'cross_check_repricing':'independent_pricing','expired_option':'boundary'},
    'black_scholes': {**_CATALOGUE_SHARED,'volatility_up_repricing':'independent_pricing',
                      'volatility_down_repricing':'independent_pricing','zero_volatility_repricing':'independent_pricing',
                      'zero_volatility_limit':'boundary','put_call_parity':'invariant',
                      'intrinsic_at_expiry':'boundary','volatility_monotonic':'invariant',
                      'underlying_monotonic':'invariant','workbook_scenario_coverage':'implementation',
                      'delta_central':'sensitivity','gamma_central':'sensitivity','vega_central':'sensitivity'},
}


def catalogue_category(family, test_id):
    return CATALOGUE_CATEGORY.get(family,{}).get(test_id,'numerical')

# The workbook is recalculated under the framework's scenarios, not only at
# its own inputs: a branch the base case never takes (a put, an expiry, a
# zero volatility) is otherwise never compared at all. Each is one Excel run.
WORKBOOK_SCENARIO_LIMIT = 12
# Scenarios a family-specific workbook test already recalculates.
WORKBOOK_SCENARIO_COVERED = frozenset({'notional_scaling', 'live_market'})
# The live market (live_market.py): the trade's inputs moved to a fresh market
# snapshot, recalculated in the workbook only once it has reproduced the
# framework on its own inputs.
LIVE_EXPECTED = "The workbook, recalculated on the live market's inputs, agrees with the framework at the same inputs"
# Said by every reason the live test does not run for, and stripped again by
# model_documentation.workbook_evidence, which imports it rather than spelling
# it a second time.
NOT_RECALCULATED = "Not recalculated on the live market: "
# Run first: the branches and boundaries a workbook's own guards decide.
WORKBOOK_SCENARIO_FIRST = ('at_expiry', 'zero_volatility', 'negative_rates')
# Limits of the model, where a closed form's sigma*sqrt(T) is zero: no time
# left, or no volatility. A workbook that gives no value there could not
# calculate the case - reported as such, not as a wrong price. A recipe's
# zero volatility is '<input>_zero', the only '_zero' scenario any builder makes.
BOUNDARY_SCENARIOS = frozenset({'at_expiry', 'zero_volatility', 'intrinsic_at_expiry'})


def _boundary(key):
    return key in BOUNDARY_SCENARIOS or key.endswith('_zero')

# Sensitivities a workbook may report beside its value, each defined by a
# bump of the framework's own pricer on an input path, whatever the model.
# `quotations` are the standard ways each is quoted; a workbook figure must
# match one of them. A measure with no definition here, or whose input the
# model does not have, is reported as not validated - never skipped.
MEASURES = {
    'delta': {'inputs': ('spot', 'forward'), 'order': 1, 'relative_bump': 1e-4,
              'quotations': {'per unit of the underlying': 1.0}},
    'gamma': {'inputs': ('spot', 'forward'), 'order': 2, 'relative_bump': 1e-3,
              'quotations': {'per unit of the underlying, squared': 1.0}},
    'vega': {'inputs': ('volatility',), 'order': 1, 'absolute_bump': 1e-4,
             'quotations': {'per 1.00 of volatility': 1.0, 'per volatility point (1%)': 0.01}},
    'rho': {'inputs': ('risk_free_rate', 'domestic_rate'), 'order': 1, 'absolute_bump': 1e-4,
            'quotations': {'per 1.00 of rate': 1.0, 'per 1% of rate': 0.01, 'per basis point': 1e-4}},
    # Moving the valuation date forward a day, everything else held: only
    # meaningful where the model's inputs are rates, not discount factors or
    # curves that already embed today's date. Per calendar day is a year of
    # the model's own day count divided by its days.
    'theta': {'inputs': ('valuation_date',), 'order': 1, 'days': 1,
              'not_with': ('discount_factor', 'domestic_discount_factor', 'foreign_discount_factor', 'discount_curve', 'legs'),
              'quotations': {'per year': 1.0, 'per calendar day': 'day', 'per trading day': 1 / 252}},
    # The rest of what a closed-form option moves in. A relative bump for the
    # discount factors so the step scales with a factor near one and stays
    # positive, which the pricer requires of it.
    'dividend_rho': {'inputs': ('dividend_yield',), 'order': 1, 'absolute_bump': 1e-4,
                     'quotations': {'per 1.00 of yield': 1.0, 'per 1% of yield': 0.01, 'per basis point': 1e-4}},
    'rho_foreign': {'inputs': ('foreign_rate',), 'order': 1, 'absolute_bump': 1e-4,
                    'quotations': {'per 1.00 of rate': 1.0, 'per 1% of rate': 0.01, 'per basis point': 1e-4}},
    'domestic_discount_sensitivity': {'inputs': ('domestic_discount_factor',), 'order': 1, 'relative_bump': 1e-4,
                                      'quotations': {'per 1.00 of the discount factor': 1.0}},
    'foreign_discount_sensitivity': {'inputs': ('foreign_discount_factor',), 'order': 1, 'relative_bump': 1e-4,
                                     'quotations': {'per 1.00 of the discount factor': 1.0}},
    'discount_factor_sensitivity': {'inputs': ('discount_factor',), 'order': 1, 'relative_bump': 1e-4,
                                    'quotations': {'per 1.00 of the discount factor': 1.0}},
}
# The sensitivities a reader of any option report looks for, so one the model
# cannot form is reported as not applicable rather than left unmentioned. The
# adapter-specific rest - an FX factor sensitivity on an equity option, a
# dividend rho on a forward - is reported where the model has it and passed
# over in silence where it does not, rather than filling every report with
# the sensitivities its model was never going to have.
CORE_MEASURES = ('delta', 'gamma', 'vega', 'rho', 'theta')
MEASURE_POLICY = {'id': 'sensitivity-measure.v1', 'relative': 1e-4, 'absolute': 1e-8,
                  'scope': "A workbook sensitivity against a central finite difference of the framework's pricer, "
                           'at one of the standard quotations of that measure'}
# The framework's own derivative against its own closed form. Tighter than
# MEASURE_POLICY because both sides are the framework's: a workbook's Greek may
# be a rounded human formula, a closed form may not. The step's own error is
# not charged against the pricer - the two estimates' disagreement is the
# measure's uncertainty and widens the band - so a coarse step costs confidence
# rather than manufacturing a failure.
GREEK_POLICY = {'id': 'framework-sensitivity.v1', 'relative': 1e-6, 'absolute': 1e-8,
                'scope': "A central finite difference of the framework's own pricer, extrapolated over two step "
                         'sizes, against the closed-form derivative of the same model, within the policy band '
                         "widened by the finite difference's own uncertainty"}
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
    finite=math.isfinite(actual) and math.isfinite(expected)
    ok=finite and math.isclose(actual,expected,abs_tol=POLICY['absolute'],rel_tol=POLICY['relative'])
    test=result(test_id,category,'passed' if ok else 'failed',expected,actual,
                absolute_difference=abs(actual-expected),policy=POLICY,**evidence)
    if not ok:
        # A failure says what disagreed and by how much, never only its name.
        test['reason']=(f"Observed {actual:.10g} against {expected:.10g}: a difference of {abs(actual-expected):.3g}, beyond the "
                        f"policy (absolute {POLICY['absolute']:g}, relative {POLICY['relative']:g})" if finite
                        else f"Observed {actual!r} against {expected!r}: not a finite number")
    return test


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


def _number(value):
    return isinstance(value,(int,float)) and not isinstance(value,bool)


def _option_scenarios(p, scenario):
    """A closed-form option moved one input at a time, by whatever inputs its
    adapter has: volatility, the underlying, each rate, and the expiry."""
    if 'volatility' not in p: return
    for direction,bump in [('up',.0001),('down',-.0001)]:
        trial=copy.deepcopy(p); trial['volatility']=max(0,trial['volatility']+bump); scenario('volatility_'+direction,trial)
    trial=copy.deepcopy(p); trial['volatility']=0; scenario('zero_volatility',trial)
    for name in ('spot','forward'):
        if _number(p.get(name)):
            for direction,factor in [('up',1.01),('down',0.99)]:
                trial=copy.deepcopy(p); trial[name]=p[name]*factor; scenario(f'{name}_{direction}',trial)
    for name in ('risk_free_rate','dividend_yield','domestic_rate','foreign_rate'):
        if _number(p.get(name)):
            for direction,bump in [('up',.0001),('down',-.0001)]:
                trial=copy.deepcopy(p); trial[name]=p[name]+bump; scenario(f'{name}_{direction}',trial)
    if _number(p.get('risk_free_rate')):
        trial=copy.deepcopy(p); trial['risk_free_rate']=-.01; scenario('negative_rates',trial)
    if p.get('expiry_date') and p.get('valuation_date') and p['expiry_date']>p['valuation_date']:
        trial=copy.deepcopy(p); trial['expiry_date']=p['valuation_date']
        # A delivery on the expiry date is settlement at expiry: it moves with it.
        if p.get('delivery_date')==p['expiry_date']: trial['delivery_date']=p['valuation_date']
        scenario('at_expiry',trial)


def _choice_scenarios(p, scenario, existing=()):
    """Every two-way choice the trade is priced with, priced the other way, so
    a workbook with a call/put or an exercise-style switch is tested on both
    branches. One that repeats a scenario already priced (`existing`, by
    input digest) is not added twice. Returns the scenario names it added."""
    from workbook_conventions import SCALAR_CHOICES
    added,seen=[],set(existing)
    for path,choices in SCALAR_CHOICES.items():
        if len(choices)!=2 or p.get(path) not in choices: continue
        other=next(c for c in choices if c!=p[path])
        trial=copy.deepcopy(p); trial[path]=other
        if digest(trial) in seen: continue
        seen.add(digest(trial)); scenario(f'{path}_{other}',trial); added.append(f'{path}_{other}')
    return added


def _one_branch(submission, spec, scenarios, choice_keys):
    """The choice scenarios the workbook cannot take, as {key: what was found}.

    A workbook built for one branch - a put-only formula beside an 'Option
    type: put' label - is not asked for the other: the choice is held in no
    input cell, or in a cell its value does not read. The second is concluded
    only from a complete trace of what the value reads; without one the
    scenario runs, so nothing is skipped on a guess."""
    out={}
    base=scenarios.get('base') or {}
    value=(spec.get('outputs') or {}).get('value') or {}
    value_cell=f"{value['sheet']}!{value['cell']}" if value.get('sheet') and value.get('cell') else 'the value'
    traced=submission.get('output_dependencies')
    read=({(d.get('sheet'),str(d.get('cell') or '').replace('$','').upper()) for d in traced}
          if traced and not submission.get('trace_truncations') else None)
    for key in choice_keys:
        changed=[k for k,v in (scenarios.get(key) or {}).items() if base.get(k)!=v]
        if len(changed)!=1: continue
        path=changed[0]
        words=path.replace('_',' ')
        source=(spec.get('provenance') or {}).get(path) or {}
        branch=base.get(path)
        if source.get('status','supplied') in ('inferred','assumed') or not (source.get('sheet') and source.get('cell')):
            read_from=f", read from {source['sheet']}!{source['cell']}" if source.get('sheet') and source.get('cell') else ''
            out[key]={'path':path,'reason':f"the workbook implements {words} {branch!r} only: no input cell holds the {words}{read_from}"}
        elif read is not None and (source['sheet'],str(source['cell']).replace('$','').upper()) not in read:
            cell=f"{source['sheet']}!{source['cell']}"
            held=source.get('value',branch)
            out[key]={'path':path,'cell':cell,'held':held,'value_cell':value_cell,
                      'reason':f"the workbook implements {words} {branch!r} only: {value_cell} does not read {cell}, which holds {held!r}"}
    return out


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
        tests.append(close_test('intrinsic_at_expiry','boundary',at_expiry,max(phi*(forward-strike),0.0),scenarios=['intrinsic_at_expiry']))
    negative=value('negative_rates')
    if negative is not None:
        tests.append(result('negative_rates','boundary','passed','Finite valuation under a negative risk-free rate',negative,scenarios=['negative_rates']))
    # The lattice's own sensitivities come from _framework_sensitivities with
    # the same extrapolated steps every family uses, so one code path forms
    # them all; they are recorded against the Black-76 limit rather than
    # judged against it, for the reason stated there.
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


def _option_invariants(adapter, p, base, outputs, scenarios, tests):
    """What any closed-form option must satisfy, stated in its own forward and
    discount factor so the same checks serve every adapter of the family."""
    def value(key):
        output=outputs.get(key)
        return output['value'] if output and 'error' not in output else None
    phi=1 if p.get('option_type')=='call' else -1
    t,forward,discount=option_terms(adapter,p)
    strike=p['strike']
    other='option_type_'+('put' if phi==1 else 'call')
    if value(other) is not None:
        call,put=(base['value'],value(other)) if phi==1 else (value(other),base['value'])
        tests.append(close_test('put_call_parity','invariant',call-put,discount*(forward-strike),
                                basis='C - P = D (F - K): discounted forward less discounted strike',scenarios=[other]))
    else:
        tests.append(result('put_call_parity','invariant','blocked','A call and a put priced under identical inputs',
                            reason=outputs.get(other,{}).get('error','The other option type was not priced')))
    zero=value('zero_volatility')
    if zero is not None:
        tests.append(close_test('zero_volatility_limit','boundary',zero,discount*max(phi*(forward-strike),0.0),
                                basis='With no volatility the option is worth its discounted intrinsic value on the forward',
                                scenarios=['zero_volatility']))
    at=value('at_expiry')
    if at is not None:
        _,forward_0,discount_0=option_terms(adapter,scenarios['at_expiry'])
        tests.append(close_test('intrinsic_at_expiry','boundary',at,discount_0*max(phi*(forward_0-strike),0.0),
                                basis='At expiry the option is worth its intrinsic value',scenarios=['at_expiry']))
    up,down=value('volatility_up'),value('volatility_down')
    if up is not None and down is not None:
        tests.append(result('volatility_monotonic','invariant','passed' if up>=down-1e-12 else 'failed',
                            'More volatility never lowers a vanilla option value',up-down,
                            reason='' if up>=down-1e-12 else 'The value fell as volatility rose',up=up,down=down,
                            scenarios=['volatility_up','volatility_down']))
    name=next((n for n in ('spot','forward') if f'{n}_up' in scenarios),None)
    if name and value(f'{name}_up') is not None and value(f'{name}_down') is not None:
        move=value(f'{name}_up')-value(f'{name}_down')
        ok=phi*move>=-1e-12
        tests.append(result('underlying_monotonic','invariant','passed' if ok else 'failed',
                            f"A call gains and a put loses as the {name} rises",move,
                            reason='' if ok else f"The value moved the wrong way for a {p.get('option_type')}",
                            up=value(f'{name}_up'),down=value(f'{name}_down'),scenarios=[f'{name}_up',f'{name}_down']))
    negative=value('negative_rates')
    if negative is not None:
        tests.append(result('negative_rates','boundary','passed' if math.isfinite(negative) else 'failed',
                            'Finite valuation under a negative risk-free rate',negative,scenarios=['negative_rates']))


def _recomputed(ranges, saved):
    """The inputs the workbook computes with its own formulas that came back
    from a recalculation different from what the file saved: the framework
    priced the scenario with them as saved, so the two are not comparable."""
    moved=[]
    for path,source in (saved or {}).items():
        read=(ranges or {}).get(path)
        if not isinstance(read,list): continue
        try: current=decode_value(path,read) if ('.' in path or '[' in path) else read[0][0]
        except (ValueError,TypeError,IndexError): continue
        if not _same(current,source.get('stored_value',source.get('value'))): moved.append(path)
    return moved


def _on_framework_scale(workbook, framework, factor):
    """(workbook's figure, framework's) to hold against each other on the
    framework's own scale. At a value the policy cannot tell from zero the
    side of the trade means nothing, so only the magnitudes are held."""
    converted=workbook/factor
    if factor<0 and abs(framework)<=2*max(POLICY['absolute'],POLICY['relative']*abs(framework)):
        return abs(converted),abs(framework)
    return converted,framework


def quotation_comparison(spec, base):
    """How the workbook's output is held against the framework's value:
    (quoted_apart, factor, converted, measure). A sign or a scale converts -
    the workbook quoting from the other side, or in thousands, is compared
    with the framework's value times `factor`, and `converted` says so;
    anything else is `quoted_apart`, the reason no value is compared."""
    from workbook_conventions import equivalents, measure_spelling, quotation_factor
    from workbook_specification import position_sides
    fields=('currency','unit','quotation_basis','sign_convention')
    stated=dict(spec.get('output_measure') or {})
    # Read for what it says in every family, not only those output_measure
    # knows: "ZAR" is the currency, "Long" is long.
    same=equivalents(spec.get('adapter'))
    for k in ('unit','quotation_basis','sign_convention'):
        held=stated.get(k)
        if not isinstance(held,str) or not held.strip() or held==base.get(k): continue
        spelled=measure_spelling(k,held,stated.get('currency') or base.get('currency'))
        spelled=(same.get(k) or {}).get(spelled,spelled)
        if spelled is None and k=='sign_convention' and position_sides(held) and base.get(k)=='receive_minus_pay': spelled=base.get(k)
        if spelled is not None: stated[k]=spelled
    # A field the workbook does not state is compared on the framework's own
    # quotation, as output_measure does for the families it knows: "not
    # stated" is not a difference.
    measure={**{k:base.get(k) for k in fields if stated.get(k) in (None,'')},**{k:v for k,v in stated.items() if v not in (None,'')}}
    differing=[k for k in fields if measure.get(k)!=base.get(k)]
    def said(k):
        held=measure.get(k)
        if held and k!='currency' and measure_spelling(k,held,measure.get('currency')) is None:
            return f"{k}: the workbook states it as '{held}', which the framework does not read as a quotation"
        return f"{k}: the workbook's output is {held or 'not stated'!s}, the framework's is {base.get(k)!s}"
    apart=[said(k) for k in differing]
    factor=1.0 if not differing else quotation_factor(measure,base) if set(differing)<={'unit','sign_convention'} else None
    quoted_apart=('the output is quoted differently from the framework\'s ('+'; '.join(apart)+')') if factor is None else None
    converted=(f"The workbook quotes its output otherwise ({'; '.join(apart)}): the framework's value times {factor:g} "
               'is what it is compared with') if differing and factor is not None else None
    return quoted_apart,(1.0 if factor is None else factor),converted,measure,apart


def live_market_workbook_test(execute_excel, scenarios, outputs, tests, *, factor=1.0, quoted_apart=None, saved=None, time_left=None):
    """The workbook recalculated on the live market inputs and held against the
    framework at the same inputs - only once it has reproduced the framework's
    value on its own inputs, since otherwise the comparison says nothing new."""
    def not_run(reason):
        return result('workbook_live_market','live_market','not_applicable',LIVE_EXPECTED,reason=reason,scenario='live_market')
    output=outputs.get('live_market') or {}
    if 'error' in output or 'value' not in output:
        return not_run("The framework did not value the trade at the market's inputs, so there is nothing to hold the workbook against: "
                       +str(output.get('error') or 'no value')[:300])
    base=next((t for t in tests if t['id']=='workbook_recalculation'),None)
    if not base or base['status']!='passed':
        return not_run(NOT_RECALCULATED + "the workbook did not first reproduce the framework's value on its "
                       f"own inputs (workbook_recalculation {base['status'] if base else 'not run'})")
    if quoted_apart: return not_run(NOT_RECALCULATED + str(quoted_apart))
    if time_left is not None and time_left()<45:
        return result('workbook_live_market','live_market','blocked',LIVE_EXPECTED,scenario='live_market',
                      reason=NOT_RECALCULATED + "the time this job allows for Excel was used up")
    try:
        got=dict(execute_excel(scenarios['live_market']))
        moved=_recomputed(got.pop('ranges',None),saved)
        if moved:
            return not_run('The workbook recomputes '+', '.join(sorted(moved))+" from the market's inputs, which the framework "
                           'holds as the file saved them, so the two are not comparable')
        if not _number(got.get('value')): raise WorkbookNoValue('The workbook returned no numeric value')
    except NotWritable as exc:
        return not_run(f"Today's inputs cannot be written into the workbook faithfully: {exc}")
    except ExcelUnavailable as exc:
        return result('workbook_live_market','live_market','blocked','Successful native recalculation',
                      reason=f'Environment: {exc}',fault='environment',scenario='live_market')
    except WorkbookNoValue as exc:
        return result('workbook_live_market','live_market','failed',LIVE_EXPECTED,scenario='live_market',
                      reason=f"{exc}; the framework's value at the market's inputs is {output['value']:.10g}"[:500],
                      framework_value=output['value'])
    except Exception as exc:  # noqa: BLE001 - the workbook's own failure on the market's inputs is this test's finding
        return result('workbook_live_market','live_market','failed',"The workbook recalculates on the live market inputs",
                      reason=str(exc)[:500],scenario='live_market')
    compared=close_test('workbook_live_market','live_market',*_on_framework_scale(got['value'],output['value'],factor),
                        scenario='live_market',workbook_value=got['value'],framework_value=output['value'],
                        method="Live market inputs written into the workbook's own cells; native Excel recalculation",
                        **({'quotation_factor':factor} if factor!=1 else {}))
    if factor!=1 and compared['status']=='passed':
        compared['reason']=(f"The workbook gives {got['value']:.10g}, quoted as the framework's value times {factor:g}; "
                            "compared on the framework's own quotation.")
    return compared


def _live_market_record(plan, outputs, tests):
    """What the validation keeps of the live market: the plan's record with the values and outcomes."""
    by={t['id']:t for t in tests}
    def value(key):
        out=(outputs or {}).get(key) or {}
        return out.get('value') if 'error' not in out else None
    framework=(outputs or {}).get('live_market') or {}
    workbook=by.get('workbook_live_market') or {}
    independent=by.get('live_market_repricing') or {}
    return {**plan['record'],
            'framework':({'value':framework['value'],'currency':framework.get('currency'),'engine_version':framework.get('engine_version')}
                         if 'value' in framework and 'error' not in framework else {'error':framework.get('error')} if framework else None),
            'independent':({'value':independent.get('expected'),'status':independent.get('status')} if independent else None),
            'workbook':({'value':(workbook.get('evidence') or {}).get('workbook_value'),'status':workbook.get('status'),
                         'reason':workbook.get('reason'),
                         'quotation_factor':(workbook.get('evidence') or {}).get('quotation_factor')} if workbook else None),
            'booked_value':value('base'),
            'tests':[k for k in ('live_market_inputs','live_market','live_market_repricing','workbook_live_market') if k in by]}


def _close_live_market(plan, tests, outputs):
    """A ready plan whose workbook test never ran says why, rather than nothing."""
    if not plan or plan.get('state')!='ready' or any(t['id']=='workbook_live_market' for t in tests): return
    output=(outputs or {}).get('live_market') or {}
    if 'error' in output: return  # the framework's own failure at the market's inputs is already recorded
    tests.append(result('workbook_live_market','live_market','not_applicable',LIVE_EXPECTED,scenario='live_market',
                        reason=NOT_RECALCULATED + "the workbook was not recalculated on its own inputs in this run"))


def workbook_scenario_tests(execute_excel, scenarios, outputs, first=(), limit=None, saved=None, time_left=None, withheld=None,
                            factor=1.0, one_branch=None):
    """The workbook recalculated under the framework's scenarios, each held
    against the framework's value for the same scenario, and one coverage
    test saying which were not run in the workbook and why.

    `saved` are the inputs read from the workbook's own formula cells: a
    scenario after which Excel gives a different value for one of them was
    priced by the framework on the saved value, so it is not compared.
    `time_left()` is the time the job can still give Excel; no run is
    started that it could not finish. `withheld` says why no scenario's value
    can be held against the framework's (the output is quoted otherwise):
    then none is run, and the coverage test says why. `factor` converts the
    framework's value to the workbook's quotation (-1 for the other side).
    `one_branch` ({key: {reason, ...}}, from `_one_branch`) are choices the
    workbook does not implement: never run in it, said, and not counted
    against its coverage."""
    import time
    limit=WORKBOOK_SCENARIO_LIMIT if limit is None else limit
    one_branch=one_branch or {}
    slowest=30.0
    ordered=list(dict.fromkeys([k for k in first if k in scenarios]+[k for k in WORKBOOK_SCENARIO_FIRST if k in scenarios]+list(scenarios)))
    candidates=[k for k in ordered if k!='base' and k not in EXPECTED_REJECTIONS and k not in WORKBOOK_SCENARIO_COVERED]
    tests,ran,not_run=[],[],{}
    stopped=None
    for key in candidates:
        if key in one_branch:
            not_run.setdefault(one_branch[key]['reason'],[]).append(key); continue
        output=outputs.get(key) or {}
        if 'error' in output or 'value' not in output:
            not_run.setdefault('the framework did not price it',[]).append(key); continue
        if withheld:
            not_run.setdefault(withheld,[]).append(key); continue
        if stopped:
            not_run.setdefault(stopped,[]).append(key); continue
        if len(ran)>=limit:
            not_run.setdefault(f'beyond the limit of {limit} workbook recalculations a run (QM_WORKBOOK_SCENARIOS)',[]).append(key); continue
        if time_left is not None and time_left()<1.5*slowest:
            stopped='the time this job allows for Excel was used up'
            not_run.setdefault(stopped,[]).append(key); continue
        started=time.monotonic()
        try:
            got=dict(execute_excel(scenarios[key]))
            slowest=max(slowest,time.monotonic()-started)
            moved=_recomputed(got.pop('ranges',None),saved)
            if moved:
                not_run.setdefault('the workbook recomputes '+', '.join(sorted(moved))+' from the changed inputs, '
                                   'which the framework holds as the file saved them',[]).append(key)
                continue
            if not _number(got.get('value')): raise WorkbookNoValue('The workbook returned no numeric value')
        except NotWritable as exc:
            not_run.setdefault(str(exc),[]).append(key); continue
        except ExcelUnavailable as exc:
            stopped=f'Excel was unavailable: {exc}'
            not_run.setdefault(stopped,[]).append(key); continue
        except WorkbookNoValue as exc:
            ran.append(key)
            if _boundary(key):
                tests.append(result('workbook_'+key,'implementation','not_calculated','The workbook recalculates under the scenario',
                                    reason=f"{exc}; the framework's value here is {output['value']:.10g}"[:500],
                                    scenario=key,framework_value=output['value']))
            else:
                tests.append(result('workbook_'+key,'implementation','failed','The workbook recalculates under the scenario',
                                    reason=str(exc)[:500],scenario=key))
            continue
        except Exception as exc:  # noqa: BLE001 - the workbook's own failure under a scenario is a finding
            ran.append(key)
            tests.append(result('workbook_'+key,'implementation','failed','The workbook recalculates under the scenario',
                                reason=str(exc)[:500],scenario=key))
            continue
        ran.append(key)
        compared=close_test('workbook_'+key,'implementation',*_on_framework_scale(got['value'],output['value'],factor),scenario=key,
                            method="The scenario's changed inputs written into the workbook's own cells; native Excel recalculation",
                            **({'quotation_factor':factor,'workbook_value':got['value']} if factor!=1 else {}))
        if factor!=1:
            compared['reason']=(f"The workbook gives {got['value']:.10g}, quoted as the framework's value times {factor:g}; "
                                "compared on the framework's own quotation.")
        tests.append(compared)
    if not candidates: return tests
    implemented=[k for k in candidates if k not in one_branch]
    unrun={why:keys for why,keys in not_run.items() if not all(k in one_branch for k in keys)}
    reason=(f"{len(ran)} of {len(implemented)} scenarios were recalculated in the workbook." +
            ''.join(f" Not run in the workbook - {why}: {', '.join(keys)}." for why,keys in unrun.items()) +
            ''.join(f" The workbook implements one branch only, so it was not run under {', '.join(keys)}: {why}."
                    for why,keys in not_run.items() if why not in unrun))
    inert=[{k:v for k,v in one_branch[key].items() if k!='reason'} for key in candidates if one_branch.get(key,{}).get('cell')]
    tests.append(result('workbook_scenario_coverage','implementation','passed' if not unrun else 'unassessed',
                        'Every scenario the framework priced is also recalculated in the workbook',
                        f'{len(ran)} of {len(implemented)}',reason=reason,ran=ran,not_run=not_run,
                        **({'one_branch':[k for k in candidates if k in one_branch],'inert_cells':inert} if one_branch else {})))
    return tests


def _measure_input(definition, p):
    for name in definition['inputs']:
        if name=='valuation_date' and p.get('valuation_date'): return name
        if _number(p.get(name)): return name
    return None


def _shifted(p, name, step):
    trial=copy.deepcopy(p)
    if name=='valuation_date':
        trial['valuation_date']=(date.fromisoformat(p['valuation_date'])+timedelta(days=step)).isoformat()
        if trial.get('settlement_date') and trial['settlement_date']<trial['valuation_date']:
            trial['settlement_date']=trial['valuation_date']
    else: trial[name]=p[name]+step
    return trial


def _days_in_year(p):
    return 360 if str(p.get('day_count','')).startswith(('Actual360','Thirty360')) else 365


def _elsewhere(case_plan, outputs):
    """{measure: why it is not the representative case's own}: a measure
    mapped outside the case table's representative row belongs to another
    trade than the one the catalogue runs on; one on that row is its own."""
    if not case_plan: return None
    row=(case_plan.get('representative') or {}).get('row')
    why=('the catalogue runs on the case table\'s representative row, and this output is not on that row, '
         'so the two are not the same trade')
    out={}
    for measure,cell in (outputs or {}).items():
        if measure=='value' or not isinstance(cell,dict): continue
        try: on_row=cell.get('sheet')==case_plan.get('sheet') and int(re.sub(r'[^0-9]','',str(cell.get('cell'))))==row
        except ValueError: on_row=False
        if not on_row: out[measure]=why
    return out


def _measure_plan(p, measure, definition=None):
    """How this model forms `measure`, or why it cannot.

    ('ok', input, step, trials) for a central difference at a step and twice
    it - four trials to price - or ('no', reason) saying what about the model,
    never about the workbook, stands in the way. This is the only place the
    model-side gating of a measure is decided, so the framework's own profile
    and the comparison against a workbook's figure refuse the same measures
    for the same stated reasons.

    `step` is the bump; for a valuation-date shift it is the pair of
    half-widths, equal either side by the refusal below.
    """
    definition=definition or MEASURES.get(measure)
    name=_measure_input(definition,p) if definition else None
    if not definition or not name: return 'no',f'the framework has no definition of {measure} for this model'
    held=[k for k in definition.get('not_with',()) if k in p]
    if held:
        return 'no',(f"the model holds {', '.join(held)} fixed, which already embed today's date, so moving the "
                     f'valuation date does not give {measure}')
    if name=='valuation_date':
        step=definition['days']
        expiry=p.get('expiry_date')
        if expiry and _shifted(p,name,2*step)['valuation_date']>=expiry:
            return 'no','the trade is within two days of expiry, where a day-step difference does not measure it'
        day_count=p.get('day_count','Actual365Fixed')
        def halves(k):
            back=_shifted(p,name,-k*step)['valuation_date']; ahead=_shifted(p,name,k*step)['valuation_date']
            return (year_fraction(back,p['valuation_date'],day_count),
                    year_fraction(p['valuation_date'],ahead,day_count))
        near,far=halves(1),halves(2)
        # A day count that counts months rather than days is a step function of
        # the calendar, so a day either side of the valuation date is not always
        # the same fraction of a year on both sides - under Thirty360BondBasis a
        # valuation date of 2026-03-30 has no width at all on its forward side,
        # and 2026-02-27 has twice as much two days out as it has back. A
        # difference over an uneven grid carries a first-order error whatever it
        # is divided by, so it is reported as not validated, never averaged.
        if min(near+far)<=0 or near[0]!=near[1] or far[0]!=far[1]:
            return 'no',(f'its {day_count} day count does not span the same fraction of a year either side of the '
                         f'valuation date ({near[0]:.6g} back against {near[1]:.6g} forward one day out, '
                         f'{far[0]:.6g} against {far[1]:.6g} two days out), so a day-step difference does not measure it')
        return 'ok',name,(near[1],far[1]),[_shifted(p,name,s) for s in (step,-step,2*step,-2*step)]
    h=definition.get('absolute_bump') or definition['relative_bump']*abs(p[name]) or 1e-4
    return 'ok',name,h,[_shifted(p,name,s) for s in (h,-h,2*h,-2*h)]


def bump_jobs(p, measures=MEASURES):
    """Every measure the framework defines, each planned or refused:
    ([job], {measure: reason}).

    A job's trials are priced in the run's own batch beside its scenarios, so
    the framework's sensitivities cost no extra worker call. They are not
    scenarios: nothing recalculates them in the workbook, and they never enter
    the scenario inventory the coverage test counts.
    """
    jobs,refused=[],{}
    for measure,definition in measures.items():
        plan=_measure_plan(p,measure,definition)
        if plan[0]=='no': refused[measure]=plan[1]; continue
        _,name,step,trials=plan
        jobs.append({'measure':measure,'input':name,'definition':definition,'step':step,'trials':trials})
    return jobs,refused


# Which Greek an input's name makes the sensitivity of, where the name says it
# at all. A recipe is bumped by the KIND of its inputs, and the `price` kind
# covers a strike as readily as an underlying: a difference over
# strike_up/strike_down is a DUAL delta, not a delta. So a recipe's
# sensitivity is named by its input and carries a Greek name only where this
# map gives one, rather than calling whatever was moved a delta.
GREEK_BY_INPUT = {'spot': 'delta', 'forward': 'delta', 'volatility': 'vega', 'risk_free_rate': 'rho',
                  'domestic_rate': 'rho', 'dividend_yield': 'dividend_rho', 'foreign_rate': 'rho_foreign'}
# The input kinds _recipe_scenarios moves, and so the only ones a recipe
# sensitivity can be formed from at all.
BUMPED_KINDS = ('price', 'rate', 'volatility')


def _recipe_sensitivities(recipe, p, base, outputs, scenarios, tests):
    """What a recipe's value does as each of its inputs moves, recorded as a
    size and never judged.

    A recipe has no closed form in this framework - METHODS has no recipe
    entry and pure_python is null - so there is no derivative to hold it
    against. What there is instead is the cross-check engine's own estimate of
    the same difference, formed from the values it returned under the same two
    scenarios: two engines of different numerical class differencing one
    model. The gap between them is banded; neither of them is a verdict.
    """
    engine=(base.get('cross_check') or {}).get('engine')
    for name,spec in (recipe.get('inputs') or {}).items():
        if spec['kind'] not in BUMPED_KINDS: continue
        words=name.replace('_',' ')
        measure=GREEK_BY_INPUT.get(name)
        expected=f"The framework's own sensitivity of the value to {words}"
        up,down=outputs.get(name+'_up'),outputs.get(name+'_down')
        if not up or not down or 'error' in up or 'error' in down:
            tests.append(result(name+'_sensitivity','sensitivity','not_applicable',expected,
                                reason=f'The {words} scenarios did not both price, so no difference could be formed '
                                       'from them; what stopped them is reported on those scenarios themselves',
                                input=name,measure=measure))
            continue
        rise=scenarios[name+'_up'][name]-p[name]; fall=p[name]-scenarios[name+'_down'][name]
        if rise<=0 or fall<=0 or abs(rise-fall)>1e-12*max(abs(rise),1.0):
            # A volatility bump is floored at zero, so on a nearly
            # deterministic input the two scenarios are not the same distance
            # out and a difference over them measures nothing.
            tests.append(result(name+'_sensitivity','sensitivity','not_applicable',expected,
                                reason=f'The {words} scenarios do not sit the same distance either side of the '
                                       f'submitted value ({fall:.6g} below against {rise:.6g} above), so a '
                                       'difference over them does not measure a derivative',
                                input=name,measure=measure))
            continue
        per_unit=(up['value']-down['value'])/(rise+fall)
        why=("A recipe has no closed form in this framework, so this difference is recorded as a size at the "
             "scenario's own step and never judged.")
        if not measure:
            why+=(f' No standard Greek corresponds to {words}: this is the sensitivity of the value to the {words} '
                  'itself, not a delta.')
        evidence=dict(input=name,measure=measure,bump=rise,framework_per_unit=per_unit,
                      quotation=f'per unit of {words}',
                      note='Two engines of different numerical class differencing one model; neither is an '
                           'independent valuation and neither figure is a verdict')
        if name in ('spot','forward'):
            evidence['second_difference']=(up['value']-2*base['value']+down['value'])/(rise*fall)
        crosses=[(side.get('cross_check') or {}).get('value') for side in (up,down)]
        if all(_number(c) for c in crosses):
            cross_per_unit=(crosses[0]-crosses[1])/(rise+fall)
            gap=per_unit-cross_per_unit
            size=abs(gap)/abs(per_unit) if per_unit else abs(gap)
            evidence.update(cross_check_per_unit=cross_per_unit,cross_check_difference=gap,cross_check_engine=engine,
                            materiality_band=band_for(size,MATERIALITY_BANDS if per_unit else MATERIALITY_ABSOLUTE_BANDS)[0])
        tests.append(result(name+'_sensitivity','sensitivity','passed' if math.isfinite(per_unit) else 'failed',
                            expected,per_unit,
                            reason=why if math.isfinite(per_unit) else 'The difference is not a finite number.',
                            **evidence))


def sensitivity_coverage_test(spec, tests):
    """Whether the workbook had any sensitivity of its own to be compared.

    Not applicable rather than unsettled: a workbook that prices only a
    premium is not defective for pricing only a premium, and the framework's
    own sensitivities are computed and reported either way. But it is said
    rather than left silent, because a reader cannot otherwise tell a workbook
    whose Greeks agreed from a workbook that had none. Where a mapped
    sensitivity could not be compared, that measure's own test carries the
    gap; this one never repeats it.
    """
    expected="Every sensitivity output the workbook maps is held against the framework's own"
    mapped=[m for m in (spec.get('outputs') or {}) if m!='value']
    if not mapped:
        value=(spec.get('outputs') or {}).get('value') or {}
        where=(f", only its value at {value['sheet']}!{value['cell']}"
               if value.get('sheet') and value.get('cell') else '')
        return result('sensitivity_coverage','sensitivity','not_applicable',expected,
                      reason=f'The workbook maps no sensitivity output{where}, so it had none of its own to hold '
                             "against the framework's. The framework's own sensitivities were computed and are "
                             'reported in full.')
    outcome={t['id']:t['status'] for t in tests}
    settled=[m for m in mapped if outcome.get('workbook_'+m) in ('passed','failed')]
    return result('sensitivity_coverage','sensitivity','passed',expected,f'{len(settled)} of {len(mapped)}',
                  reason='; '.join(f"{m}: {outcome.get('workbook_'+m,'not recorded')}" for m in mapped),
                  mapped=_listed(mapped),compared=_listed(settled) if settled else None)


def _curve_convexity(p, base, outputs, independent, tests):
    """How each curve's DV01 itself moves, from the +/-1bp pair already priced.

    The DV01 beside it uses only (up - down)/2 and never the base, so the
    curvature those two scenarios sit on costs nothing: no scenario and no
    pricing is added. For the discount curve there is an exact reference - a
    parallel shift of a continuously compounded zero curve multiplies every
    discount factor by exp(-shift * tau), at any day count, because the curve
    interpolates log-linearly in the same year fraction the shift is measured
    in, so the value is sum(pv_i exp(-shift tau_i)) and its second derivative
    is sum(tau_i^2 pv_i). A projection shift moves forecast rates rather than
    discounting and has no such form, so it is reported without one.

    Recorded, not judged, as every curve sensitivity of this family is: one
    step pair cannot separate the step's own truncation from a difference.
    """
    exact=None
    if 'base' in independent:
        day_count=p['discount_curve']['day_count']
        exact=sum(year_fraction(p['valuation_date'],f['payment_date'],day_count)**2*f['signed_pv']
                  for leg in independent['base']['legs'] for f in leg['cashflows'])
    for kind in ('discount','projection'):
        up,down=outputs.get(kind+'_up'),outputs.get(kind+'_down')
        expected=f'Finite central second difference of the PV under a parallel +/-1bp {kind}-curve shift'
        if not up:
            tests.append(result(kind+'_convexity','sensitivity','not_applicable','A projection curve',
                                reason='No floating leg'))
            continue
        if 'error' in up or 'error' in down:
            tests.append(result(kind+'_convexity','sensitivity','blocked',expected,
                                reason='The shifted curves did not price: '+str(up.get('error') or down.get('error'))))
            continue
        bump=.0001
        # Quoted per basis point squared, the convention the DV01 beside it
        # uses: the bump is one basis point, so the plain second difference
        # already is that figure.
        per_bp=up['value']-2*base['value']+down['value']
        evidence=dict(input=kind+'_curve',bump=bump,framework_per_unit=per_bp/(bump*bump),
                      quotation='per basis point, squared',unit=p['currency']+'/bp^2',
                      up=up['value'],down=down['value'],
                      note='A local second derivative of a parallel zero shift: how this DV01 itself moves, not a '
                           'convexity adjustment and not a risk limit')
        reference=exact if kind=='discount' else None
        if reference is not None:
            difference=per_bp/(bump*bump)-reference
            size=abs(difference)/abs(reference) if reference else abs(difference)
            evidence.update(exact_reference=reference,difference=difference,
                            materiality_band=band_for(size,MATERIALITY_BANDS if reference else MATERIALITY_ABSOLUTE_BANDS)[0],
                            basis='sum of tau squared times the cashflow present values')
        tests.append(result(kind+'_convexity','sensitivity','passed' if math.isfinite(per_bp) else 'failed',
                            expected,per_bp,
                            reason='' if math.isfinite(per_bp) else 'The second difference is not a finite number.',
                            **evidence))


def _extrapolated(values, job, base_value):
    """(the measure, its own uncertainty) from a job's four priced trials.

    A central difference at a step and at twice it, combined by the two
    half-widths actually used rather than by an assumed doubling: a day count
    that is a step function of the calendar gives a two-day span that is not
    twice the one-day span, and the familiar (4*one - two)/3 weights are only
    right where it is. Where the step does double this is identically those
    weights. The two estimates' disagreement is the measure's own uncertainty,
    which widens the band rather than counting against the pricer.
    """
    up,down,up2,down2=(v['value'] for v in values)
    h=job['step']
    if job['input']=='valuation_date':
        # h is the pair of half-widths, equal either side by _measure_plan.
        one,two=(up-down)/(2*h[0]),(up2-down2)/(2*h[1]); h1,h2=h
    elif job['definition']['order']==1:
        one,two=(up-down)/(2*h),(up2-down2)/(4*h); h1,h2=h,2*h
    else:
        one,two=(up-2*base_value+down)/(h*h),(up2-2*base_value+down2)/(4*h*h); h1,h2=h,2*h
    weight=h2*h2-h1*h1
    return (h2*h2*one-h1*h1*two)/weight, abs(one-two)*h1*h1/weight


def _primary_quotation(definition):
    """The label a measure is naturally quoted in - per unit of the input, per
    year - which is the one the report's sensitivity profile shows."""
    return next((label for label,scale in definition['quotations'].items() if scale==1.0),
                next(iter(definition['quotations'])))


def _framework_sensitivities(adapter, p, base, jobs, refused, priced, tests, judged=True):
    """The framework's own sensitivities, each beside the closed-form
    derivative of the same model.

    `judged` holds the difference against GREEK_POLICY, which is right where
    the framework's pricer IS that closed form. On a lattice it is not: the
    value is American and discretised, so a bump of it departs from any closed
    form by exactly the discretisation that step_convergence already measures,
    and there the closed form is recorded for scale and banded rather than
    made a verdict.
    """
    analytic=option_greeks(adapter,p)
    for measure in CORE_MEASURES:
        if measure not in refused: continue
        tests.append(result(measure+'_central','sensitivity','not_applicable',
                            f"The framework's own {measure}",
                            reason=f'The framework does not form {measure} for this model: {refused[measure]}'))
    for job in jobs:
        measure=job['measure']
        reference=analytic.get(measure)
        expected=(f"The framework's own {measure} agrees with the closed-form {measure} of the same model" if judged and reference
                  else f"A finite central-difference {measure} of the framework's own pricer")
        values=priced.get(measure) or []
        failed=next((v for v in values if 'error' in v),None)
        if failed or len(values)!=len(job['trials']):
            # Nothing else records this: the bumps are not scenarios, so there
            # is no scenario test carrying the pricer's error.
            tests.append(result(measure+'_central','sensitivity','blocked',expected,
                                reason='The bumped valuations did not price: '
                                       +str((failed or {}).get('error','they were not priced')),input=job['input']))
            continue
        framework,uncertainty=_extrapolated(values,job,base['value'])
        quotation=_primary_quotation(job['definition'])
        evidence=dict(input=job['input'],bump=job['step'][0] if isinstance(job['step'],tuple) else job['step'],
                      framework_per_unit=framework,finite_difference_uncertainty=uncertainty,quotation=quotation)
        if reference is None:
            # The framework formed it, but this model has no closed form to
            # hold it against - a size, honestly labelled as one.
            tests.append(result(measure+'_central','sensitivity','passed' if math.isfinite(framework) else 'failed',
                                expected,framework,
                                reason=('The framework has no closed-form '+measure+' for this model at these inputs, so '
                                        'this difference is recorded as a size and not judged.'),**evidence))
            continue
        difference=framework-reference
        size=abs(difference)/abs(reference) if reference else abs(difference)
        band,_=band_for(size,MATERIALITY_BANDS if reference else MATERIALITY_ABSOLUTE_BANDS)
        evidence.update(closed_form=reference,difference=difference,materiality_band=band,
                        **({'basis':'absolute'} if not reference else {}))
        if not judged:
            tests.append(result(measure+'_central','sensitivity','passed' if math.isfinite(framework) else 'failed',
                                expected,framework,
                                reason=f"Closed form {reference:.10g} against the framework's {framework:.10g}."
                                       if math.isfinite(framework) else 'The difference is not a finite number.',
                                note='The closed form is the continuous limit of this model, recorded for scale; the band '
                                     'is a description of size, not a verdict',**evidence))
            continue
        # Two different claims, and the reader is told which one was earned.
        # Inside the policy band the derivative is verified to the policy.
        # Inside only the step's own uncertainty it agreed as closely as the
        # step can resolve - true, and weaker - which is the honest outcome
        # wherever the step is coarse by construction, as a whole-day theta is.
        allowed=max(GREEK_POLICY['relative']*abs(reference),GREEK_POLICY['absolute'])
        within=abs(difference)<=allowed
        ok=math.isfinite(framework) and abs(difference)<=allowed+uncertainty
        evidence['agreement']=('within the policy band' if within else
                               "within the finite difference's own resolution" if ok else 'beyond both')
        if ok and within: reason=''
        elif ok:
            reason=(f'Agrees to {abs(difference):.3g}, inside this difference\'s own uncertainty of '
                    f'{uncertainty:.3g} though not inside the policy band of {allowed:.3g}. The step this measure '
                    'can be taken over does not resolve it more finely, so that is the whole of the claim.')
        else:
            reason=(f"The framework's own {measure} is {framework:.10g} against a closed form of {reference:.10g}: "
                    f'a difference of {abs(difference):.3g}, beyond the policy '
                    f"(relative {GREEK_POLICY['relative']:g}, absolute {GREEK_POLICY['absolute']:g}) widened by the "
                    f"finite difference's own uncertainty of {uncertainty:.3g}")
        tests.append(result(measure+'_central','sensitivity','passed' if ok else 'failed',expected,framework,
                            reason=reason,policy=GREEK_POLICY,**evidence))


def measure_tests(adapter, p, mapped, workbook_values, base, exact, timeout=240, elsewhere=None, quoted_apart=None, factor=1.0,
                  priced=None):
    """Every mapped output beside the value is tested or said to be untested.

    A measure the framework defines (MEASURES) is a central finite difference
    of the framework's own pricer, taken at two step sizes and extrapolated;
    the two estimates' disagreement is its own uncertainty, which is allowed
    for beside the sensitivity policy. The workbook's figure must match one
    of the measure's standard quotations. On a lattice or grid a measure the
    workbook takes from its nodes differs from a bump of the price by
    construction, so there the difference is recorded, not judged.
    `elsewhere` says why the workbook's figure is not the same trade's.
    `quoted_apart` says how the workbook's output is quoted otherwise than
    the framework's: a match is still evidence, a difference is not judged.
    Where the output is quoted by a factor of the framework's (`factor`: -1
    from the other side, 0.001 in thousands), the workbook's measure may be
    quoted either way, and matching either is a match.
    `priced` carries {measure: four priced trials} already computed in the
    run's own batch; a measure absent from it is priced here.
    """
    tests,jobs=[],[]
    for measure,cell in (mapped or {}).items():
        if measure=='value': continue
        where=f"{cell.get('sheet')}!{cell.get('cell')}"
        definition=MEASURES.get(measure)
        expected=f"The workbook's {measure} ({where}) agrees with the framework's"
        def untested(reason):
            tests.append(result('workbook_'+measure,'sensitivity','unassessed',expected,workbook_values.get(measure),
                                reason=f"{measure} is mapped at {where}, but {reason}; it is not validated",cell=where))
        away=elsewhere.get(measure) if isinstance(elsewhere,dict) else elsewhere
        if away: untested(away); continue
        # What the model cannot form is said before what the workbook did with
        # it: a measure this model has no derivative for was never going to be
        # compared, whatever the workbook's cell holds.
        plan=_measure_plan(p,measure,definition)
        if plan[0]=='no': untested(plan[1]); continue
        error=(workbook_values.get('errors') or {}).get(measure)
        if error:
            tests.append(result('workbook_'+measure,'sensitivity','failed',expected,None,
                                reason=f"The workbook's {measure} at {where} does not calculate: {error}",cell=where))
            continue
        if not _number(workbook_values.get(measure)): untested('the workbook was not recalculated, so it was not compared'); continue
        _,name,h,trials=plan
        jobs.append({'measure':measure,'where':where,'input':name,'definition':definition,'step':h,'trials':trials})
    if not jobs: return tests
    outstanding=[job for job in jobs if not (priced or {}).get(job['measure'])]
    fresh=iter(price_many([{'adapter':adapter,'inputs':trial} for job in outstanding for trial in job['trials']],timeout=timeout)
               if outstanding else ())
    for job in jobs:
        measure,where,name,definition,h=job['measure'],job['where'],job['input'],job['definition'],job['step']
        values=(priced or {}).get(measure) or [next(fresh) for _ in job['trials']]
        expected=f"The workbook's {measure} ({where}) agrees with the framework's"
        failed=next((v for v in values if 'error' in v),None)
        if failed:
            tests.append(result('workbook_'+measure,'sensitivity','blocked',expected,
                                reason='The bumped valuations did not price: '+str(failed['error']),cell=where))
            continue
        framework,uncertainty=_extrapolated(values,job,base['value'])
        got=workbook_values[measure]
        scales={label:(1/_days_in_year(p) if scale=='day' else scale) for label,scale in definition['quotations'].items()}
        converted_label={}
        if factor not in (None,1,1.0):
            for label,scale in list(scales.items()):
                # A separate name: reusing `name` here would overwrite the
                # bumped input, which the evidence reports and the report's
                # sensitivity profile reads.
                converted=f'{label}, as the output is quoted (times {factor:g})'
                scales[converted]=scale*factor; converted_label[converted]=factor
        quoted={label:framework*scale for label,scale in scales.items()}
        def agrees(label):
            # A quotation scaled like the output is held on the framework's own
            # scale, so thousands do not loosen the policy a thousandfold.
            f=converted_label.get(label,1.0)
            slack=uncertainty*abs(scales[label]/f)
            return abs(got/f-quoted[label]/f)<=max(MEASURE_POLICY['relative']*abs(quoted[label]/f),MEASURE_POLICY['absolute'])+slack
        matched=[label for label in quoted if agrees(label)]
        nearest=min(quoted,key=lambda label: abs(got-quoted[label]))
        size=abs(got-quoted[nearest])/abs(quoted[nearest]) if quoted[nearest] else abs(got-quoted[nearest])
        evidence=dict(cell=where,input=name,bump=h if not isinstance(h,tuple) else h[0],framework_per_unit=framework,
                      finite_difference_uncertainty=uncertainty,quotations=quoted,
                      materiality_band=band_for(size,MATERIALITY_BANDS)[0],policy=MEASURE_POLICY)
        if not exact:
            tests.append(result('workbook_'+measure,'sensitivity','unassessed',expected,got,
                                reason=(f"Closest quotation {nearest}: {quoted[nearest]:.6g} against the workbook's {got:.6g}. "
                                        'On a lattice or grid a measure taken from the nodes differs from a bump of the price by '
                                        'construction; the difference is recorded, not judged.'),**evidence))
        elif matched:
            tests.append(result('workbook_'+measure,'sensitivity','passed',expected,got,
                                reason=f"Matches the framework's {measure} quoted {' and '.join(matched)} ({quoted[matched[0]]:.10g}).",
                                quotation=matched[0],**evidence))
        elif quoted_apart:
            tests.append(result('workbook_'+measure,'sensitivity','unassessed',expected,got,
                                reason=(f"The workbook gives {got:.10g}; the framework's {measure} is "
                                        + '; '.join(f'{v:.10g} {label}' for label,v in quoted.items())
                                        + f". Not judged: {quoted_apart}, so the difference may be one of quotation."),
                                **evidence))
        else:
            tests.append(result('workbook_'+measure,'sensitivity','failed',expected,got,
                                reason=(f"The workbook gives {got:.10g}; the framework's {measure} is "
                                        + '; '.join(f'{v:.10g} {label}' for label,v in quoted.items())
                                        + '. None agrees within the sensitivity policy and the finite difference\'s own uncertainty.'),
                                **evidence))
    return tests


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
    # Each cell with what it holds ("Call"), as any mapped cell is recorded, so
    # a scenario writes the other choice in the workbook's own spelling.
    held = next((r['values'] for r in table['rows'] if r['row'] == representative['row']), {})
    provenance = {**spec.get('provenance', {}),
                  **{p: {**cell, 'status': 'supplied', 'case': representative['label'],
                         **({'value': held[p]} if p in held else {})} for p, cell in cells.items()}}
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


def _case_tests(adapter, plan, read_workbook_cases, timeout, factor=1.0, quoted_apart=None, contradicted=None):
    """Each case priced and held against the workbook's declared and computed
    values, on the workbook's quotation (`factor`); where its output is quoted
    in a way no number converts (`quoted_apart`), priced and not compared.
    `contradicted` says the workbook's figures are on the framework's own
    quotation though another is stated: compared so, and noted."""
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
        # The case's own inputs travel with its test, so the audit workbook can
        # rebuild each case's value in Excel rather than only quote it.
        test_id, evidence = f"case_row_{case['row']}", {'case': case['label'], 'inputs': case.get('inputs') or {}}
        if case['issues']:
            tests.append(result(test_id, 'case_table', 'blocked', CASE_EXPECTATION, reason='; '.join(case['issues']), **evidence))
            continue
        output = priced[case['row']]
        if 'error' in output:
            tests.append(result(test_id, 'case_table', 'failed', CASE_EXPECTATION, reason=output['error'], **evidence))
            continue
        value, problems, compared = output['value'], [], 0
        if quoted_apart:
            evidence.update(declared=case['declared'], **({'workbook': workbook[case['row']]} if case['row'] in workbook else {}))
            tests.append(result(test_id, 'case_table', 'unassessed', CASE_EXPECTATION, value,
                                reason=f'Priced, not compared: {quoted_apart}', policy=POLICY, **evidence))
            continue
        # The framework's value on the workbook's quotation: the other side, or in thousands.
        quoted = value * factor
        if factor != 1: evidence.update(quotation_factor=factor, framework_as_quoted=quoted)
        if contradicted: evidence['note'] = contradicted
        if case['declared'] is not None:
            compared += 1
            tolerance, difference = declared_tolerance(case['declared']), quoted - case['declared']
            size = abs(difference) / abs(case['declared']) if case['declared'] else abs(difference)
            evidence.update(declared=case['declared'], declared_difference=difference, declared_tolerance=tolerance,
                            declared_band=band_for(size, MATERIALITY_BANDS)[0])
            if abs(difference) > tolerance:
                problems.append(f"differs from the declared {case['declared']:g} by {difference:.3g}, beyond the "
                                f"{tolerance:.1g} its stated precision allows")
        if case['row'] in workbook:
            compared += 1
            # On the framework's own scale: the same policy whatever the workbook's.
            difference = value - workbook[case['row']] / factor
            evidence.update(workbook=workbook[case['row']], workbook_difference=difference)
            if not math.isclose(*_on_framework_scale(workbook[case['row']], value, factor), abs_tol=POLICY['absolute'], rel_tol=POLICY['relative']):
                problems.append(f"differs from the workbook's own computed value {workbook[case['row']]:g} by {difference:.3g}"
                                + (f" on the framework's own quotation (the workbook's figure divided by {factor:g})" if factor != 1 else ''))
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


UNSTATED = ('inferred', 'assumed')
STATUS_WORDS = {'inferred': 'read from the workbook', 'assumed': 'neutral default', 'derived': 'worked out from mapped cells'}
SOURCE_WORDS = {'formula': 'read from a formula', 'text': 'read from a label or note', 'value': 'read from a stored value'}


def source_kind(entry, formula_cells=(), text_cells=()):
    """What kind of cell a convention was read from: a formula, a label or
    note, or a stored value. None when the reading names no cell."""
    key=(entry.get('sheet'),entry.get('cell'))
    if not all(key): return None
    if key in formula_cells: return 'formula'
    if key in text_cells: return 'text'
    return 'value'


def submission_cells(submission):
    """(formula cells, text cells) of a submission, for saying where a reading came from."""
    formulas={(f.get('sheet'),f.get('cell')) for f in submission.get('formulas') or []}
    text={(c.get('sheet'),c.get('cell')) for c in (submission.get('workbook_evidence') or {}).get('cells') or []
          if isinstance(c.get('value'),str)}
    return formulas,text


def unstated_conventions_test(spec, cells=((), ())):
    """One test naming every convention no workbook cell holds, or None.

    Never a failure and never a blocker: the valuation runs on them. It is
    `unassessed` because nobody has confirmed them, and a convention the
    workbook does not actually share shows up as a difference in the workbook
    recalculation, which is what tests it.
    """
    entries=[a for a in spec.get('assumptions') or [] if a.get('status') in UNSTATED]
    if not entries: return None
    read=sum(1 for a in entries if a['status']=='inferred'); defaulted=len(entries)-read
    parts=([f'{read} read from the workbook by the identification agent'] if read else []) + \
          ([f'{defaulted} set to the neutral convention because the workbook is silent'] if defaulted else [])
    def words(a):
        kind=source_kind(a,*cells) if a['status']=='inferred' else None
        return SOURCE_WORDS.get(kind) if kind else STATUS_WORDS[a['status']]
    return result('unstated_conventions','static','unassessed','Every convention the valuation depends on is held in a workbook cell',
                  [f"{a['path']} = {a['value']!r} ({words(a)}{' ' + a['sheet'] + '!' + a['cell'] if a.get('sheet') and a.get('cell') else ''}): {a['reason']}"
                   for a in entries],
                  reason=f"{len(entries)} convention(s) are not held in a workbook cell: {' and '.join(parts)}. The valuation ran on them; "
                         'confirm each. One the workbook does not share shows as a difference in the workbook recalculation.',
                  conventions=entries)


OUTPUT_QUOTATION=('unit','quotation_basis','sign_convention')
# The rates an adapter takes as continuously compounded.
CONTINUOUS_RATES=('risk_free_rate','domestic_rate','foreign_rate')
# A number a convention fixes at one value (FIXED_NUMBERS) has no listed
# alternative; this is the other value it is tried at.
ALTERNATIVE_NUMBER={'gearing':1.1,'spread':0.001,'dividend_yield':0.01}


def _listed(items):
    items=[str(i) for i in items]
    return items[0] if len(items)==1 else ', '.join(items[:-1])+' and '+items[-1] if items else ''


def convention_alternatives(adapter, p, path):
    """Each other value a convention the valuation ran on could have taken,
    as (label, the inputs the pricer would then have seen). Empty when the
    framework knows no other value of it, or the inputs do not hold it."""
    from workbook_conventions import BOOLEAN_LEAVES, CONVENTION_LEAVES, FIXED_NUMBERS, SCALAR_CHOICES, SCALAR_CONVENTIONS
    from workbook_specification import get_path, set_path
    leaf=path.rsplit('.',1)[-1]
    try: held=get_path(p,path)
    except (KeyError,IndexError,TypeError): return []
    def trial(value):
        changed=copy.deepcopy(p); set_path(changed,path,value); return changed
    if path=='rate_compounding':
        # The rate the workbook holds, read as compounded otherwise: its
        # continuous equivalent is what the pricer would have been given.
        rates=[k for k in ADAPTERS.get(adapter,{}).get('required',()) if k in CONTINUOUS_RATES and _number(p.get(k))]
        if held!='continuous' or not rates: return []
        out=[]
        for label,convert in (('annually',lambda r: math.log1p(r)),('semi-annually',lambda r: 2*math.log1p(r/2))):
            changed=copy.deepcopy(p)
            try:
                for k in rates: changed[k]=convert(p[k])
            except ValueError: continue
            out.append((f"{' and '.join(rates)} compounded {label}",changed))
        return out
    if leaf in BOOLEAN_LEAVES and isinstance(held,bool): return [(str(not held).lower(),trial(not held))]
    if leaf in FIXED_NUMBERS and _number(held):
        others=[x for x in FIXED_NUMBERS[leaf] if x!=held] or [ALTERNATIVE_NUMBER.get(leaf)]
        return [(f'{leaf} {x:g}',trial(x)) for x in others if x is not None]
    choices=SCALAR_CHOICES.get(leaf) if path in SCALAR_CONVENTIONS else CONVENTION_LEAVES.get(leaf)
    return [(str(c),trial(c)) for c in choices or () if c!=held]


def confirm_conventions(adapter, p, tests, outputs, timeout=240, measure=None, time_left=None):
    """Settle what the unstated_conventions test can, in place.

    A convention no cell holds is confirmed when the workbook's own value
    agreed with the framework's - the native recalculation of this run, or,
    where this run could not recalculate it, the rebuild of the same reading
    - and every other value the convention could have taken was priced and
    would have moved the framework's value beyond twice the numerical policy:
    the agreement then rules each of them out. The output's quotation is
    confirmed by this run's recalculation alone, which compares the two on the
    stated quotation (`measure`), and only where the value is not zero: a
    scaled or sign-flipped quotation would then not have agreed. A convention
    the framework prices no other way, one whose alternatives give the same
    figure here or do not price, stays for the reviewer, with the reason.
    """
    from workbook_conventions import equivalents, measure_spelling
    from workbook_specification import position_sides
    index=next((i for i,t in enumerate(tests) if t['id']=='unstated_conventions'),None)
    if index is None: return
    by_id={t['id']:t for t in tests}
    value=(outputs.get('base') or {}).get('value')
    if not _number(value): return
    tolerance=2*max(POLICY['absolute'],POLICY['relative']*abs(value))
    recalculation=(by_id.get('workbook_recalculation') or {}).get('status')
    recalculated=recalculation=='passed'
    # The rebuild stands in only where this run could not recalculate the
    # workbook, never where it did and disagreed, and only for the value this
    # run priced: the same reading, the same figure.
    rebuild=by_id.get('reading_rebuild') or {}
    copied=(rebuild.get('evidence') or {}).get('copy_value')
    rebuilt=(rebuild.get('status')=='passed' and recalculation!='failed' and _number(copied)
             and abs(copied-value)<=tolerance)
    if not (recalculated or rebuilt): return
    if time_left is not None and time_left()<20:
        tests[index]['evidence']['confirmation']={'by':None,'confirmed':[],'why':{},'open':{},
                                                   'not_attempted':'too little of the job\'s time was left to price the alternatives'}
        tests[index]['reason']=str(tests[index].get('reason') or '')+(' The workbook\'s value agreed, but too little of the job\'s time '
                                                                         'was left to price the alternatives that would confirm them.')
        return
    test=tests[index]
    entries=test['evidence'].get('conventions') or []
    agreed=('the workbook\'s own recalculation' if recalculated else 'the rebuild of this reading')
    same=equivalents(adapter)
    stated=measure or {}
    verdicts,jobs={},[]
    for n,entry in enumerate(entries):
        path=entry['path']
        field=path.split('.',1)[1] if path.startswith('output.') else path
        if field in OUTPUT_QUOTATION or path.startswith('output.'):
            spelled=measure_spelling(field,entry.get('value'),stated.get('currency')) if isinstance(entry.get('value'),str) else None
            spelled=(same.get(field) or {}).get(spelled,spelled)
            # A swap's position text ("Pay fixed / Receive floating") is its sign: the legs take their direction from it.
            if spelled is None and field=='sign_convention' and family_of(adapter)=='interest_rate_swap' and position_sides(entry.get('value')):
                spelled=stated.get(field)
            if not recalculated:
                verdicts[n]=(False,"the workbook's output was not compared with the framework's on the same quotation")
            elif spelled is None or spelled!=stated.get(field):
                verdicts[n]=(False,f"the framework does not read '{entry.get('value')}' as the quotation the comparison used")
            elif abs(value)<=tolerance:
                verdicts[n]=(False,'the value is zero here, so every quotation gives the same figure')
            else:
                verdicts[n]=(True,"the workbook's figure equals the framework's on this quotation, so a scaled or sign-flipped "
                                  'quotation would not have agreed')
            continue
        trials=convention_alternatives(adapter,p,path)
        if not trials: verdicts[n]=(False,'the framework prices no other value of it, so the agreement cannot single it out'); continue
        jobs.append((n,trials))
    budget=timeout if time_left is None else max(10,min(timeout,time_left()-10))
    priced=iter(price_many([{'adapter':adapter,'inputs':t} for _,trials in jobs for _,t in trials],timeout=budget) if jobs else [])
    for n,trials in jobs:
        same_value,moved,unpriced=[],[],[]
        for label,_ in trials:
            got=next(priced)
            if 'error' in got or not _number(got.get('value')): unpriced.append(label); continue
            (same_value if abs(got['value']-value)<=tolerance else moved).append(label)
        if same_value:
            verdicts[n]=(False,f"{_listed(same_value)} would give the same value here, so the agreement does not tell them apart")
        elif unpriced:
            verdicts[n]=(False,f"{_listed(unpriced)} could not be priced here, so the agreement does not rule "
                               f"{'it' if len(unpriced)==1 else 'them'} out")
        else:
            verdicts[n]=(True,f"{_listed(moved)} would {'each ' if len(moved)>1 else ''}have moved the value beyond the policy")
    confirmed=[n for n,(ok,_) in verdicts.items() if ok]
    left=[n for n in range(len(entries)) if n not in confirmed]
    test['evidence']['confirmation']={'by':'workbook_recalculation' if recalculated else 'reading_rebuild',
                                      'confirmed':[entries[n]['path'] for n in confirmed],
                                      'why':{entries[n]['path']:verdicts[n][1] for n in confirmed},
                                      'open':{entries[n]['path']:verdicts[n][1] for n in left}}
    head=str(test.get('reason') or '').split('. The valuation ran on them')[0]
    if not left:
        test['status']='passed'
        test['reason']=(f"{head}. Each is confirmed by {agreed}: the workbook's value agrees with the framework's, and none of the "
                        "alternatives tried for any of them would have.")
    else:
        test['reason']=(f"{head}. The valuation ran on them. "
                        + (f"{len(confirmed)} {'is' if len(confirmed)==1 else 'are'} confirmed by {agreed}; confirm the other {len(left)}: "
                           if confirmed else
                           "The workbook's value agrees with the framework's, but that confirms none of them; confirm each: ")
                        + '; '.join(f"{entries[n]['path']} ({verdicts[n][1]})" for n in left)+'.')


def reading_rebuild_test(submission, reviewed_by=None):
    """Did a copy of the workbook, built by the framework from this reading,
    reproduce the workbook? None when no check applied (`reading_check`).

    Passed when it did; failed when the reading was validated although it did
    not - under whose name is said; unassessed when the check could not run.
    """
    check=submission.get('reading_check') or {}
    state=check.get('state')
    if not state or state=='not_checkable': return None
    expected="A copy built by the framework from the reading reproduces the workbook's output in Excel"
    choice=submission.get('reading_choice') or {}
    chosen=f" The reading was chosen by {choice['by']}: {choice['label']}." if choice.get('by') else ''
    if check.get('inspected_at')!=submission.get('inspected_at'):
        return result('reading_rebuild','static','unassessed',expected,reason='The last check was of an earlier reading of this workbook')
    figures={k:check.get(k) for k in ('copy_value','workbook_value','quantlib_value','difference','band','quotation_factor')
             if k!='quotation_factor' or check.get(k) is not None}
    quoted=(f" The workbook quotes its output as the framework's value times {check['quotation_factor']:g}, and the two were compared so."
            if _number(check.get('quotation_factor')) else
            f" The workbook's figure is the framework's value as the framework quotes it, not times {check['quotation_contradicted']:g} "
            'as the quotation stated for it would make it; the validation reports that once.'
            if _number(check.get('quotation_contradicted')) else '')
    p=check.get('perturbation') or {}
    if state=='confirmed':
        pf=p.get('quotation_factor') if _number(p.get('quotation_factor')) else 1
        after=(f" After '{p['label']}' in both, they agree again ({p.get('copy_value')*pf if _number(p.get('copy_value')) else p.get('copy_value')!r} and {p.get('workbook_value')!r})."
               if p.get('state')=='matches' else
               f" The perturbation was not run: {p.get('reason')}." if p.get('reason') else '')
        return result('reading_rebuild','static','passed',expected,check.get('copy_value'),
                      reason=f"The framework's copy gives {check.get('copy_value')!r}; the workbook recalculates to "
                             f"{check.get('workbook_value')!r} (difference {check.get('difference')!r}).{quoted}{after}{chosen}",
                      perturbation=p or None,**figures)
    if state in ('differs','incomplete'):
        who=f"validated under {reviewed_by}'s name" if reviewed_by else 'validated'
        what=(f"the framework's copy gives {check.get('copy_value')!r} where the workbook recalculates to "
              f"{check.get('workbook_value')!r} (difference {check.get('difference')!r})"
              if state=='differs' and check.get('copy_value') is not None and check.get('workbook_value') is not None else
              f"after '{p.get('label')}' the copy gives {p.get('copy_value')!r} and the workbook {p.get('workbook_value')!r}"
              if state=='differs' else
              'the reading could not be priced: '+'; '.join(check.get('issues') or ['inputs are incomplete']))
        return result('reading_rebuild','static','failed',expected,check.get('copy_value'),
                      reason=f"The reading did not reproduce the workbook - {what} - and was {who} regardless.{chosen}",
                      alternatives=[{k:a.get(k) for k in ('label','state','difference')} for a in check.get('alternatives') or []],
                      **figures)
    return result('reading_rebuild','static','unassessed',expected,
                  reason=f"The reading check did not run to a result ({state}): {check.get('reason') or 'no reason recorded'}")


def _same(a, b):
    if isinstance(a,list) and isinstance(b,list): return len(a)==len(b) and all(_same(x,y) for x,y in zip(a,b))
    if isinstance(a,bool) or isinstance(b,bool): return a is b
    if isinstance(a,(int,float)) and isinstance(b,(int,float)): return math.isclose(a,b,rel_tol=1e-9,abs_tol=1e-12)
    return a==b


def saved_inputs(spec):
    """Inputs read from formula cells, as {path: provenance}: values the file
    saved, which only a native recalculation can confirm."""
    return {path:source for path,source in (spec.get('provenance') or {}).items()
            if source.get('basis')=='saved' and source.get('sheet')}


def derived_inputs_test(spec, ranges=None, note=None):
    """Are the formula-driven inputs the valuation was priced from what the
    workbook's formulas give when Excel recalculates them? None when no input
    was read from a formula cell.

    `ranges` is what the Excel worker read back ({path: matrix}); without it
    the saved values stand unconfirmed and the test says so.
    """
    saved=saved_inputs(spec)
    if not saved: return None
    expected='Inputs read from formula cells equal what a native Excel recalculation gives'
    where=[f"{path} from {s['sheet']}!{s.get('range') or s.get('cell')}" for path,s in saved.items()]
    if not ranges:
        return result('derived_inputs','implementation','unassessed',expected,where,
                      reason=f"{len(saved)} input(s) are computed by the workbook's own formulas and were read as the file saved them. "
                             + (note or 'No native recalculation confirmed them.'),inputs=sorted(saved))
    stale,unread=[],[]
    for path,source in saved.items():
        read=ranges.get(path)
        if not isinstance(read,list): unread.append(path); continue
        try:
            current=decode_value(path,read) if ('.' in path or '[' in path) else read[0][0]
        except (ValueError,TypeError,IndexError) as exc:
            stale.append(f'{path}: recalculated range is not readable ({exc})'); continue
        # A cell held in percent is compared as the cell holds it.
        held=source.get('stored_value',source.get('value'))
        if not _same(current,held):
            stale.append(f"{path} ({source['sheet']}!{source.get('range') or source.get('cell')}): the file saved "
                         f"{_brief(held)}, Excel recalculates {_brief(current)}")
    if stale:
        return result('derived_inputs','implementation','failed',expected,stale,
                      reason='The values saved in the file are not what its formulas give: '+'; '.join(stale[:5])
                             +'. The valuation was priced from the saved values; recalculate and save the workbook in Excel, then upload that copy.',
                      inputs=sorted(saved))
    if unread:
        return result('derived_inputs','implementation','unassessed',expected,where,
                      reason=f"{len(unread)} of {len(saved)} formula-driven input(s) could not be read back from Excel: {', '.join(unread[:5])}",
                      inputs=sorted(saved))
    return result('derived_inputs','implementation','passed',expected,where,
                  reason=f"{len(saved)} input(s) computed by the workbook's own formulas; each equals the native Excel recalculation",
                  inputs=sorted(saved),method='Read back from the recalculated disposable copy; nothing written to these cells')


def _brief(value):
    if isinstance(value,list): return f'{len(value)} values ({value[0]!r} .. {value[-1]!r})' if value else 'no values'
    return repr(value)


def workbook_scenario_limit():
    try: return max(0, int(os.environ.get('QM_WORKBOOK_SCENARIOS', WORKBOOK_SCENARIO_LIMIT)))
    except ValueError: return WORKBOOK_SCENARIO_LIMIT


def run_validation(submission, *, execute_excel=None, reviewed_by=None, timeout=240, case_plan=None,
                   read_workbook_cases=None, excel_writable=None, workbook_scenarios=False, time_left=None,
                   live_market=None):
    """`excel_writable` is the set of structured paths whose cells a scenario
    may overwrite; None means every mapped one (a workbook laid out in the
    pricer's own fields). A scenario that would have to write over a formula
    is reported as not applicable rather than run against the wrong cells.

    `workbook_scenarios` says `execute_excel` writes only what a scenario
    changes and raises NotWritable for what it cannot write faithfully; the
    workbook is then recalculated under the framework's scenarios too.

    `live_market` is `live_market.prepare`'s plan, given only when a reviewer
    named the live series: the trade is valued on the live market too, and the
    validation keeps what was used as `live_market`. Without it nothing of
    the live market is added."""
    def unrun(validation):
        # No valuation ran on the workbook's own inputs, so none ran on the live market.
        if live_market:
            tests.append(result('live_market_inputs','live_market','not_applicable',"Live market inputs for the trade",
                                reason="Not valued on the live market: no valuation ran on the workbook's own inputs"))
            validation=summary(tests,{},{})
            validation['live_market']=_live_market_record(live_market,{},tests)
        return validation
    if case_plan: submission = case_plan['submission']
    spec=submission['specification']; adapter=spec.get('adapter'); p=spec['inputs']
    family=family_of(adapter)
    tests=[]
    tests.append(result('workbook_structure','static','failed' if submission.get('blocked') else 'passed',
                        'Supported deterministic formulas and no unsafe workbook features',submission.get('blocked',[]),
                        workbook_sha256=submission['workbook_sha256']))
    gaps=list(dict.fromkeys(list(spec.get('completion_issues') or [])+validate_inputs(adapter,p)))
    tests.append(result('input_completeness','static','failed' if gaps else 'passed','Complete typed pricing inputs',gaps,
                        source_paths=list(spec.get('provenance',{}))))
    evidence=(submission.get('inference') or {}).get('decision',{}).get('evidence',[])
    if submission.get('macro_project'):
        # Not failed and not blocked: nothing here executed it, and nothing
        # here assessed it. The reviewer reads it in the findings table.
        tests.append(result('vba_project','static','unassessed','No executable content influences the valuation',
                            f"VBA project present ({submission['macro_project']['bytes']:,} bytes); never executed",
                            reason='Macros are force-disabled in every Excel recalculation; the VBA project itself is not assessed',
                            part=submission['macro_project'].get('part')))
    custom=submission.get('custom_xml')
    if custom:
        # Described, not blocked: a custom XML part cannot compute and no
        # formula can read it. What is not recognised is said, not passed.
        unknown=[p for p in custom.get('parts') or [] if not p.get('recognised')]
        clean=not unknown and not custom.get('xml_maps')
        reason=('Office/SharePoint document metadata only; nothing in it can compute or feed a cell' if clean else
                '; '.join(([f"Not recognised as Office or SharePoint metadata: "
                            + ', '.join(f"{p['part']} (<{p.get('root') or '?'}> {p.get('namespace') or 'no namespace'})" for p in unknown)]
                           if unknown else [])
                          + (['The workbook maps cells to an XML schema; the mapped cells hold the values saved in the file '
                              'and nothing here re-imports them'] if custom.get('xml_maps') else [])))
        tests.append(result('custom_xml','static','passed' if clean else 'unassessed',
                            'Package metadata only: nothing that computes or feeds a cell',
                            [f"{p['part']}: {p['kind']}" for p in custom.get('parts') or []] or ['customXml folder with no item parts'],
                            reason=reason))
    scope=submission.get('unsupported_scope') or {}
    if scope.get('scoped'):
        aside=scope.get('set_aside') or []
        names=sorted({f for c in aside for f in c.get('functions') or []}) or ['an unsupported reference']
        reason=(f"{len(aside)} cell(s) call {', '.join(names)}, which the framework cannot evaluate with macros disabled; "
                'no mapped valuation output reads them, so they are outside this validation')
        if scope.get('unvalidated'):
            reason+='. Not validated: '+'; '.join(f"{u['measure']} at {u['cell']} ({u['reason']})" for u in scope['unvalidated'])
        tests.append(result('unevaluable_cells','static','unassessed' if scope.get('unvalidated') else 'passed',
                            'No mapped output reads a cell the framework cannot evaluate',[c['text'] for c in aside],
                            reason=reason,unvalidated_outputs=scope.get('unvalidated') or []))
    tests.append(result('model_identity','static','passed' if submission.get('identity_basis')=='established' else 'unassessed',
                        'Calculation evidence supports the selected model',submission.get('inferred_model_name'),
                        source_cells=evidence))
    unstated=unstated_conventions_test(spec,submission_cells(submission))
    if unstated: tests.append(unstated)
    rebuild=reading_rebuild_test(submission,reviewed_by)
    if rebuild: tests.append(rebuild)
    can_run=not gaps and not submission.get('blocked') and not submission.get('ambiguous_inputs')
    if submission.get('identity_basis') != 'established' and not reviewed_by: can_run=False
    if not can_run:
        reason='; '.join(gaps or submission.get('pricing_blockers') or ['Model identity requires review'])
        for test_id in FAMILY_NUMERICAL_TESTS.get(family,NUMERICAL_TESTS):
            tests.append(result(test_id,catalogue_category(family,test_id),'blocked',
                                'Required model inputs and execution prerequisites',reason=reason))
        unconfirmed=derived_inputs_test(spec,note='The numerical tests did not run, so no native recalculation confirmed them.')
        if unconfirmed: tests.append(unconfirmed)
        return unrun(summary(tests,{}, {}))
    if family not in PRICED_FAMILIES:
        # Fail closed: without registered pricing coverage no numerical test
        # can run, and the gap is one named finding rather than a wrong-branch
        # execution or a failed job.
        reason=f"No pricing implementation is registered for model family '{family}'"
        tests.append(result('scenario_coverage','static','blocked',
                            'A registered pricing and scenario catalogue for the model family',family,reason=reason))
        for test_id in FAMILY_NUMERICAL_TESTS.get(family,NUMERICAL_TESTS):
            tests.append(result(test_id,catalogue_category(family,test_id),'blocked',
                                'Registered pricing coverage for the model family',reason=reason))
        return unrun(summary(tests,{}, {}))
    scenarios={}
    def scenario(key, values): scenarios[key]=copy.deepcopy(values)
    scenario('base',p)
    recipe=ADAPTERS.get(adapter,{}).get('recipe')
    builder=SCENARIO_BUILDERS.get(family)
    if recipe: _recipe_scenarios(recipe,p,scenario)
    elif builder: builder(p, scenario)
    choice_keys=[] if recipe else _choice_scenarios(p,scenario,{digest(v) for v in scenarios.values()})
    if live_market:
        if live_market.get('state')=='ready': scenario('live_market',live_market['inputs'])
        else:
            # A feed that cannot say the live market blocks this test only, never as the environment.
            tests.append(result('live_market_inputs','live_market','blocked' if live_market.get('state')=='blocked' else 'not_applicable',
                                "Live market inputs for the trade, from the series the reviewer named",
                                reason=live_market.get('reason') or "The live market: not prepared",
                                snapshot_sha256=((live_market.get('record') or {}).get('snapshot') or {}).get('sha256')))
    # The sensitivity bumps ride in the scenarios' own batch: price_many spawns
    # a worker per call, so a second call would cost a whole interpreter and
    # QuantLib import for arithmetic the framework is already paying for. They
    # are appended, never added to `scenarios`, so the scenario inventory, the
    # workbook recalculation candidates and the coverage count are untouched.
    sensitivity_jobs,sensitivity_refused=bump_jobs(p)
    priced=price_many([{'adapter':adapter,'inputs':s} for s in scenarios.values()]
                      +[{'adapter':adapter,'inputs':t} for job in sensitivity_jobs for t in job['trials']],timeout=timeout)
    outputs=dict(zip(scenarios,priced))           # zip stops at the shorter: the bumps are not outputs
    bumped=iter(priced[len(scenarios):])
    sensitivity_priced={job['measure']:[next(bumped) for _ in job['trials']] for job in sensitivity_jobs}
    base=outputs['base']
    if 'error' in base:
        tests.append(result('base_valuation','numerical','failed','Finite model valuation',reason=base['error']))
    else:
        version=base.get('engine_version')
        tests.append(result('base_valuation','numerical','passed','Finite model valuation',base['value'],
                            engine=(f'QuantLib {version}' if base.get('engine','quantlib')=='quantlib' else f"{base['engine']} (QuantLib {version})")))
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
            if key in choice_keys:
                # The other branch of a choice the adapter does not price is not a fault of this one.
                tests.append(result(key,'numerical','not_applicable','A valuation of the other branch of the choice',
                                    reason='The framework does not price this branch: '+str(output['error'])[:300]))
            elif key!='base': tests.append(result(key,'live_market' if key=='live_market' else 'numerical','failed',
                                                  'Finite scenario valuation',reason=output['error']))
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
    quoted_apart,factor,contradicted=None,1.0,False
    if 'error' not in base:
        read_back,unconfirmed=None,'No native recalculation confirmed them.'
        quoted_apart,factor,converted,measure,apart=quotation_comparison(spec,base)
        if execute_excel and spec.get('outputs',{}).get('value'):
            # Recalculated either way: what the workbook computes is evidence
            # whatever its output's quotation - its formula-driven inputs, its
            # own scaling, and Greeks that match the framework's. Only the
            # comparisons of value against value wait for the quotations to agree.
            try:
                workbook=dict(execute_excel(p))
                read_back=workbook.pop('ranges',None)
                outputs['workbook']={**measure,**workbook,'origin':'workbook',**({'compared':False} if quoted_apart else {}),
                                     **({'quotation_factor':factor} if converted else {})}
                if quoted_apart:
                    tests.append(result('workbook_recalculation','implementation','blocked','Explicit aligned output currency, unit, basis and sign',
                                        actual=measure,workbook_value=workbook['value'],
                                        reason=(f"The workbook recalculates in Excel to {workbook['value']:.10g}, but the two values are quoted "
                                                'differently, so they were not compared. '+'; '.join(apart))))
                else:
                    # Compared on the framework's own scale, so a figure in thousands
                    # is held to the same policy as one in currency units.
                    recalculation=close_test('workbook_recalculation','implementation',*_on_framework_scale(workbook['value'],base['value'],factor),
                                             method='Native Excel CalculateFullRebuild; no cached fallback',
                                             **({'quotation_factor':factor,'workbook_value':workbook['value']} if converted else {}))
                    if converted: recalculation['reason']=converted+'; the two are compared on the framework\'s own quotation.'
                    from assessment import power_of_ten
                    scale=power_of_ten(recalculation['actual'],recalculation['expected']) if recalculation['status']=='failed' else None
                    if scale:
                        # Not a model difference: a unit read differently on one
                        # side. Neither value can be put to the trade, and the
                        # assessment withholds the report until it is settled.
                        recalculation['evidence']['scale_factor']=scale
                        recalculation['reason']=(f"The workbook recalculates to {workbook['value']:.10g}, the framework's value "
                                                 f"{base['value']:.10g} times {scale:g} exactly. An exact power of ten is a unit read "
                                                 "differently on one side (a notional in millions, a price per hundred), not a model "
                                                 "difference; neither value can be put to the trade until it is settled.")
                    tolerance=2*max(POLICY['absolute'],POLICY['relative']*abs(base['value']))
                    if (converted and recalculation['status']=='failed' and abs(base['value'])>tolerance
                            and math.isclose(workbook['value'],base['value'],abs_tol=POLICY['absolute'],rel_tol=POLICY['relative'])):
                        # The figure is the framework's own, unconverted: what
                        # disagrees is the stated quotation, not the model. One
                        # finding, not a failure under every scenario.
                        stated=converted.split('(',1)[1].split('):')[0]
                        quoted_apart=("the workbook's figure is the framework's value as the framework quotes it, which contradicts "
                                      f"the quotation stated for it ({stated})")
                        outputs['workbook']={**outputs['workbook'],'compared':False,'contradicted':stated}
                        outputs['workbook'].pop('quotation_factor',None)
                        contradicted=True
                        recalculation=result('workbook_recalculation','implementation','blocked','Explicit aligned output currency, unit, basis and sign',
                                             actual=measure,workbook_value=workbook['value'],contradicted=stated,
                                             reason=(f"The workbook recalculates in Excel to {workbook['value']:.10g}: the framework's value as the "
                                                     f"framework quotes it, not times {factor:g} as the quotation stated for it would make it "
                                                     f"({stated}). Settle how the output is quoted before the two are compared."))
                        factor=1.0
                    tests.append(recalculation)
                if 'live_market' in scenarios:
                    # Before the other scenarios, so the test the reviewer asked for gets Excel's time first.
                    tests.append(live_market_workbook_test(execute_excel,scenarios,outputs,tests,factor=factor,quoted_apart=quoted_apart,
                                                           saved=saved_inputs(spec),time_left=time_left))
                if 'notional_scaling' in scenarios:
                    scaled=[f'legs[{i}].notional' for i,_ in enumerate(p.get('legs') or [])]
                    expected_scaling='A notional held in a stored cell that a scenario can overwrite'
                    if excel_writable is not None and not all(path in excel_writable for path in scaled):
                        # The notional is not in a cell the framework can
                        # overwrite, so there is nothing faithful to write.
                        tests.append(result('workbook_notional_scaling','implementation','not_applicable',expected_scaling,
                                            reason='The notional is computed by a formula or translated on the way in; the workbook was not rewritten'))
                    else:
                        try:
                            changed=dict(execute_excel(scenarios['notional_scaling'])); changed.pop('ranges',None)
                            tests.append(close_test('workbook_notional_scaling','implementation',changed['value'],2*workbook['value'],method='Recalculate disposable workbook with doubled notionals'))
                        except NotWritable as exc:
                            tests.append(result('workbook_notional_scaling','implementation','not_applicable',expected_scaling,reason=str(exc)))
                        except ExcelUnavailable as exc:
                            tests.append(result('workbook_notional_scaling','implementation','blocked','Successful native recalculation',
                                                reason=f'Environment: {exc}',fault='environment'))
                        except Exception as exc:  # noqa: BLE001 - the workbook's own failure with doubled notionals is that test's finding
                            tests.append(result('workbook_notional_scaling','implementation','failed','The workbook recalculates with doubled notionals',
                                                reason=str(exc)[:500]))
                if workbook_scenarios:
                    tests.extend(workbook_scenario_tests(execute_excel,scenarios,outputs,first=choice_keys,limit=workbook_scenario_limit(),
                                                         saved=saved_inputs(spec),time_left=time_left,withheld=quoted_apart,
                                                         factor=factor if factor is not None else 1.0,
                                                         one_branch=_one_branch(submission,spec,scenarios,choice_keys)))
            except ExcelUnavailable as exc:
                # The environment broke, not the workbook: rerunnable, and
                # never allowed to masquerade as an implementation failure.
                tests.append(result('workbook_recalculation','implementation','blocked','Successful native recalculation',
                                    reason=f'Environment: {exc}'+(f'. Had it run, {quoted_apart}, so the values would not have been compared.'
                                                                   if quoted_apart else ''),fault='environment',
                                    **({'quoted_apart':quoted_apart} if quoted_apart else {})))
                unconfirmed=f'Excel was unavailable ({exc}), so no native recalculation confirmed them.'
            except Exception as exc:
                tests.append(result('workbook_recalculation','implementation','failed','Successful native recalculation',
                                    reason=str(exc)+(f'. Besides, {quoted_apart}.' if quoted_apart else ''),
                                    **({'quoted_apart':quoted_apart} if quoted_apart else {})))
                unconfirmed='The workbook recalculation failed, so nothing confirmed them.'
        else: tests.append(result('workbook_recalculation','implementation','blocked','Mapped numeric workbook valuation formula',reason='No recalculable mapped output'))
        # Where this run could not recalculate the workbook, the rebuild of the
        # same reading may already have shown its figure on the framework's own
        # quotation though another is stated: said here, and the case table
        # compared so, rather than at a factor the workbook does not use.
        check=submission.get('reading_check') or {}
        if (converted and 'workbook' not in outputs and _number(check.get('quotation_contradicted'))
                and check.get('inspected_at')==submission.get('inspected_at')):
            note=("When its reading was checked, the workbook's figure was the framework's value as the framework quotes it, "
                  f"not times {check['quotation_contradicted']:g} as the quotation stated for it would make it")
            contradicted,factor=True,1.0
            recalculation=next((t for t in tests if t['id']=='workbook_recalculation'),None)
            if recalculation:
                recalculation['reason']=(str(recalculation.get('reason') or '').rstrip('.')+'. '+note+'.').lstrip('. ')
                recalculation['evidence']['contradicted']=converted.split('(',1)[1].split('):')[0]
        derived=derived_inputs_test(spec,read_back,unconfirmed)
        if derived: tests.append(derived)
        if any(m!='value' for m in spec.get('outputs') or {}):
            engine_class=(SHAPES[next(o['shape'] for o in recipe['objects'] if o['id']==recipe['price']['engine'])].numerical_class
                          if recipe else None)
            exact=family in ('black_scholes','interest_rate_swap') or engine_class=='analytic'
            tests.extend(measure_tests(adapter,p,spec.get('outputs'),outputs.get('workbook') or {},base,exact,timeout=timeout,
                                       elsewhere=_elsewhere(case_plan,spec.get('outputs')),
                                       quoted_apart=quoted_apart,factor=factor if factor is not None else 1.0,
                                       priced=sensitivity_priced))
        # Outside that guard on purpose: a workbook with no sensitivity output
        # is exactly the case a reader cannot otherwise tell apart from one
        # whose sensitivities agreed.
        tests.append(sensitivity_coverage_test(spec,tests))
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
                # A rate set on the valuation date with no stored fixing is
                # projected, as a workbook pricing from its curve alone does.
                projected=[f"leg {i+1}, period paid {f['payment_date']}" for i,l in enumerate(independent['base']['legs'])
                           for f in l['cashflows'] if 'valuation-date' in str(f.get('index_source') or '')]
                if projected:
                    tests.append(result('valuation_date_fixing','static','unassessed','A stored fixing for a rate set on the valuation date',projected,
                                        reason=f"{len(projected)} coupon(s) fix on the valuation date and the workbook stores no fixing for it; "
                                               'the rate is projected from the curve. If that rate has already been published, supply it as a fixing.'))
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
                if 'par_rate' not in extra: tests.append(result('par_rate',catalogue_category(family,'par_rate'),'not_applicable',
                                                                'Live fixed/floating legs',reason='No nonzero fixed-leg annuity'))
            _curve_convexity(p,base,outputs,independent,tests)
        elif family=='binomial_tree':
            _tree_invariants(p,base,outputs,scenarios,tests)
            # Not judged: the lattice's value is American and discretised, so
            # a bump of it departs from any closed form by exactly the
            # discretisation step_convergence already measures.
            _framework_sensitivities(adapter,p,base,sensitivity_jobs,sensitivity_refused,sensitivity_priced,tests,
                                     judged=False)
        elif family=='black_scholes' and not recipe:
            _option_invariants(adapter,p,base,outputs,scenarios,tests)
            # The pricer here IS the closed form, so its own derivative is held
            # against the closed-form derivative rather than recorded as a size.
            _framework_sensitivities(adapter,p,base,sensitivity_jobs,sensitivity_refused,sensitivity_priced,tests)
        elif recipe:
            _recipe_invariants(recipe,p,base,outputs,scenarios,tests)
            _recipe_sensitivities(recipe,p,base,outputs,scenarios,tests)
    if case_plan:
        tests += _case_tests(adapter, case_plan, read_workbook_cases, timeout,
                             **({'contradicted':"The workbook's figures are on the framework's own quotation, not the one stated for them"}
                                if contradicted else {'factor':factor,'quoted_apart':quoted_apart}))
    confirm_conventions(adapter,p,tests,outputs,timeout=timeout,measure=spec.get('output_measure'),time_left=time_left)
    _close_live_market(live_market,tests,outputs)
    validation=summary(tests,outputs,scenarios)
    if live_market: validation['live_market']=_live_market_record(live_market,outputs,tests)
    return validation


def summary(tests,outputs,scenarios):
    for t in tests:
        # An open test always says why: a reviewer cannot act on a name.
        if t['status'] in ('failed','blocked','unassessed','not_calculated') and not str(t.get('reason') or '').strip():
            actual=t.get('actual')
            shown='; '.join(map(str,actual))[:400] if isinstance(actual,list) else str(actual)[:400]
            t['reason']=(f"Expected {t.get('expected')}; observed {shown}" if actual not in (None,'',[])
                         else f"Expected {t.get('expected')}; nothing was observed")
    counts=dict(Counter(t['status'] for t in tests))
    # 'uncalculated': complete, except cases at a limit of the model the
    # workbook could not calculate (its value cell held no number there).
    state=('failed' if counts.get('failed') else 'partial' if counts.get('blocked') or counts.get('unassessed')
           else 'uncalculated' if counts.get('not_calculated') else 'completed')
    return {'version':'model-validation.v1','state':state,'tests':tests,'counts':counts,'numerical_policy':POLICY,
            'outputs':outputs,'scenarios':{k:{'inputs':p,'sha256':digest(p)} for k,p in scenarios.items()},
            'approval_status':'Not approved; numerical consistency is not model governance approval'}
