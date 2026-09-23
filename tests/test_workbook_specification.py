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
