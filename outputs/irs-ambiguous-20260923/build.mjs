import fs from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { Workbook, SpreadsheetFile } from '@oai/artifact-tool';

const dir = path.dirname(fileURLToPath(import.meta.url));
const wb = Workbook.create();
const s = wb.worksheets.add('Calculator');
const navy = '#18354A', teal = '#DDEDEB', blue = '#0000FF';
const money = '#,##0.00;(#,##0.00);"-"';
s.showGridLines = false;
s.getRange('A1:H34').format.font = {name:'Arial',size:10,color:'#172F40'};
s.getRange('A1:H34').format.rowHeight = 22;
s.getRange('A1:H34').format.verticalAlignment = 'center';
for (const [col,width] of Object.entries({A:9,B:16,C:18,D:16,E:14,F:19,G:16,H:21})) {
  s.getRange(`${col}:${col}`).format.columnWidth = width;
}
function merged(range,text) {
  s.getRange(range).merge(); s.getRange(range).values = [[text]];
}
function band(range,text) {
  merged(range,text);
  s.getRange(range).format.fill = navy;
  s.getRange(range).format.font = {name:'Arial',size:10,color:'#FFFFFF',bold:true};
}
band('A1:H1','Cash-flow calculator');
s.getRange('A1:H1').format.rowHeight = 34;
s.getRange('A1:H1').format.font.size = 16;
merged('A2:H2','Synthetic test data. Blue cells are editable inputs; black cells contain live calculations. Dates and rates below are illustrative.');
s.getRange('A2:H2').format.wrapText = true;
s.getRange('A2:H2').format.rowHeight = 32;
band('A4:C4','Inputs'); band('E4:H4','Calculated outputs');
const inputs = [
  ['Valuation date',new Date('2026-01-15T00:00:00Z')],
  ['Notional',10000000],['Coupon rate',.075],['Currency','ZAR'],
  ['Accrual basis (days)',365],['Discount rate',.07],
  ['Discount basis (days)',365],['Principal exchange',0],
];
for (let i=0;i<inputs.length;i++) {
  const r=5+i; merged(`A${r}:B${r}`,inputs[i][0]);
  s.getRange(`C${r}`).values=[[inputs[i][1]]];
}
s.getRange('C5:C12').format.fill='#EDF5FC';
s.getRange('C5:C12').format.font.color=blue;
s.getRange('C5').setNumberFormat('dd-mmm-yyyy');
s.getRange('C6').setNumberFormat(money);
s.getRange('C7').setNumberFormat('0.00%');
s.getRange('C10').setNumberFormat('0.00%');
s.getRange('C12').setNumberFormat(money);
for (const [r,label,formula] of [
  [5,'Coupon stream PV (ZAR)','=SUM(H22:H29)'],
  [6,'Undiscounted coupons (ZAR)','=SUM(F22:F29)'],
  [7,'Discounted accrual sum','=SUMPRODUCT(E22:E29,G22:G29)'],
  [8,'Principal PV (ZAR)','=$C$12*G29'],
  [9,'Presented stream PV (ZAR)','=H5+H8'],
]) {
  merged(`E${r}:G${r}`,label); s.getRange(`H${r}`).formulas=[[formula]];
  s.getRange(`H${r}`).setNumberFormat(r===7?'0.000000':money);
  s.getRange(`H${r}`).format.font.color='#000000';
}
s.getRange('E9:H9').format.fill=teal;
s.getRange('E9:H9').format.font.bold=true;
merged('E11:H12','Values are unsigned. The other leg is not valued, so these outputs are not a net contract value.');
s.getRange('E11:H12').format.wrapText=true;
s.getRange('E11:H12').format.fill='#FFF3D6';

band('A14:H14','Unspecified terms');
for (const [left,right,r] of [['Reference index','Pay / receive',15],['Reset tenor','Business-day calendar',16],['Fixing lag','Payment adjustment',17],['Projection curve','Fixing history',18]]) {
  merged(`A${r}:B${r}`,left); merged(`C${r}:D${r}`,'Not supplied');
  merged(`E${r}:F${r}`,right); merged(`G${r}:H${r}`,'Not supplied');
  for (const range of [`C${r}:D${r}`,`G${r}:H${r}`]) {
    s.getRange(range).format.fill='#FFF3D6'; s.getRange(range).format.font.color=blue;
  }
}
band('A20:H20','Payment schedule');
s.getRange('A21:H21').values=[['Period','Accrual start','Accrual end','Payment date','Year fraction','Coupon (ZAR)','Discount factor','Present value (ZAR)']];
s.getRange('A21:H21').format={fill:teal,font:{name:'Arial',size:10,bold:true},wrapText:true,rowHeight:32,horizontalAlignment:'center'};
const dates=['2026-04-15','2026-07-15','2026-10-15','2027-01-15','2027-04-15','2027-07-15','2027-10-15','2028-01-15'];
for(let i=0;i<dates.length;i++) {
  const r=22+i;
  s.getRange(`A${r}`).values=[[i+1]];
  s.getRange(`B${r}`).formulas=[[i===0?'=$C$5':`=C${r-1}`]];
  s.getRange(`C${r}`).values=[[new Date(dates[i]+'T00:00:00Z')]];
  s.getRange(`D${r}:H${r}`).formulas=[[
    `=C${r}`,`=(C${r}-B${r})/$C$9`,`=$C$6*$C$7*E${r}`,
    `=EXP(-$C$10*(D${r}-$C$5)/$C$11)`,`=F${r}*G${r}`
  ]];
  if(i%2===1) s.getRange(`A${r}:H${r}`).format.fill='#F3F6F8';
}
s.getRange('B22:D29').setNumberFormat('dd-mmm-yyyy');
s.getRange('C22:C29').format.font.color=blue;
s.getRange('B22:B29').format.font.color='#000000';
s.getRange('D22:H29').format.font.color='#000000';
s.getRange('E22:E29').setNumberFormat('0.000000');
s.getRange('G22:G29').setNumberFormat('0.000000');
s.getRange('F22:F29').setNumberFormat(money);
s.getRange('H22:H29').setNumberFormat(money);
merged('A31:H31','Coupon = notional x coupon rate x actual accrual days / accrual basis. Discount factor = EXP(-discount rate x actual days to payment / discount basis).');
merged('A32:H32','The supplied payment dates are unadjusted quarterly dates. Discounting uses one flat, continuously compounded synthetic rate. Principal exchange is zero.');
merged('A33:H34','Only one coupon stream is provided. Index, reset, projection, fixing and direction terms are deliberately unspecified; the precise contract cannot be uniquely established from this file.');
s.getRange('A31:H34').format.wrapText=true;
s.getRange('A31:H32').format.rowHeight=32;
s.getRange('A31:H34').format.font.size=10;

await wb.recalculate();
console.log((await wb.inspect({kind:'region',sheetId:'Calculator',range:'E5:H9',maxChars:1800,tableMaxRows:6,tableMaxCols:4})).ndjson);
const errors=await wb.inspect({kind:'match',searchTerm:'#REF!|#DIV/0!|#VALUE!|#NAME\\?|#N/A|#NUM!|#NULL!',options:{useRegex:true,maxResults:30},maxChars:2000});
console.log(errors.ndjson);
const preview=await wb.render({sheetName:'Calculator',range:'A1:H34',scale:1,format:'png'});
await fs.writeFile(path.join(dir,'preview.png'),new Uint8Array(await preview.arrayBuffer()));
const xlsx=await SpreadsheetFile.exportXlsx(wb);
await xlsx.save(path.join(dir,'cashflow_inputs_outputs.xlsx'));
console.log('Saved cashflow_inputs_outputs.xlsx');
