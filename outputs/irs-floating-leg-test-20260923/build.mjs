import fs from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { Workbook, SpreadsheetFile } from '@oai/artifact-tool';

const outDir = path.dirname(fileURLToPath(import.meta.url));
const wb = Workbook.create();
const calc = wb.worksheets.add('Calculator');
const inputs = wb.worksheets.add('Inputs');
const flows = wb.worksheets.add('Cashflows');
const validation = wb.worksheets.add('Validation');
const docs = wb.worksheets.add('Documentation');

const navy = '#18354A';
const blue = '#0000FF';
const teal = '#DDEDEB';
const amber = '#FFF3D6';
const red = '#FCE4D6';
const paleBlue = '#EDF5FC';
const grey = '#F3F6F8';
const black = '#172F40';
const money = '#,##0.00;(#,##0.00);"-"';

function setBase(sheet, range, lastCol = 'H', lastRow = 50) {
  sheet.showGridLines = false;
  sheet.getRange(`A1:${lastCol}${lastRow}`).format.font = { name: 'Arial', size: 10, color: black };
  sheet.getRange(`A1:${lastCol}${lastRow}`).format.verticalAlignment = 'center';
}
function widths(sheet, pairs) {
  for (const [col, width] of Object.entries(pairs)) sheet.getRange(`${col}:${col}`).format.columnWidth = width;
}
function mergeText(sheet, range, text) {
  sheet.getRange(range).merge();
  sheet.getRange(range).values = [[text]];
}
function band(sheet, range, text) {
  mergeText(sheet, range, text);
  sheet.getRange(range).format.fill = navy;
  sheet.getRange(range).format.font = { name: 'Arial', size: 10, color: '#FFFFFF', bold: true };
}
function header(sheet, range) {
  sheet.getRange(range).format.fill = teal;
  sheet.getRange(range).format.font = { name: 'Arial', size: 10, color: black, bold: true };
  sheet.getRange(range).format.horizontalAlignment = 'center';
  sheet.getRange(range).format.wrapText = true;
  sheet.getRange(range).format.borders = { preset: 'outside', style: 'thin', color: '#9FB4C1' };
}
function inputStyle(sheet, range) {
  sheet.getRange(range).format.fill = paleBlue;
  sheet.getRange(range).format.font = { name: 'Arial', size: 10, color: blue };
}
function missingStyle(sheet, range) {
  sheet.getRange(range).format.fill = amber;
  sheet.getRange(range).format.font = { name: 'Arial', size: 10, color: blue, bold: true };
}

// Calculator: primary framework-facing sheet with exact G15:G17 positions.
setBase(calc, 'A1:H40');
widths(calc, { A: 22, B: 16, C: 18, D: 18, E: 25, F: 17, G: 20, H: 32 });
band(calc, 'A1:H1', 'Floating-leg IRS test case');
calc.getRange('A1:H1').format.rowHeight = 34;
calc.getRange('A1:H1').format.font.size = 16;
mergeText(calc, 'A2:H2', 'Deliberately incomplete test workbook. It contains a synthetic one-sided stream for formula tracing, but it does not contain enough terms to value a net IRS.');
calc.getRange('A2:H2').format.wrapText = true;
calc.getRange('A2:H2').format.rowHeight = 34;
band(calc, 'A4:C4', 'Core inputs');
band(calc, 'E4:H4', 'Available outputs');
const core = [
  ['valuation_date', new Date('2026-01-15T00:00:00Z')],
  ['currency', 'ZAR'],
  ['notional', 10000000],
  ['coupon_rate_placeholder', 0.075],
  ['flat_discount_rate', 0.07],
  ['day_count_denominator', 365],
  ['principal_exchange', 0],
];
core.forEach(([label, value], i) => {
  const r = 5 + i;
  mergeText(calc, `A${r}:B${r}`, label);
  calc.getRange(`C${r}`).values = [[value]];
});
inputStyle(calc, 'C5:C11');
calc.getRange('C5').setNumberFormat('dd-mmm-yyyy');
calc.getRange('C7').setNumberFormat(money);
calc.getRange('C8:C9').setNumberFormat('0.00%');
calc.getRange('C11').setNumberFormat(money);

const outRows = [
  [5, 'one_sided_stream_pv', '=SUM(H25:H32)', money],
  [6, 'undiscounted_stream_cashflows', '=SUM(F25:F32)', money],
  [7, 'net_irs_npv', '="Not available: both legs are not supplied"', '@'],
  [8, 'model_status', '=IF(COUNTIF(Validation!$D$6:$D$16,"BLOCKED")>0,"BLOCKED","READY")', '@'],
  [9, 'adapter_status', '="Cannot upgrade to fixed_float_irs or term_basis_swap"', '@'],
];
for (const [r, label, formula, fmt] of outRows) {
  mergeText(calc, `E${r}:G${r}`, label);
  calc.getRange(`H${r}`).formulas = [[formula]];
  calc.getRange(`H${r}`).setNumberFormat(fmt);
}
calc.getRange('H5:H9').format.font.color = '#000000';
calc.getRange('E8:H9').format.fill = amber;
calc.getRange('E8:H9').format.font.bold = true;

band(calc, 'A14:H14', 'Unspecified terms and mapping blockers');
const unspecified = [
  ['reference_index', 'Not supplied', 'pay_receive_direction', 'Not supplied'],
  ['reset_tenor', 'Not supplied', 'business_day_calendar', 'Not supplied'],
  ['fixing_lag', 'Not supplied', 'payment_date_adjustment', 'Not supplied'],
  ['projection_curve', 'Not supplied', 'fixing_history', 'Not supplied'],
];
unspecified.forEach((row, i) => {
  const r = 15 + i;
  mergeText(calc, `A${r}:B${r}`, row[0]);
  mergeText(calc, `C${r}:D${r}`, row[1]);
  mergeText(calc, `E${r}:F${r}`, row[2]);
  mergeText(calc, `G${r}:H${r}`, row[3]);
  missingStyle(calc, `C${r}:D${r}`);
  missingStyle(calc, `G${r}:H${r}`);
});
mergeText(calc, 'A20:H20', 'G15 = pay_receive_direction, G16 = business_day_calendar, G17 = payment_date_adjustment');
calc.getRange('A20:H20').format.font = { name: 'Arial', size: 9, color: '#6B4E00', italic: true };

band(calc, 'A22:H22', 'Synthetic one-sided stream for formula tracing');
calc.getRange('A23:H23').values = [['period', 'accrual_start', 'accrual_end', 'payment_date', 'year_fraction', 'cashflow', 'discount_factor', 'present_value']];
header(calc, 'A23:H23');
const payDates = ['2026-04-15', '2026-07-15', '2026-10-15', '2027-01-15', '2027-04-15', '2027-07-15', '2027-10-15', '2028-01-15'];
payDates.forEach((d, i) => {
  const r = 25 + i;
  calc.getRange(`A${r}`).values = [[i + 1]];
  calc.getRange(`B${r}`).formulas = [[i === 0 ? '=$C$5' : `=C${r - 1}`]];
  calc.getRange(`C${r}`).values = [[new Date(`${d}T00:00:00Z`)]];
  calc.getRange(`D${r}`).formulas = [[`=C${r}`]];
  calc.getRange(`E${r}`).formulas = [[`=(C${r}-B${r})/$C$10`]];
  calc.getRange(`F${r}`).formulas = [[`=$C$7*$C$8*E${r}`]];
  calc.getRange(`G${r}`).formulas = [[`=EXP(-$C$9*(D${r}-$C$5)/$C$10)`]];
  calc.getRange(`H${r}`).formulas = [[`=F${r}*G${r}`]];
  if (i % 2 === 1) calc.getRange(`A${r}:H${r}`).format.fill = grey;
});
calc.getRange('B25:D32').setNumberFormat('dd-mmm-yyyy');
calc.getRange('E25:E32').setNumberFormat('0.000000');
calc.getRange('F25:F32').setNumberFormat(money);
calc.getRange('G25:G32').setNumberFormat('0.000000');
calc.getRange('H25:H32').setNumberFormat(money);
mergeText(calc, 'A34:H34', 'This stream is intentionally a placeholder for an input/output test. It is not the floating leg of a priced IRS because no index, tenor, fixing lag or projection curve is supplied.');
calc.getRange('A34:H34').format.wrapText = true;
calc.getRange('A34:H34').format.rowHeight = 32;
calc.freezePanes.freezeRows(23);

// Inputs: a normalized field/value table for direct inspection and later mapping.
setBase(inputs, 'A1:F40');
widths(inputs, { A: 30, B: 24, C: 30, D: 26, E: 20, F: 55 });
band(inputs, 'A1:F1', 'Normalized inputs and explicit omissions');
mergeText(inputs, 'A2:F2', 'Blue cells are editable or intentionally empty. The workbook preserves missing values as “Not supplied” so the framework can report them.');
inputs.getRange('A2:F2').format.wrapText = true;
inputs.getRange('A2:F2').format.rowHeight = 30;
inputs.getRange('A4:F4').values = [['field', 'value', 'status', 'expected role', 'source / basis', 'notes']];
header(inputs, 'A4:F4');
const records = [
  ['valuation_date', new Date('2026-01-15T00:00:00Z'), 'Supplied', 'required scalar', 'Synthetic test input', 'Valuation/as-of date.'],
  ['currency', 'ZAR', 'Supplied', 'required scalar', 'Synthetic test input', 'Currency for the illustrative stream.'],
  ['notional', 10000000, 'Supplied', 'leg input', 'Synthetic test input', 'Illustrative notional.'],
  ['coupon_rate_placeholder', 0.075, 'Supplied', 'placeholder only', 'Synthetic test input', 'Used only for the one-sided stream formula.'],
  ['discount_curve', 'Not supplied', 'Missing', 'required pricing input', 'User-specified omission', 'A flat rate is present, but no dated discount curve object is supplied.'],
  ['legs', 'Not supplied', 'Missing', 'required pricing input', 'User-specified omission', 'No structured fixed/floating leg objects are supplied.'],
  ['settlement_date', 'Not supplied', 'Missing', 'required pricing input', 'User-specified omission', 'Not explicitly distinguished from valuation_date.'],
  ['include_settlement_date_flows', 'Not supplied', 'Missing', 'required pricing input', 'User-specified omission', 'Boolean input is absent.'],
  ['reference_index', 'Not supplied', 'Missing', 'floating leg input', 'User-specified omission', 'No floating/term index is defined.'],
  ['reset_tenor', 'Not supplied', 'Missing', 'floating leg input', 'User-specified omission', 'Reset tenor is absent.'],
  ['fixing_lag', 'Not supplied', 'Missing', 'floating leg input', 'User-specified omission', 'Fixing lag is absent.'],
  ['projection_curve', 'Not supplied', 'Missing', 'floating leg input', 'User-specified omission', 'Forward/projection curve is absent.'],
  ['pay_receive_direction', 'Not supplied', 'Missing', 'leg direction', 'User-specified omission', 'G15 is Not supplied.'],
  ['business_day_calendar', 'Not supplied', 'Missing', 'schedule input', 'User-specified omission', 'G16 is Not supplied.'],
  ['payment_date_adjustment', 'Not supplied', 'Missing', 'schedule input', 'User-specified omission', 'G17 is Not supplied.'],
  ['day_count', 365, 'Ambiguous', 'leg input', 'User-specified input', 'Numeric denominator only; no named convention such as Actual365Fixed.'],
  ['flat_discount_rate', 0.07, 'Supplied', 'placeholder only', 'Synthetic test input', 'Single flat continuously-compounded rate, not a full curve.'],
  ['include_principal_exchange', false, 'Supplied', 'placeholder only', 'Synthetic test input', 'Principal exchange is zero in the illustrative stream.'],
];
records.forEach((row, i) => {
  const r = 5 + i;
  inputs.getRange(`A${r}:F${r}`).values = [row];
  inputs.getRange(`B${r}`).format.font.color = blue;
  if (row[2] === 'Missing') missingStyle(inputs, `B${r}`);
  if (row[2] === 'Ambiguous') inputs.getRange(`B${r}`).format.fill = amber;
});
inputs.getRange('B5').setNumberFormat('dd-mmm-yyyy');
inputs.getRange('B7').setNumberFormat(money);
inputs.getRange('B8:B8').setNumberFormat('0.00%');
inputs.getRange('B20').setNumberFormat('0');
inputs.getRange('B21').setNumberFormat('0.00%');
inputs.getRange('A5:F22').format.borders = { insideHorizontal: { style: 'thin', color: '#D9E2E7' } };
inputs.getRange('F5:F22').format.wrapText = true;
inputs.getRange('A24:F26').values = [
  ['Input design note', '', '', '', '', ''],
  ['Framework target', 'No framework execution requested', '', '', '', 'The workbook is returned as a test fixture only.'],
  ['Expected behavior', 'Report missing inputs and block unsupported upgrade', '', '', '', 'Do not invent a floating leg, direction, calendar or named day-count convention.'],
];
header(inputs, 'A24:F24');
inputs.getRange('A25:F26').format.wrapText = true;

// Cashflows: transparent formula build linked to Calculator inputs.
setBase(flows, 'A1:J35');
widths(flows, { A: 10, B: 18, C: 18, D: 18, E: 14, F: 18, G: 16, H: 18, I: 18, J: 42 });
band(flows, 'A1:J1', 'Cash-flow build');
mergeText(flows, 'A2:J2', 'The build makes the available mathematics visible. It deliberately computes only an illustrative one-sided stream, not a net fixed/floating IRS.');
flows.getRange('A2:J2').format.wrapText = true;
flows.getRange('A4:J4').values = [['period', 'accrual_start', 'accrual_end', 'payment_date', 'year_fraction', 'cashflow', 'discount_factor', 'present_value', 'leg_status', 'formula note']];
header(flows, 'A4:J4');
for (let i = 0; i < 8; i++) {
  const r = 5 + i;
  flows.getRange(`A${r}`).formulas = [[`=Calculator!A${25 + i}`]];
  flows.getRange(`B${r}`).formulas = [[`=Calculator!B${25 + i}`]];
  flows.getRange(`C${r}`).formulas = [[`=Calculator!C${25 + i}`]];
  flows.getRange(`D${r}`).formulas = [[`=Calculator!D${25 + i}`]];
  flows.getRange(`E${r}`).formulas = [[`=Calculator!E${25 + i}`]];
  flows.getRange(`F${r}`).formulas = [[`=Calculator!F${25 + i}`]];
  flows.getRange(`G${r}`).formulas = [[`=Calculator!G${25 + i}`]];
  flows.getRange(`H${r}`).formulas = [[`=Calculator!H${25 + i}`]];
  flows.getRange(`I${r}`).values = [['Illustrative only']];
  flows.getRange(`J${r}`).values = [['cashflow = notional × placeholder coupon × year fraction; PV = cashflow × discount factor']];
  if (i % 2 === 1) flows.getRange(`A${r}:J${r}`).format.fill = grey;
}
flows.getRange('B5:D12').setNumberFormat('dd-mmm-yyyy');
flows.getRange('E5:E12').setNumberFormat('0.000000');
flows.getRange('F5:F12').setNumberFormat(money);
flows.getRange('G5:G12').setNumberFormat('0.000000');
flows.getRange('H5:H12').setNumberFormat(money);
flows.getRange('J5:J12').format.wrapText = true;
flows.getRange('A5:J12').format.rowHeight = 30;
flows.getRange('A14:J18').values = [
  ['Output', 'Value', '', '', '', '', '', '', '', ''],
  ['One-sided stream PV', null, '', '', '', '', '', '', '', 'Not a net IRS NPV'],
  ['Net IRS NPV', 'Not available', '', '', '', '', '', '', '', 'Both legs are not supplied'],
  ['Discounting basis', 'Flat continuous rate', '', '', '', '', '', '', '', 'Placeholder, not a dated curve'],
  ['Day-count basis', '365 numeric denominator', '', '', '', '', '', '', '', 'Cannot map to a named convention'],
];
header(flows, 'A14:J14');
flows.getRange('B15').formulas = [['=SUM(H5:H12)']];
flows.getRange('B15').setNumberFormat(money);
flows.getRange('A14:J18').format.wrapText = true;
flows.getRange('A15:J18').format.rowHeight = 30;

// Validation: explicit issue register, with formulas driving counts/status.
setBase(validation, 'A1:F30');
widths(validation, { A: 14, B: 48, C: 16, D: 14, E: 24, F: 68 });
band(validation, 'A1:F1', 'Validation and framework readiness');
mergeText(validation, 'A2:F2', 'These are deliberate validation findings for the test case. They are not framework output; they are workbook evidence for the user to test against.');
validation.getRange('A2:F2').format.wrapText = true;
validation.getRange('A4:F4').values = [['#', 'issue', 'severity', 'status', 'source cell', 'validation note']];
header(validation, 'A4:F4');
const issues = [
  ['Missing input: discount_curve', 'Blocking', 'BLOCKED', 'Inputs!B9', 'No full dated discount curve object is supplied.'],
  ['Missing input: legs', 'Blocking', 'BLOCKED', 'Inputs!B10', 'No structured leg definitions are supplied.'],
  ['Missing input: settlement_date', 'Blocking', 'BLOCKED', 'Inputs!B11', 'Settlement date is absent and not distinguished from valuation_date.'],
  ['Missing input: include_settlement_date_flows', 'Blocking', 'BLOCKED', 'Inputs!B12', 'Settlement-date inclusion flag is absent.'],
  ['No floating/term-index leg is defined', 'Blocking', 'BLOCKED', 'Inputs!B13:B16', 'Reference index, reset tenor, fixing lag and projection curve are all Not supplied.'],
  ['Cannot upgrade to fixed_float_irs or term_basis_swap', 'Blocking', 'BLOCKED', 'Inputs!B13:B16', 'Additional floating-leg data is required.'],
  ['Pay/receive direction is not specified', 'Blocking', 'BLOCKED', 'Calculator!G15', 'G15 = Not supplied.'],
  ['Business-day calendar is not specified', 'Blocking', 'BLOCKED', 'Calculator!G16', 'G16 = Not supplied.'],
  ['Payment-date adjustment convention is not specified', 'Blocking', 'BLOCKED', 'Calculator!G17', 'G17 = Not supplied.'],
  ['Day count is not a named convention', 'Warning', 'BLOCKED', 'Inputs!B20', 'Numeric denominator 365 cannot be mapped per the naming rule.'],
  ['Settlement date is not explicitly distinct from valuation date', 'Warning', 'BLOCKED', 'Inputs!B11', 'The workbook has valuation_date but no separate settlement_date.'],
  ['Discount curve may be a placeholder', 'Warning', 'BLOCKED', 'Inputs!B21', 'Flat continuously-compounded rate is not a full curve; intent is unclear.'],
];
issues.forEach((row, i) => {
  const r = 5 + i;
  validation.getRange(`A${r}:F${r}`).values = [[i + 1, ...row]];
  validation.getRange(`C${r}`).format.fill = row[1] === 'Blocking' ? red : amber;
  validation.getRange(`D${r}`).format.fill = red;
  validation.getRange(`D${r}`).format.font = { name: 'Arial', size: 10, color: '#9C0006', bold: true };
});
validation.getRange('F5:F16').format.wrapText = true;
validation.getRange('B5:F16').format.wrapText = true;
validation.getRange('A5:F16').format.rowHeight = 30;
validation.getRange('A19:F22').values = [
  ['Metric', 'Value', '', '', '', ''],
  ['Issue count', null, '', '', '', ''],
  ['Blocking count', null, '', '', '', ''],
  ['Overall status', null, '', '', '', ''],
];
header(validation, 'A19:F19');
validation.getRange('B20').formulas = [['=COUNTA(B5:B16)']];
validation.getRange('B21').formulas = [['=COUNTIF(D5:D16,"BLOCKED")']];
validation.getRange('B22').formulas = [['=IF(B21>0,"BLOCKED","READY")']];
validation.getRange('A22:F22').format.fill = red;
validation.getRange('A22:F22').format.font.bold = true;
validation.getRange('A24:F27').values = [
  ['Test expectation', '', '', '', '', ''],
  ['Framework run', 'Not run by request', '', '', '', 'User will run the framework against this workbook.'],
  ['Documentation generation', 'Expected to be tested', '', '', '', 'Workbook includes explicit issue wording and source cells.'],
  ['Validation behavior', 'Expected to block', '', '', '', 'Missing required inputs must remain visible rather than becoming zeros.'],
];
header(validation, 'A24:F24');
validation.getRange('A25:F27').format.wrapText = true;

// Documentation: concise test instructions and assumptions.
setBase(docs, 'A1:F30');
widths(docs, { A: 28, B: 26, C: 26, D: 26, E: 26, F: 70 });
band(docs, 'A1:F1', 'Test-case documentation');
mergeText(docs, 'A2:F2', 'Purpose: test whether the framework can infer, document and validate an incomplete floating-leg IRS workbook without inventing contract terms.');
docs.getRange('A2:F2').format.wrapText = true;
docs.getRange('A4:F4').values = [['Topic', 'Workbook evidence', '', '', '', 'Expected framework interpretation']];
header(docs, 'A4:F4');
const docRows = [
  ['Intended instrument', 'Floating-leg IRS', '', '', '', 'Treat as an incomplete interest-rate-swap test case, not a complete priced IRS.'],
  ['Computed mathematics', 'Synthetic one-sided stream', '', '', '', 'Use formulas as evidence of a stream calculation, but do not call it net IRS NPV.'],
  ['Missing pricing inputs', 'Inputs!B9:B12', '', '', '', 'Report each exact missing input.'],
  ['Missing floating-leg data', 'Inputs!B13:B16', '', '', '', 'Do not upgrade to fixed_float_irs or term_basis_swap.'],
  ['Direction and schedule', 'Calculator!G15:G17', '', '', '', 'Report pay/receive, calendar and payment adjustment as missing.'],
  ['Day count', 'Inputs!B20', '', '', '', 'Do not map numeric 365 to Actual365Fixed automatically.'],
  ['Discounting', 'Inputs!B21:B22', '', '', '', 'Flag flat continuous rate as a possible placeholder.'],
];
docRows.forEach((row, i) => docs.getRange(`A${5 + i}:F${5 + i}`).values = [row]);
docs.getRange('F5:F11').format.wrapText = true;
docs.getRange('A14:F14').values = [['Suggested user test sequence', '', '', '', '', '']];
header(docs, 'A14:F14');
const steps = [
  ['1', 'Run workbook inspection/inference', '', '', '', 'Confirm the workbook is identified as incomplete and retains missing_information.'],
  ['2', 'Run validation', '', '', '', 'Confirm missing required fields and unresolved floating-leg metadata are blocking findings.'],
  ['3', 'Run documentation generation', '', '', '', 'Confirm the generated documentation cites the exact inputs and limitations.'],
  ['4', 'Add terms deliberately', '', '', '', 'Populate the missing fields only in a copy, then verify whether the framework upgrades the model.'],
];
steps.forEach((row, i) => docs.getRange(`A${15 + i}:F${15 + i}`).values = [row]);
docs.getRange('F15:F18').format.wrapText = true;
mergeText(docs, 'A21:F22', 'No framework or external pricing engine was run while creating this workbook. The formulas are limited to the included illustrative one-sided stream so that inputs, outputs and blockers remain traceable.');
docs.getRange('A21:F22').format.wrapText = true;
docs.getRange('A21:F22').format.fill = amber;

for (const sheet of [calc, inputs, flows, validation, docs]) sheet.getUsedRange().format.rowHeight = 22;
calc.getRange('A1:H2').format.rowHeight = 34;
inputs.getRange('A1:F2').format.rowHeight = 30;
flows.getRange('A1:J2').format.rowHeight = 30;
validation.getRange('A1:F2').format.rowHeight = 30;
docs.getRange('A1:F2').format.rowHeight = 30;
for (const sheet of [inputs, flows, validation, docs]) sheet.freezePanes.freezeRows(4);

wb.recalculate();
const inspect = await wb.inspect({ kind: 'table', sheetId: 'Calculator', range: 'E5:H9', include: 'values,formulas', tableMaxRows: 8, tableMaxCols: 4, maxChars: 4000 });
console.log(inspect.ndjson);
const errors = await wb.inspect({ kind: 'match', searchTerm: '#REF!|#DIV/0!|#VALUE!|#NAME\\?|#N/A|#NUM!|#NULL!|#SPILL!|#CALC!', options: { useRegex: true, maxResults: 100 }, summary: 'final formula error scan' });
console.log(errors.ndjson);
for (const sheetName of ['Calculator', 'Inputs', 'Cashflows', 'Validation', 'Documentation']) {
  const png = await wb.render({ sheetName, autoCrop: 'all', scale: 1, format: 'png' });
  await fs.writeFile(path.join(outDir, `${sheetName}.png`), new Uint8Array(await png.arrayBuffer()));
}
const xlsx = await SpreadsheetFile.exportXlsx(wb);
await xlsx.save(path.join(outDir, 'irs_floating_leg_test_case.xlsx'));
console.log('Saved irs_floating_leg_test_case.xlsx');
