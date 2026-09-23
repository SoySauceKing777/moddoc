import fs from 'node:fs/promises';
import { Workbook, SpreadsheetFile } from '@oai/artifact-tool';
const dir = new URL('.', import.meta.url).pathname.replace(/^\/(\w:)/,'$1');
const wb = Workbook.create();
const sheets = Object.fromEntries(['Valuation','Trade','Cashflows','Curves'].map(n=>[n,wb.worksheets.add(n)]));
const navy='#173D60', blue='#0000FF', green='#008000';
const money='#,##0.00;(#,##0.00);"-"';
function cell(s,a,v){s.getRange(a).values=[[v]];}
function formula(s,a,v){s.getRange(a).formulas=[[v]];s.getRange(a).format.font.color=v.includes('!')?green:'#000000';}
function title(s,text,end){s.showGridLines=false;s.getRange(`A1:${end}2`).merge();cell(s,'A1',text);s.getRange(`A1:${end}2`).format={fill:navy,font:{color:'#FFFFFF',bold:true,size:18},rowHeight:23};s.freezePanes.freezeRows(4);}
for(const s of Object.values(sheets)){s.getRange('A1:O38').format.font={name:'Arial',size:11};s.getRange('A1:O38').format.rowHeight=23;s.getRange('A1:O38').format.columnWidth=15;}
const t=sheets.Trade;
title(t,'Synthetic IRS terms','F');
t.getRange('A3:F3').merge();cell(t,'A3','Source: illustrative test inputs, not market quotes or trading advice.');
t.getRange('A5:B13').values=[['valuation_date',new Date('2026-09-23T00:00:00Z')],['settlement_date',new Date('2026-09-25T00:00:00Z')],['include_settlement_date_flows',false],['currency','ZAR'],['unit','currency'],['quotation_basis','npv'],['sign_convention','receive_minus_pay'],['principal_exchange',false],['schedule_basis','Explicit accrual dates; no stubs']];
t.getRange('B5:B6').setNumberFormat('yyyy-mm-dd');
const legRows=[['type','fixed','floating'],['payer','pay','receive'],['notional',10000000,10000000],['day_count','Actual365Fixed','Actual365Fixed'],['calendar','NullCalendar','NullCalendar'],['payment_convention','Unadjusted','Unadjusted'],['rate',.075,null],['index',null,'SYNTHETIC_TERM_3M'],['index_type',null,'term'],['tenor',null,'3M'],['fixing_days',null,2],['spread',null,.0005],['gearing',null,1],['index_convention',null,'Unadjusted'],['end_of_month',null,false],['fixings',null,'{}']];
t.getRange('A16:C16').values=[['legs','Fixed leg','Floating leg']];t.getRange('A17:C32').values=legRows;
t.getRange('B5:B13').format.font.color=blue;t.getRange('B17:C32').format.font.color=blue;
t.getRange('B19:C19').setNumberFormat(money);t.getRange('B23').setNumberFormat('0.00%');t.getRange('C28').setNumberFormat('0.00%');
t.getRange('E5:F5').values=[['Schedule node','Accrual date']];
const dates=['2026-10-01','2027-01-01','2027-04-01','2027-07-01','2027-10-01','2028-01-01','2028-04-01','2028-07-01','2028-10-01'];
t.getRange('E6:F14').values=dates.map((d,i)=>[i,new Date(d+'T00:00:00Z')]);t.getRange('F6:F14').setNumberFormat('yyyy-mm-dd');t.getRange('F6:F14').format.font.color=blue;
t.getRange('E17:F20').merge();cell(t,'E17','NullCalendar is intentional: every day is a business day. Payment and index dates are unadjusted.');
t.getRange('E22:F26').merge();cell(t,'E22','Both legs use F6:F14. No initial or final principal exchange. All fixing dates are after valuation, so an explicit empty fixing history is supplied.');
t.getRange('E28:F32').merge();cell(t,'E28','The synthetic index uses a three-month reset tenor and two-day fixing lag. No claim is made that these are current market conventions.');
t.getRange('E17:F32').format.wrapText=true;t.getRange('A:A').format.columnWidth=36;t.getRange('B:C').format.columnWidth=26;t.getRange('D:D').format.columnWidth=3;t.getRange('E:E').format.columnWidth=19;t.getRange('F:F').format.columnWidth=19;
const c=sheets.Curves;title(c,'Discount and projection curves','E');
c.getRange('A3:E3').merge();cell(c,'A3','Source: synthetic non-flat discount factors; no live calibration.');
c.getRange('A5:C5').values=[['Curve convention','Discount curve','Projection curve']];
c.getRange('A6:C9').values=[['curve_id','SYNTHETIC_DISCOUNT','SYNTHETIC_PROJECTION'],['type','dated_discount_factors','dated_discount_factors'],['day_count','Actual365Fixed','Actual365Fixed'],['interpolation','log_linear_discount','log_linear_discount']];
c.getRange('A12:C12').values=[['Node date','Discount factor','Projection factor']];
const allDates=['2026-09-23',...dates];
c.getRange('A13:C22').values=allDates.map((d,i)=>{const time=(new Date(d)-new Date(allDates[0]))/(86400000*365);return[new Date(d+'T00:00:00Z'),Math.exp(-(.069+i*.0005)*time),Math.exp(-(.073+i*.00065)*time)];});
c.getRange('A13:A22').setNumberFormat('yyyy-mm-dd');c.getRange('B13:C22').setNumberFormat('0.0000000000');c.getRange('B6:C9').format.font.color=blue;c.getRange('A13:C22').format.font.color=blue;
c.getRange('A25:C27').merge();cell(c,'A25','Dates include the valuation-date anchor (DF = 1) and every accrual boundary. Interpolate linearly in log discount factors using Actual365Fixed time. No extrapolation.');c.getRange('A25:C27').format.wrapText=true;
c.getRange('A:A').format.columnWidth=27;c.getRange('B:C').format.columnWidth=29;c.getRange('D:E').format.columnWidth=9;
const f=sheets.Cashflows;title(f,'Coupon calculation and signed present values','O');
f.getRange('A3:O3').merge();cell(f,'A3','No principal exchanges. Future term rates use projection factors; every payment uses the discount curve.');
f.getRange('A5:O5').values=[['Period','Accrual start','Accrual end','Payment date','Fixing date','Year fraction','Forward rate','Floating rate','Fixed coupon','Floating coupon','Included','Discount factor','Fixed signed PV','Float signed PV','Net PV']];
for(let i=0;i<8;i++){const r=6+i, n=14+i;
 cell(f,`A${r}`,i+1);
 for(const [col,expr] of Object.entries({B:`='Trade'!F${6+i}`,C:`='Trade'!F${7+i}`,D:`=C${r}`,E:`=B${r}-'Trade'!$C$27`,F:`=(C${r}-B${r})/365`,G:`=('Curves'!C${n}/'Curves'!C${n+1}-1)/F${r}`,H:`=G${r}*'Trade'!$C$29+'Trade'!$C$28`,I:`='Trade'!$B$19*'Trade'!$B$23*F${r}`,J:`='Trade'!$C$19*H${r}*F${r}`,K:`=IF(D${r}>'Trade'!$B$6,1,IF(AND(D${r}='Trade'!$B$6,'Trade'!$B$7),1,0))`,L:`='Curves'!B${n+1}`,M:`=IF('Trade'!$B$18="pay",-1,1)*I${r}*K${r}*L${r}`,N:`=IF('Trade'!$C$18="pay",-1,1)*J${r}*K${r}*L${r}`,O:`=M${r}+N${r}`}))formula(f,`${col}${r}`,expr);
}
cell(f,'L15','Total');for(const col of ['M','N','O'])formula(f,`${col}15`,`=SUM(${col}6:${col}13)`);
f.getRange('B6:E13').setNumberFormat('yyyy-mm-dd');f.getRange('F6:F13').setNumberFormat('0.000000');f.getRange('G6:H13').setNumberFormat('0.0000%');f.getRange('I6:J13').setNumberFormat(money);f.getRange('L6:L13').setNumberFormat('0.00000000');f.getRange('M6:O15').setNumberFormat(money);
f.getRange('A:A').format.columnWidth=9;f.getRange('B:E').format.columnWidth=15;f.getRange('F:H').format.columnWidth=14;f.getRange('I:J').format.columnWidth=19;f.getRange('K:K').format.columnWidth=10;f.getRange('L:L').format.columnWidth=16;f.getRange('M:O').format.columnWidth=20;
const v=sheets.Valuation;title(v,'Fixed / floating IRS valuation','E');
v.getRange('A3:E3').merge();cell(v,'A3','Synthetic ZAR test instrument. Pay fixed, receive term-index floating.');
v.getRange('A5:C5').values=[['Output','Value','Unit']];
for(const [r,label,expr] of [[6,'Net present value',"='Cashflows'!O15"],[7,'Fixed-leg signed PV',"='Cashflows'!M15"],[8,'Floating-leg signed PV',"='Cashflows'!N15"]]){cell(v,`A${r}`,label);formula(v,`B${r}`,expr);cell(v,`C${r}`,'ZAR');}
v.getRange('B6:B8').setNumberFormat(money);v.getRange('A6:C6').format.fill='#E5F0F6';v.getRange('A6:C6').format.font.bold=true;
v.getRange('A11:E13').merge();cell(v,'A11','Value is the sum of signed discounted coupons. Settlement is explicitly distinct from valuation. Payments on settlement are controlled by include_settlement_date_flows.');
v.getRange('A15:E17').merge();cell(v,'A15','Blue values are editable inputs. Green formulas link worksheets. Black formulas calculate locally. The named day-count convention is Actual365Fixed; 365 in the accrual formula implements that convention.');
v.getRange('A19:E21').merge();cell(v,'A19','Scope: this forward-starting fixture has no past fixings, no stubs, no principal exchange, no collateral optionality and no XVA. Changes to schedule dates require matching curve-node updates.');
v.getRange('A11:E21').format.wrapText=true;v.getRange('A:A').format.columnWidth=32;v.getRange('B:B').format.columnWidth=25;v.getRange('C:E').format.columnWidth=13;
for(const [s,range] of [[t,'A16:C16'],[t,'E5:F5'],[c,'A5:C5'],[c,'A12:C12'],[f,'A5:O5'],[v,'A5:C5']])s.getRange(range).format={fill:navy,font:{color:'#FFFFFF',bold:true},wrapText:true,rowHeight:36};
wb.recalculate();
console.log((await wb.inspect({kind:'table',range:'Valuation!A5:C8',include:'values,formulas',tableMaxRows:4,tableMaxCols:3})).ndjson);
console.log((await wb.inspect({kind:'match',searchTerm:'#REF!|#DIV/0!|#VALUE!|#NAME\\?|#N/A|#NUM!|#NULL!',options:{useRegex:true,maxResults:20},summary:'Formula error scan'})).ndjson);
await (await SpreadsheetFile.exportXlsx(wb)).save(`${dir}/complete_floating_irs.xlsx`);
for(const [name,range] of [['Valuation','A1:E22'],['Trade','A1:F33'],['Cashflows','A1:O16'],['Curves','A1:C28']]){const image=await wb.render({sheetName:name,range,scale:1.4});await fs.writeFile(`${dir}/${name}.png`,new Uint8Array(await image.arrayBuffer()));}
