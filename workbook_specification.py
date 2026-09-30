"""Typed, source-grounded workbook inputs. No model-generated values or code."""
from __future__ import annotations

import copy
import json
import math
import re
from datetime import date
from openpyxl.utils.cell import range_boundaries, get_column_letter

MISSING_TEXT = frozenset({'', 'not supplied', 'not available', 'missing', 'n/a', 'tbd', 'unknown'})
DAY_COUNTS = ('Actual365Fixed', 'Actual360', 'Thirty360BondBasis')
CALENDARS = ('NullCalendar', 'SouthAfrica', 'TARGET', 'UnitedKingdom', 'UnitedStatesSettlement')
CONVENTIONS = ('Following', 'ModifiedFollowing', 'Preceding', 'Unadjusted')
# Lattice-option vocabulary. A futures-style premium is margined daily and
# never discounted; an up-front premium is. The smoothing names the one the
# validated Murex implementation uses: Black-76 in place of the last step.
EXERCISE_STYLES = ('american', 'european')
PREMIUM_STYLES = ('futures_style', 'upfront')
SMOOTHINGS = ('none', 'black76_step_n_minus_1')
STEP_RANGE = (2, 5000)
# Rates and volatilities are decimals. A workbook storing 5 for 5% priced a
# nonsense 36.99 in a stress run, independently "confirmed" because both sides
# read the same wrong input - so a value past these bounds is refused, never
# rescaled. 100% a year for a rate and 500% for a volatility are well beyond
# any market this framework prices.
RATE_BOUND = 1.0
VOLATILITY_BOUND = 5.0


def percent_issue(value, bound):
    """Why `value` cannot be a decimal rate or volatility, or None."""
    if not numeric(value) or abs(value) <= bound: return None
    return f'{value:g} looks like a percentage; a decimal is required ({value / 100:g} for {value:g}%)'
# Stored as text in a workbook, matched without regard to case.
LOWERCASE_CHOICES = ('option_type', 'exercise_style', 'premium_style', 'terminal_smoothing')
CURVE_FIELDS = {'type', 'rate', 'day_count', 'interpolation', 'dates', 'discount_factors'}
LEG_FIELDS = {'type', 'payer', 'notional', 'schedule', 'day_count', 'calendar', 'payment_convention',
              'rate', 'index', 'index_type', 'tenor', 'fixing_days', 'fixings', 'spread', 'gearing',
              'index_convention', 'end_of_month'}


def missing(value):
    return value is None or isinstance(value, str) and value.strip().lower() in MISSING_TEXT


def numeric(value):
    return type(value) in (int, float) and math.isfinite(value)


def _swap_path(path):
    match = re.fullmatch(r'discount_curve\.([a-z_]+)', path)
    if match: return match[1] in CURVE_FIELDS
    match = re.fullmatch(r'legs\[([01])\]\.(?:forward_curve\.)?([a-z_]+)', path)
    if not match: return False
    return match[2] in (CURVE_FIELDS if '.forward_curve.' in path else LEG_FIELDS)


# Structured-mapping vocabulary by family. A family without an entry accepts
# no structured paths: its mappings are rejected with the reason recorded, not
# decoded through another family's field vocabulary.
STRUCTURED_PATHS = {'interest_rate_swap': _swap_path}


def structured_path_documentation():
    """The agent-facing description of the same vocabulary valid_path enforces."""
    curve = ','.join(sorted(CURVE_FIELDS))
    leg = ','.join(sorted(LEG_FIELDS))
    return (f"Supported paths: discount_curve.{{{curve}}}; legs[0] or legs[1] followed by .{{{leg}}}; "
            "and legs[n].forward_curve followed by the same curve fields.")


def valid_path(path, family=None):
    if not isinstance(path, str): return False
    if family is None:
        return any(check(path) for check in STRUCTURED_PATHS.values())
    check = STRUCTURED_PATHS.get(family)
    return bool(check) and check(path)


def path_parts(path):
    return [int(p) if p.isdigit() else p for p in re.findall(r'[A-Za-z_]+|\d+', path)]


def get_path(data, path):
    for part in path_parts(path): data = data[part]
    return data


def set_path(data, path, value):
    parts = path_parts(path)
    target = data
    for i, part in enumerate(parts[:-1]):
        factory = list if isinstance(parts[i + 1], int) else dict
        if isinstance(part, int):
            while len(target) <= part: target.append({})
            target = target[part]
        else:
            target = target.setdefault(part, factory())
    target[parts[-1]] = value


def range_cells(sheet, address, cells):
    if not isinstance(address, str) or not re.fullmatch(r'[A-Z]{1,3}[1-9]\d*(?::[A-Z]{1,3}[1-9]\d*)?', address):
        raise ValueError('expected a bounded A1 cell/range')
    left, top, right, bottom = range_boundaries(address)
    if (right-left+1)*(bottom-top+1) > 2000: raise ValueError('mapping exceeds 2000 cells')
    result = []
    for row in range(top, bottom + 1):
        values = []
        for col in range(left, right + 1):
            key = (sheet, f'{get_column_letter(col)}{row}')
            source = cells.get(key)
            if source is None: raise ValueError(f'{sheet}!{key[1]} absent from inspected evidence')
            if source['type'] in ('f', 'e'): raise ValueError('input mapping requires stored values, not formulas/errors')
            if missing(source['value']): raise ValueError(f'{sheet}!{key[1]} is missing')
            values.append(source['value'])
        result.append(values)
    return result


def decode_value(path, matrix):
    leaf = path.rsplit('.', 1)[-1]
    flat = [v for row in matrix for v in row]
    if leaf == 'fixings':
        if len(flat) == 1:
            value = json.loads(flat[0]) if isinstance(flat[0], str) else flat[0]
            if not isinstance(value, dict): raise ValueError('fixings must be an explicit object or date/rate pairs')
            return value
        if any(len(row) != 2 for row in matrix): raise ValueError('fixings range needs date and rate columns')
        if len({row[0] for row in matrix}) != len(matrix): raise ValueError('duplicate fixing date')
        return dict(matrix)
    if leaf in ('schedule', 'dates', 'discount_factors') or leaf == 'notional' and len(flat) > 1:
        if len(matrix) > 1 and len(matrix[0]) > 1: raise ValueError('vector must be one row or column')
        return flat
    if len(flat) != 1: raise ValueError('scalar mapping contains several cells')
    value = flat[0]
    if leaf in ('payer', 'end_of_month', 'include_settlement_date_flows'):
        if type(value) is bool: return value
        vocabulary = {'true': True, 'false': False}
        if leaf == 'payer': vocabulary.update(pay=True, payer=True, receive=False, receiver=False)
        if isinstance(value, str) and value.lower().strip() in vocabulary:
            return vocabulary[value.lower().strip()]
        raise ValueError('explicit Boolean (or pay/receive for payer) required')
    return value


def extract_structured(evidence, mappings, family=None):
    cells = {(c['sheet'], c['cell']): c for c in evidence['cells']}
    inputs, sources, rejected = {}, {}, []
    for mapping in mappings:
        path = mapping.get('path')
        label = f"{mapping.get('sheet')}!{mapping.get('range')} as {path}"
        try:
            if not valid_path(path, family): raise ValueError('unsupported structured parameter path for this model family')
            if path in sources: raise ValueError('duplicate structured mapping')
            matrix = range_cells(mapping.get('sheet'), mapping.get('range'), cells)
            value = decode_value(path, matrix)
            set_path(inputs, path, value)
            sources[path] = {**mapping, 'value': value, 'status': 'supplied', 'method': 'cell_mapping'}
        except (ValueError, TypeError, KeyError) as exc:
            rejected.append(f'{label}: {exc}')
    return inputs, sources, rejected


def flatten_inputs(data, prefix=''):
    result = {}
    for key, value in data.items():
        path = f'{prefix}.{key}' if prefix else key
        if isinstance(value, dict) and key != 'fixings': result.update(flatten_inputs(value, path))
        elif key == 'legs' and isinstance(value, list):
            for i, leg in enumerate(value): result.update(flatten_inputs(leg, f'legs[{i}]'))
        else: result[path] = value
    return result


def validate_inputs(adapter, inputs, entry=None):
    """Full type/domain checks, separate from presence-only adapter requirements.

    Typed checks dispatch on the adapter's family. A family with no registered
    checks gets presence checks only: absent domain validation is a coverage
    gap the documentation reports, never grounds to invent an input failure.
    `entry` stands in for the registry while a candidate recipe is dry-run.
    """
    from pricing_engine import ADAPTERS, requirements
    entry = entry or ADAPTERS.get(adapter)
    issues = requirements(adapter, inputs, entry=entry)
    if entry is None: return issues
    def problem(path, text): issues.append(f'{path}: {text}')
    def iso(value, path):
        try: return date.fromisoformat(value)
        except (ValueError, TypeError): problem(path, 'expected ISO date'); return None
    def number(value, path, positive=False, nonnegative=False):
        if not numeric(value) or positive and value <= 0 or nonnegative and value < 0:
            problem(path, 'finite ' + ('positive ' if positive else 'nonnegative ' if nonnegative else '') + 'number required')
            return False
        return True
    def choice(value, path, options):
        if value not in options: problem(path, 'expected ' + ', '.join(options))
    def decimal(value, path, bound=RATE_BOUND):
        issue = percent_issue(value, bound)
        if issue: problem(path, issue)
    def curve(data, path):
        if not isinstance(data, dict): problem(path, 'curve object required'); return
        choice(data.get('day_count'), path+'.day_count', DAY_COUNTS)
        if data.get('type') == 'flat_continuous':
            number(data.get('rate'), path+'.rate'); decimal(data.get('rate'), path+'.rate')
            return
        choice(data.get('interpolation'), path+'.interpolation', ('log_linear_discount',))
        dates, factors = data.get('dates'), data.get('discount_factors')
        if not isinstance(dates, list) or not isinstance(factors, list) or len(dates) < 2 or len(dates) != len(factors):
            problem(path, 'matching dated nodes and discount factors (at least two) required'); return
        parsed = [iso(d, path+'.dates') for d in dates]
        for factor in factors: number(factor, path+'.discount_factors', positive=True)
        if all(parsed) and any(a >= b for a, b in zip(parsed, parsed[1:])): problem(path, 'node dates must strictly increase')
        if dates[0] != inputs.get('valuation_date') or factors[0] != 1: problem(path, 'first node must be valuation_date with factor 1')
    asof = iso(inputs.get('valuation_date'), 'valuation_date')
    def swap_checks():
        from pricing_engine import SWAP_CURRENCIES
        choice(inputs.get('currency'), 'currency', SWAP_CURRENCIES)
        settlement = iso(inputs.get('settlement_date'), 'settlement_date')
        if asof and settlement and settlement < asof: problem('settlement_date', 'precedes valuation_date')
        if type(inputs.get('include_settlement_date_flows')) is not bool: problem('include_settlement_date_flows', 'Boolean required')
        curve(inputs.get('discount_curve'), 'discount_curve')
        legs = inputs.get('legs')
        if not isinstance(legs, list): return
        for i, leg in enumerate(legs):
            path = f'legs[{i}]'
            if not isinstance(leg, dict): problem(path, 'leg object required'); continue
            if type(leg.get('payer')) is not bool: problem(path+'.payer', 'Boolean required')
            choice(leg.get('day_count'), path+'.day_count', DAY_COUNTS)
            choice(leg.get('calendar'), path+'.calendar', CALENDARS)
            choice(leg.get('payment_convention'), path+'.payment_convention', CONVENTIONS)
            schedule = leg.get('schedule')
            if not isinstance(schedule, list) or len(schedule) < 2:
                problem(path+'.schedule', 'at least two accrual dates required'); schedule = []
            parsed = [iso(d, path+'.schedule') for d in schedule]
            if all(parsed) and any(a >= b for a, b in zip(parsed, parsed[1:])): problem(path+'.schedule', 'dates must strictly increase')
            notionals = leg.get('notional')
            notionals = notionals if isinstance(notionals, list) else [notionals]
            if len(notionals) not in (1, len(schedule)-1): problem(path+'.notional', 'notional count differs from accrual periods')
            for value in notionals: number(value, path+'.notional', positive=True)
            if leg.get('type') == 'fixed': number(leg.get('rate'), path+'.rate'); decimal(leg.get('rate'), path+'.rate')
            elif leg.get('type') == 'floating':
                decimal(leg.get('spread'), path+'.spread')
                choice(leg.get('index_type', 'term'), path+'.index_type', ('term',))
                if missing(leg.get('index')): problem(path+'.index', 'reference index required')
                if not re.fullmatch(r'[1-9]\d*[DWMY]', str(leg.get('tenor', ''))): problem(path+'.tenor', 'positive D/W/M/Y tenor required')
                if type(leg.get('fixing_days')) is not int or leg['fixing_days'] < 0: problem(path+'.fixing_days', 'nonnegative integer required')
                number(leg.get('spread'), path+'.spread'); number(leg.get('gearing'), path+'.gearing')
                choice(leg.get('index_convention', leg.get('payment_convention')), path+'.index_convention', CONVENTIONS)
                if 'end_of_month' in leg and type(leg['end_of_month']) is not bool: problem(path+'.end_of_month', 'Boolean required')
                curve(leg.get('forward_curve'), path+'.forward_curve')
                if not isinstance(leg.get('fixings'), dict): problem(path+'.fixings', 'explicit fixing object required ({} if none)')
                else:
                    for fixing_date, fixing in leg['fixings'].items():
                        iso(fixing_date, path+'.fixings'); number(fixing, path+'.fixings')
    def option_checks():
        choice(inputs.get('day_count'), 'day_count', DAY_COUNTS)
        for key in ('spot', 'strike', 'forward', 'discount_factor', 'domestic_discount_factor', 'foreign_discount_factor'):
            if key in inputs: number(inputs[key], key, positive=True)
        for key in ('risk_free_rate', 'dividend_yield', 'domestic_rate', 'foreign_rate'):
            if key in inputs: number(inputs[key], key); decimal(inputs[key], key)
        number(inputs.get('volatility'), 'volatility', nonnegative=True)
        decimal(inputs.get('volatility'), 'volatility', VOLATILITY_BOUND)
        choice(inputs.get('option_type'), 'option_type', ('call', 'put'))
        expiry = iso(inputs.get('expiry_date'), 'expiry_date')
        delivery = iso(inputs.get('delivery_date', inputs.get('expiry_date')), 'delivery_date')
        if asof and expiry and expiry < asof: problem('expiry_date', 'precedes valuation_date')
        if expiry and delivery and delivery < expiry: problem('delivery_date', 'precedes expiry_date')
    def tree_checks():
        option_checks()
        number(inputs.get('risk_free_rate'), 'risk_free_rate')
        choice(inputs.get('exercise_style'), 'exercise_style', EXERCISE_STYLES)
        choice(inputs.get('premium_style'), 'premium_style', PREMIUM_STYLES)
        choice(inputs.get('terminal_smoothing'), 'terminal_smoothing', SMOOTHINGS)
        steps = inputs.get('steps')
        if type(steps) is not int or not STEP_RANGE[0] <= steps <= STEP_RANGE[1]:
            problem('steps', f'integer between {STEP_RANGE[0]} and {STEP_RANGE[1]} required')
    def recipe_checks():
        from pricing_recipes import validate_recipe_inputs
        issues.extend(validate_recipe_inputs(entry['recipe'], inputs))
    checks = {'interest_rate_swap': swap_checks, 'black_scholes': option_checks, 'binomial_tree': tree_checks,
              'recipe': recipe_checks}.get(entry['family'])
    if checks: checks()
    return list(dict.fromkeys(issues))


FX_RATE_INPUTS = ('domestic_rate', 'foreign_rate', 'rate_compounding')


def normalise_values(values):
    """Spellings a workbook stores that mean the same input.

    "Put" is a put. The label scan accepted it in any case, the validator
    then refused it, and a correctly identified Black-76 submission lost
    every numerical test to a capital letter. The same for every stored
    choice, and for a step count Excel hands over as the float 30.0.
    """
    values = dict(values)
    for key in LOWERCASE_CHOICES:
        if isinstance(values.get(key), str):
            values[key] = values[key].strip().lower()
    if type(values.get('steps')) is float and values['steps'].is_integer():
        values['steps'] = int(values['steps'])
    return values


def case_inputs(adapter, constants, row_values):
    """One case of a case table: the workbook's constants overlaid with the
    row's own values, normalised and cut to what the adapter prices from."""
    from pricing_engine import ADAPTERS
    relevant = set(ADAPTERS.get(adapter, {}).get('required', ())) | set(FX_RATE_INPUTS)
    return {k: v for k, v in normalise_values({**constants, **row_values}).items() if k in relevant}


def make_specification(inspection, adapter, structured_mappings=()):
    from pricing_engine import family_of
    values = {k: v['value'] for k, v in inspection.get('suggested_inputs', {}).items() if not missing(v.get('value'))}
    structured, sources, rejected = extract_structured(inspection['workbook_evidence'], structured_mappings,
                                                       family_of(adapter) if adapter else None)
    values.update(structured)
    values = normalise_values(values)
    provenance = {k: {**v, 'status': 'derived' if v.get('derived') else 'supplied'}
                  for k, v in inspection.get('suggested_inputs', {}).items() if k in values}
    provenance.update(sources)
    from pricing_engine import ADAPTERS
    relevant = set(ADAPTERS.get(adapter, {}).get('required', ())) | {'domestic_rate', 'foreign_rate', 'rate_compounding'}
    values = {k: v for k, v in values.items() if k in relevant}
    return {'version': 'model-specification.v1', 'adapter': adapter, 'inputs': values,
            'provenance': {k: v for k, v in provenance.items() if k.split('.')[0].split('[')[0] in relevant},
            'outputs': copy.deepcopy(inspection.get('suggested_outputs', {})),
            'output_measure': {k: inspection['suggested_inputs'][k]['value'] for k in ('currency','unit','quotation_basis','sign_convention') if k in inspection.get('suggested_inputs', {})},
            'rejected_mappings': rejected,
            'input_issues': validate_inputs(adapter, values) if adapter else ['No executable adapter selected'],
            'workbook_sha256': inspection['workbook_sha256']}
