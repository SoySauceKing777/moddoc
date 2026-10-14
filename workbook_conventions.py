"""From the workbook as it was built to the inputs the pricer consumes.

A workbook is not laid out for a validation framework. It holds its curve as
zero rates against tenors, its schedule as two columns of formulas, its
direction as one cell reading "Pay fixed / Receive floating", and it says
nothing at all about a holiday calendar it never applies. Refusing such a
workbook until someone re-keys it into the pricer's own vocabulary validates
the re-keying, not the model.

`complete` does three things, in this order, and records every one of them:

  inferred  a convention the identification agent read from the workbook's
            formulas and cited a cell for (a leg is floating because its rate
            is a ratio of discount factors). Never a number the trade is
            priced from: no rate, date, notional or curve node.
  derived   something that follows from what was mapped: a schedule from its
            start and end columns, a decimal from basis points, dated discount
            factors evaluated from stored zero rates.
  assumed   the neutral convention where the workbook is silent - the one
            under which the framework does exactly what an unadorned workbook
            does. No calendar means the dates are used as held.

Nothing here blocks. Each entry is listed in the specification
(`assumptions`), carried into the report's inputs, and raised as one
`unstated_conventions` test for a reviewer to confirm. A wrong reading does
not hide: the framework's value is compared with the workbook's own
recalculation, and a convention the workbook does not share shows up there.
"""
from __future__ import annotations

import copy
import math
import re
from datetime import date

from workbook_specification import (AS_BUILT_CURVE_FIELDS, AS_BUILT_LEG_FIELDS, CALENDARS, COMPOUNDINGS, CONVENTIONS,
                                    DAY_COUNTS, INTERPOLATIONS, LEG_TYPES, canonical_choice, get_path, missing,
                                    numeric, position_sides, quoted, set_path, valid_path)

# What an agent may state without a cell holding it. Conventions and the
# structural zeros and ones a formula implies - never a market or trade number.
CONVENTION_LEAVES = {
    'type': LEG_TYPES, 'day_count': DAY_COUNTS, 'calendar': CALENDARS, 'payment_convention': CONVENTIONS,
    'index_convention': CONVENTIONS, 'interpolation': INTERPOLATIONS, 'compounding': COMPOUNDINGS,
}
BOOLEAN_LEAVES = ('payer', 'end_of_month', 'include_settlement_date_flows')
TEXT_LEAVES = ('index', 'index_type', 'tenor', 'unit', 'quotation_basis', 'sign_convention', 'rate_compounding')
# A number may be stated only where the formula's shape fixes it: no dividend
# term is a zero dividend yield, no spread term is a zero spread.
FIXED_NUMBERS = {'gearing': (1,), 'spread': (0,), 'fixing_days': (0, 1, 2, 3, 5), 'dividend_yield': (0,)}
SCALAR_CONVENTIONS = ('day_count', 'rate_compounding', 'include_settlement_date_flows', 'unit', 'quotation_basis',
                      'sign_convention', 'dividend_yield', 'option_type', 'exercise_style', 'premium_style',
                      'terminal_smoothing')
SCALAR_CHOICES = {'day_count': DAY_COUNTS, 'rate_compounding': ('continuous',), 'option_type': ('call', 'put'),
                  'exercise_style': ('american', 'european'), 'premium_style': ('futures_style', 'upfront'),
                  'terminal_smoothing': ('none', 'black76_step_n_minus_1')}
# How each family's own valuation is quoted. Used where the workbook does not
# say how its output is quoted, so the two numbers are compared, not withheld.
NATIVE_MEASURE = {'interest_rate_swap': {'unit': 'currency', 'quotation_basis': 'npv', 'sign_convention': 'receive_minus_pay'},
                  'black_scholes': {'unit': 'currency', 'quotation_basis': 'per_unit', 'sign_convention': 'long'}}
# How an output can be quoted, in the words workbooks use for it. A text that
# is none of these says nothing the framework can read about the quotation:
# beside a bare "Unit" heading it is the next heading ("Model"), and is never
# taken as one; under an explicit label ("Output unit") it is kept as written,
# and the comparison it governs waits until someone settles it. Names other
# than the families' own (NATIVE_MEASURE) are quotations the framework
# recognises; a sign or a scale converts (quotation_factor), the rest wait.
MEASURE_WORDS = {
    'unit': {
        'currency': ('currency', 'ccy', 'currency units', 'currency unit', 'amount', 'money', 'cash', 'currency amount'),
        'percent': ('%', 'percent', 'per cent', 'pct', 'percentage'),
        'basis_points': ('bp', 'bps', 'basis points', 'basis point'),
        'points': ('points', 'point', 'pts', 'index points', 'index point', 'price points'),
        'price_per_100': ('per 100', 'price per 100', '% of par', 'percent of par', 'per 100 nominal', 'per 100 notional'),
        'currency_thousands': ('thousands', 'thousand', "'000", '000', "000's", '000s', "'000s", 'k', 'in thousands'),
        'currency_millions': ('millions', 'million', 'm', 'mn', 'mio', 'mm', 'in millions'),
        'currency_billions': ('billions', 'billion', 'bn', 'in billions'),
    },
    'quotation_basis': {
        'per_unit': ('per unit', 'unit', 'per option', 'per share', 'per point', 'per index point', 'per unit of underlying',
                     'per unit underlying', 'premium per unit', 'unit price', 'per unit notional', 'per 1 notional', 'per 1 unit'),
        'npv': ('npv', 'net present value', 'present value', 'pv', 'mtm', 'mark to market', 'market value', 'fair value'),
        'per_contract': ('per contract', 'contract', 'per lot'),
        'position': ('position', 'total', 'position value', 'portfolio', 'book', 'total position', 'trade', 'per trade'),
        'percent_of_notional': ('% of notional', 'percent of notional', 'percentage of notional'),
        'clean_price': ('clean', 'clean price'),
        'dirty_price': ('dirty', 'dirty price', 'full price', 'all in price', 'all in'),
    },
    'sign_convention': {
        'long': ('long', 'buy', 'bought', 'holder', 'purchased', 'buyer', 'owner'),
        'short': ('short', 'sell', 'sold', 'writer', 'written', 'seller'),
        # "Receive - Pay" is a difference; "Receive/Pay" is a heading for a direction column, and names none.
        'receive_minus_pay': ('receive minus pay', 'received minus paid', 'received less paid', 'receive less pay', 'receiver view'),
        'pay_minus_receive': ('pay minus receive', 'paid minus received', 'paid less received', 'pay less receive', 'payer view'),
    },
}
# Words that say what is held, not which side: "Long call", "Sold put option".
SIGN_FILLERS = frozenset({'call', 'put', 'calls', 'puts', 'option', 'options', 'position', 'swap', 'trade'})
# What a family's own quotation is also called. One swap's value "for the
# position" or "for the trade" is its NPV; an option on an index is priced in
# index points, which is its per-unit figure in the underlying's own units.
FAMILY_EQUIVALENTS = {'interest_rate_swap': {'quotation_basis': {'position': 'npv'}},
                      # Index and equity options only: an FX premium in "points" is in pips.
                      'black_scholes_merton': {'unit': {'points': 'currency'}},
                      'black_forward': {'unit': {'points': 'currency'}}}


def equivalents(adapter):
    """The words that name the adapter's own quotation in its family's terms:
    the adapter's own entry, else its family's."""
    from pricing_engine import family_of
    return FAMILY_EQUIVALENTS.get(adapter) or FAMILY_EQUIVALENTS.get(family_of(adapter) if adapter else None) or {}
# ISO 4217 codes in use: a three-letter text is a currency only when it is one
# of these ("NPV" and "PUT" are not).
ISO_CURRENCIES = frozenset((
    'AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB BRL BSD BTN BWP BYN BZD CAD CDF CHF CLP '
    'CNY CNH COP CRC CUP CVE CZK DJF DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD GNF GTQ GYD HKD HNL HTG HUF '
    'IDR ILS INR IQD IRR ISK JMD JOD JPY KES KGS KHR KMF KPW KRW KWD KYD KZT LAK LBP LKR LRD LSL LYD MAD MDL MGA MKD MMK '
    'MNT MOP MRU MUR MVR MWK MXN MYR MZN NAD NGN NIO NOK NPR NZD OMR PAB PEN PGK PHP PKR PLN PYG QAR RON RSD RUB RWF SAR '
    'SBD SCR SDG SEK SGD SHP SLE SOS SRD SSP STN SVC SYP SZL THB TJS TMT TND TOP TRY TTD TWD TZS UAH UGX USD UYU UZS VES '
    'VND VUV WST XAF XCD XOF XPF YER ZAR ZMW ZWG ZWL').split())
# A currency symbol names any of these currencies.
CURRENCY_SYMBOLS = {'R': ('ZAR',), '$': ('USD', 'AUD', 'CAD', 'NZD', 'HKD', 'SGD', 'MXN'), '€': ('EUR',), '£': ('GBP',),
                    '¥': ('JPY', 'CNY')}
SCALES = {'currency': 1.0, 'currency_thousands': 1e-3, 'currency_millions': 1e-6, 'currency_billions': 1e-9}
OPPOSITE_SIGNS = {('long', 'short'), ('short', 'long'), ('receive_minus_pay', 'pay_minus_receive'),
                  ('pay_minus_receive', 'receive_minus_pay')}
# A unit qualifier that leaves a currency a per-unit figure; per contract,
# per lot or per 100 nominal does not.
PER_UNIT_WORDS = ('per unit', 'per point', 'per index point', 'per share', 'per option', 'per unit of underlying')


def _measure_key(text):
    """'Receive - pay', 'receive_minus_pay' and 'RECEIVE MINUS PAY' alike."""
    text = re.sub(r'\s+[-\u2013\u2212]\s+', ' minus ', text.lower().replace('_', ' '))
    words = re.sub(r"[^a-z0-9%']+", ' ', text).split()
    return ' '.join(w for w in words if w not in ('the', 'a', 'an'))


def _named(field, key):
    for name, spellings in MEASURE_WORDS[field].items():
        if key == _measure_key(name) or key in (_measure_key(s) for s in spellings): return name
    return None


# Currencies named in words, each with the codes it can mean.
CURRENCY_NAMES = {'rand': ('ZAR',), 'rands': ('ZAR',), 'euro': ('EUR',), 'euros': ('EUR',), 'pound': ('GBP',),
                  'pounds': ('GBP',), 'sterling': ('GBP',), 'yen': ('JPY',), 'dollar': CURRENCY_SYMBOLS['$'],
                  'dollars': CURRENCY_SYMBOLS['$'], 'us$': ('USD',), 'usd$': ('USD',)}
# Words beside a currency that say what is measured, not how: "Value (ZAR)",
# "ZAR amount", "Currency (ZAR)", "ZAR - thousands".
CURRENCY_FILLERS = frozenset({'in', 'of', 'value', 'values', 'amount', 'amounts', 'price', 'premium', 'npv', 'pv', 'mtm',
                              'currency', 'ccy', 'minus', 'expressed', 'quoted', 'figures', 'all', 'result', 'results'})


def measure_spelling(field, value, currency=None):
    """The quotation a stated unit, quotation basis or sign convention names,
    as its canonical name; None when the text names none the framework knows.

    A unit may name a currency, by its code in capitals, its symbol or its
    name: the trade's own currency (or any, when the trade's is unknown) is
    'currency', another code is itself, and a currency with a scale ("ZAR
    '000", "Rm", "Value (USD millions)") is that scale. "ZAR per unit" is a
    currency; "ZAR per contract" is not a unit the framework can read."""
    if not isinstance(value, str) or not value.strip() or len(value) > 60: return None
    if field not in MEASURE_WORDS: return None
    if field == 'sign_convention':
        # "Receive-Pay" is a difference whether or not the hyphen is spaced; "Receive/Pay" is a heading.
        value = re.sub(r'(?<=[A-Za-z])\s*[-\u2013\u2212]\s*(?=[A-Za-z])', ' minus ', value)
    key = _measure_key(value)
    if field != 'unit':
        named = _named(field, key)
        if named or field == 'quotation_basis': return named
        rest = ' '.join(w for w in key.split() if w not in SIGN_FILLERS)
        return _named(field, rest) if rest and rest != key else None
    own = currency.upper() if isinstance(currency, str) and currency.strip() else None
    text = value.strip()
    # Written in capitals, as codes are: "Top" and "Try" are words, not TOP and
    # TRY. A code may carry its scale glued on ("ZARm", "USDbn").
    codes = list(dict.fromkeys(re.findall(r"(?<![A-Za-z])([A-Z]{3})(?=$|[^A-Za-z]|(?:m|mn|bn|k)(?![A-Za-z]))", text)))
    codes = [c for c in codes if c in ISO_CURRENCIES]
    # An FX price is one currency per unit of another: "ZAR per USD", "ZAR per
    # 1 USD", "ZAR per unit of USD notional". The first is the currency; the
    # rest is a per-unit qualifier, as "per share" is. A pair ("USD/ZAR") is
    # not a quotation and still reads as nothing.
    if len(codes) == 2:
        per = re.compile(rf"\bper\s+(?:1\s+|one\s+|each\s+|(?:a\s+)?unit\s+of\s+)?{codes[1]}(?![A-Za-z])"
                         r"(?:\s+1(?![0-9]))?(?:\s+(?:of\s+)?(?:notional|nominal|amount))?", re.IGNORECASE)
        found = per.search(text)
        if found and text.find(codes[0]) < found.start():
            text = text[:found.start()] + 'per unit' + text[found.end():]
            codes = codes[:1]
    # A symbol opens the text or a bracket, or stands alone: "Rm", "(R'000)", "Amount R".
    symbol = re.search(r"(?:^|(?<=[\s(]))(R|\$|€|£|¥)(?=$|[\s'’0-9)]|(?:m|mn|bn|k)(?![A-Za-z]))", text) if not codes else None
    names = [w for w in re.findall(r"[a-z$]+", text.lower()) if w in CURRENCY_NAMES] if not codes and not symbol else []
    if len(codes) == 1:
        code = codes[0]
        rest = re.sub(rf"(?<![A-Za-z]){code}", ' ', text, count=1)
        which = 'currency' if own in (None, code) else code
    elif symbol:
        rest = text[:symbol.start()] + ' ' + text[symbol.end():]
        which = 'currency' if own is None or own in CURRENCY_SYMBOLS[symbol.group(1)] else None
        if which is None: return None
    elif len(set(names)) == 1:
        rest = re.sub(re.escape(names[0]), ' ', text, count=1, flags=re.IGNORECASE)
        which = 'currency' if own is None or own in CURRENCY_NAMES[names[0]] else None
        if which is None: return None
    elif not codes and not names:
        return _named(field, key)
    else:
        return None
    rest = ' '.join(w for w in _measure_key(rest).split() if w not in CURRENCY_FILLERS)
    if not rest: return which
    if rest.startswith('per '): return which if rest in PER_UNIT_WORDS else None
    for scale in ('currency_thousands', 'currency_millions', 'currency_billions'):
        if rest in (' '.join(w for w in _measure_key(s).split() if w not in CURRENCY_FILLERS) for s in MEASURE_WORDS['unit'][scale]):
            return scale if which == 'currency' else f"{which}_{scale.split('_')[1]}"
    return None


def quotation_factor(measure, native):
    """The number the framework's value is multiplied by to be quoted as the
    workbook quotes its output: 1 where the two agree, -1 for the other side
    of the trade, 0.001 for thousands; None where no number converts one into
    the other (another currency, per contract, a text nobody has read)."""
    measure, native = measure or {}, native or {}
    if measure.get('currency') != native.get('currency') and measure.get('currency') and native.get('currency'): return None
    if measure.get('quotation_basis') != native.get('quotation_basis'): return None
    held, own = measure.get('unit'), native.get('unit')
    if held != own and (held not in SCALES or own not in SCALES): return None
    factor = SCALES[held] / SCALES[own] if held != own else 1.0
    signs = (measure.get('sign_convention'), native.get('sign_convention'))
    if signs[0] == signs[1]: return factor
    return -factor if signs in OPPOSITE_SIGNS else None


def coerce_convention(path, value):
    """An agent-stated convention as a typed value, or ValueError saying why not."""
    leaf = path.rsplit('.', 1)[-1]
    text = value.strip() if isinstance(value, str) else value
    if leaf in BOOLEAN_LEAVES:
        if type(text) is bool: return text
        vocabulary = {'true': True, 'false': False}
        if leaf == 'payer': vocabulary.update(pay=True, payer=True, receive=False, receiver=False)
        if isinstance(text, str) and text.lower() in vocabulary: return vocabulary[text.lower()]
        raise ValueError('expected true or false' + (' (or pay/receive)' if leaf == 'payer' else ''))
    if leaf == 'fixings':
        if text in ('{}', {}): return {}
        raise ValueError('fixings can only be stated as empty; fixing values must be stored in cells')
    if leaf in FIXED_NUMBERS:
        try: number = float(text)
        except (TypeError, ValueError): raise ValueError('expected a number') from None
        if number not in FIXED_NUMBERS[leaf]:
            raise ValueError(f"only {' or '.join(str(n) for n in FIXED_NUMBERS[leaf])} can be stated without a cell; "
                             'any other value must be stored in the workbook')
        return int(number) if leaf in ('fixing_days', 'gearing') else number
    choices = SCALAR_CHOICES.get(leaf) if path in SCALAR_CONVENTIONS else CONVENTION_LEAVES.get(leaf)
    if choices:
        chosen = canonical_choice(leaf, text)
        if isinstance(chosen, str) and chosen.lower() in choices: chosen = chosen.lower()
        if chosen not in choices: raise ValueError('expected ' + ', '.join(choices))
        return chosen
    if leaf == 'tenor':
        chosen = canonical_choice('tenor', text)
        if not re.fullmatch(r'[1-9]\d*[DWMY]', str(chosen)): raise ValueError('expected a tenor such as 3M')
        return chosen
    if leaf in TEXT_LEAVES:
        if not isinstance(text, str) or not text or len(text) > 60: raise ValueError('expected a short name')
        return text
    raise ValueError('not a convention: a value the trade is priced from must be stored in a workbook cell')


def convention_path(path, family):
    """Is this a place an agent-stated convention may go?"""
    if not isinstance(path, str): return False
    if path in SCALAR_CONVENTIONS: return True
    if family != 'interest_rate_swap' or not valid_path(path, family): return False
    leaf = path.rsplit('.', 1)[-1]
    return leaf in CONVENTION_LEAVES or leaf in BOOLEAN_LEAVES or leaf in TEXT_LEAVES or leaf in FIXED_NUMBERS or leaf == 'fixings'


def _year_fraction(start, end, convention):
    from independent_valuation import year_fraction
    return year_fraction(start, end, convention)


def _iso(value):
    try: return date.fromisoformat(value)
    except (TypeError, ValueError): return None


def _months_between(a, b):
    """Whole months from a to b when b is a month-roll of a, else None."""
    months = (b.year - a.year) * 12 + (b.month - a.month)
    if months <= 0: return None
    import calendar
    last = lambda d: calendar.monthrange(d.year, d.month)[1]
    # The same day of the month, clipped to a shorter month; or month end to month end.
    return months if b.day == min(a.day, last(b)) or (a.day == last(a) and b.day == last(b)) else None


def schedule_tenor(schedule):
    """'3M' for a schedule of regular three-month periods, else None."""
    dates = [_iso(d) for d in schedule or []]
    if len(dates) < 2 or not all(dates): return None
    steps = {_months_between(a, b) for a, b in zip(dates, dates[1:])}
    if len(steps) == 1 and None not in steps: return f'{steps.pop()}M'
    return None


def valuation_dates(values):
    """Every date the valuation reads a curve on: accrual dates, the payment
    dates they roll to and, for a floating leg, each index period's own start
    and end. A curve evaluated on these is never interpolated by the pricer."""
    asof = values.get('valuation_date')
    found = {d for d in (asof, values.get('settlement_date')) if _iso(d)}
    for leg in values.get('legs') or []:
        if not isinstance(leg, dict): continue
        schedule = [d for d in leg.get('schedule') or [] if _iso(d)]
        found.update(schedule)
        plain = leg.get('calendar') == 'NullCalendar' and leg.get('payment_convention') == 'Unadjusted'
        tenor = leg.get('tenor') if re.fullmatch(r'[1-9]\d*[DWMY]', str(leg.get('tenor', ''))) else None
        if (plain and not (leg.get('type') == 'floating' and tenor)) or len(schedule) < 2: continue
        if leg.get('calendar') not in CALENDARS or leg.get('payment_convention') not in CONVENTIONS: continue
        try:
            from independent_valuation import date_tools
            ql, cal, qdate = date_tools(leg)
        except Exception:
            continue
        convention = getattr(ql, leg['payment_convention'])
        for start, end in zip(schedule, schedule[1:]):
            found.add(cal.adjust(qdate(end), convention).ISO())
            if leg.get('type') == 'floating' and tenor and type(leg.get('fixing_days')) is int:
                fixing = cal.advance(qdate(start), -leg['fixing_days'], ql.Days, ql.Preceding)
                value_date = cal.advance(fixing, leg['fixing_days'], ql.Days)
                index_convention = getattr(ql, leg.get('index_convention', leg['payment_convention']), convention)
                found.add(value_date.ISO())
                found.add(cal.advance(value_date, ql.Period(tenor), index_convention, bool(leg.get('end_of_month', False))).ISO())
    return sorted(d for d in found if asof and d >= asof)


def _discount_from_zero(rate, t, compounding):
    if compounding == 'continuous': return math.exp(-rate * t)
    if compounding == 'annual': return (1 + rate) ** (-t)
    return 1 / (1 + rate * t)


def _zero_from_discount(factor, t, compounding):
    if compounding == 'continuous': return -math.log(factor) / t
    if compounding == 'annual': return factor ** (-1 / t) - 1
    return (1 / factor - 1) / t


def _interpolate(xs, ys, x, *, flat):
    """Linear in y between nodes. Outside them: the end value when `flat`, else None."""
    if x <= xs[0]: return ys[0] if flat or x == xs[0] else None
    if x >= xs[-1]: return ys[-1] if flat or x == xs[-1] else None
    import bisect
    i = bisect.bisect_right(xs, x)
    w = (x - xs[i - 1]) / (xs[i] - xs[i - 1])
    return ys[i - 1] * (1 - w) + ys[i] * w


CURVE_DESCRIPTIONS = {'linear_zero': 'linear in the zero rate', 'log_linear_discount': 'log-linear in the discount factor'}
DAY_COUNT_NAMES = {'Actual365Fixed': 'Actual/365 (Fixed)', 'Actual360': 'Actual/360', 'Thirty360BondBasis': '30/360 (bond basis)'}


def resolve_curve(curve, asof, needed, path, note, problem, where, freeze=lambda path: None):
    """A curve as the workbook holds it, as the dated discount factors the pricer reads.

    Dates with discount factors, log-linear, pass through. Anything else -
    tenors instead of dates, zero rates instead of discount factors, a
    different interpolation - is evaluated here, exactly, on every date the
    valuation uses. The pricer then finds each date at a node and never
    interpolates, so the workbook's own interpolation is what is priced.
    Returns (curve, description or None).
    """
    curve = dict(curve)
    for leaf in ('interpolation', 'compounding', 'day_count', 'type'):
        if leaf in curve: curve[leaf] = canonical_choice(leaf, curve[leaf])
    def default(leaf, value, reason):
        if missing(curve.get(leaf)):
            curve[leaf] = value
            note(f'{path}.{leaf}', value, 'assumed', reason)
    has_nodes = any(not missing(curve.get(k)) for k in ('dates', 'times', 'discount_factors', 'zero_rates'))
    if not has_nodes:
        if missing(curve.get('rate')): return curve, None
        default('day_count', 'Actual365Fixed', 'No day count is stored for the flat rate; time is measured Actual/365 (Fixed)')
        compounding = curve.pop('compounding', None)
        if curve.get('type') == 'flat_continuous' and compounding in (None, 'continuous'): return curve, None
        if missing(curve.get('type')) and compounding in (None, 'continuous'):
            curve['type'] = 'flat_continuous'
            note(f'{path}.type', 'flat_continuous', 'assumed' if compounding is None else 'derived',
                 'One rate is stored for the whole curve' + ('; it is taken as continuously compounded' if compounding is None else ''))
            return curve, None
        # One rate, not continuously compounded: a zero curve with one node.
        curve = {'times': [1.0], 'zero_rates': [curve['rate']], 'compounding': compounding or 'continuous',
                 'day_count': curve['day_count'], 'interpolation': 'linear_zero'}
    xs_dates, times = curve.get('dates'), curve.get('times')
    factors, zeros = curve.get('discount_factors'), curve.get('zero_rates')
    if not missing(factors) and not missing(zeros):
        problem(f'{path}: both discount factors and zero rates are mapped; keep one'); return curve, None
    ys = factors if not missing(factors) else zeros
    if missing(ys):
        problem(f'{path}: node {"dates" if not missing(xs_dates) else "tenors"} are mapped without the discount factors or zero rates at them')
        return curve, None
    if missing(xs_dates) and missing(times):
        problem(f'{path}: {"discount factors" if not missing(factors) else "zero rates"} are mapped without the dates or tenors '
                'they belong to; map the node dates (dates) or the tenors in years (times) beside them')
        return curve, None
    if not missing(xs_dates) and not missing(times):
        problem(f'{path}: both node dates and node times are mapped; keep one'); return curve, None
    by_date = not missing(xs_dates)
    xs = xs_dates if by_date else times
    if not isinstance(xs, list) or not isinstance(ys, list) or len(xs) != len(ys) or not xs:
        problem(f'{path}: {len(xs) if isinstance(xs, list) else 1} node {"dates" if by_date else "times"} against '
                f'{len(ys) if isinstance(ys, list) else 1} values; the two ranges must be the same length')
        return curve, None
    if any(not numeric(y) for y in ys) or (not by_date and any(not numeric(x) for x in xs)) \
            or (by_date and any(_iso(x) is None for x in xs)):
        problem(f'{path}: curve nodes must be {"dates" if by_date else "numbers"} against numbers'); return curve, None
    # A convention the framework cannot evaluate leaves the curve as held. Say
    # which one: the specification check that follows only sees its symptoms
    # (no dated nodes, the wrong interpolation) and cannot name the cause.
    def unknown(leaf, value, choices):
        problem(f'{path}.{leaf}: {quoted(value)} is not a {leaf.replace("_", " ")} the framework knows '
                f'({", ".join(choices)}); the curve is left as the workbook holds it')
        return curve, None
    default('day_count', 'Actual365Fixed', 'No day count is stored for the curve; node times are measured Actual/365 (Fixed)')
    if curve['day_count'] not in DAY_COUNTS: return unknown('day_count', curve['day_count'], DAY_COUNTS)
    as_zero = not missing(zeros)
    stated = not missing(curve.get('interpolation'))
    if not stated: curve['interpolation'] = 'linear_zero' if as_zero else 'log_linear_discount'
    if curve['interpolation'] not in INTERPOLATIONS: return unknown('interpolation', curve['interpolation'], INTERPOLATIONS)
    if as_zero: default('compounding', 'continuous', 'No compounding is stored for the zero rates; they are taken as continuously compounded')
    compounding = curve.get('compounding') or 'continuous'
    if compounding not in COMPOUNDINGS: return unknown('compounding', compounding, COMPOUNDINGS)

    if by_date and not as_zero and curve['interpolation'] == 'log_linear_discount':
        # Already what the pricer reads. A curve that starts after the
        # valuation date gains the node every curve has by definition.
        dates, values = list(xs), list(ys)
        if asof and dates[0] > asof:
            dates.insert(0, asof); values.insert(0, 1)
            note(f'{path}.dates', dates, 'derived', 'The first stored node is after the valuation date; the valuation date '
                                                   'is added with discount factor 1, which it has by definition')
            freeze(path)
        if not stated:
            between = [d for d in needed if dates[0] <= d <= dates[-1] and d not in set(dates)]
            note(f'{path}.interpolation', 'log_linear_discount', 'assumed',
                 (f'No interpolation is stored. {len(between)} of the dates the valuation uses fall between curve nodes '
                  f'(first {between[0]}); the discount factor there is interpolated log-linearly') if between else
                 'No interpolation is stored; every date the valuation uses is a curve node, so none is applied')
        return {'type': curve.get('type') or 'dated_discount_factors', 'dates': dates, 'discount_factors': values,
                'day_count': curve['day_count'], 'interpolation': 'log_linear_discount'}, None
    if not stated:
        note(f'{path}.interpolation', curve['interpolation'], 'assumed', 'No interpolation is stored; values between nodes are taken '
             + CURVE_DESCRIPTIONS[curve['interpolation']])

    if not asof or _iso(asof) is None:
        problem(f'{path}: the curve cannot be evaluated without a valuation date'); return curve, None
    node_times = [_year_fraction(asof, x, curve['day_count']) for x in xs] if by_date else [float(x) for x in xs]
    if any(b <= a for a, b in zip(node_times, node_times[1:])) or node_times[0] < 0:
        problem(f'{path}: curve nodes must increase from the valuation date'); return curve, None
    if curve['interpolation'] == 'linear_zero':
        pairs = [(t, y if as_zero else _zero_from_discount(y, t, compounding)) for t, y in zip(node_times, ys) if as_zero or t > 0]
        if not pairs: problem(f'{path}: no curve node after the valuation date'); return curve, None
        ts, zs = [t for t, _ in pairs], [z for _, z in pairs]
        def factor(t): return 1.0 if t == 0 else _discount_from_zero(_interpolate(ts, zs, t, flat=True), t, compounding)
        outside = lambda t: t > ts[-1]
    else:
        pairs = [(t, math.log(_discount_from_zero(y, t, compounding) if as_zero else y)) for t, y in zip(node_times, ys)]
        if pairs[0][0] > 0: pairs.insert(0, (0.0, 0.0))
        ts, logs = [t for t, _ in pairs], [v for _, v in pairs]
        def factor(t):
            value = _interpolate(ts, logs, t, flat=False)
            return None if value is None else math.exp(value)
        outside = lambda t: False
    dates, values, beyond = [], [], []
    for day in needed:
        t = _year_fraction(asof, day, curve['day_count'])
        value = factor(t)
        if value is None:
            problem(f'{path}: the curve ends before {day}, which the valuation needs'); return curve, None
        if outside(t): beyond.append(day)
        dates.append(day); values.append(1 if day == asof else value)
    if len(dates) < 2:
        problem(f'{path}: no valuation date beyond the valuation date to evaluate the curve on'); return curve, None
    shape = (f"{'zero rates' if as_zero else 'discount factors'} against {'dates' if by_date else 'tenors in years'}")
    method = (f"{CURVE_DESCRIPTIONS[curve['interpolation']]}"
              + (f", {compounding} compounding" if as_zero or curve['interpolation'] == 'linear_zero' else '')
              + f", time measured {DAY_COUNT_NAMES[curve['day_count']]}")
    description = {'held_as': shape, 'source': where.get('source') or 'the mapped curve cells', 'interpolation': curve['interpolation'],
                   'compounding': compounding if as_zero or curve['interpolation'] == 'linear_zero' else None,
                   'day_count': curve['day_count'], 'source_nodes': len(xs), 'evaluated_on': len(dates),
                   'extrapolated': beyond,
                   'text': (f"The workbook holds this curve as {shape} ({where.get('source') or 'mapped cells'}). The framework "
                            f"evaluated it ({method}) on the {len(dates)} dates the valuation uses, so no value is interpolated "
                            'by the pricer.' + (f" {len(beyond)} date(s) lie beyond the last node, where the last zero rate is held flat."
                                                if beyond else ''))}
    # The mapped cells are what the curve was evaluated FROM; the nodes the
    # pricer reads are the framework's. One entry for the whole curve says so,
    # and the mapped cells are never written back over.
    freeze(path)
    note(path, f'{len(dates)} dated discount factors', 'derived', description['text'], covers_children=True)
    return {'type': 'dated_discount_factors', 'dates': dates, 'discount_factors': values,
            'day_count': curve['day_count'], 'interpolation': 'log_linear_discount'}, description


def complete(adapter, values, provenance, conventions=()):
    """Values and provenance as mapped -> what the pricer consumes.

    Returns {'inputs', 'provenance', 'assumptions', 'issues', 'resolved_curves'}.
    `assumptions` is every inferred, derived and assumed entry in the order it
    was made; `issues` are faults in what was mapped that no neutral reading
    repairs (curve ranges of different lengths, a broken schedule).
    """
    from pricing_engine import ADAPTERS, LEG_SHAPES, family_of
    values, provenance = copy.deepcopy(values), copy.deepcopy(provenance)
    family = family_of(adapter) if adapter else None
    assumptions, issues, resolved = [], [], {}

    def source_of(path):
        s = provenance.get(path) or {}
        return f"{s['sheet']}!{s.get('range', s.get('cell'))}" if s.get('sheet') else None

    def note(path, value, status, reason, **extra):
        entry = {'path': path, 'value': value, 'status': status, 'reason': reason, **extra}
        assumptions.append(entry)
        kept = {k: v for k, v in (provenance.get(path) or {}).items() if k in ('sheet', 'range', 'cell')} \
            if status == 'derived' else {}
        provenance[path] = {**kept, 'value': value, 'status': status, 'reason': reason,
                            **{k: v for k, v in extra.items() if k in ('sheet', 'cell', 'range', 'covers_children') and v}}

    def freeze(path):
        """Cells a value was worked out FROM are read, never written back."""
        for key, source in provenance.items():
            if key.startswith(path + '.') and source.get('path'): source['read_only'] = True

    # 1. What the agent read from the formulas, wherever no cell supplies it.
    for item in conventions or ():
        path, value = item['path'], item['value']
        try:
            present = not missing(get_path(values, path))
        except (KeyError, IndexError, TypeError):
            present = False
        if present: continue
        if path in SCALAR_CONVENTIONS: values[path] = value
        else: set_path(values, path, value)
        note(path, value, 'inferred', item['reason'], sheet=item.get('sheet'), cell=item.get('cell'))

    if family == 'interest_rate_swap' and isinstance(values.get('legs'), list) and any(isinstance(l, dict) and l for l in values['legs']):
        _complete_swap(adapter, values, provenance, note, issues.append, source_of, resolved, LEG_SHAPES, freeze)
    elif family == 'interest_rate_swap' and isinstance(values.get('discount_curve'), dict):
        asof = values.get('valuation_date')
        values['discount_curve'], description = resolve_curve(
            values['discount_curve'], asof, valuation_dates(values), 'discount_curve', note, issues.append,
            _curve_context(values['discount_curve'], 'discount_curve', source_of), freeze)
        if description: resolved['discount_curve'] = description
    return {'inputs': values, 'provenance': provenance, 'assumptions': assumptions,
            'issues': list(dict.fromkeys(issues)), 'resolved_curves': resolved}


def _curve_context(curve, path, source_of):
    parts = [source_of(f'{path}.{leaf}') for leaf in ('dates', 'times', 'discount_factors', 'zero_rates')]
    return {'source': ' and '.join(p for p in parts if p) or None, 'interpolation_stated': not missing((curve or {}).get('interpolation'))}


def _complete_swap(adapter, values, provenance, note, problem, source_of, resolved, leg_shapes, freeze):
    asof = values.get('valuation_date')
    legs = values['legs']
    for i, leg in enumerate(legs):
        if not isinstance(leg, dict): legs[i] = {}
    def has(leg, key): return not missing(leg.get(key)) if key != 'fixings' else isinstance(leg.get(key), dict)

    # Types first: a position cell, the defaults and the curve all depend on them.
    for i, leg in enumerate(legs):
        if has(leg, 'type'): leg['type'] = canonical_choice('type', leg['type']); continue
        fixed = any(has(leg, k) for k in ('rate', 'rate_percent'))
        floating = any(has(leg, k) for k in ('index', 'tenor', 'fixing_days', 'forward_curve', 'fixings', 'spread',
                                              'spread_bp', 'gearing', 'index_convention'))
        if fixed != floating:
            leg['type'] = 'fixed' if fixed else 'floating'
            note(f'legs[{i}].type', leg['type'], 'derived', 'Follows from the fields mapped for this leg: '
                 + ('a fixed rate' if fixed else 'an index, spread or projection curve'))
    shape = list(leg_shapes.get(adapter, []))
    untyped = [i for i, leg in enumerate(legs) if not has(leg, 'type')]
    if len(shape) == len(legs) and len(untyped) == 1:
        remaining = list(shape)
        for leg in legs:
            if has(leg, 'type') and leg['type'] in remaining: remaining.remove(leg['type'])
        if len(remaining) == 1:
            legs[untyped[0]]['type'] = remaining[0]
            others = [l['type'] for l in legs if has(l, 'type')]
            note(f'legs[{untyped[0]}].type', remaining[0], 'derived',
                 (f'The other leg is {others[0]}; this model has one leg of each type' if others
                  else f'The identified model is a single {remaining[0]} leg'))

    for i, leg in enumerate(legs):
        prefix = f'legs[{i}]'
        # Units the workbook holds a number in.
        if has(leg, 'rate_percent') and not has(leg, 'rate') and numeric(leg['rate_percent']):
            leg['rate'] = leg['rate_percent'] / 100
            note(f'{prefix}.rate', leg['rate'], 'derived', f"Stored in percent ({leg['rate_percent']:g}); divided by 100",
                 **_cells(provenance, f'{prefix}.rate_percent'))
        if has(leg, 'spread_bp') and not has(leg, 'spread') and numeric(leg['spread_bp']):
            leg['spread'] = leg['spread_bp'] / 10000
            note(f'{prefix}.spread', leg['spread'], 'derived', f"Stored in basis points ({leg['spread_bp']:g}); divided by 10,000",
                 **_cells(provenance, f'{prefix}.spread_bp'))
        # The schedule, from however the workbook lays out its periods.
        ends, starts, start = leg.get('accrual_ends'), leg.get('accrual_starts'), leg.get('start_date')
        if not has(leg, 'schedule') and isinstance(ends, list) and ends:
            first = starts[0] if isinstance(starts, list) and starts else start
            if missing(first):
                problem(f'{prefix}.schedule: accrual end dates are mapped without the first accrual start; map '
                        'accrual_starts or start_date as well')
            else:
                if isinstance(starts, list) and (len(starts) != len(ends) or any(s != e for s, e in zip(starts[1:], ends))):
                    problem(f'{prefix}.schedule: the accrual start and end columns do not describe back-to-back periods')
                leg['schedule'] = [first, *ends]
                origin = 'accrual_starts' if isinstance(starts, list) and starts else 'start_date'
                note(f'{prefix}.schedule', leg['schedule'], 'derived',
                     f"First accrual start ({source_of(f'{prefix}.{origin}') or origin}) followed by every accrual end "
                     f"({source_of(f'{prefix}.accrual_ends') or 'accrual_ends'})", **_cells(provenance, f'{prefix}.accrual_ends'))
        elif has(leg, 'schedule') and isinstance(leg['schedule'], list) and not missing(start) and _iso(start) \
                and _iso(leg['schedule'][0]) and start < leg['schedule'][0]:
            leg['schedule'] = [start, *leg['schedule']]
            note(f'{prefix}.schedule', leg['schedule'], 'derived',
                 f"The mapped column holds the period ends; the start date ({source_of(f'{prefix}.start_date') or 'start_date'}) "
                 'is the first accrual start', **_cells(provenance, f'{prefix}.schedule'))
        for leaf in ('day_count', 'calendar', 'payment_convention', 'index_convention'):
            if has(leg, leaf): leg[leaf] = canonical_choice(leaf, leg[leaf])
        if not has(leg, 'calendar'):
            leg['calendar'] = 'NullCalendar'
            note(f'{prefix}.calendar', 'NullCalendar', 'assumed', 'No holiday calendar is stored; the schedule dates are used exactly as the workbook holds them')
        if not has(leg, 'payment_convention'):
            leg['payment_convention'] = 'Unadjusted'
            note(f'{prefix}.payment_convention', 'Unadjusted', 'assumed', 'No business-day convention is stored; each coupon is paid on its accrual end date as held')
        if leg.get('type') == 'floating':
            if not has(leg, 'index'):
                leg['index'] = ' '.join(x for x in (values.get('currency') if isinstance(values.get('currency'), str) else None, 'term index') if x)
                note(f'{prefix}.index', leg['index'], 'assumed', 'No index name is stored; the name only labels the projected rate and carries no convention')
            if has(leg, 'tenor'): leg['tenor'] = canonical_choice('tenor', leg['tenor'])
            elif schedule_tenor(leg.get('schedule')):
                leg['tenor'] = schedule_tenor(leg['schedule'])
                note(f'{prefix}.tenor', leg['tenor'], 'derived', 'Every accrual period in the schedule is this long, and the index is projected over its accrual period')
            if 'fixing_days' not in leg or missing(leg['fixing_days']):
                leg['fixing_days'] = 0
                note(f'{prefix}.fixing_days', 0, 'assumed', 'No fixing lag is stored; each rate is set at the start of its accrual period')
            if not isinstance(leg.get('fixings'), dict):
                leg['fixings'] = {}
                note(f'{prefix}.fixings', {}, 'assumed', 'No historical fixings are stored; every coupon is projected from the curve')
            if not has(leg, 'gearing'):
                leg['gearing'] = 1
                note(f'{prefix}.gearing', 1, 'assumed', 'No gearing is stored; the index rate is taken once')
            if not has(leg, 'spread'):
                leg['spread'] = 0.0
                note(f'{prefix}.spread', 0.0, 'assumed', 'No spread over the index is stored')

    # One notional for the swap, and the other side of a two-leg position.
    with_notional = [l for l in legs if has(l, 'notional')]
    if len(with_notional) == 1 and len(legs) == 2:
        i = next(i for i, l in enumerate(legs) if not has(l, 'notional'))
        legs[i]['notional'] = copy.deepcopy(with_notional[0]['notional'])
        origin = provenance.get(f'legs[{1 - i}].notional') or {}
        note(f'legs[{i}].notional', legs[i]['notional'], 'derived', 'The workbook stores one notional; both legs of the swap use it',
             **{k: origin[k] for k in ('sheet', 'range', 'cell') if origin.get(k)})
        # The one cell is this leg's source too, so a scenario that scales the
        # notional writes it once and both legs follow, as in the workbook.
        if origin.get('path'):
            provenance[f'legs[{i}].notional'].update(path=f'legs[{i}].notional',
                                                     **({'read_only': True} if origin.get('read_only') else {}))
    for i, leg in enumerate(legs):
        if isinstance(leg.get('payer'), str):
            sides = position_sides(leg['payer'])
            if leg.get('type') in sides:
                text, leg['payer'] = leg['payer'], sides[leg['type']]
                note(f'legs[{i}].payer', leg['payer'], 'derived',
                     f'The workbook states the position once for the whole swap ("{text}"); this is the {leg["type"]} leg',
                     **_cells(provenance, f'legs[{i}].payer'))
            else:
                problem(f'legs[{i}].payer: "{leg["payer"]}" does not say which side the {leg.get("type") or "untyped"} leg is on')
                leg.pop('payer')
    decided = [l for l in legs if type(l.get('payer')) is bool]
    if len(decided) == 1 and len(legs) == 2:
        i = next(i for i, l in enumerate(legs) if type(l.get('payer')) is not bool)
        legs[i]['payer'] = not decided[0]['payer']
        note(f'legs[{i}].payer', legs[i]['payer'], 'derived', 'The other leg of a two-leg swap: one side pays, the other receives')

    if missing(values.get('settlement_date')) and asof:
        values['settlement_date'] = asof
        note('settlement_date', asof, 'assumed', 'No settlement date is stored; cash flows are valued from the valuation date')
    if type(values.get('include_settlement_date_flows')) is not bool:
        values['include_settlement_date_flows'] = False
        on_date = sum(1 for leg in legs for d in (leg.get('schedule') or [])[1:] if d == values.get('settlement_date'))
        note('include_settlement_date_flows', False, 'assumed',
             'Not stored; a payment falling on the settlement date itself is treated as already settled'
             + (f'. {on_date} payment(s) fall on that date, so this choice changes the value' if on_date
                else '. No payment falls on that date, so the choice does not change the value'))

    # Curves last: they are evaluated on the dates the legs have just fixed.
    needed = valuation_dates(values)
    discount = values.get('discount_curve')
    if isinstance(discount, dict):
        values['discount_curve'], description = resolve_curve(discount, asof, needed, 'discount_curve', note, problem,
                                                              _curve_context(discount, 'discount_curve', source_of), freeze)
        if description: resolved['discount_curve'] = description
    for i, leg in enumerate(legs):
        if leg.get('type') != 'floating': continue
        path = f'legs[{i}].forward_curve'
        own = leg.get('forward_curve') if isinstance(leg.get('forward_curve'), dict) else {}
        # Conventions alone are not a curve: with no nodes and no rate of its
        # own, the leg projects from the discount curve like any single-curve workbook.
        if any(not missing(own.get(k)) for k in ('dates', 'times', 'discount_factors', 'zero_rates', 'rate')):
            leg['forward_curve'], description = resolve_curve(own, asof, needed, path, note, problem,
                                                              _curve_context(own, path, source_of), freeze)
            if description: resolved[path] = description
        elif isinstance(values.get('discount_curve'), dict) and values['discount_curve']:
            leg['forward_curve'] = copy.deepcopy(values['discount_curve'])
            note(path, 'the discount curve', 'assumed', 'No separate projection curve is stored; the index is projected from the '
                                                        'discount curve (single-curve valuation)', covers_children=True)
            if 'discount_curve' in resolved: resolved[path] = resolved['discount_curve']
    for leg in legs:
        for key in AS_BUILT_LEG_FIELDS: leg.pop(key, None)


def _cells(provenance, path):
    source = provenance.get(path) or {}
    return {k: source[k] for k in ('sheet', 'range', 'cell') if source.get(k)}


def output_measure(adapter, measure, currency, sources=None):
    """The four fields a comparison needs, with the family's own quotation
    wherever the workbook does not state one. Returns (measure, assumptions).

    A stated field is read for what it names (MEASURE_WORDS), in the family's
    own terms (FAMILY_EQUIVALENTS): a spelling of the family's own quotation is
    that quotation; another recognised quotation stays under its canonical
    name, and the comparison converts it (quotation_factor) or says the two
    differ; a text the framework cannot read stays as the workbook wrote it,
    and the value comparison waits for someone to settle it. `sources` says
    where each stated field was read from; it is kept for callers that pass it."""
    from pricing_engine import family_of
    family = family_of(adapter) if adapter else None
    native = NATIVE_MEASURE.get(family)
    measure, assumed = dict(measure), []
    if not native: return measure, assumed
    same = equivalents(adapter)
    for field, value in native.items():
        held = measure.get(field)
        if missing(held) or held == value: continue
        spelled = measure_spelling(field, held, currency)
        spelled = (same.get(field) or {}).get(spelled, spelled)
        # "NPV" is npv and "Receive minus pay" is receive_minus_pay: a spelling.
        if spelled == value:
            measure[field] = value
        # A swap's position cell says which side is paid. The legs take their
        # direction from that same cell, so the value is receive minus pay.
        elif field == 'sign_convention' and family == 'interest_rate_swap' and position_sides(held):
            measure[field] = value
            assumed.append({'path': 'output.sign_convention', 'value': value, 'status': 'derived',
                            'reason': f'The workbook states the position ("{held}"), and each leg takes its direction from it; '
                                      'valued from that side, the output is what is received less what is paid'})
        elif spelled is None:
            measure[field] = ' '.join(str(held).split())
        else:
            measure[field] = spelled
    if missing(measure.get('currency')) and isinstance(currency, str) and not missing(currency):
        measure['currency'] = currency
        assumed.append({'path': 'output.currency', 'value': currency, 'status': 'derived',
                        'reason': 'The valuation is in the currency the workbook stores for the trade'})
    for key, value in native.items():
        if missing(measure.get(key)) or measure.get(key) == 'unresolved':
            measure[key] = value
            assumed.append({'path': f'output.{key}', 'value': value, 'status': 'assumed',
                            'reason': 'The workbook does not state how its output is quoted; it is compared on the '
                                      "model's own basis, and a difference of sign or scale shows in the comparison"})
    return measure, assumed
