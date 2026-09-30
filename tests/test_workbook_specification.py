"""Extraction failures seen in the original incomplete IRS workbook."""
from datetime import datetime

from openpyxl import Workbook
from openpyxl.workbook.defined_name import DefinedName

from workbook_execution import inspect_workbook, trace_output
from workbook_specification import extract_structured, validate_inputs


def save(tmp_path, populate):
    book = Workbook()
    populate(book.active, book)
    path = tmp_path / 'input.xlsx'
    book.save(path)
    return inspect_workbook(path)


def test_headers_and_documentation_are_not_numeric_inputs(tmp_path):
    def populate(s, b):
        s.append(['discount_factor','present_value'])
        s.append(['day_count','Inputs!B20'])
        s.append(['day_count','Actual365Fixed'])
        s.append(['include_settlement_date_flows',False])
        s['E1'] = '=COUNTIF(B1:B4,"Not supplied")'
    result = save(tmp_path, populate)
    assert 'discount_factor' not in result['input_candidates']
    assert result['ambiguous_inputs'] == []
    assert result['suggested_inputs']['include_settlement_date_flows']['value'] is False
    assert result['blocked'] == []


def test_merged_label_and_linked_summary_resolve_one_original(tmp_path):
    def populate(s, b):
        s.merge_cells('A1:B1'); s['A1'] = 'spot'; s['C1'] = 100
        s['A2'] = 'spot'; s['B2'] = '=C1'
        b.defined_names.add(DefinedName('spot_price', attr_text="'Sheet'!$C$1"))
        s['D4'] = '=SUM(C1:C2)'
    result = save(tmp_path, populate)
    assert len(result['input_candidates']['spot']) == 1
    assert result['suggested_inputs']['spot']['cell'] == 'C1'
    assert ('Sheet','C1') in trace_output(result, {'sheet':'Sheet','cell':'D4'})


def test_structured_data_retain_types_and_provenance(tmp_path):
    def populate(s, b):
        s.append(['type','floating'])
        s.append(['payer','receive'])
        s.append(['fixings','{}'])
        s.append(['day_count','Actual365Fixed'])
        s.append(['date',datetime(2026,1,15)])
        s.append(['date',datetime(2026,4,15)])
    result = save(tmp_path, populate)
    mappings = [{'path':f'legs[0].{p}','sheet':'Sheet','range':r} for p,r in [
        ('type','B1'),('payer','B2'),('fixings','B3'),('day_count','B4'),('schedule','B5:B6')]]
    values, provenance, errors = extract_structured(result['workbook_evidence'], mappings)
    assert errors == []
    assert values['legs'][0]['payer'] is False
    assert values['legs'][0]['fixings'] == {}
    assert values['legs'][0]['schedule'] == ['2026-01-15','2026-04-15']
    assert provenance['legs[0].schedule']['range'] == 'B5:B6'


def test_formula_and_missing_source_cannot_be_structured_inputs(tmp_path):
    result = save(tmp_path, lambda s,b: s.append(['Not supplied','=1+2']))
    values, sources, errors = extract_structured(result['workbook_evidence'], [
        {'path':'discount_curve.rate','sheet':'Sheet','range':'B1'},
        {'path':'legs[0].index','sheet':'Sheet','range':'A1'}])
    assert not values and not sources and len(errors) == 2


def test_lattice_inputs_are_checked_by_kind_not_by_presence_alone():
    from conftest import make_tree_inputs
    assert validate_inputs('crr_american_futures', make_tree_inputs()) == []
    def issues(**override):
        return validate_inputs('crr_american_futures', make_tree_inputs(**override))
    assert any(i.startswith('steps:') for i in issues(steps=1))
    assert any(i.startswith('steps:') for i in issues(steps=5001))
    assert any(i.startswith('steps:') for i in issues(steps=30.0))
    assert any(i.startswith('steps:') for i in issues(steps=True))
    assert any(i.startswith('exercise_style:') for i in issues(exercise_style='bermudan'))
    assert any(i.startswith('premium_style:') for i in issues(premium_style='Futures_Style'))
    assert any(i.startswith('terminal_smoothing:') for i in issues(terminal_smoothing='richardson'))
    assert any(i.startswith('forward:') for i in issues(forward=-1))


def test_stored_choices_are_lowercased_and_excel_step_counts_become_integers():
    from workbook_specification import make_specification
    inspection = {'workbook_sha256': '0' * 64, 'workbook_evidence': {'cells': [], 'truncated': False},
                  'suggested_inputs': {k: {'value': v, 'sheet': 'Inputs', 'cell': 'B1'} for k, v in
                                       {'option_type': 'Call', 'exercise_style': 'American', 'premium_style': 'FUTURES_STYLE',
                                        'terminal_smoothing': 'Black76_Step_N_Minus_1', 'steps': 30.0, 'forward': 61.774}.items()}}
    values = make_specification(inspection, 'crr_american_futures')['inputs']
    assert values['option_type'] == 'call' and values['exercise_style'] == 'american'
    assert values['premium_style'] == 'futures_style' and values['terminal_smoothing'] == 'black76_step_n_minus_1'
    assert values['steps'] == 30 and type(values['steps']) is int


def test_malformed_leg_inputs_are_diagnostics_not_exceptions():
    for legs in (None,'Not supplied',{},[None]):
        assert validate_inputs('fixed_float_irs', {'legs':legs})


def test_declared_flat_curve_is_valid_without_invented_nodes():
    p = {'valuation_date':'2026-01-15','currency':'ZAR','settlement_date':'2026-01-16',
         'include_settlement_date_flows':False,
         'discount_curve':{'type':'flat_continuous','rate':0.07,'day_count':'Actual365Fixed'},
         'legs':[{'type':'fixed','payer':False,'notional':100,'rate':0.075,
                  'schedule':['2026-01-15','2026-04-15'], 'calendar':'NullCalendar',
                  'payment_convention':'Unadjusted','day_count':'Actual365Fixed'}]}
    assert validate_inputs('fixed_leg_pv', p) == []
    p['legs'][0]['day_count'] = 365
    assert any('day_count' in issue for issue in validate_inputs('fixed_leg_pv', p))


def test_a_percentage_stored_as_a_whole_number_is_refused_not_rescaled():
    """5 for 5% priced a nonsense 36.99 in a stress run, confirmed by an
    independent check that read the same wrong input."""
    base = {'valuation_date': '2026-01-02', 'currency': 'USD', 'expiry_date': '2026-12-31', 'day_count': 'Actual365Fixed',
            'spot': 100, 'strike': 105, 'volatility': 0.2, 'risk_free_rate': 0.05, 'dividend_yield': 0.01, 'option_type': 'call'}
    assert validate_inputs('black_scholes_merton', base) == []
    issues = validate_inputs('black_scholes_merton', {**base, 'risk_free_rate': 5, 'volatility': 20, 'dividend_yield': 1.5})
    assert 'risk_free_rate: 5 looks like a percentage; a decimal is required (0.05 for 5%)' in issues
    assert 'volatility: 20 looks like a percentage; a decimal is required (0.2 for 20%)' in issues
    assert any(i.startswith('dividend_yield: 1.5 looks like a percentage') for i in issues)
    # A volatile underlying and a deeply negative rate are real, not percentages.
    assert validate_inputs('black_scholes_merton', {**base, 'volatility': 1.2, 'risk_free_rate': -0.5}) == []


def test_a_percentage_is_refused_in_swaps_and_recipes_too():
    from conftest import make_recipe, make_recipe_inputs, make_swap_inputs
    from pricing_recipes import validate_recipe_inputs
    swap = make_swap_inputs()
    swap['legs'][0]['rate'] = 7.5
    swap['legs'][1]['spread'] = 5
    issues = validate_inputs('fixed_float_irs', swap)
    assert any(i.startswith('legs[0].rate: 7.5 looks like a percentage') for i in issues)
    assert any(i.startswith('legs[1].spread: 5 looks like a percentage') for i in issues)
    recipe_issues = validate_recipe_inputs(make_recipe(), make_recipe_inputs(risk_free_rate=5, volatility=25))
    assert any(i.startswith('risk_free_rate: 5 looks like a percentage') for i in recipe_issues)
    assert any(i.startswith('volatility: 25 looks like a percentage') for i in recipe_issues)
