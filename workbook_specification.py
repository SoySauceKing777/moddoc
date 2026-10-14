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
# any market this framework prices. A cell the identification explicitly maps
# as percent or basis points is a stated unit, converted once and recorded;
# this bound is for a number nobody said anything about.
RATE_BOUND = 1.0
VOLATILITY_BOUND = 5.0


def percent_issue(value, bound):
    """Why `value` cannot be a decimal rate or volatility, or None."""
    if not numeric(value) or abs(value) <= bound: return None
    return f'{value:g} looks like a percentage; a decimal is required ({value / 100:g} for {value:g}%)'
# Stored as text in a workbook, matched without regard to case.
LOWERCASE_CHOICES = ('option_type', 'exercise_style', 'premium_style', 'terminal_smoothing')
# What the pricer consumes. A workbook is not required to be laid out this
# way: the fields below it are how workbooks are actually built, and
# `workbook_conventions.complete` turns them into these.
CANONICAL_CURVE_FIELDS = frozenset({'type', 'rate', 'day_count', 'interpolation', 'dates', 'discount_factors'})
CANONICAL_LEG_FIELDS = frozenset({'type', 'payer', 'notional', 'schedule', 'day_count', 'calendar', 'payment_convention',
                                  'rate', 'index', 'index_type', 'tenor', 'fixing_days', 'fixings', 'spread', 'gearing',
                                  'index_convention', 'end_of_month'})
# A curve given by tenor instead of by date, or as zero rates instead of
# discount factors; a schedule given as separate accrual start and end columns
# or as a start date beside the period ends; a spread in basis points or a
# rate in percent. Each is a stored representation, never a guess.
AS_BUILT_CURVE_FIELDS = frozenset({'times', 'zero_rates', 'compounding'})
AS_BUILT_LEG_FIELDS = frozenset({'accrual_starts', 'accrual_ends', 'start_date', 'spread_bp', 'rate_percent'})
CURVE_FIELDS = set(CANONICAL_CURVE_FIELDS | AS_BUILT_CURVE_FIELDS)
LEG_FIELDS = set(CANONICAL_LEG_FIELDS | AS_BUILT_LEG_FIELDS)
INTERPOLATIONS = ('log_linear_discount', 'linear_zero')
COMPOUNDINGS = ('continuous', 'annual', 'simple')
LEG_TYPES = ('fixed', 'floating')
VECTOR_LEAVES = frozenset({'schedule', 'dates', 'discount_factors', 'times', 'zero_rates', 'accrual_starts', 'accrual_ends'})
# A cell mapped to one of these holds a name: ACT/365, Modified Following,
# Linear on zero rates. A longer text is a note about the workbook, even one
# that mentions the convention ("Continuously compounded, ACT/365. Tenors must
# stay in ascending order."); read as the convention it reached the pricer as
# an unknown day count and blocked every numerical test. Such a mapping is
# refused; a convention a note states is the agent's to give in
# inferred_conventions, citing the note. A short name the pricer does not know
# (30E/360) is kept, and blocks by name.
NAMED_LEAVES = {'day_count': DAY_COUNTS, 'calendar': CALENDARS, 'payment_convention': CONVENTIONS,
                'index_convention': CONVENTIONS, 'interpolation': INTERPOLATIONS, 'compounding': COMPOUNDINGS}
NOTE_WORDS = 6


def quoted(value, limit=60):
    text = ' '.join(str(value).split())
    return repr(text if len(text) <= limit else text[:limit - 1].rstrip() + '…')


def _key(text):
    return re.sub(r'[^a-z0-9]', '', str(text).lower())


# Spellings a workbook stores that name one registered convention. Each maps
# an explicit name to its registered form; a bare denominator (360, 365) is
# still not a day count, and 30E/360 is deliberately absent because it is a
# different convention from the bond basis.
ALIASES_BY_LEAF = {
    'day_count': {'Actual365Fixed': ('actual365fixed', 'act365fixed', 'act365f', 'act365', 'actual365', 'a365f', 'a365', 'actact365', '365fixed'),
                  'Actual360': ('actual360', 'act360', 'a360'),
                  'Thirty360BondBasis': ('thirty360bondbasis', 'thirty360', '30360', '30360bondbasis', 'bondbasis', '30a360', '30360isda')},
    'calendar': {'NullCalendar': ('nullcalendar', 'null', 'none', 'nocalendar', 'noholidays'),
                 'SouthAfrica': ('southafrica', 'johannesburg', 'zajo'),
                 'TARGET': ('target', 'target2', 'eurtarget'),
                 'UnitedKingdom': ('unitedkingdom', 'uk', 'london', 'gblo'),
                 'UnitedStatesSettlement': ('unitedstatessettlement', 'unitedstates', 'ussettlement', 'newyork', 'usny')},
    'payment_convention': {'Following': ('following', 'f', 'fol'), 'Preceding': ('preceding', 'p', 'prec'),
                           'ModifiedFollowing': ('modifiedfollowing', 'modfollowing', 'modfol', 'mf', 'modified'),
                           'Unadjusted': ('unadjusted', 'unadj', 'none', 'noadjustment', 'nobusinessdayadjustment')},
    'type': {'fixed': ('fixed', 'fix', 'fixedleg', 'fixedrate', 'fixedrateleg'),
             'floating': ('floating', 'float', 'floatingleg', 'floatingrate', 'floatingrateleg', 'variable', 'floater')},
    'interpolation': {'log_linear_discount': ('loglineardiscount', 'loglinear', 'loglineardf', 'loglineardiscountfactor',
                                              'loglineardiscountfactors', 'loglinearindiscountfactor', 'loglinearindiscountfactors'),
                      'linear_zero': ('linearzero', 'linearzerorate', 'linearzerorates', 'linearinzero', 'linearinzerorate',
                                      'linearonzerorates', 'linearonzerorate', 'linearonthezerorate', 'linear')},
    'compounding': {'continuous': ('continuous', 'continuously', 'continuouslycompounded', 'cont', 'cc', 'exponential'),
                    'annual': ('annual', 'annually', 'annuallycompounded', 'annualcompounding', 'nacc1', 'naca'),
                    'simple': ('simple', 'simpleinterest', 'moneymarket')},
}
ALIASES_BY_LEAF['index_convention'] = ALIASES_BY_LEAF['payment_convention']
_ALIAS_INDEX = {leaf: {alias: name for name, aliases in table.items() for alias in aliases}
                for leaf, table in ALIASES_BY_LEAF.items()}
_TENOR_WORDS = {'monthly': '1M', 'quarterly': '3M', 'semiannual': '6M', 'semiannually': '6M', 'halfyearly': '6M',
                'annual': '1Y', 'annually': '1Y', 'yearly': '1Y'}


def canonical_choice(leaf, value):
    """The registered name for a stored spelling of a convention, else the value unchanged."""
    if not isinstance(value, str): return value
    if leaf == 'tenor':
        text = value.strip()
        match = re.fullmatch(r'(\d+)\s*-?\s*(d|w|m|y|days?|weeks?|months?|years?)', text, re.I)
        if match: return f'{int(match[1])}{match[2][0].upper()}'
        return _TENOR_WORDS.get(_key(text), text)
    return _ALIAS_INDEX.get(leaf, {}).get(_key(value), value.strip() if leaf in _ALIAS_INDEX else value)


_POSITION = re.compile(r'\b(pay(?:s|er|ing)?|rec(?:eive[sr]?|eiving|v)?)\b\W+(?:the\s+)?(fix(?:ed)?|float(?:ing)?|variable)\b', re.I)


def position_sides(text):
    """Which leg type a swap-level position cell says is paid.

    "Pay fixed / Receive floating" is one cell describing both legs, where the
    pricer wants pay or receive on each. {'fixed': True, 'floating': False}
    for that text; one side named ("Pay fixed") gives the other its opposite.
    Empty when the text names no side.
    """
    if not isinstance(text, str): return {}
    sides = {('fixed' if kind.lower().startswith('fix') else 'floating'): side.lower().startswith('pay')
             for side, kind in _POSITION.findall(text)}
    if len(sides) == 1:
        (kind, pays), = sides.items()
        sides['floating' if kind == 'fixed' else 'fixed'] = not pays
    return sides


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
            "and legs[n].forward_curve followed by the same curve fields.\n"
            "Map the representation the workbook actually holds. A curve is dates or times (year fractions "
            "from the valuation date) with discount_factors or zero_rates. A schedule is one schedule vector "
            "(first accrual start, then every accrual end), or accrual_starts and accrual_ends columns, or a "
            "start_date cell beside accrual_ends. A spread held in basis points is spread_bp and a rate held "
            "in percent is rate_percent.")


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


NO_SAVED_VALUE = ('is a formula with no saved value: the workbook has never been calculated; '
                  'open it in Excel, save it and upload that copy')


def cell_lookup(evidence, formulas=None):
    """Every cell whose value is known: the listed evidence, and every formula
    with the value the file saved for it. A formula shape repeated down a
    column is summarised in the evidence rather than listed, so a schedule
    column would otherwise be 'absent' three cells in."""
    cells = {(c['sheet'], c['cell']): c for c in (evidence or {}).get('cells') or []}
    for formula in formulas or []:
        key = (formula['sheet'], formula['cell'])
        if key not in cells:
            cells[key] = {'sheet': formula['sheet'], 'cell': formula['cell'], 'value': formula['formula'], 'type': 'f',
                          **{k: formula[k] for k in ('saved', 'saved_error') if k in formula}}
    return cells


def _outside_listing(evidence, sheet, cell, formulas_known=False):
    """Could the evidence be silent about a cell that does hold a value?

    Yes where it was cut, where a sheet or a case table is only sampled, and -
    unless the full formula list was supplied, which names every one of them -
    inside a repeated formula shape that is summarised instead of listed.
    """
    if not evidence: return True
    if evidence.get('truncated') or evidence.get('omitted_cells'): return True
    from openpyxl.utils.cell import coordinate_from_string, column_index_from_string
    letters, row = coordinate_from_string(cell)
    column = column_index_from_string(letters)
    for key in ('unreferenced_sheets', 'case_rows') + (() if formulas_known else ('repeated_formulas',)):
        for region in evidence.get(key) or []:
            if region.get('sheet') != sheet or not region.get('range'): continue
            left, top, right, bottom = range_boundaries(region['range'])
            if left <= column <= right and top <= row <= bottom: return True
    return False


def read_range(sheet, address, cells, evidence=None, formulas_known=False):
    """The values in a mapped range, as the workbook holds them.

    A stored cell gives its value. A formula cell gives the value the file
    saved for it, and the range is then marked derived: it is the workbook's
    own calculation, read rather than re-entered. An empty cell is None, so a
    formula-driven column sized for the longest trade can be trimmed by the
    caller; a formula error, or a formula in a workbook that was never
    calculated, is refused by name. Returns (matrix, formula cell count).
    """
    if not isinstance(address, str) or not re.fullmatch(r'[A-Z]{1,3}[1-9]\d*(?::[A-Z]{1,3}[1-9]\d*)?', address):
        raise ValueError('expected a bounded A1 cell/range')
    left, top, right, bottom = range_boundaries(address)
    if (right-left+1)*(bottom-top+1) > 2000: raise ValueError('mapping exceeds 2000 cells')
    result, formula_cells, unsaved = [], 0, []
    for row in range(top, bottom + 1):
        values = []
        for col in range(left, right + 1):
            key = (sheet, f'{get_column_letter(col)}{row}')
            source = cells.get(key)
            if source is None:
                # Not listed. That is an empty cell unless the evidence was
                # cut or summarised there, in which case nothing is known.
                if _outside_listing(evidence, *key, formulas_known):
                    raise ValueError(f'{sheet}!{key[1]} absent from inspected evidence')
                values.append(None); continue
            if source['type'] == 'e' or source.get('saved_error'):
                raise ValueError(f"{sheet}!{key[1]} holds a formula error ({source.get('saved_error') or source['value']})")
            if source['type'] == 'f':
                formula_cells += 1
                if 'saved' not in source: unsaved.append(key[1])
                values.append(source.get('saved'))
            else:
                values.append(source['value'])
        result.append(values)
    flat = [v for r in result for v in r]
    # A formula showing "" is a blank; a column where no formula has any value
    # was never calculated at all, which is a different thing to say.
    if unsaved and all(v is None for v in flat):
        raise ValueError(f'{sheet}!{unsaved[0]} {NO_SAVED_VALUE}')
    return result, formula_cells


def range_cells(sheet, address, cells):
    """`read_range` for a range that must be fully populated."""
    matrix, _ = read_range(sheet, address, cells)
    for r, row in enumerate(matrix):
        for c, value in enumerate(row):
            if missing(value):
                left, top, _, _ = range_boundaries(address)
                raise ValueError(f'{sheet}!{get_column_letter(left + c)}{top + r} is missing')
    return matrix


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
    if leaf in VECTOR_LEAVES or leaf == 'notional' and len(flat) > 1:
        if len(matrix) > 1 and len(matrix[0]) > 1: raise ValueError('vector must be one row or column')
        # Trailing blanks are a formula-driven column sized for the longest
        # trade, not data. A blank between two values is a hole.
        while flat and missing(flat[-1]): flat.pop()
        if not flat: raise ValueError('mapped range holds no values')
        if any(missing(v) for v in flat): raise ValueError('mapped range has a blank between its values')
        return flat
    if len(flat) != 1: raise ValueError('scalar mapping contains several cells')
    value = flat[0]
    if missing(value): raise ValueError('mapped cell is empty')
    if leaf in ('payer', 'end_of_month', 'include_settlement_date_flows'):
        if type(value) is bool: return value
        vocabulary = {'true': True, 'false': False}
        if leaf == 'payer': vocabulary.update(pay=True, payer=True, receive=False, receiver=False)
        if isinstance(value, str) and value.lower().strip() in vocabulary:
            return vocabulary[value.lower().strip()]
        # One cell describing the whole swap ("Pay fixed / Receive floating")
        # is kept as written; which side this leg is on is settled once the
        # leg's type is known (workbook_conventions.complete).
        if leaf == 'payer' and position_sides(value): return value.strip()
        raise ValueError('explicit Boolean (or pay/receive for payer) required')
    if leaf == 'fixing_days' and type(value) is float and value.is_integer(): return int(value)
    chosen = canonical_choice(leaf, value)
    if leaf in NAMED_LEAVES and chosen not in NAMED_LEAVES[leaf] and isinstance(value, str) \
            and len(value.split()) > NOTE_WORDS:
        raise ValueError(f"the cell holds a note ({quoted(value)}), not a {leaf.replace('_', ' ')}; a convention a "
                         "note states is given in inferred_conventions, citing the cell")
    return chosen


def writable(path, raw, value, formula_cells):
    """Can a scenario write this input back into the cells it was read from?

    Only a stored value held in the pricer's own vocabulary. A formula is the
    workbook's calculation and is never overwritten; a value that was
    translated on the way in (a spelling, a swap-level position, basis points)
    has no faithful way back.
    """
    leaf = path.rsplit('.', 1)[-1]
    if formula_cells or leaf in AS_BUILT_CURVE_FIELDS or leaf in AS_BUILT_LEG_FIELDS: return False
    if leaf == 'payer' and isinstance(value, str): return False
    if isinstance(value, str) and isinstance(raw, str) and leaf in _ALIAS_INDEX and raw != value: return False
    return True


def extract_structured(evidence, mappings, family=None, formulas=None):
    """Read each mapped range. `formulas` is the inspection's full formula
    list, which is what lets a range run through cells the evidence only
    summarises. A range read from formula cells is `derived`: the workbook
    computed it, the framework took it as built and never writes it back."""
    cells = cell_lookup(evidence, formulas)
    inputs, sources, rejected = {}, {}, []
    for mapping in mappings:
        path = mapping.get('path')
        label = f"{mapping.get('sheet')}!{mapping.get('range')} as {path}"
        try:
            if not valid_path(path, family): raise ValueError('unsupported structured parameter path for this model family')
            if path in sources: raise ValueError('duplicate structured mapping')
            matrix, formula_cells = read_range(mapping.get('sheet'), mapping.get('range'), cells, evidence,
                                               formulas is not None)
            value = decode_value(path, matrix)
            set_path(inputs, path, value)
            raw = matrix[0][0] if matrix and matrix[0] else None
            source = {**{k: mapping[k] for k in ('path', 'sheet', 'range')}, 'value': value,
                      'status': 'derived' if formula_cells else 'supplied', 'method': 'cell_mapping'}
            if formula_cells:
                source.update(formula_cells=formula_cells, basis='saved',
                              reason='Computed by the workbook\'s own formulas; read as saved in the file')
            if not writable(path, raw, value, formula_cells): source['read_only'] = True
            sources[path] = source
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
    # "ACT/365" is Actual365Fixed: a spelling, not a different convention.
    if isinstance(values.get('day_count'), str):
        values['day_count'] = canonical_choice('day_count', values['day_count'])
    return values


def case_inputs(adapter, constants, row_values):
    """One case of a case table: the workbook's constants overlaid with the
    row's own values, normalised and cut to what the adapter prices from."""
    from pricing_engine import ADAPTERS
    relevant = set(ADAPTERS.get(adapter, {}).get('required', ())) | set(FX_RATE_INPUTS)
    return {k: v for k, v in normalise_values({**constants, **row_values}).items() if k in relevant}


def make_specification(inspection, adapter, structured_mappings=(), conventions=()):
    """The typed inputs the adapter prices from, and where each came from.

    Stored cells, cells the workbook computes (read as saved), conventions the
    agent read from the formulas, and the neutral conventions where the
    workbook is silent - in that order of precedence, each one recorded
    (`provenance`, `assumptions`). See workbook_conventions.complete.
    """
    from pricing_engine import ADAPTERS, family_of
    from workbook_conventions import complete, output_measure
    values = {k: v['value'] for k, v in inspection.get('suggested_inputs', {}).items() if not missing(v.get('value'))}
    structured, sources, rejected = extract_structured(inspection['workbook_evidence'], structured_mappings,
                                                       family_of(adapter) if adapter else None,
                                                       inspection.get('formulas'))
    values.update(structured)
    values = normalise_values(values)
    provenance = {k: {**v, 'status': 'derived' if v.get('derived') else 'supplied'}
                  for k, v in inspection.get('suggested_inputs', {}).items() if k in values}
    provenance.update(sources)
    completed = complete(adapter, values, provenance, conventions)
    values, provenance = normalise_values(completed['inputs']), completed['provenance']
    relevant = set(ADAPTERS.get(adapter, {}).get('required', ())) | {'domestic_rate', 'foreign_rate', 'rate_compounding'}
    values = {k: v for k, v in values.items() if k in relevant}
    suggested = inspection.get('suggested_inputs', {})
    stated = {k: suggested[k]['value'] for k in ('currency','unit','quotation_basis','sign_convention') if k in suggested}
    stated_at = {k: suggested[k] for k in stated}
    # A convention the agent read for the output's quotation counts as stated.
    for item in completed['assumptions']:
        if item['path'] in ('unit', 'quotation_basis', 'sign_convention') and item['path'] not in stated:
            stated[item['path']] = item['value']
            stated_at[item['path']] = item
    measure, measure_notes = output_measure(adapter, stated, values.get('currency'), stated_at)
    assumptions = [a for a in completed['assumptions'] if a['path'].split('.')[0].split('[')[0] in relevant | {'unit', 'quotation_basis', 'sign_convention'}]
    issues = (validate_inputs(adapter, values) if adapter else ['No executable adapter selected'])
    return {'version': 'model-specification.v1', 'adapter': adapter, 'inputs': values,
            'provenance': {k: v for k, v in provenance.items() if k.split('.')[0].split('[')[0] in relevant},
            'outputs': copy.deepcopy(inspection.get('suggested_outputs', {})),
            'output_measure': measure,
            'rejected_mappings': rejected,
            # Everything not read straight from a stored cell, in the order it
            # was settled: inferred by the agent, derived, or assumed.
            'assumptions': assumptions + measure_notes,
            'resolved_curves': completed['resolved_curves'],
            # Faults in what was mapped that no neutral reading repairs.
            'completion_issues': completed['issues'],
            'input_issues': list(dict.fromkeys(completed['issues'] + issues)),
            'workbook_sha256': inspection['workbook_sha256']}
