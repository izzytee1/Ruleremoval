'use strict';
const {extractMCA,summarizeStatements} = require('./mca_detection.cjs');

/* Scanner processing engine. */
const EMBEDDED_TEXT_MIN_CHARS = 80;
const MONTH_LABEL = ['', 'JAN', 'FEB', 'MAR', 'APR', 'MAY', 'JUN', 'JUL', 'AUG', 'SEP', 'OCT', 'NOV', 'DEC'];
let STATE = { records: [], finalRows: [], auditRows: [], blankFiles: [], sourceFiles: {} };
let SCAN_BATCH_COUNT = 0;

/* BEGIN SCANNER CORE */
function cleanSpace(value) { return String(value || '').replace(/\u00a0/g, ' ').replace(/\s+/g, ' ').trim(); }

function shortSourceName(src, kind = '', statementEndValue = '', isMtd = false) {
  if (kind === 'application' || /(?:^|[\s_./\-])(app|application|use_this_app)(?:[\s_./\-]|$)/i.test(String(src || ''))) return 'App';
  if (isMtd || kind === 'mtd' || /(?:^|[\s_\-])mtd(?:[\s_\-]|$)|month[\s_\-]*to[\s_\-]*date/i.test(String(src || ''))) return 'MTD';
  const dateText = String(statementEndValue || '');
  const monthNumber = /^\d{4}-(\d{2})/.test(dateText) ? Number(dateText.slice(5, 7)) : 0;
  if (monthNumber >= 1 && monthNumber <= 12) return MONTH_LABEL[monthNumber];
  const sourceText = String(src || '');
  const monthMatch = sourceText.match(/\b(January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\b/i);
  if (monthMatch) {
    const key = monthMatch[1].slice(0, 3).toLowerCase();
    const index = ['jan','feb','mar','apr','may','jun','jul','aug','sep','oct','nov','dec'].indexOf(key);
    if (index >= 0) return MONTH_LABEL[index + 1];
  }
  return kind === 'bank' ? 'Statement' : 'Document';
}
function safeScannerQueueLabel(name,index=0){const source=String(name||''),raw=source.toLowerCase();let company='';try{company=companyFromFolderSource(source)||companyFromFilename(source)||'';}catch{}company=cleanSpace(company).replace(/\s+/g,' ').slice(0,52);let tag='DOC';if(/(?:^|[\s_./\-])(?:app|application)(?:[\s_./\-]|$)|use_this_app|signed[ _.:/\-]*(?:app|application)/i.test(raw))tag='APP';else if(/\bmtd\b|month[ _-]?to[ _-]?date/.test(raw))tag='MTD';else{const months=[['jan','JAN'],['feb','FEB'],['mar','MAR'],['apr','APR'],['may','MAY'],['jun','JUN'],['jul','JUL'],['aug','AUG'],['sep','SEP'],['oct','OCT'],['nov','NOV'],['dec','DEC']];for(const [token,label] of months){if(new RegExp('(?:^|[^a-z])'+token+'[a-z]*(?:[^a-z]|$)','i').test(raw)){tag=label;break;}}}return cleanSpace((company?company+' ':'')+tag)||('Document '+(index+1));}

function cleanLines(text) { return String(text || '').split(/\r?\n/).map(cleanSpace).filter(Boolean); }
function digits(value) { return String(value || '').replace(/\D/g, ''); }
function fmtRound(value) {
  if (value == null || value === '') return '';
  const number = Number(value);
  return Number.isFinite(number) ? new Intl.NumberFormat('en-US', {style:'currency', currency:'USD', maximumFractionDigits:0}).format(number) : '';
}
function roundUpRevenue(value) {
  if (value == null || value === '') return null;
  const n = Number(value);
  if (!Number.isFinite(n)) return null;
  if (n <= 0) return n;
  // Revenue always ceilings to the next $50,000 increment; exact increments stay unchanged.
  const increment = 50000;
  return Math.ceil(n / increment) * increment;
}
function displayAccount(value) {
  const raw = String(value || '').trim();
  if (!raw) return '';
  if (/[Xx*]/.test(raw)) return 'XXXX' + digits(raw).slice(-4);
  const d = digits(raw);
  return d.length > 4 ? d : (d ? 'XXXX' + d.slice(-4) : '');
}
function extractRoutingNumber(text) {
  const match = String(text || '').match(/\b(?:routing(?:\s+(?:number|no\.?|#))?|ABA(?:\s+(?:number|no\.?|#))?)(?:\s*\([^)]{1,16}\))?\s*[:#-]?\s*(\d{9})\b/i);
  if (!match) return '';
  const d = [...match[1]].map(Number);
  return (3*(d[0]+d[3]+d[6])+7*(d[1]+d[4]+d[7])+d[2]+d[5]+d[8])%10===0 ? match[1] : '';
}
function maskAccount(value) {
  const d = digits(value);
  if (!d) return '';
  return 'XXXXX' + d.slice(-4);
}
function moneyVals(text) {
  const out = [];
  const re = /\(?\$?\s*([0-9]{1,3}(?:,[0-9]{3})+(?:\.\d{2})?|[0-9]{4,}(?:\.\d{2})?|[0-9]{1,3}\.\d{2})\)?/g;
  let m;
  while ((m = re.exec(String(text || '')))) {
    const raw = m[0];
    const bareDigits = raw.replace(/\D/g, '');
    if (bareDigits.length >= 7 && !/[,$.]/.test(raw)) continue; // account, trace and compact-date IDs are not money
    let v = parseFloat(m[1].replace(/,/g, ''));
    const chunk = String(text || '').slice(Math.max(0, m.index - 3), Math.min(String(text || '').length, re.lastIndex + 3));
    if (chunk.includes('-') || (chunk.includes('(') && chunk.includes(')'))) v = -v;
    if (Math.abs(v) <= 50000000) out.push(v);
  }
  return out;
}
function moneyAbs(text) {
  const vals = moneyVals(text).filter(v => !(Math.abs(v) >= 2020 && Math.abs(v) <= 2030));
  return vals.length ? Math.abs(vals[0]) : null;
}
function normAcct(value) {
  return String(value || '')
    .replace(/\u00a0/g, ' ')
    .replace(/[^0-9Xx*\- ]/g, '')
    .trim()
    .replace(/\s+/g, '')
    .replace(/[x*]/g, 'X')
    .replace(/-/g, '');
}
function safeLocalDate(year,month,day){
  const y=Number(year),m=Number(month),d=Number(day);
  if(!Number.isInteger(y)||!Number.isInteger(m)||!Number.isInteger(d)||y<1900||y>2100||m<1||m>12||d<1)return null;
  const max=new Date(y,m,0).getDate(); if(d>max)return null;
  return new Date(y,m-1,d);
}
function parseDate(value) {
  const s = cleanSpace(cleanSpace(value).replace(/,/g, ' '));
  let m = s.match(/\b(19\d{2}|20\d{2})[\/-](\d{1,2})[\/-](\d{1,2})\b/);
  if (m) return safeLocalDate(Number(m[1]),Number(m[2]),Number(m[3]));
  m = s.match(/\b(\d{1,2})[\/-](\d{1,2})[\/-](\d{2,4})\b/);
  if (m) { let y=Number(m[3]); if(y<100)y+=y>=30?1900:2000; return safeLocalDate(y,Number(m[1]),Number(m[2])); }
  m=s.match(/\b(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{1,2})\s+(\d{4})\b/i);
  if(m){const month=['january','february','march','april','may','june','july','august','september','october','november','december'].indexOf(m[1].toLowerCase())+1;return safeLocalDate(Number(m[3]),month,Number(m[2]));}
  m=s.match(/\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)[\s\/-]+(\d{1,2})[\s\/-]+(\d{2,4})\b/i);
  if(m){const mons=['jan','feb','mar','apr','may','jun','jul','aug','sep','oct','nov','dec'];const month=mons.indexOf(m[1].slice(0,3).toLowerCase())+1;let y=Number(m[3]);if(y<100)y+=y>=30?1900:2000;return safeLocalDate(y,month,Number(m[2]));}
  return null;
}
function isoDate(date) {
  if (!date) return '';
  return date.getFullYear() + '-' + String(date.getMonth() + 1).padStart(2, '0') + '-' + String(date.getDate()).padStart(2, '0');
}
function statementEnd(text, filename) {
  const t = String(text || '').replace(/\u00a0/g, ' ');
  let m;
  const patterns = [
    [/End\s+Date\s*:?\s*(\d{1,2}[\/-]\d{1,2}[\/-]\d{2,4})/i, 1, 'text-end-date'],
    [/Statement\s+Date\s*:?\s*(\d{1,2}[\/-]\d{1,2}[\/-]\d{2,4})/i, 1, 'text-statement-date'],
    [/Statement\s+Ending\s*:?\s*(\d{1,2}[\/-]\d{1,2}[\/-]\d{2,4})/i, 1, 'text-statement-ending']
  ];
  for (const [re, group, source] of patterns) {
    m = t.match(re);
    if (m) {
      const d = parseDate(m[group]);
      if (d) return [d, source];
    }
  }
  // Prefer an explicit statement period over ancillary fee/service-charge periods elsewhere on the page.
  // Common layout: "Statement Period: Mar 1 - Mar 31, 2026" (year printed once at the end).
  m = t.match(/Statement\s+Period\s*:?\s*([A-Za-z]{3,9})\s+(\d{1,2})\s*[-–]\s*([A-Za-z]{3,9})\s+(\d{1,2}),?\s+(20\d{2})/i);
  if (m) { const d=parseDate(m[3]+' '+m[4]+' '+m[5]); if(d) return [d,'text-explicit-statement-period']; }
  // Header-style statement date: a standalone "Date" label followed by a long-form date.
  // This is authoritative for statements whose activity period closes on the first day of the next month.
  m = t.match(/(?:^|[\r\n])\s*Date[ \t]*[\r\n]+[ \t]*([A-Za-z]{3,9}\s+\d{1,2},?\s+20\d{2})/i);
  if (m) { const d=parseDate(m[1]); if(d) return [d,'text-header-date']; }
  m = t.match(/STATEMENT\s+ISSUED\s*[\r\n ]+\s*(\d{1,2}[\/-]\d{1,2}[\/-]\d{2,4})/i);
  if (m) { const d=parseDate(m[1]); if(d) return [d,'text-statement-issued']; }
  m = t.match(/Statement\s+Period\s*[\r\n ]+\s*([A-Za-z]{3,9}\s+\d{1,2}\s+\d{4})\s*[-–]\s*([A-Za-z]{3,9}\s+\d{1,2}\s+\d{4})/i);
  if (m) { const d=parseDate(m[2]); if(d) return [d,'text-period-next-line']; }
  m = t.match(/Statement\s+of\s+Accounts[\s\S]{0,120}?([A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4})\s+(?:through|thru|to)\s+([A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4})/i);
  if (m) { const d=parseDate(m[2]); if(d) return [d,'text-statement-of-accounts-range']; }
  m=t.match(/(?:Statement\s+)?Period\s+([A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4})\s*[|]\s*([A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4})/i);
  if(m){const d=parseDate(m[2]);if(d)return[d,'text-period-pipe-end'];}
  const rangePatterns = [
    /From\s+(\d{1,2}[\/-]\d{1,2}[\/-]\d{2,4})\s+(?:Thru|Through|To)\s+(\d{1,2}[\/-]\d{1,2}[\/-]\d{2,4})/i,
    /For\s+the\s+Period\s+(\d{1,2}[\/-]\d{1,2}[\/-]\d{2,4})\s+(?:to|through|thru|[-–])\s+(\d{1,2}[\/-]\d{1,2}[\/-]\d{2,4})/i,
    /\b(?:from\s*)?(\d{1,2}[\/-]\d{1,2}[\/-]\d{2,4})\s*(?:through|thru|to|[-–])\s*(\d{1,2}[\/-]\d{1,2}[\/-]\d{2,4})\b/i
  ];
  for (const re of rangePatterns) {
    m = t.match(re);
    if (m) {
      const d = parseDate(m[2]);
      if (d) return [d, 'text-range-end'];
    }
  }
  m = t.match(/\b(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},?\s+\d{4}\s*(?:through|thru|to|[-–])\s*((?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},?\s+\d{4})\b/i);
  if (m) {
    const d = parseDate(m[1]);
    if (d) return [d, 'text-range-end'];
  }
  m = t.match(/\b(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)[\s]+\d{1,2},?\s+\d{4}\s*(?:through|thru|to|[-–])\s*((?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)[\s]+\d{1,2},?\s+\d{4})\b/i);
  if (m) { const d = parseDate(m[1]); if (d) return [d, 'text-range-end']; }
  m = t.match(/\b([A-Za-z]{3,9}\.?\s+\d{1,2},?\s+\d{4})\s*(?:through|thru|to|[-–])\s*([A-Za-z]{3,9}\.?\s+\d{1,2},?\s+\d{4})\b/i);
  if (m) { const d = parseDate(m[2].replace(/\./g,'')); if (d) return [d, 'text-range-end']; }
  m = t.match(/Statement\s+Date\s*:?[\s\S]{0,50}?(?:through|thru|to)\s+([A-Za-z]{3,9})\s+(\d{1,2}),?\s+(20\d{2})/i);
  if (m) { const d = parseDate(m[1]+' '+m[2]+' '+m[3]); if (d) return [d, 'text-statement-range-end']; }
  m = t.match(/Statement\s+Date[\s\S]{0,140}?(?:through|thru|to)\s+([A-Za-z]{3,9})\s+(\d{1,2}),?[\s\S]{0,120}?\b(20\d{2})\b/i);
  if (m) { const d = parseDate(m[1]+' '+m[2]+' '+m[3]); if (d) return [d, 'text-statement-range-end']; }
  m = t.match(/\b(\d{1,2}[\/-]\d{1,2}[\/-]\d{2,4}),\s*\d{1,2}:\d{2}\s*(?:AM|PM)?/i);
  if (m) { const d = parseDate(m[1]); if (d) return [d, 'text-snapshot-date']; }
  m = t.match(/\b(\d{2})\.\s*(\d{1,2})\.\s*(\d{1,2})\.\s*(?:오전|오후|\d{1,2}:)/);
  if (m) { const y=2000+Number(m[1]); return [new Date(y,Number(m[2])-1,Number(m[3])),'text-snapshot-date']; }
  const base = String(filename || '').split('/').pop().replace(/_/g, ' ');
  const dates = [...base.matchAll(/\b\d{4}-\d{1,2}-\d{1,2}\b/g)].map(x => x[0]);
  if (dates.length >= 2) {
    const parts = dates[dates.length - 1].split('-').map(Number);
    return [new Date(parts[0], parts[1] - 1, parts[2]), 'filename-range-end'];
  }
  if (dates.length === 1) {
    const parts = dates[0].split('-').map(Number);
    return [new Date(parts[0], parts[1] - 1, parts[2]), 'filename-single-end-date'];
  }
  const compact = [...base.matchAll(/\b(20\d{2})(0[1-9]|1[0-2])([0-2]\d|3[01])\b/g)];
  if (compact.length) {
    const d = compact[compact.length - 1];
    return [new Date(Number(d[1]), Number(d[2]) - 1, Number(d[3])), 'filename-compact-date'];
  }
  m = base.match(/\b(20\d{2})[_-](0?[1-9]|1[0-2])\b/);
  if (m) return [new Date(Number(m[1]), Number(m[2]), 0), 'filename-year-month'];
  const low = base.toLowerCase();
  const year = (low.match(/20\d{2}/) || ['2026'])[0];
  const mons = ['jan','feb','mar','apr','may','jun','jul','aug','sep','oct','nov','dec'];
  for (let i = 0; i < 12; i++) {
    if (new RegExp('\\b' + mons[i] + '[a-z]*\\b').test(low)) {
      return [new Date(Number(year), i, new Date(Number(year), i + 1, 0).getDate()), 'filename-month'];
    }
  }
  return [null, 'none'];
}
function nextMoney(lines, index, count = 4) {
  for (let j = index + 1; j < Math.min(lines.length, index + 1 + count); j++) {
    const v = moneyAbs(lines[j]);
    if (v != null) return [v, j, lines[j]];
  }
  return [null, null, ''];
}
function prevMoney(lines, index, count = 7) {
  for (let j = index - 1; j > Math.max(-1, index - 1 - count); j--) {
    const v = moneyAbs(lines[j]);
    if (v != null) return [v, j, lines[j]];
  }
  return [null, null, ''];
}
function labeledMoney(lines, index, nextCount = 4) {
  const same = moneyAbs(lines[index]);
  return same != null ? same : nextMoney(lines, index, nextCount)[0];
}
function detectBank(text, filename) {
  const lines = cleanLines(text);
  const header = lines.slice(0, 120).join('\n').toLowerCase();
  const all = String(text || '').toLowerCase();
  const f = String(filename || '').toLowerCase();
  const firstHeader = lines.slice(0, 35).join('\n').toLowerCase();
  if (firstHeader.includes('wellsone') || firstHeader.includes('wells fargo bank')) return 'Wells Fargo';
  if (/\bm&t\b|manufacturers and traders trust|mtb\.com/i.test(header+' '+all)) return 'M&T Bank';
  if (/santanderbank\.com|santander bank/i.test(header+' '+all)) return 'Santander Bank';
  if (/hudson valley (?:federal )?credit union|hvfcu/i.test(header+' '+all)) return 'Hudson Valley Credit Union';
  if (/comerica bank|comerica\.com/i.test(header+' '+all)) return 'Comerica Bank';
  if (/bmo bank|bmo\.com/i.test(header)) return 'BMO Bank';
  if (/bankofcolorado\.com|bank of colorado/i.test(header)) return 'Bank of Colorado';
  if (/capital one,? n\.a\.|capital one bank|capitalone\.com/i.test(header+' '+all)) return 'Capital One';
  if (/parknationalbank\.com|park national bank/i.test(header+' '+all)) return 'Park National Bank';
  if (/\bcitibank\b|citi\.com/i.test(header+' '+all)) return 'Citibank';
  if (/\bmacu\.com\b|mountain america credit union/i.test(header+' '+all)) return 'Mountain America Credit Union';
  if (/first security bank/i.test(header+' '+all+' '+f)) return 'First Security Bank';
  if (/routing\s*114000093/i.test(header+' '+all)) return 'Frost Bank';
  if (/huntington national bank|huntington business|huntington\.com/i.test(header)) return 'Huntington Bank';
  if (header.includes('thread bank')) return 'Thread Bank';
  if (header.includes('stockman bank') || all.includes('stockmanbank.com')) return 'Stockman Bank';
  if (header.includes('frost') || /frost statement|frost statment/i.test(f)) return 'Frost Bank';
  if (header.includes('ent credit union') || all.includes('registered trademark of ent credit union')) return 'Ent Credit Union';
  if (header.includes('infirst') || all.includes('infirstfcu.org')) return 'InFirst Federal Credit Union';
  if (header.includes('horicon bank') || all.includes('horiconbank.com')) return 'Horicon Bank';
  if (all.includes('200 east austin st') && /credit union/i.test(all)) return 'WesTex Community Credit Union';
  if (header.includes('nicolet national bank') || all.includes('nicoletbank.com')) return 'Nicolet National Bank';
  if (header.includes('truist')) return 'Truist';
  if (header.includes('jpmorgan chase bank') || header.includes('chase business') || header.includes('printed from chase for business')) return 'Chase';
  if (header.includes('regions bank') || all.includes('1-800-regions')) return 'Regions Bank';
  if (header.includes('pnc bank')) return 'PNC Bank';
  if (header.includes('bank of america')) return 'Bank of America';
  if (header.includes('wells fargo') || all.includes('wellsfargo.com')) return 'Wells Fargo';
  if (header.includes('td bank') || all.includes('tdbank.com')) return 'TD Bank';
  if (header.includes('u.s. bank') || header.includes('us bank') || all.includes('usbank.com')) return 'U.S. Bank';
  if (header.includes('citizens bank') || all.includes('citizensbank.com')) return 'Citizens Bank';
  if (header.includes('first citizens bank') || all.includes('firstcitizens.com')) return 'First Citizens Bank';
  if (header.includes('city national bank') || all.includes('cnb.com')) return 'City National Bank';
  if (header.includes('m&t bank') || header.includes('m and t bank') || all.includes('mtb.com')) return 'M&T Bank';
  if (header.includes('keybank') || all.includes('key.com')) return 'KeyBank';
  if (header.includes('california coast credit union') || all.includes('calcoastcu.org')) return 'California Coast Credit Union';
  if (header.includes('bluevine') || all.includes('bluevine.com')) return 'BlueVine';
  if (header.includes('navy federal credit union') || all.includes('navyfederal.org')) return 'Navy Federal Credit Union';
  if (header.includes('huntington national bank') || all.includes('huntington.com')) return 'Huntington Bank';
  if (header.includes('fifth third bank') || all.includes('53.com')) return 'Fifth Third Bank';
  if (header.includes('middlesex federal') || all.includes('middlesexfederal.com')) return 'Middlesex Federal Savings';
  if (all.includes('thomastonsb.com')) return 'Thomaston Savings Bank';
  if (all.includes('htb.com')) return 'HomeTrust Bank';
  if (all.includes('vbank.com')) return 'Valliance Bank';
  if (all.includes('vystarcu.org')) return 'VyStar Credit Union';
  if (header.includes('visions federal credit union') || all.includes('visionsfcu.org')) return 'Visions Federal Credit Union';
  if (header.includes('nano') && header.includes('ban')) return 'Nano Banc';
  if (all.includes('carterbank.com')) return 'Carter Bank';
  if (all.includes('bankwithsouthern.com')) return 'Southern Bank';
  if (all.includes('bank name: cal coast')) return 'California Coast Credit Union';
  if (all.includes('1-866-322-4249')) return 'First Citizens Bank';
  if (/\bcnb\b/i.test(f)) return 'CNB';
  if (header.includes('old national') || f.includes('old national')) return 'Old National Bank';
  if (header.includes('keypoint') || all.includes('kpcu.com')) return 'KeyPoint Credit Union';
  if (all.includes('bluestonefcu') || header.includes('bluestone federal')) return 'Bluestone Federal Credit Union';
  if (all.includes('dfcu') || header.includes('the cash back')) return 'DFCU Financial Credit Union';
  if (all.includes('800-453-bank') || all.includes('mybusiness checking')) return 'Commerce Bank';
  if (all.includes('nyse symbol "pb"')) return 'Prosperity Bank';
  if (header.includes('frost') || all.includes('frostbank.com') || /frost statement|frost statment/i.test(f)) return 'Frost Bank';
  if (header.includes('ent credit union') || all.includes('ent.com') || all.includes('registered trademark of ent credit union')) return 'Ent Credit Union';
  if (header.includes('thread bank') || all.includes('thread.bank')) return 'Thread Bank';
  if (header.includes('infirst') || all.includes('infirstfcu.org')) return 'InFirst Federal Credit Union';
  if (header.includes('horicon bank') || all.includes('horiconbank.com')) return 'Horicon Bank';
  if (header.includes('west texas') && header.includes('credit union')) return 'WesTex Community Credit Union';
  if (header.includes('community') && all.includes('200 east austin st') && all.includes('credit union')) return 'WesTex Community Credit Union';
  // Conservative fallback for statement headers that expose the institution name as text
  // but are not yet in the alias table. Do not infer a bank from company/folder names.
  for (const raw of lines.slice(0, 80)) {
    const line = cleanSpace(raw).replace(/[:|]+$/, '').trim();
    if (line.length < 4 || line.length > 70 || /account|statement|balance|deposit|checking|savings|customer|business/i.test(line)) continue;
    if (/^[A-Za-z0-9&.' -]{2,60}\s+(?:Bank|Credit Union|Federal Credit Union|FCU|Savings Bank)$/i.test(line)) return line.replace(/\bFcu\b/i, 'FCU');
  }
  return '';
}
function extractAccount(text) {
  const lines = cleanLines(text);
  let endingAcct = String(text || '').match(/(?:checking\s+(?:account\s+)?(?:for|ending)|account\s+ending)\s+([Xx*\d-]{5,})/i);
  if (endingAcct) return normAcct(endingAcct[1]);
  if (lines.some(l => l.toUpperCase().includes('MICRO BUSINESS DRAFT'))) {
    let m = cleanSpace(text).match(/MEMBER\s*#\s*:?\s*(\d{4,})/i);
    if (m) return m[1] + '-050';
    for (let i = 0; i < lines.length; i++) {
      if (lines[i].toLowerCase() === 'member #:') {
        for (let j = i + 1; j < i + 4 && j < lines.length; j++) {
          m = lines[j].match(/\b(\d{4,})\b/);
          if (m) return m[1] + '-050';
        }
      }
    }
  }
  const accountPatterns = [
    /Primary Account Number\s*[:#]?\s*([Xx*\- ]*\d[\d Xx*\-]{3,})/i,
    /Account number\s*[:#]?\s*([Xx*\- ]*\d[\d Xx*\-]{3,})/i,
    /Account No\.?\s*[:#]?\s*([Xx*\- ]*\d[\d Xx*\-]{3,})/i,
    /Account #\s*([Xx*\- ]*\d[\d Xx*\-]{3,})/i,
    /myBusiness Checking Account #\s*([Xx*\- ]*\d[\d Xx*\-]{3,})/i,
    /TX Small Business(?: Checking)? Account No\s*([Xx*]+\d{4})/i
  ];
  for (const line of lines.slice(0, 180)) {
    for (const pat of accountPatterns) {
      const m = line.match(pat);
      if (m) {
        let token = normAcct(m[1]);
        if (/^X+\d{4,}$/.test(token)) return token;
        if (token.length > 14 && /^\d+$/.test(token)) {
          if (token.length === 24) token = token.slice(0, 12);
          else if (token.length === 18 && token.slice(0, 9) === token.slice(9)) token = token.slice(0, 9);
        }
        if (token && !/^(1800|1888|1877|1866|1855|1844|1833|844|888|877|866|855|833)/.test(token)) return token;
      }
    }
  }
  let m = String(text || '').match(/([Xx*]{2,}[\- Xx*]*\d{4,})/);
  if (m) return normAcct(m[1]);
  for (let i = 0; i < lines.length && i < 180; i++) {
    const low = lines[i].toLowerCase();
    if (/^(account number|account #|account no\.?|primary account number)$/.test(low)) {
      for (let j = i + 1; j < i + 8 && j < lines.length; j++) {
        const raw = lines[j];
        if (/page|cycle|enclosures|customer service|chase\.com|800-|1-800|service center|date/i.test(raw)) continue;
        const token = normAcct(raw);
        if (token && /\d{4,}/.test(token) && !/^(001|092|0000|0|26)$/.test(token) && !/^(1800|1888|1877|1866|1855|1844|1833|844|888|877|866|855|833)/.test(token)) return token;
      }
    }
  }
  if (lines.slice(0, 60).some(l => l.toUpperCase() === 'ACCOUNTS SUMMARY') && lines.slice(0, 70).some(l => l.toUpperCase().includes('ACCOUNT NUMBER'))) {
    for (let i = 0; i < lines.length && i < 120; i++) {
      if (/Business Checking|Business Draft/i.test(lines[i])) {
        for (let j = i + 1; j < i + 6 && j < lines.length; j++) {
          const token = normAcct(lines[j]);
          if (/^\d{5,12}$/.test(token) && !/^(2026|2025)/.test(token)) return token;
        }
      }
    }
  }
  for (let i = 0; i < lines.length && i < 90; i++) {
    if (lines[i].startsWith('Account Summary Account #')) {
      for (let j = i - 1; j > Math.max(-1, i - 10); j--) {
        const token = normAcct(lines[j]);
        if (/^\d{8,12}$/.test(token) && !/^(800|888|877|866|855|844|833)/.test(token)) return token;
      }
    }
  }
  for (const line of lines.slice(0, 35)) {
    if (/\d{1,2}\/\d{1,2}\/\d{2,4}|\d{4}-\d{1,2}-\d{1,2}|\(|\)/.test(line)) continue;
    const token = normAcct(line);
    if (/^\d{10,17}$/.test(token) && !/^(1800|1888|1877|1866|1855|1844|1833|844|888|877|866|855|833)/.test(token)) return token;
  }
  m = String(text || '').match(/\*{2,}\s*(\d{4})/);
  if (m) return 'XXXX' + m[1];
  return '';
}
function parseSummary(text) {
  const lines = cleanLines(text);
  function signedStatementMoney(value) {
    const raw=String(value||'').trim();
    const m=raw.match(/\(?\$?\s*([0-9][0-9,]*(?:\.\d{2})?)\s*\)?\s*(-)?\s*(?:OD)?\b/i);
    if(!m)return null;
    const n=Number(m[1].replace(/,/g,'')); if(!Number.isFinite(n))return null;
    const neg=/\(.*\)/.test(raw)||Boolean(m[2])||/\bOD\b/i.test(raw)&&/-/.test(raw);
    return neg?-Math.abs(n):n;
  }
  function firstStatementMoney(line) {
    const vals = moneyVals(line).filter(v => !(Math.abs(v) >= 2020 && Math.abs(v) <= 2030));
    return vals.length ? vals[0] : null;
  }
  function lastStatementMoney(line) {
    const vals = moneyVals(line).filter(v => !(Math.abs(v) >= 2020 && Math.abs(v) <= 2030));
    return vals.length ? vals[vals.length - 1] : null;
  }
  function absStatementMoney(line) {
    const v = firstStatementMoney(line); return v == null ? null : Math.abs(v);
  }
  function adapterExplicitStatementTotals() {
    // Prefer printed statement-summary totals over transaction inference. Restrict matches
    // to summary-style label lines so individual "Deposit" transactions are never totals.
    let beginning=null, ending=null, combined=null, deposits=null, otherCredits=null;
    for (let i=0;i<Math.min(lines.length,140);i++) {
      const line=lines[i], low=line.toLowerCase();
      const vals=moneyVals(line).filter(v=>Number.isFinite(v)&&Math.abs(v)<50000000&&!(Math.abs(v)>=2020&&Math.abs(v)<=2030));
      if(!vals.length) continue;
      if(beginning==null && /\bbeginning\s+balance\b/.test(low)) beginning=vals[vals.length-1];
      if(/\b(?:ending|closing)\s+balance\b/.test(low)) ending=vals[vals.length-1];
      if(/^(?:total\s+)?(?:\d+\s+)?deposits?\s+(?:and|&)\s+(?:other\s+)?credits\b/i.test(line.trim()) || /^(?:total\s+)?(?:\d+\s+)?deposits?\s+(?:and|&)\s+additions\b/i.test(line.trim())) combined=Math.abs(vals[vals.length-1]);
      else if(/^(?:total\s+)?(?:\d+\s+)?deposits?\b/i.test(line.trim()) && !/deposit services|deposit identification/i.test(low)) deposits=Math.abs(vals[vals.length-1]);
      else if(/^(?:total\s+)?(?:\d+\s+)?other\s+credits\b/i.test(line.trim())) otherCredits=Math.abs(vals[vals.length-1]);
    }
    const dep=combined!=null?combined:(deposits!=null?(deposits+(otherCredits||0)):null);
    if(dep!=null && ending!=null) return {beginning,deposits:dep,ending,confidence:101,evidence:'Explicit printed statement totals'};
    return null;
  }
  function adapterPeriodCreditsSummary() {
    if (!/Account Summary/i.test(text) || !/Credit\(s\) This Period/i.test(text) || !/Ending Balance/i.test(text)) return null;
    const r={beginning:null,deposits:null,withdrawals:null,ending:null};
    for(const line of lines.slice(0,100)){
      if(/Beginning Balance/i.test(line)){const v=lastStatementMoney(line);if(v!=null)r.beginning=v;}
      else if(/Credit\(s\) This Period/i.test(line)){const v=lastStatementMoney(line);if(v!=null)r.deposits=Math.abs(v);}
      else if(/Debit\(s\) This Period/i.test(line)){const v=lastStatementMoney(line);if(v!=null)r.withdrawals=Math.abs(v);}
      else if(/Ending Balance/i.test(line)){const v=lastStatementMoney(line);if(v!=null)r.ending=v;}
    }
    return r.deposits!=null&&r.ending!=null?{...r,confidence:100,evidence:'Account period credits/debits summary'}:null;
  }
  function adapterActivitySummary() {
    if (!/Activity summary/i.test(text) || !/Deposits and other credits/i.test(text) || !/Closing balance on/i.test(text)) return null;
    const r={beginning:null,deposits:null,withdrawals:null,ending:null};
    for(const line of lines.slice(0,80)){
      if(/^Opening balance on\b/i.test(line)){const v=lastStatementMoney(line);if(v!=null)r.beginning=v;}
      else if(/^Deposits and other credits\b/i.test(line)){const v=lastStatementMoney(line);if(v!=null)r.deposits=Math.abs(v);}
      else if(/^Debits\b/i.test(line)){const v=lastStatementMoney(line);if(v!=null)r.withdrawals=Math.abs(v);}
      else if(/^Closing balance on\b/i.test(line)){const v=lastStatementMoney(line);if(v!=null)r.ending=v;}
    }
    return r.deposits!=null&&r.ending!=null?{...r,confidence:100,evidence:'Activity summary'}:null;
  }
  function adapterWellsOne() {
    if(!/Wells Fargo|WellsOne®? Account/i.test(text) || !/Account number Beginning balance Total credits Total debits Ending balance/i.test(text)) return null;
    const idx=lines.findIndex(line=>/Account number Beginning balance Total credits Total debits Ending balance/i.test(line));
    if(idx<0)return null;
    for(let i=idx+1;i<Math.min(lines.length,idx+5);i++){
      const vals=moneyVals(lines[i]).filter(v=>!(Math.abs(v)>=2020&&Math.abs(v)<=2030));
      // Account number is not a money token; four financial values follow it.
      if(vals.length>=4){
        // Some Wells Fargo summaries put the unmasked account number at the start of the row.
        // Always take the final four monetary columns so the account number cannot shift the summary.
        const fin=vals.slice(-4);
        return {beginning:fin[0],deposits:Math.abs(fin[1]),withdrawals:Math.abs(fin[2]),ending:fin[3],confidence:100,evidence:'Wells Fargo Account summary'};
      }
    }
    return null;
  }
  function adapterComerica() {
    if (!/COMERICA BANK|comerica\.com/i.test(text) || !/Account summary/i.test(text)) return null;
    const r={beginning:null,deposits:null,withdrawals:0,ending:null}; let wd=0;
    for(let i=0;i<Math.min(lines.length,90);i++){
      const low=lines[i].toLowerCase();
      if(low==='beginning balance'){const vals=nextMoney(lines,i,3);if(vals.length)r.beginning=vals[0];}
      else if(/^electronic deposits\b/.test(low)){const v=firstStatementMoney(lines[i]);if(v!=null)r.deposits=Math.abs(v);}
      else if(/^electronic \(eft\) withdrawals\b/.test(low)||/^fees and service charges\b/.test(low)||/^transfers to other accounts\b/.test(low)){const v=firstStatementMoney(lines[i]);if(v!=null){r.withdrawals+=Math.abs(v);wd++;}}
      else if(low==='ending balance'){const vals=nextMoney(lines,i,3);if(vals.length)r.ending=vals[0];}
    }
    if(!wd)r.withdrawals=null;
    return r.deposits!=null&&r.ending!=null?{...r,confidence:100,evidence:'Comerica Account summary'}:null;
  }
  function adapterBmo() {
    if (!/\bBMO\b|bmo\.com/i.test(text) || !/Account Summary -/i.test(text)) return null;
    const idx=lines.findIndex(line=>/Account Summary -/i.test(line));
    if(idx<0)return null;
    for(let i=idx;i<Math.min(lines.length,idx+20);i++){
      const vals=moneyVals(lines[i]).filter(v=>!(Math.abs(v)>=2020&&Math.abs(v)<=2030));
      if(vals.length>=5){return {beginning:vals[0],deposits:Math.abs(vals[1]),withdrawals:Math.abs(vals[2])+Math.abs(vals[3]),ending:vals[4],confidence:100,evidence:'BMO account summary table'};}
    }
    return null;
  }
  function adapterHudsonValleyBusinessChecking() {
    if (!/Hudson Valley (?:Federal )?Credit Union|HVFCU/i.test(text) || !/VALUE BUSINESS CHECKING/i.test(text)) return null;
    const start = lines.findIndex(line => /VALUE BUSINESS CHECKING\s+ID/i.test(line));
    if (start < 0) return null;
    const end = lines.findIndex((line, index) => index > start && /^(?:[A-Z][A-Z ]+\s+ID\s+\d+|The maximum number of fee-free withdrawals)/.test(line));
    const block = lines.slice(start, end > start ? end : Math.min(lines.length, start + 90));
    for (let i = 0; i < Math.min(block.length - 1, 16); i++) {
      const header = block.slice(i, i + 5).join(' ');
      if (/Beginning\s+Balance/i.test(header) && /Deposits/i.test(header) && /Withdrawals/i.test(header) && /Ending\s+Balance/i.test(header)) {
        for (let j = i + 1; j < Math.min(block.length, i + 7); j++) {
          const vals = moneyVals(block[j]).filter(v => !(Math.abs(v) >= 2020 && Math.abs(v) <= 2030));
          if (vals.length >= 4) return {beginning:vals[0], deposits:Math.abs(vals[1]), withdrawals:Math.abs(vals[2]), ending:vals[3], confidence:100, evidence:'Hudson Valley VALUE BUSINESS CHECKING summary'};
        }
      }
    }
    return null;
  }
  function adapterSantander() {
    if(!/santanderbank\.com|Santander Bank/i.test(text) || !/Deposits\/Credits/i.test(text) || !/Withdrawals\/Debits/i.test(text)) return null;
    const r={beginning:null,deposits:null,withdrawals:null,ending:null};
    for(const line of lines.slice(0,110)){
      if(/\bBeginning Balance\b/i.test(line) && /\bEnding Balance\b/i.test(line)){
        const vals=moneyVals(line); if(vals.length>=2){r.beginning=vals[0];r.ending=vals[1];}
      } else if(/^Beginning Balance\b/i.test(line)) r.beginning=firstStatementMoney(line);
      else if(/^Ending Balance\b/i.test(line)) r.ending=firstStatementMoney(line);
      else if(/^Deposits\/Credits\b/i.test(line)) {const v=firstStatementMoney(line);if(v!=null)r.deposits=Math.abs(v);}
      else if(/^Withdrawals\/Debits\b/i.test(line)) {const v=firstStatementMoney(line);if(v!=null)r.withdrawals=Math.abs(v);}
    }
    return r.deposits!=null&&r.ending!=null?{...r,confidence:100,evidence:'Santander Balances summary'}:null;
  }
  function adapterHuntington() {
    if(!/Huntington Business|Huntington National Bank|huntington\.com/i.test(text) || !/Statement Activity From:/i.test(text))return null;
    const r={beginning:null,deposits:null,withdrawals:null,ending:null};
    for(const line of lines.slice(0,90)){
      if(/\bBeginning Balance\b/i.test(line)&&r.beginning==null){const v=lastStatementMoney(line);if(v!=null)r.beginning=v;}
      else if(/\bCredits \(\+\)/i.test(line)&&r.deposits==null){const v=lastStatementMoney(line);if(v!=null)r.deposits=Math.abs(v);}
      else if(/\bDebits \(-\)/i.test(line)&&r.withdrawals==null){const v=lastStatementMoney(line);if(v!=null)r.withdrawals=Math.abs(v);}
      else if(/\bEnding Balance\b/i.test(line)&&r.ending==null){const v=lastStatementMoney(line);if(v!=null)r.ending=v;}
    }
    return r.deposits!=null&&r.ending!=null?{...r,confidence:100,evidence:'Huntington Statement Activity summary'}:null;
  }
  function adapterMt() {
    if(!/M&T SIMPLE CHECKING|MANUFACTURERS AND TRADERS TRUST/i.test(text))return null;
    const r={beginning:null,deposits:null,withdrawals:0,ending:null};
    let hasWd=false;
    for(const line of lines.slice(0,80)){
      if(/BEGINNING BALANCE/i.test(line)){const v=lastStatementMoney(line);if(v!=null)r.beginning=v;}
      else if(/DEPOSITS\s*&\s*CREDITS/i.test(line)){const v=lastStatementMoney(line);if(v!=null)r.deposits=Math.abs(v);}
      else if(/LESS CHECKS\s*&\s*DEBITS/i.test(line)){const v=lastStatementMoney(line);if(v!=null){r.withdrawals+=Math.abs(v);hasWd=true;}}
      else if(/LESS SERVICE CHARGES/i.test(line)){const v=lastStatementMoney(line);if(v!=null){r.withdrawals+=Math.abs(v);hasWd=true;}}
      else if(/ENDING BALANCE/i.test(line)){const v=lastStatementMoney(line);if(v!=null)r.ending=v;}
    }
    if(!hasWd)r.withdrawals=null;
    return r.deposits!=null&&r.ending!=null?{...r,confidence:100,evidence:'M&T statement summary'}:null;
  }
  function adapterChase() {
    if(!/Chase Business|JPMorgan Chase Bank/i.test(text) || !/CHECKING SUMMARY/i.test(text))return null;
    const r={beginning:null,deposits:null,withdrawals:0,ending:null}; let wdHits=0;
    let inSummary=false;
    for(const line of lines.slice(0,140)){
      if(/CHECKING SUMMARY/i.test(line)){inSummary=true;continue;}
      if(!inSummary)continue;
      if(/\*end\*summary/i.test(line)||/How to Avoid the Monthly Service Fee/i.test(line))break;
      if(/^Beginning Balance\b/i.test(line)){const v=lastStatementMoney(line);if(v!=null)r.beginning=v;continue;}
      if(/^Deposits and Additions\b/i.test(line)){const v=lastStatementMoney(line);if(v!=null)r.deposits=Math.abs(v);continue;}
      if(/^Ending Balance\b/i.test(line)){const v=lastStatementMoney(line);if(v!=null)r.ending=v;continue;}
      if(/^(?:Checks Paid|ATM\s*&\s*Debit Card Withdrawals|Electronic Withdrawals|Other Withdrawals|Fees)\b/i.test(line)){
        const v=lastStatementMoney(line);if(v!=null){r.withdrawals+=Math.abs(v);wdHits++;}
      }
    }
    if(!wdHits)r.withdrawals=null;
    return r.deposits!=null&&r.ending!=null?{...r,confidence:100,evidence:'Chase Checking Summary'}:null;
  }
  function adapterBankOfAmerica() {
    if(!/Bank of America/i.test(text) || !/Account summary/i.test(text) || !/Deposits and other credits/i.test(text))return null;
    const r={beginning:null,deposits:null,withdrawals:0,ending:null};let wdHits=0;
    let inSummary=false;
    for(const line of lines.slice(0,90)){
      if(/^Account summary$/i.test(line)){inSummary=true;continue;}
      if(!inSummary)continue;
      if(/^Beginning balance on\b/i.test(line)){const v=firstStatementMoney(line.replace(/^Beginning balance on\s+\w+\s+\d{1,2},\s+20\d{2}/i,''));if(v!=null)r.beginning=v;}
      else if(/^Deposits and other credits\b/i.test(line)){const v=firstStatementMoney(line);if(v!=null)r.deposits=Math.abs(v);}
      else if(/^Withdrawals and other debits\b/i.test(line)){const v=firstStatementMoney(line);if(v!=null){r.withdrawals+=Math.abs(v);wdHits++;}}
      else if(/^Checks\b/i.test(line)){const v=firstStatementMoney(line);if(v!=null){r.withdrawals+=Math.abs(v);wdHits++;}}
      else if(/^Service fees\b/i.test(line)){const v=firstStatementMoney(line);if(v!=null){r.withdrawals+=Math.abs(v);wdHits++;}}
      else if(/^Ending balance on\b/i.test(line)){const vals=moneyVals(line);if(vals.length)r.ending=vals[vals.length-1];break;}
    }
    if(!wdHits)r.withdrawals=null;
    return r.deposits!=null&&r.ending!=null?{...r,confidence:100,evidence:'Bank of America Account summary'}:null;
  }
  function adapterWellsFargo() {
    if(!/Wells Fargo/i.test(text) || !/Statement period activity summary/i.test(text))return null;
    const r={beginning:null,deposits:null,withdrawals:null,ending:null};
    for(const line of lines.slice(0,150)){
      if(/Beginning balance on\b/i.test(line)){const v=lastStatementMoney(line);if(v!=null)r.beginning=v;}
      else if(/^Deposits\/Credits\b/i.test(line)){const v=lastStatementMoney(line);if(v!=null)r.deposits=Math.abs(v);}
      else if(/^Withdrawals\/Debits\b/i.test(line)){const v=lastStatementMoney(line);if(v!=null)r.withdrawals=Math.abs(v);}
      else if(/Ending balance on\b/i.test(line)){const v=lastStatementMoney(line);if(v!=null)r.ending=v;}
    }
    return r.deposits!=null&&r.ending!=null?{...r,confidence:100,evidence:'Wells Fargo activity summary'}:null;
  }
  function adapterCapitalOne() {
    if(!/Capital One/i.test(text) || !/ACCOUNT SUMMARY/i.test(text))return null;
    const r={beginning:null,deposits:null,withdrawals:0,ending:null};let wdHits=0;
    for(const line of lines.slice(0,100)){
      if(/^Previous Balance\b/i.test(line)){const v=firstStatementMoney(line);if(v!=null)r.beginning=v;}
      else if(/^(?:\d+\s+)?Deposits\/Credits\b/i.test(line)){const v=firstStatementMoney(line);if(v!=null)r.deposits=Math.abs(v);}
      else if(/^(?:\d+\s+)?Checks\/Debits\b/i.test(line)){const v=firstStatementMoney(line);if(v!=null){r.withdrawals+=Math.abs(v);wdHits++;}}
      else if(/^Service Charges\b/i.test(line)){const v=lastStatementMoney(line);if(v!=null){r.withdrawals+=Math.abs(v);wdHits++;}}
      else if(/^Ending Balance\b/i.test(line)){const v=firstStatementMoney(line);if(v!=null)r.ending=v;}
    }
    if(!wdHits)r.withdrawals=null;
    return r.deposits!=null&&r.ending!=null?{...r,confidence:100,evidence:'Capital One Account Summary'}:null;
  }
  function adapterStockman() {
    if(!/Stockman Bank|stockmanbank\.com/i.test(text) || !/Account Summary/i.test(text)) return null;
    let beginning=null,deposits=null,withdrawals=null,ending=null;
    const dollar=line=>{ const m=String(line||'').match(/\$\s*([0-9][0-9,]*\.\d{2})/); return m?Number(m[1].replace(/,/g,'')):null; };
    for(const line of lines.slice(0,100)){
      const v=dollar(line);
      if(v==null)continue;
      if(/Beginning Balance/i.test(line)) beginning=v;
      else if(/Credit\(s\) This Period/i.test(line)) deposits=v;
      else if(/Debit\(s\) This Period/i.test(line)) withdrawals=v;
      else if(/Ending Balance/i.test(line)) ending=v;
    }
    if(deposits!=null&&ending!=null)return {beginning,deposits,withdrawals,ending,confidence:100,evidence:'Stockman Account Summary'};
    return null;
  }
  function adapterFrost() {
    if(!/\bFROST\b/i.test(text) || !/BALANCE LAST STATEMENT/i.test(text) || !/BALANCE THIS STATEMENT/i.test(text))return null;
    for(let i=0;i<Math.min(lines.length,80);i++){
      if(!/BALANCE LAST STATEMENT/i.test(lines[i]))continue;
      for(let j=i+1;j<Math.min(lines.length,i+5);j++){
        if(!lines[j].includes('|'))continue;
        const parts=lines[j].split('|').map(x=>x.trim());
        if(parts.length<6)continue;
        const beginning=signedStatementMoney(parts[0]), deposits=Math.abs(signedStatementMoney(parts[2])??NaN), withdrawals=Math.abs(signedStatementMoney(parts[4])??NaN), ending=signedStatementMoney(parts[5]);
        if([beginning,deposits,withdrawals,ending].every(Number.isFinite)) return {beginning,deposits,withdrawals,ending,confidence:100,evidence:'Frost statement summary table'};
      }
    }
    return null;
  }
  function adapterEntChecking() {
    if(!/Ent Credit Union|registered trademark of Ent Credit Union/i.test(text))return null;
    // High-confidence form layouts: business-address label plus street/locality in aligned columns.
  const formatResult=c=>{const loc=[cleanSpace(c.city||''),normState(c.state||'')||c.state||''].filter(Boolean).join(', ')+(c.zip?' '+c.zip:'');return [cleanStreet(c.street),loc].filter(Boolean).join(', ').trim();};
  for(let i=0;i<lines.length;i++){
    const raw=String(lines[i]||'');
    const lm=raw.match(/\b(?:Business Physical Street Address|Business Street Address|Business Address|Physical Address(?:\s*\(No P\.O\. Boxes\))?|Bus\. Address)\b/i);
    if(!lm)continue;
    let after=raw.slice((lm.index||0)+lm[0].length).replace(/^[\s:#|;\-]+/,'').trim();
    // Explicit City/State/ZIP labels on the same physical text line.
    let em=cleanSpace(after).match(/^(.*?)\s+City\s*[:;]?\s*([A-Za-z .'-]+?)\s+State\s*[:;*™]?\s*([A-Za-z]{2,20})\s+(?:Zip(?:\s*Code)?|ip)\s*[:;]?\s*(\d{5}(?:-\d{4})?)/i);
    if(em&&validStreet(em[1]))return formatResult({street:em[1],city:em[2],state:em[3],zip:em[4]});
    let street='';
    const direct=parseFull(after);if(direct)return formatResult(direct);
    const afterParts=after.split(/\s{2,}/).map(cleanSpace).filter(Boolean);
    street=afterParts.find(validStreet)||'';
    // Header-only row: inspect the next row for aligned Street / City / State / ZIP columns or a full inline address.
    if(!street||/\bCity\b.*\bState\b.*\bZip/i.test(after)){
      for(let j=i+1;j<Math.min(lines.length,i+5);j++){
        const v=String(lines[j]||'').trim();if(!v)continue;
        const full=parseFull(v);if(full)return formatResult(full);
        const cols=v.split(/\s{2,}/).map(cleanSpace).filter(Boolean);
        for(let k=0;k<cols.length;k++){
          if(!validStreet(cols[k]))continue;
          // Four aligned fields.
          if(cols[k+1]&&cols[k+2]&&cols[k+3]&&normState(cols[k+2])&&/^\d{5}/.test(cols[k+3]))return formatResult({street:cols[k],city:cols[k+1],state:cols[k+2],zip:cols[k+3]});
          street=cols[k];break;
        }
        if(street)break;
      }
    }
    if(!validStreet(street))continue;
    // Street can end with a redundant state fragment; use the next locality row as authority.
    for(let j=i+1;j<Math.min(lines.length,i+6);j++){
      const v=String(lines[j]||'').trim();if(!v)continue;
      // Unit continuation such as "2C" before locality.
      if(/^(?:apt\s*)?[A-Za-z0-9#-]{1,8}$/i.test(cleanSpace(v))&&!parseLocality(v)){street=cleanSpace(street+' '+v);continue;}
      let loc=parseLocality(v);
      if(!loc){for(const piece of v.split(/\s{2,}/).map(cleanSpace).filter(Boolean)){loc=parseLocality(piece);if(loc)break;}}
      if(loc){street=street.replace(new RegExp('\\s*,?\\s*'+loc.state+'\\s*$','i'),'');return formatResult({street,city:loc.city,state:loc.state,zip:loc.zip});}
    }
  }
  const candidates=[];
    for(let i=0;i<lines.length;i++){
      if(!/^(?:CHECKING|SAVINGS) SUMMARY\b/i.test(lines[i]))continue;
      const type=/CHECKING/i.test(lines[i])?'checking':'savings';
      const r={type,beginning:null,deposits:null,withdrawals:0,ending:null};
      for(let j=i+1;j<Math.min(lines.length,i+14);j++){
        const l=lines[j], low=l.toLowerCase(), vals=moneyVals(l).filter(v=>Number.isFinite(v));
        if(/beginning balance/.test(low)&&vals.length)r.beginning=Math.abs(vals[vals.length-1]);
        else if(/deposits and other credits/.test(low)&&vals.length)r.deposits=Math.abs(vals[vals.length-1]);
        else if(/(?:checks cleared|electronic|other) withdrawals/.test(low)&&vals.length)r.withdrawals+=Math.abs(vals[vals.length-1]);
        else if(/ending balance/.test(low)&&vals.length){r.ending=Math.abs(vals[vals.length-1]);break;}
      }
      if(r.deposits!=null&&r.ending!=null)candidates.push(r);
    }
    if(!candidates.length)return null;
    candidates.sort((a,b)=>(b.type==='checking')-(a.type==='checking') || (b.deposits||0)-(a.deposits||0));
    const r=candidates[0];
    if([r.beginning,r.deposits,r.ending].every(Number.isFinite)) r.withdrawals=Math.round((r.beginning+r.deposits-r.ending)*100)/100;
    return {beginning:r.beginning,deposits:r.deposits,withdrawals:r.withdrawals,ending:r.ending,confidence:100,evidence:'Ent '+r.type+' summary'};
  }
  function adapterThreadBank() {
    if(!/Thread Bank/i.test(text) || !/WITHDRAWALS\s*\/\s*DEBIT/i.test(text) || !/DEPOSITS\s*\/\s*CREDIT/i.test(text))return null;
    let beginning=null, ending=null, prev=null, deposits=0, withdrawals=0, rows=0;
    for(const line of lines){
      if(!/^(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d{1,2}\b/i.test(line))continue;
      const vals=moneyVals(line).filter(v=>Number.isFinite(v)&&Math.abs(v)<50000000);
      if(/Opening Balance/i.test(line)&&vals.length){ beginning=Math.abs(vals[vals.length-1]); prev=beginning; ending=beginning; continue; }
      if(!vals.length)continue;
      const bal=Math.abs(vals[vals.length-1]);
      if(prev!=null){ const delta=Math.round((bal-prev)*100)/100; if(delta>0)deposits+=delta; else if(delta<0)withdrawals+=Math.abs(delta); rows++; }
      prev=bal; ending=bal;
    }
    if(beginning!=null&&ending!=null&&rows>=3)return {beginning,deposits:Math.round(deposits*100)/100,withdrawals:Math.round(withdrawals*100)/100,ending,confidence:96,evidence:'Thread Bank balance-delta ledger'};
    return null;
  }
  function adapterWestTexasSummary() {
    if(!/SUMMARY OF YOUR ACCOUNTS|STATEMENT PERIOD/i.test(text) || !/(?:West|Community).{0,20}Credit Union/i.test(text.replace(/\n/g,' ')))return null;
    const joined=lines.slice(0,80).join('\n');
    const pick=(re)=>{const m=joined.match(re);return m?Number(m[1].replace(/,/g,'')):null;};
    const beginning=pick(/BEG(?:IN)?NING?\s+BALANCE[^0-9]*([0-9][0-9,]*\.\d{2})/i);
    const deposits=pick(/DEPOSITS?[^0-9\n]*(?:\d+[^0-9\n]+)?([0-9][0-9,]*\.\d{2})/i);
    const withdrawals=pick(/(?:WITHDRAWALS|MITHDRAWALS)[^0-9\n]*(?:\d+[^0-9\n]+)?([0-9][0-9,]*\.\d{2})/i);
    const ending=pick(/ENDING\s+BALANCE[^0-9]*([0-9][0-9,]*\.\d{2})/i);
    if(deposits!=null&&ending!=null)return {beginning,deposits,withdrawals,ending,confidence:92,evidence:'West Texas statement summary OCR'};
    return null;
  }
  function adapterInFirstEnding() {
    if(!/infirstfcu\.org|InFirst Federal Credit Union/i.test(text))return null;
    const m=String(text).match(/Account Balances at a Glance:[\s\S]{0,180}?Checking:\s*\$?([0-9][0-9,]*\.\d{2})/i);
    if(m)return {ending:Number(m[1].replace(/,/g,'')),confidence:82,evidence:'InFirst account-balance-at-a-glance; deposits require more pages'};
    return null;
  }
  function rowValues(start, maxRows = 3) {
    const vals = [];
    for (let j = start; j < Math.min(lines.length, start + maxRows); j++) vals.push(...moneyVals(lines[j]).map(Math.abs));
    return vals.filter(v => v <= 50000000 && !(v >= 2020 && v <= 2030));
  }
  function adapterFourColumn() {
    for (let i = 0; i < lines.length - 1; i++) {
      const low = lines[i].toLowerCase();
      if ((low.includes('beginning balance') || low.includes('starting balance')) &&
          (low.includes('total deposits') || low.includes('income') || low.includes('deposits')) &&
          (low.includes('ending balance'))) {
        const vals = rowValues(i + 1, 2);
        if (vals.length >= 4) return { beginning: vals[0], deposits: vals[1], withdrawals: vals[2], ending: vals[3], confidence: 97, evidence: 'Four-column account summary' };
      }
      if (low.includes('previous date') && low.includes('beginning balance') && low.includes('deposits') && low.includes('ending balance')) {
        const vals = rowValues(i + 1, 2);
        if (vals.length >= 6) return { beginning: vals[0], deposits: vals[1], withdrawals: vals.length >= 7 ? vals[4] + vals[5] : vals[3], ending: vals[vals.length - 1], confidence: 97, evidence: 'Account Summary table' };
      }
    }
    return null;
  }
  function adapterOnlineActivity() {
    const lowText = String(text || '').toLowerCase();
    if (lowText.includes('account detail - wells fargo')) {
      let deposits = null, ending = null;
      for (let i=0;i<lines.length;i++) {
        const low=lines[i].toLowerCase();
        if (low === 'totals' || low.startsWith('totals ')) { const v=moneyVals(lines[i]).map(Math.abs); if(v.length>=2) deposits=v[0]; }
        if (low.startsWith('current posted balance') || low.startsWith('ending collected balance')) { const v=moneyVals(lines[i]).map(Math.abs); if(v.length) ending=v[0]; else ending=nextMoney(lines,i,2)[0]; }
      }
      if (deposits!=null && ending!=null) return {deposits,ending,confidence:94,evidence:'Wells Fargo online activity totals'};
    }
    if (lowText.includes('printed from chase for business')) {
      let deposits=0,hits=0,ending=null;
      for(let i=0;i<lines.length;i++){
        const low=lines[i].toLowerCase(), vals=moneyVals(lines[i]).map(Math.abs).filter(v=>!(v>=2020&&v<=2030));
        if ((low.includes('ach credit') || low.includes('wire credit') || low.includes('zelle credit') || low.includes('account transfer')) && vals.length>=2 && !/[—–-]\s*$/.test(lines[i])) { deposits+=vals[vals.length-2]; hits++; }
        if(low.includes('present balance')) ending=vals.length?vals[0]:prevMoney(lines,i,3)[0];
      }
      if(hits && ending!=null) return {deposits:Math.round(deposits*100)/100,ending,confidence:88,evidence:'Chase online posted-credit activity'};
    }
    return null;
  }
  function adapterSummaryBlock() {
    for (let i = 0; i < lines.length; i++) {
      const low = lines[i].toLowerCase();
      if (!/^(?:\d{1,2}[\/-]\d{1,2}[\/-]\d{2,4}\s+)?(?:beginning|starting|previous)\s+(?:statement\s+)?balance\b/.test(low)) continue;
      const beginningVals = moneyVals(lines[i]).map(Math.abs).filter(v => !(v >= 2020 && v <= 2030));
      if (!beginningVals.length) continue;
      const r = { beginning: beginningVals[0] }, dep = [], wd = [];
      let endAt = -1;
      for (let j = i + 1; j < Math.min(lines.length, i + 18); j++) {
        const l = lines[j].toLowerCase();
        const vals = moneyVals(lines[j]).map(Math.abs).filter(v => !(v >= 2020 && v <= 2030));
        if (!vals.length) continue;
        if (/^(?:\d{1,2}[\/-]\d{1,2}[\/-]\d{2,4}\s+)?(?:ending|current|new)\s+balance\b/.test(l)) { r.ending = vals[vals.length - 1]; endAt = j; break; }
        if (/^[+]?\s*(?:\d+\s+)?(?:credits|deposits|other deposits|card deposits|electronic deposits|other credits|deposits?\s*(?:&|and)\s*credits?|deposits?\s*(?:&|and)\s*additions|deposits?\s+and\s+other\s+credits|deposits?\(s\)\s+this\s+period|credits?\(s\)\s+this\s+period|income)\b/.test(l)) dep.push(vals[0]);
        if (/^(?:\d+\s+)?(?:withdrawals?|debits?\(s\)\s+this\s+period|checks paid|electronic payments|other withdrawals|card withdrawals|expenses)\b/.test(l)) wd.push(vals[vals.length - 1]);
      }
      if (endAt > 0 && dep.length) {
        r.deposits = dep.reduce((a,b)=>a+b,0); if (wd.length) r.withdrawals = wd.reduce((a,b)=>a+b,0);
        return { ...r, confidence: 98, evidence: 'Bounded account-summary block' };
      }
    }
    return null;
  }
  function adapterPnc() {
    if (!/\bpnc bank\b/i.test(text) || !/Balance Summary/i.test(text)) return null;
    const i = lines.findIndex(l => /^Balance Summary$/i.test(l));
    if (i >= 0) {
      for (let j = i + 1; j < Math.min(lines.length, i + 10); j++) {
        const vals = moneyVals(lines[j]).filter(v => !(Math.abs(v) >= 2020 && Math.abs(v) <= 2030));
        if (vals.length >= 4) return { beginning: vals[0], deposits: Math.abs(vals[1]), withdrawals: Math.abs(vals[2]), ending: vals[3], confidence: 100, evidence: 'PNC Balance Summary' };
      }
    }
    return null;
  }
  function adapterKeyPoint() {
    if (!text.includes('Account No.') || !text.includes('Deposits')) return null;
    let idx = -1;
    for (let i = 0; i < 60 && i < lines.length; i++) {
      if (lines[i].toLowerCase() === 'balance' && i > 0 && lines[i - 1].toLowerCase() === 'ending') { idx = i; break; }
    }
    if (idx >= 0) {
      const vals = [];
      for (let j = idx + 1; j < Math.min(lines.length, idx + 12); j++) {
        const v = moneyAbs(lines[j]);
        if (v != null) vals.push(v);
        if (vals.length >= 6) break;
      }
      if (vals.length >= 6) return { beginning: vals[0], deposits: vals[1], withdrawals: vals[3], ending: vals[5], confidence: 96, evidence: 'KeyPoint top summary' };
    }
    return null;
  }
  function adapterCommerce() {
    if (!text.includes('Account Summary Account #') || !text.includes('Deposits & Other Credits')) return null;
    for (let i = 0; i < lines.length; i++) {
      if (lines[i].startsWith('Beginning Balance on')) {
        const vals = [];
        for (let j = i + 1; j < Math.min(lines.length, i + 20); j++) {
          const v = moneyAbs(lines[j]);
          if (v != null) vals.push(v);
          if (vals.length >= 6) break;
        }
        let ending = null;
        for (let j = i + 1; j < Math.min(lines.length, i + 30); j++) {
          if (lines[j].startsWith('Ending Balance')) ending = labeledMoney(lines, j, 3);
        }
        if (vals.length >= 6 && ending != null) return { beginning: vals[0], deposits: vals[1], withdrawals: vals.slice(2, 6).reduce((a, b) => a + b, 0), ending, confidence: 95, evidence: 'Commerce Account Summary' };
      }
    }
    return null;
  }
  function adapterBluestone() {
    if (!lines.some(l => l.toUpperCase().includes('MICRO BUSINESS DRAFT'))) return null;
    for (let i = 0; i < lines.length; i++) {
      if (lines[i].toUpperCase().includes('MICRO BUSINESS DRAFT')) {
        const vals = [];
        for (let j = i + 1; j < Math.min(lines.length, i + 10); j++) {
          const v = moneyAbs(lines[j]);
          if (v != null) vals.push(v);
          if (vals.length >= 4) break;
        }
        if (vals.length >= 4) return { beginning: vals[0], withdrawals: vals[1], deposits: vals[2], ending: vals[3], confidence: 96, evidence: 'Bluestone MICRO BUSINESS DRAFT table' };
      }
    }
    return null;
  }
  function adapterTruist() {
    if (!text.includes('Account summary') || !text.includes('Your new balance')) return null;
    const r = {};
    for (let i = 0; i < lines.length; i++) {
      const low = lines[i].toLowerCase();
      if (low.startsWith('your previous balance') && r.beginning == null) r.beginning = labeledMoney(lines, i, 3);
      if (low.startsWith('deposits, credits and interest') && r.deposits == null) r.deposits = labeledMoney(lines, i, 3);
      if (low.startsWith('other withdrawals, debits') && r.withdrawals == null) r.withdrawals = labeledMoney(lines, i, 3);
      if (low.startsWith('your new balance') && r.ending == null) r.ending = labeledMoney(lines, i, 3);
    }
    return r.deposits != null && r.ending != null ? { ...r, confidence: 96, evidence: 'Truist Account summary' } : null;
  }
  function adapterLabelValue() {
    const terms = [
      ['beginning', /^(Beginning balance|Previous Statement Balance)/i],
      ['deposits', /^(Deposits\s*&\s*Credits|Deposits\/Credits|Deposits and other credits|Total Deposits and Other Credits|Additions|Total Additions)$/i],
      ['withdrawals', /^(Withdrawals|Withdrawals\/Debits|Withdrawals and other debits|Subtractions|Total Subtractions)$/i],
      ['ending', /^(Ending balance|Current Statement Balance|New Balance|Balance this statement)/i]
    ];
    const r = {};
    for (const [key, re] of terms) {
      for (let i = 0; i < lines.length; i++) {
        if (re.test(lines[i])) {
          const v = labeledMoney(lines, i, 3);
          if (v != null) { r[key] = v; break; }
        }
      }
    }
    return r.deposits != null && r.ending != null ? { ...r, confidence: 92, evidence: 'Label/value statement summary' } : null;
  }
  function adapterProsperity() {
    if (!text.includes('STATEMENT SUMMARY') || !text.includes('Deposits/Other Credits')) return null;
    const r = {};
    for (let i = 0; i < lines.length; i++) {
      const low = lines[i].toLowerCase();
      if (low === 'beginning balance' && r.beginning == null) r.beginning = prevMoney(lines, i, 7)[0];
      if (low === 'deposits/other credits' && r.deposits == null) {
        const vals = [];
        for (let j = i - 1; j > Math.max(-1, i - 10); j--) {
          const v = moneyAbs(lines[j]);
          if (v != null) vals.push(v);
          if (vals.length >= 3) break;
        }
        r.deposits = vals.length >= 2 ? vals[1] : (vals[0] || null);
      }
      if (low === 'ending balance' && r.ending == null) r.ending = prevMoney(lines, i, 8)[0];
    }
    return r.deposits != null && r.ending != null ? { ...r, confidence: 90, evidence: 'Prosperity STATEMENT SUMMARY' } : null;
  }
  function adapterGeneric() {
    const map = {
      beginning: ['beginning balance', 'opening balance', 'previous balance'],
      deposits: ['deposits & credits', 'deposits and credits', 'deposits and additions', 'deposits & other credits', 'deposits and other credits', 'deposits, credits and interest', 'deposits/other credits', 'total deposits', 'total credits', 'deposits/credits', 'additions', 'total additions'],
      withdrawals: ['withdrawals', 'withdrawals/debits', 'checks/other debits', 'total debits', 'subtractions', 'total subtractions'],
      ending: ['ending balance', 'closing balance', 'current statement balance', 'your new balance', 'new balance', 'balance this statement', 'ending/new balance']
    };
    const r = {};
    for (const key of Object.keys(map)) {
      for (let i = 0; i < lines.length; i++) {
        const low = lines[i].toLowerCase();
        if (map[key].some(term => low === term || low.startsWith(term))) {
          let v = labeledMoney(lines, i, 4);
          if (v == null) v = prevMoney(lines, i, 5)[0];
          if (v != null) { r[key] = v; break; }
        }
      }
    }
    return r.deposits != null && r.ending != null ? { ...r, confidence: 65, evidence: 'Generic summary' } : null;
  }
  function adapterOnlineTransactionHistory() {
    const lowText=String(text||'').toLowerCase();
    const looksOnline=/account history|search results|current balance|available balance/.test(lowText) && /\bdate\b/.test(lowText) && /\bamount\b/.test(lowText);
    if(!looksOnline)return null;
    let ending=null;
    for(let i=0;i<Math.min(lines.length,90);i++){
      const low=lines[i].toLowerCase(), vals=moneyVals(lines[i]);
      if(/^current balance\b/.test(low)&&vals.length){ending=Math.abs(vals[0]);break;}
      if(/^available balance\b/.test(low)&&vals.length&&ending==null)ending=Math.abs(vals[0]);
      if(/^balance\b/.test(low)&&!/(?:available|beginning|ending)/.test(low)&&vals.length&&ending==null)ending=Math.abs(vals[0]);
    }
    let deposits=0,withdrawals=0,hits=0;
    // Standard date-first transaction rows.
    for(let i=0;i<lines.length;i++){
      const line=lines[i];
      if(!/^(?:\d{1,2}[\/-]\d{1,2}[\/-]\d{2,4}|[A-Z][a-z]{2}\s+\d{1,2},\s+20\d{2})\b/.test(line))continue;
      const vals=moneyVals(line); if(!vals.length)continue;
      const amount=Number(vals[vals.length-1]); if(!Number.isFinite(amount))continue;
      if(amount>0){deposits+=amount;hits++;} else if(amount<0){withdrawals+=Math.abs(amount);hits++;}
    }
    // Nicolet: description+amount, followed by date+running balance.
    if(/nicolet national bank|nicoletbank\.com/.test(lowText)){
      deposits=0;withdrawals=0;hits=0;
      for(let i=0;i<lines.length-1;i++){
        const next=lines[i+1];
        if(!/^[A-Z][a-z]{2}\s+\d{1,2},\s+20\d{2}\b/.test(next))continue;
        const vals=moneyVals(lines[i]); if(!vals.length)continue;
        const amount=Number(vals[vals.length-1]); if(amount>0){deposits+=amount;hits++;} else if(amount<0){withdrawals+=Math.abs(amount);hits++;}
      }
    }
    if(hits&&ending!=null)return{deposits:Math.round(deposits*100)/100,withdrawals:Math.round(withdrawals*100)/100,ending,confidence:88,evidence:'Online account-history transaction totals'};
    return null;
  }
  function adapterCountedDepositSummary() {
    let deposits=null, ending=null, beginning=null, withdrawals=null;
    for (const line of lines.slice(0,120)) {
      let m=line.match(/^\$?\s*Starting Balance\s+\$?\s*([\d,]+(?:\.\d{1,2})?)/i); if(m) beginning=Number(m[1].replace(/,/g,''));
      m=line.match(/^\+?\s*\d+\s+Deposits(?:\/Credits)?\s+\$?\s*([\d,]+(?:\.\d{1,2})?)/i); if(m) deposits=Number(m[1].replace(/,/g,''));
      m=line.match(/^-\s*\d+\s+(?:Checks\s*&\s*Withdrawals|Withdrawals|Debits)\s+\$?\s*([\d,]+(?:\.\d{1,2})?)/i); if(m) withdrawals=Number(m[1].replace(/,/g,''));
      m=line.match(/^=\s*Ending Balance\s+\$?\s*([\d,]+(?:\.\d{1,2})?)/i); if(m) ending=Number(m[1].replace(/,/g,''));
    }
    return deposits!=null&&ending!=null?{beginning,deposits,withdrawals,ending,confidence:98,evidence:'Counted deposit statement summary'}:null;
  }
  function adapterFirstSecurityCompact() {
    const p=lines.findIndex(l=>/^PREVIOUS STATEMENT BALANCE AS OF/i.test(l));
    if(p<0||!lines.slice(p,p+12).some(l=>/^DEPOSITS AND OTHER CREDITS$/i.test(l)))return null;
    const vals=[];
    for(let i=p;i<Math.min(lines.length,p+24);i++){ const v=firstStatementMoney(lines[i]); if(v!=null) vals.push(v); }
    if(vals.length>=4)return{beginning:vals[0],deposits:Math.abs(vals[1]),withdrawals:Math.abs(vals[2]),ending:vals[3],confidence:98,evidence:'First Security compact statement summary'};
    return null;
  }
  function adapterNavyFederalSummary() {
    if(!/NAVY FEDERAL|NFCU|navyfederal\.org/i.test(text)||!/Previous Deposits\/ Withdrawals\/ Ending/i.test(text))return null;
    for(const line of lines.slice(0,70)){
      const vals=moneyVals(line).filter(v=>!(Math.abs(v)>=2020&&Math.abs(v)<=2030));
      if(/^\d{6,}\s+\$/.test(line)&&vals.length>=5)return{beginning:vals[0],deposits:Math.abs(vals[1]),withdrawals:Math.abs(vals[2]),ending:vals[3],confidence:98,evidence:'Navy Federal deposit account summary'};
    }
    return null;
  }
  function adapterUSBankCustomerDeposits() {
    if(!/U\.S\. Bank|US Bank/i.test(text))return null;
    let deposits=null,ending=null;
    for(const line of lines.slice(0,120)){
      let m=line.match(/Total Customer Deposits\s+\$?\s*([\d,]+(?:\.\d{1,2})?)/i); if(m)deposits=Number(m[1].replace(/,/g,''));
      m=line.match(/Ending Balance on .*?\$\s*([\d,]+(?:\.\d{1,2})?)/i); if(m)ending=Number(m[1].replace(/,/g,''));
    }
    return deposits!=null&&ending!=null?{deposits,ending,confidence:96,evidence:'U.S. Bank customer deposit summary'}:null;
  }
  function adapterBylineDailyActivity() {
    if(!/Byline Bank/i.test(text)||!/DAILY ACTIVITY/i.test(text)||!/Date Description Additions Subtractions Balance/i.test(text))return null;
    let beginning=null,ending=null,deposits=0,withdrawals=0,hits=0;
    for(const line of lines){
      if(!/^\d{2}-\d{2}\s+/.test(line))continue;
      const vals=moneyVals(line).filter(v=>!(Math.abs(v)>=2020&&Math.abs(v)<=2030));
      if(!vals.length)continue;
      if(/Beginning balance/i.test(line)){ beginning=vals[vals.length-1]; ending=beginning; continue; }
      if(vals.length>=2){ const amount=vals[vals.length-2], balance=vals[vals.length-1]; ending=balance; if(amount>0)deposits+=amount; else if(amount<0)withdrawals+=Math.abs(amount); hits++; }
    }
    return hits&&ending!=null?{beginning,deposits:Math.round(deposits*100)/100,withdrawals:Math.round(withdrawals*100)/100,ending,confidence:94,evidence:'Byline daily activity ledger'}:null;
  }
  function adapterFalconBankTransactions() {
    if(!/falconbank\.com|Falcon Bank/i.test(text)||!/Summary of Accounts/i.test(text))return null;
    let ending=null,deposits=0,hits=0;
    const h=lines.findIndex(l=>/Account Type Ending Balance/i.test(l));
    if(h>=0){ for(let i=h+1;i<Math.min(lines.length,h+5);i++){ const vals=moneyVals(lines[i]); if(vals.length){ending=vals[vals.length-1];break;} } }
    for(const line of lines){
      if(!/^\d{2}\/\d{2}\/\d{4}\s+/.test(line)||!/\b(?:Deposit|Credit)\b/i.test(line))continue;
      const vals=moneyVals(line).filter(v=>!(Math.abs(v)>=2020&&Math.abs(v)<=2030)); if(vals.length){deposits+=Math.abs(vals[vals.length-1]);hits++;}
    }
    return hits&&ending!=null?{deposits:Math.round(deposits*100)/100,ending,confidence:88,evidence:'Falcon Bank dated deposit transactions'}:null;
  }
  function adapterTransactionTotals() {
    if(/MEMBER ACCOUNT HISTORY/i.test(text)) return null;
    let deposits = 0, hits = 0, ending = null;
    for (let i = 0; i < lines.length; i++) {
      const l = lines[i], low = l.toLowerCase();
      const vals = moneyVals(l).map(Math.abs).filter(v => !(v >= 2020 && v <= 2030));
      const dated = /^(?:\d{1,2}[\/-]\d{1,2}(?:[\/-]\d{2,4})?|20\d{2}-\d{2}-\d{2})\s+/.test(low);
      if (dated && /\b(?:deposit|credit)\b/.test(low) && !/ending balance|balance forward/.test(low) && vals.length >= 2) {
        deposits += vals[vals.length - 2]; hits++;
      }
      if (/\bending balance\b/.test(low) && vals.length) ending = vals[vals.length - 1];
      else if (dated && vals.length >= 2) ending = vals[vals.length - 1];
    }
    if (hits && ending != null) return { deposits: Math.round(deposits * 100) / 100, ending, confidence: 78, evidence: 'Summed dated deposit/credit transactions' };
    return null;
  }
  for (const fn of [adapterExplicitStatementTotals, adapterPeriodCreditsSummary, adapterActivitySummary, adapterWellsOne, adapterComerica, adapterBmo, adapterHudsonValleyBusinessChecking, adapterSantander, adapterHuntington, adapterMt, adapterChase, adapterBankOfAmerica, adapterWellsFargo, adapterCapitalOne, adapterPnc, adapterStockman, adapterFrost, adapterEntChecking, adapterThreadBank, adapterWestTexasSummary, adapterInFirstEnding, adapterOnlineActivity, adapterSummaryBlock, adapterFourColumn, adapterKeyPoint, adapterCommerce, adapterBluestone, adapterTruist, adapterProsperity, adapterFirstSecurityCompact, adapterCountedDepositSummary, adapterNavyFederalSummary, adapterUSBankCustomerDeposits, adapterBylineDailyActivity, adapterFalconBankTransactions, adapterGeneric, adapterLabelValue, adapterOnlineTransactionHistory, adapterTransactionTotals]) {
    const result = fn();
    if (result && (result.deposits != null || result.ending != null)) {
      if (result.beginning != null && result.deposits != null && result.withdrawals != null && result.ending != null) {
        result.math_diff = Math.round((result.beginning + result.deposits - result.withdrawals - result.ending) * 100) / 100;
      }
      return result;
    }
  }
  return { confidence: 0, evidence: 'No summary found' };
}
function valueAfter(text, labels, maxLen = 140) {
  const lines = cleanLines(text);
  for (const line of lines) {
    const low = line.toLowerCase();
    for (const label of labels) {
      const idx = low.indexOf(label);
      if (idx >= 0) {
        const val = line.slice(idx + label.length).replace(/^[\s:#\-|]+/, '').trim();
        if (val.length > 1) return val.slice(0, maxLen);
      }
    }
  }
  for (let i = 0; i < lines.length - 1; i++) {
    const low = lines[i].toLowerCase();
    if (labels.some(label => low.includes(label))) return lines[i + 1].slice(0, maxLen);
  }
  return '';
}
function cleanCompany(value) {
  let v = cleanSpace(value).replace(/^(legal company name|legal business name|business name|company name|dba)\s*:?\s*/i, '');
  v = v.replace(/[^A-Za-z0-9&.,'\- /]/g, '').trim();
  return /[A-Za-z]{3}/.test(v) ? v.slice(0, 90) : '';
}
function companyFromFilename(filename) {
  const base = String(filename || '').split('/').pop().replace(/\.[a-z0-9]+$/i, '').replace(/use_this_app|application|statement|bank|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec|\d+/gi, ' ').replace(/[_\-]+/g, ' ');
  return cleanCompany(base);
}

function valueAfterFrom(lines, label, startIdx, endIdx) {
  const lab = String(label || '').toLowerCase();
  startIdx = Math.max(0, startIdx || 0);
  endIdx = Math.min(lines.length, endIdx == null ? lines.length : endIdx);
  for (let i = startIdx; i < endIdx; i++) {
    const line = String(lines[i] || '');
    const low = line.toLowerCase();
    if (low.startsWith(lab)) return { value: line.slice(label.length).replace(/^[\s:#\-|]+/, '').trim(), index: i };
    const idx = low.indexOf(lab);
    if (idx >= 0) return { value: line.slice(idx + label.length).replace(/^[\s:#\-|]+/, '').trim(), index: i };
  }
  return { value: '', index: -1 };
}
const FIELD_BOUNDARY = /\s{2,}(?=(?:City|State|Zip(?: Code)?|Full Name|First Name|Middle Name|Last Name|Date of Birth|DOB|SSN|Social Security|Ownership|Monthly Credit Card Processing|Home Address|Business Address|Business Telephone|Business Phone|Mobile|Cell|Email|Signature|Title)\b\s*:?[ \t]*)/i;
function boundedField(value) {
  return cleanSpace(String(value || '').split(FIELD_BOUNDARY)[0]).replace(/\s*:\s*$/, '').replace(/\s*[;|]\s*/g, ', ').replace(/(?:,\s*){2,}/g, ', ').replace(/\s+,/g, ',').trim();
}
function normalizeDOB(v) {
  v = boundedField(String(v || '').replace(/\s+0:00:00\b/i, ''));
  if (!v) return '';
  if (/\b[A-Za-z]{3,9},?\s+\d{1,2},?\s+\d{2}\b/.test(v) && !/\b(?:19|20)\d{2}\b/.test(v)) return '';
  let m = v.match(/\b((?:19|20)\d{2})[\/-](\d{1,2})[\/-](\d{1,2})\b/);
  if (m) return String(m[2]).padStart(2, '0') + '/' + String(m[3]).padStart(2, '0') + '/' + m[1].slice(-2);
  m = v.match(/\b(\d{1,2})[\/-](\d{1,2})[\/-](\d{2,4})\b/);
  if (m) {
    let y = Number(m[3]);
    if (y < 100) y += y >= 30 ? 1900 : 2000;
    return String(m[1]).padStart(2, '0') + '/' + String(m[2]).padStart(2, '0') + '/' + String(y).slice(-2);
  }
  const d = parseDate(v);
  if (d && d.getFullYear() >= 1900 && d.getFullYear() <= new Date().getFullYear()) return String(d.getMonth()+1).padStart(2,'0') + '/' + String(d.getDate()).padStart(2,'0') + '/' + String(d.getFullYear()).slice(-2);
  return ''; // incomplete or ambiguous DOB is safer left for review
}
function parseApplicationMoney(value) {
  const s = cleanSpace(value).replace(/^[\s:;=\-$]+/, '');
  const m = s.match(/\(?\$*\s*([0-9][0-9,]*(?:\.\d+)?)\s*([kKmM])?(?![A-Za-z])\)?/);
  if (!m) return null;
  let n = Number(m[1].replace(/,/g, ''));
  if (!Number.isFinite(n) || n <= 0) return null;
  if (/k/i.test(m[2] || '')) n *= 1000;
  if (/m/i.test(m[2] || '')) n *= 1000000;
  return n <= 50000000 ? n : null;
}
function extractApplicationRevenue(lines) {
  const monthlyLabel = /\b(?:average\s+)?(?:gross\s+)?(?:total\s+)?monthly\s+(?:business\s+)?(?:revenue|sales|deposits?)\b/i;
  const annualLabel = /\b(?:estimated\s+)?(?:average\s+)?(?:gross\s+)?(?:annual|yearly)\s+(?:business\s+)?(?:revenue|sales?|deposit\s+volume)\b/i;
  const valuesFrom = value => {
    const out=[], raw=String(value||''), re=/\(?\$?\s*([0-9][0-9,]*(?:\.\d+)?)\s*([kKmM])?(?![A-Za-z])\)?/g; let m;
    while((m=re.exec(raw))){
      const before=m.index?raw[m.index-1]:''; const after=raw[m.index+m[0].length]||'';
      if(before&&/[A-Za-z0-9]/.test(before))continue;
      if(after&&/[A-Za-z]/.test(after)&&!m[2])continue;
      let n=Number(m[1].replace(/,/g,'')); if(!Number.isFinite(n)||n<=0)continue;
      if(/k/i.test(m[2]||''))n*=1000; if(/m/i.test(m[2]||''))n*=1000000;
      if(n<=50000000&&!(n>=1900&&n<=2100))out.push(n);
    }
    return out;
  };
  const nextStandaloneValue = i => {
    const next=cleanSpace(lines[i+1]||''), vals=valuesFrom(next);
    if(!vals.length)return null;
    const letters=next.replace(/[kKmM]/g,'').match(/[A-Za-z]{3,}/g)||[];
    return next.length<=36 && !letters.length ? vals[0] : null;
  };
  // Funding amount + annual deposit volume often share headings and values.
  for(let i=0;i<lines.length;i++){
    const line=cleanSpace(lines[i]);
    if(annualLabel.test(line)&&/(?:desired|requested|funding)\s+(?:funding\s+)?amount/i.test(line)){
      const nextVals=valuesFrom(lines[i+1]||''), prevVals=valuesFrom(lines[i-1]||'');
      const vals=nextVals.length>=2?nextVals:prevVals;
      if(vals.length>=2)return {value:Math.round(vals[vals.length-1]/12),source:'application annual deposit volume divided by 12'};
    }
  }
  // Forms may print annual and monthly labels together and both values on the next row.
  for(let i=0;i<lines.length;i++){
    const line=cleanSpace(lines[i]);
    if(monthlyLabel.test(line)&&annualLabel.test(line)){
      const vals=valuesFrom(lines[i+1]||'');
      if(vals.length>=2)return {value:Math.round(vals[vals.length-1]),source:'application monthly revenue'};
    }
  }
  for(let i=0;i<lines.length;i++){
    const line=cleanSpace(lines[i]),match=line.match(monthlyLabel); if(!match)continue;
    const after=line.slice((match.index||0)+match[0].length); let value=parseApplicationMoney(after);
    if(value==null)value=nextStandaloneValue(i);
    if(value!=null)return {value:Math.round(value),source:'application monthly revenue'};
  }
  for(let i=0;i<lines.length;i++){
    const line=cleanSpace(lines[i]),match=line.match(annualLabel); if(!match)continue;
    const after=line.slice((match.index||0)+match[0].length); let value=parseApplicationMoney(after);
    if(value==null)value=nextStandaloneValue(i);
    if(value==null){
      const next=cleanSpace(lines[i+1]||''), vals=valuesFrom(next);
      // Some applications place the annual value first, followed by start-date/use-of-funds text.
      if(vals.length && /^\s*\$?\s*[0-9]/.test(next) && vals[0]>=10000) value=vals[0];
    }
    if(value!=null)return {value:Math.round(value/12),source:'application annual revenue divided by 12'};
  }
  return {value:null,source:'application revenue not found'};
}
function cleanAddressPart(value) {
  let v=cleanSpace(value)
    .replace(/\b(?:Business Address|Address|City|State|Zip(?: Code)?)\s*:\s*/gi,' ')
    .replace(/\b(?:No P\.?O\.? Boxes|We accept|Write\s*:|Mail(?:ing)? Address)\b\s*[:;,-]?\s*/gi,' ')
    .replace(/[;|]+/g,', ')
    .replace(/\s*,\s*/g,', ')
    .replace(/(?:,\s*){2,}/g,', ')
    .replace(/^\s*[,()\-]+\s*/,'')
    .replace(/\s+,/g,',')
    .replace(/^,|,$/g,'')
    .trim();
  const street=v.match(/(?:^|\s)(\d{1,6}\s+[A-Za-z0-9][A-Za-z0-9 .#'\-]{2,})/);
  if(street&&street.index>0){
    const prefix=v.slice(0,street.index);
    if(!/[A-Za-z]/.test(prefix)||/retail|wholesale|restaurant|lodging|service|other|rented|leased|mortgaged|corporation|partnership/i.test(prefix))v=street[1].trim();
  }
  return v.replace(/(?:,\s*){2,}/g,', ').replace(/^,|,$/g,'').trim();
}
function normalizeDateField(value) {
  const raw = boundedField(value);
  if (!raw) return '';
  const d = parseDate(raw);
  if (d && !Number.isNaN(d.getTime())) return String(d.getMonth()+1).padStart(2,'0') + '/' + String(d.getDate()).padStart(2,'0') + '/' + d.getFullYear();
  // Preserve month/year when the source only supplies month/year. Never invent a day.
  let m=cleanSpace(raw).match(/\b(0?[1-9]|1[0-2])[\/-](\d{2}|\d{4})\b/);
  if(m){let y=Number(m[2]);if(y<100)y+=y>=30?1900:2000;return String(Number(m[1])).padStart(2,'0')+'/'+y;}
  m=cleanSpace(raw).match(/\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)[\s,\/-]+(19\d{2}|20\d{2})\b/i);
  if(m){const mons=['jan','feb','mar','apr','may','jun','jul','aug','sep','oct','nov','dec'];const mon=mons.indexOf(m[1].slice(0,3).toLowerCase())+1;return String(mon).padStart(2,'0')+'/'+m[2];}
  return '';
}
function extractApplicationStartDate(lines){
  const labels=['Business Start Date','Start Date','Date Business Started','Business start date under','Date/Year Started','Date Year Started','Date Started','Business Established Date','Established Date'];
  for(const label of labels){
    const found=valueAfterFrom(lines,label,0); if(found.index<0)continue;
    let v=normalizeDateField(found.value); if(v)return v;
    for(let j=found.index+1;j<Math.min(lines.length,found.index+4);j++){v=normalizeDateField(lines[j]);if(v)return v;}
  }
  // Some forms split establishment month and year into two columns.
  for(let i=0;i<lines.length;i++){
    if(/\bEst\.?\s*Month\b.*\bEst\.?\s*Year\b/i.test(lines[i])){
      for(let j=i+1;j<Math.min(lines.length,i+4);j++){
        const line=cleanSpace(lines[j]);
        let m=line.match(/\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\b[\s|,]+(19\d{2}|20\d{2})\b/i);
        if(m){const mons=['jan','feb','mar','apr','may','jun','jul','aug','sep','oct','nov','dec'];const mon=mons.indexOf(m[1].slice(0,3).toLowerCase())+1;return String(mon).padStart(2,'0')+'/'+m[2];}
        m=line.match(/\b(0?[1-9]|1[0-2])\b[\s|,]+(19\d{2}|20\d{2})\b/);if(m)return String(Number(m[1])).padStart(2,'0')+'/'+m[2];
      }
    }
  }
  return '';
}
function companyFromFolderSource(src) {
  let folder = folderOf(src);
  if (!folder) return '';
  folder = cleanSpace(folder.replace(/[_]+/g, ' '))
    .replace(/\s+(?:0?[1-9]|1[0-2])[_\s.-]+(?:0?[1-9]|[12]\d|3[01])[_\s.-]+20\d{2}\s*$/i, '')
    .replace(/^replacements?\s*/i, '')
    .trim();
  return cleanCompany(folder);
}
function normalizeCompanyKey(value) {
  return cleanSpace(value).toLowerCase().replace(/&/g,' and ')
    .replace(/[’']s\b/g,'s')
    .replace(/\bdba\b.*$/,' ')
    .replace(/\b(incorporated|inc|llc|ltd|limited|corp|corporation|co|company|pllc|pc|lp|partnership)\b/g,' ')
    .replace(/[^a-z0-9]+/g,' ').replace(/\s+/g,' ').trim();
}
function isGenericApplicationCompany(value) {
  const n = normalizeCompanyKey(value);
  return !n || /^(?:app|application|document|merchant|merchant application|pre qualification form|merchant pre qualification form)$/.test(n);
}
function cleanApplicationCompanyValue(value) {
  return cleanCompany(cleanSpace(value)
    .replace(/\s+(?:Requested Amount|Amount Requested|DBA|Doing Business As|Federal EIN|Federal Tax ID|Tax ID|EIN|State of Incorporation|Business Start Date|Business Phone|Phone)\b.*$/i,' ')
    .replace(/\s+(?:\+?1[\s.-]?)?\(?[2-9]\d{2}\)?[\s.-]?[2-9]\d{2}[\s.-]?\d{4}\s*$/,' ')
    .trim());
}
function applicationCompanyFromLines(lines, src) {
  const labels = ['Legal Company Name','Legal Business Name','Business Legal Name','Company Name','Business Name','Merchant Legal Name','Merchant Name','Bus. Name'];
  let parsed = '';
  for (const label of labels) {
    const found = valueAfterFrom(lines, label, 0);
    if (found.index < 0) continue;
    const raw = boundedField(found.value);
    const cleaned = cleanApplicationCompanyValue(raw.replace(/\s+(?:DBA|Doing Business As|Business Address|Mobile Number|Business Phone|State of Incorporation)\b\s*:?.*$/i, ''));
    if (cleaned && !isGenericApplicationCompany(cleaned)) { parsed = cleaned; break; }
  }
  const folderCompany = companyFromFolderSource(src);
  if (!parsed) return folderCompany || companyFromFilename(src);
  if (folderCompany) {
    const a = normalizeCompanyKey(parsed), b = normalizeCompanyKey(folderCompany);
    if (!a || (a !== b && !a.includes(b) && !b.includes(a))) return folderCompany;
    const legalSuffix=/\b(?:LLC|INC\.?|CORP(?:ORATION)?|LTD\.?|LIMITED PARTNERSHIP|LP|PLLC|PC)\b/i;
    if(a===b && legalSuffix.test(folderCompany) && !legalSuffix.test(parsed) && !/\bDBA\b/i.test(folderCompany)) return folderCompany;
  }
  return parsed;
}
function cleanPersonName(value) {
  let v = cleanSpace(String(value || ''))
    .replace(/^for\s+owner\s+/i, '').replace(/^owner\s+/i, '')
    .replace(/\s+Name\s+Printed\s*:?.*$/i, '').replace(/\s+Full\s*$/i, '')
    .replace(/\s+(?:Name|Title|Ownership|Percent|%|SSN|Social Security|DOB|Date of Birth|Mobile|Cell|Phone|Email|IP Address|Email Address|Signature Adopted At|Package Signed At)\s*:?\s*$/i, '')
    .replace(/\s+(?:Title|Ownership|Percent|%|SSN|Social Security|DOB|Date of Birth|Mobile|Cell|Phone|Email|IP Address|Email Address|Signature Adopted At|Package Signed At)\b.*$/i, '')
    .replace(/[^A-Za-z'\- ]/g, ' ').replace(/\s+/g, ' ').trim();
  if (!v || v.length < 3 || v.length > 70) return '';
  if (/\b(?:print name|first name|last name|full name|owner name|signature|title|fico|ssn|social security|email|phone|mobile|ownership|name title|street address|home address|business address)\b/i.test(v)) return '';
  const parts = v.split(/\s+/).filter(Boolean);
  return parts.length >= 2 && parts.length <= 5 ? v : '';
}
function extractApplicationOwners(lines) {
  const owners=[];
  const add=v=>{const c=cleanPersonName(v); if(c && !owners.some(x=>x.toLowerCase()===c.toLowerCase())) owners.push(c);};
  const titles='president|ceo|chief executive officer|owner|member|manager|partner|vice president|vp|treasurer|secretary|director';
  const stripTitle=v=>cleanSpace(String(v||'').replace(/\s+Print(?:ed)?\s*Name.*$/i,' ').replace(new RegExp('\\s+(?:'+titles+')(?:\\s+.*)?$','i'),' '));

  // Strong label/value layouts first.
  for(let i=0;i<lines.length;i++){
    const line=String(lines[i]||'');
    if(/^\s*Name\s+Title\s*$/i.test(line) && lines[i+1]) add(stripTitle(lines[i+1]));
    if(/\bName\s+Title\s+Ownership\s*%/i.test(line) && lines[i+1]) add(stripTitle(lines[i+1].replace(/\s+\d{1,3}(?:\.\d+)?\s*%?.*$/,'')));
    if(/\bFirst Name\s*:\s*\s*Last Name\s*:/i.test(line) && lines[i+1]) {
      const m=String(lines[i+1]).match(/^\s*([A-Za-z'\-]+)\s+([A-Za-z'\-]+)\b/); if(m)add(m[1]+' '+m[2]);
    }
    let m=line.match(/\bFull Name\s*:\s*([A-Za-z][A-Za-z'\-]+(?:\s+[A-Za-z][A-Za-z'\-]+){1,3})\b/i); if(m)add(m[1]);
    m=line.match(/\bOwner Name\s*:?\s*([A-Za-z][A-Za-z'\-]+(?:\s+[A-Za-z][A-Za-z'\-]+){1,3})\b/i); if(m)add(m[1]);
    m=line.match(/\bFull Legal Name\s+([A-Za-z][A-Za-z'\-]+(?:\s+[A-Za-z][A-Za-z'\-]+){1,3})\b/i); if(m)add(m[1]);
    m=line.match(/\bYour Full Name\s*:?\s*([A-Za-z][A-Za-z'\-]+(?:\s+[A-Za-z][A-Za-z'\-]+){1,3})\b/i); if(m)add(m[1]);
    if(!/\b(?:IP Address|Signature Adopted At|Package Signed At|Envelope ID|Certificate Of Completion)\b/i.test(line)){m=line.match(/^\s*name\s*:?[ \t]+([A-Z][A-Za-z'\-]+(?:[ \t]+[A-Z][A-Za-z'\-]+){1,3})\b/i);if(m)add(m[1]);}
    if(/^\s*Name\s*:\s*$/i.test(line)&&lines[i+1])add(stripTitle(lines[i+1]));
    m=line.match(/Owner\s*#?\s*1\s*Name\s*\(Print\)\s*:?\s*([A-Za-z][A-Za-z'\-]+(?:\s+[A-Za-z][A-Za-z'\-]+){1,3})/i); if(m)add(m[1]);
  }
  const labels=['Owner 1 Full Name','Full Name -Owner #1','Full Legal Name','Primary Owner Name','Owner Name','Your Full Name','Full Name','Name Printed','Printed Name','Print Name'];
  for(const label of labels){
    const found=valueAfterFrom(lines,label,0);
    if(found.index>=0 && !/_{3,}/.test(found.value)) add(stripTitle(boundedField(found.value)));
  }
  // First/Last header + next value row, common two-column applications.
  for(let i=0;i<lines.length;i++){
    const line=String(lines[i]||'');
    if(/First Name\s*:\s+Last Name\s*:/i.test(line) && lines[i+1]){
      const m=String(lines[i+1]).match(/^\s*([A-Za-z'\-]+)\s+([A-Za-z'\-]+)\b/); if(m)add(m[1]+' '+m[2]);
    }
  }
  if(!owners.length){
    const first=boundedField(valueAfterFrom(lines,'First Name',0).value).replace(/[^A-Za-z'\- ]/g,'').trim();
    const last=boundedField(valueAfterFrom(lines,'Last Name',0).value).replace(/[^A-Za-z'\- ]/g,'').trim();
    add(first+' '+last);
  }
  const cleanedOwners = owners.map(v=>cleanSpace(v).replace(/\s+Name\s+Printed\s*$/i,'').replace(/\s+Full\s*$/i,'')).filter(v=>!/(?:fico|name\s+fico|title|signature)/i.test(v));
  return cleanedOwners.filter((v,i,a)=>a.findIndex(x=>x.toLowerCase()===v.toLowerCase())===i);
}
function validContactEmail(value){
  const e=String(value||'').trim().toLowerCase();
  if(!/^[a-z0-9._%+\-]+@[a-z0-9.\-]+\.[a-z]{2,}$/.test(e))return'';
  const local=e.split('@')[0];
  if(/^(?:na|n\.?a|none|noemail|no-email|test|unknown)$/i.test(local))return'';
  return e;
}
function formatPhoneNumber(value){ const d=digits(value).slice(-10); return d.length===10?'('+d.slice(0,3)+') '+d.slice(3,6)+'-'+d.slice(6):''; }
function extractApplicationPhones(lines, joined){
  const phoneRe=/(?<!\d)(?:\+?1[\s.\-]?)?\(?([2-9]\d{2})\)?[\s.\-]?([2-9]\d{2})[\s.\-]?(\d{4})(?!\d)/g;
  const mobile=[],landline=[],other=[],seen=new Set();
  const add=(arr,v)=>{const f=formatPhoneNumber(v);if(f&&!seen.has(f)){seen.add(f);arr.push(f);}};
  let section='',sectionBudget=0;
  for(let i=0;i<lines.length;i++){
    const line=String(lines[i]||''),low=line.toLowerCase();
    if(/^\s*(?:mobile|mobile numbers?|cell|cell phones?)\s*:?\s*$/i.test(line)){section='mobile';sectionBudget=6;continue;}
    if(/^\s*(?:landline|land line|business phone|business telephone|office phone|home phone|residential)\s*:?\s*$/i.test(line)){section='landline';sectionBudget=6;continue;}
    if(/^\s*(?:email|e-mail|address|business address|home address|references?|funding|authorization)\b/i.test(line)){section='';sectionBudget=0;}
    let vals=[...(line.match(phoneRe)||[])];
    if(!vals.length&&/(?:mobile|cell(?:ular)?|landline|business\s+(?:telephone|phone)|office\s+(?:telephone|phone)|home\s+phone|residential)/i.test(line))vals=[...((lines[i+1]||'').match(phoneRe)||[])];
    if(vals.length){
      if(/\b(?:mobile|cell(?:ular)?)\b/i.test(low)||section==='mobile')vals.forEach(v=>add(mobile,v));
      else if(/\b(?:landline|business\s+(?:telephone|phone)|office\s+(?:telephone|phone)|home\s+phone|residential)\b/i.test(low)||section==='landline')vals.forEach(v=>add(landline,v));
      if(sectionBudget>0)sectionBudget--;
    }else if(sectionBudget>0&&--sectionBudget<=0)section='';
  }
  // Unlabeled application numbers are still retained, but only when a complete number exists on one physical text line.
  for(const line of lines){for(const v of(String(line||'').match(phoneRe)||[])){const f=formatPhoneNumber(v);if(f&&!seen.has(f)){seen.add(f);other.push(f);}}}
  return{mobile,landline,other,all:[...mobile,...landline,...other]};
}
function extractApplicationContacts(lines){
  const contacts=[];const phoneRe=/(?<!\d)(?:\+?1[\s.\-]?)?\(?[2-9]\d{2}\)?[\s.\-]?[2-9]\d{2}[\s.\-]?\d{4}(?!\d)/g;const emailRe=/[a-z0-9._%+\-]+@[a-z0-9.\-]+\.[a-z]{2,}/gi;
  const add=(name,start,end)=>{name=cleanPersonName(name);if(!name)return;let window=lines.slice(start,Math.min(lines.length,end));const nextOwner=window.findIndex((line,index)=>index>0&&/\b(?:Owner Name|Full Name|First Name\s*:\s*Last Name)\b/i.test(String(line)));if(nextOwner>=0)window=window.slice(0,nextOwner);const phones=[...new Set(window.flatMap(line=>(String(line).match(phoneRe)||[]).map(formatPhoneNumber)).filter(Boolean))];const emails=[...new Set(window.flatMap(line=>String(line).match(emailRe)||[]).map(v=>v.toLowerCase()))];const existing=contacts.find(c=>c.name.toLowerCase()===name.toLowerCase());if(existing){existing.phones=[...new Set([...existing.phones,...phones])];existing.emails=[...new Set([...existing.emails,...emails])];}else contacts.push({name,phones,emails});};
  for(let i=0;i<lines.length;i++){
    const line=String(lines[i]||'');
    if(/First Name\s*:\s+Last Name\s*:/i.test(line)&&lines[i+1]){const m=String(lines[i+1]).match(/^\s*([A-Za-z'\-]+)\s+([A-Za-z'\-]+)\b/);if(m)add(m[1]+' '+m[2],i+1,i+11);}
    let m=line.match(/\bFull Name\s*:\s*([A-Za-z][A-Za-z'\-]+(?:\s+[A-Za-z][A-Za-z'\-]+){1,3})\b/i);if(m)add(m[1],i,i+9);
    m=line.match(/\bOwner Name\s*:?\s*([A-Za-z][A-Za-z'\-]+(?:\s+[A-Za-z][A-Za-z'\-]+){1,3})\b/i);if(m)add(m[1],i,i+9);
  }
  return contacts;
}
function applicationContactLines(lines){
  const cut=lines.findIndex((line,i)=>i>4&&/\b(?:certificate of completion|completion certificate|sender information|envelope summary|package details|document history|audit trail|audit report)\b/i.test(String(line||'')));
  return cut>0?lines.slice(0,cut):lines;
}
function applicationAddressFromLines(lines){
  const stateMap={alabama:'AL',alaska:'AK',arizona:'AZ',arkansas:'AR',california:'CA',colorado:'CO',connecticut:'CT',delaware:'DE',florida:'FL',georgia:'GA',hawaii:'HI',idaho:'ID',illinois:'IL',indiana:'IN',iowa:'IA',kansas:'KS',kentucky:'KY',louisiana:'LA',maine:'ME',maryland:'MD',massachusetts:'MA',michigan:'MI',minnesota:'MN',mississippi:'MS',missouri:'MO',montana:'MT',nebraska:'NE',nevada:'NV','new hampshire':'NH','new jersey':'NJ','new mexico':'NM','new york':'NY','north carolina':'NC','north dakota':'ND',ohio:'OH',oklahoma:'OK',oregon:'OR',pennsylvania:'PA','rhode island':'RI','south carolina':'SC','south dakota':'SD',tennessee:'TN',texas:'TX',utah:'UT',vermont:'VT',virginia:'VA',washington:'WA','west virginia':'WV',wisconsin:'WI',wyoming:'WY'};
  const normState=v=>{v=cleanSpace(v).replace(/[^A-Za-z ]/g,'').trim();if(!v)return'';if(/^[A-Za-z]{2}$/.test(v))return v.toUpperCase();return stateMap[v.toLowerCase()]||'';};
  const fullStates=Object.keys(stateMap).sort((a,b)=>b.length-a.length).map(x=>x.replace(/ /g,'\\s+')).join('|');
  const roadSrc='(?:street|st|road|rd|avenue|ave|drive|dr|court|ct|boulevard|blvd|parkway|pkwy|highway|hwy|lane|ln|way|place|pl|trail|trl|circle|cir|terrace|ter|route|turnpike|tpke|m\\s*\\d{1,3}-\\d{1,3})';
  const roadRe=new RegExp('\\b'+roadSrc+'\\b','i');
  const bad=v=>/@|\b(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|january|february|march|april|may|june|july|august|september|october|november|december)\b|\b(?:email|phone|ssn|social security|date of birth|dob|ein|tax id|signature|credit score)\b/i.test(String(v||''));
  const cleanStreet=v=>cleanAddressPart(String(v||''))
    .replace(/,?\s*State\s+of\s+[A-Za-z]{2,20}\s*$/i,'')
    .replace(/\s+(?:I|l|\|)\s*$/,'').replace(/\s*,\s*$/,'').trim();
  const validStreet=v=>{v=cleanStreet(v);return (/^\d{1,6}\b/.test(v)||/^P\.?\s*O\.?\s+Box\s+\d+/i.test(v))&&/[A-Za-z]{2}/.test(v)&&!bad(v);};
  const splitStreetCity=prefix=>{
    prefix=cleanSpace(prefix).replace(/^x\s+/i,'');
    const re=new RegExp('\\b'+roadSrc+'\\b','ig');let m,last=null;while((m=re.exec(prefix)))last=m;if(!last)return null;
    let end=last.index+last[0].length;
    const tail=prefix.slice(end),unit=tail.match(/^\s+(?:(?:apt|apartment|suite|ste|unit|#)\s*[A-Za-z0-9-]+)\b/i);if(unit)end+=unit[0].length;
    const street=cleanStreet(prefix.slice(0,end)),city=cleanSpace(prefix.slice(end).replace(/^[,;\s]+/,''));
    return validStreet(street)&&city?{street,city}:null;
  };
  const parseFull=v=>{
    v=cleanSpace(v).replace(/,?\s*(?:USA|United States)\s*$/i,'');if(!v||bad(v))return null;
    let m=v.match(/^(\d{1,6}\s+.+?),\s*([A-Za-z .'-]+),\s*([A-Za-z]{2})\s*,?\s*(\d{5}(?:-\d{4})?)$/i);
    if(m)return{street:cleanStreet(m[1]),city:cleanSpace(m[2]),state:m[3].toUpperCase(),zip:m[4]};
    m=v.match(new RegExp("^(\\d{1,6}\\s+.+?),\\s*([A-Za-z .'-]+),\\s*("+fullStates+")\\s*,?\\s*(\\d{5}(?:-\\d{4})?)$",'i'));
    if(m)return{street:cleanStreet(m[1]),city:cleanSpace(m[2]),state:normState(m[3]),zip:m[4]};
    m=v.match(/^(.*?)\s+([A-Za-z]{2})\s+(\d{5}(?:-\d{4})?)$/i);
    if(m){const sc=splitStreetCity(m[1]);if(sc)return{...sc,state:m[2].toUpperCase(),zip:m[3]};}
    m=v.match(new RegExp('^(.*?)\\s+('+fullStates+')\\s+(\\d{5}(?:-\\d{4})?)$','i'));
    if(m){const sc=splitStreetCity(m[1]);if(sc)return{...sc,state:normState(m[2]),zip:m[3]};}
    m=v.match(new RegExp("^(\\d{1,6}\\s+.*?)\\s+("+fullStates+")\\s+([A-Za-z .'-]+)\\s+(\\d{5}(?:-\\d{4})?)$",'i'));
    if(m&&validStreet(m[1]))return{street:cleanStreet(m[1]),city:cleanSpace(m[3]),state:normState(m[2]),zip:m[4]};
    m=v.match(/^(.*?)\s+([A-Za-z]{2})$/i);
    if(m){const sc=splitStreetCity(m[1]);if(sc)return{...sc,state:m[2].toUpperCase(),zip:''};}
    return null;
  };
  const parseLocality=v=>{
    v=cleanSpace(v).replace(/^[|,;\s]+/,'').replace(/[,;\s]+$/,'');
    let m=v.match(/^([A-Za-z .'-]+),?\s+([A-Za-z]{2})\s*,?\s+(\d{5}(?:-\d{4})?)(?:\s+.*)?$/i);
    if(m)return{city:cleanSpace(m[1]).replace(/^(?:LLC|INC\.?|CORP(?:ORATION)?|LTD\.?)\s+/i,''),state:m[2].toUpperCase(),zip:m[3]};
    m=v.match(new RegExp("^([A-Za-z .'-]+),?\\s+("+fullStates+")\\s*,?\\s+(\\d{5}(?:-\\d{4})?)(?:\\s+.*)?$",'i'));
    if(m)return{city:cleanSpace(m[1]).replace(/^(?:LLC|INC\.?|CORP(?:ORATION)?|LTD\.?)\s+/i,''),state:normState(m[2]),zip:m[3]};
    return null;
  };
  // High-confidence aligned business-address layouts. Prefer these before any home-address candidate.
  for(let i=0;i<lines.length;i++){
    const raw=String(lines[i]||'');
    let m=raw.match(/\b(?:Business Address|Business Street Address)\b\s*:?\s{2,}(\d{1,6}.+)$/i);
    if(m){
      let street=cleanStreet(m[1]);
      for(let j=i+1;j<Math.min(lines.length,i+6);j++){
        const v=String(lines[j]||'').trim();if(!v)continue;
        if(j===i+1&&/^[A-Za-z0-9#-]{1,8}$/i.test(cleanSpace(v))&&!parseLocality(v)){street=cleanSpace(street+' '+v);continue;}
        let loc=parseLocality(v);
        if(!loc){for(const piece of v.split(/\s{2,}/).map(cleanSpace).filter(Boolean)){loc=parseLocality(piece);if(loc)break;}}
        if(loc){street=street.replace(new RegExp('\\s*,?\\s*'+loc.state+'\\s*$','i'),'');const locality=loc.city+', '+loc.state+(loc.zip?' '+loc.zip:'');return [cleanStreet(street),locality].join(', ');}
      }
    }
    m=raw.match(/^\s*Business Street Address\s*:\s*(\d{1,6}.+)$/i);
    if(m){
      const street=cleanStreet(m[1]);let city='',state='',zip='';
      for(let j=i+1;j<Math.min(lines.length,i+8);j++){
        const v=cleanSpace(lines[j]);let q=v.match(/^Business City\s*:\s*(.+)$/i);if(q)city=cleanSpace(q[1]);
        q=v.match(/^Business State\s*:\s*(.+)$/i);if(q)state=normState(q[1]);
        q=v.match(/^Business Zip(?:\s*code)?\s*:\s*(\d{5}(?:-\d{4})?)/i);if(q)zip=q[1];
      }
      if(street&&city&&state)return street+', '+city+', '+state+(zip?' '+zip:'');
    }
  }
  const candidates=[];
  const add=(c,idx,kind='business',source='label')=>{
    if(!c?.street)return;c={...c,street:cleanStreet(c.street),city:cleanSpace(c.city||''),state:normState(c.state||'')||String(c.state||'').toUpperCase(),zip:(String(c.zip||'').match(/\d{5}(?:-\d{4})?/)||[])[0]||''};
    if(!validStreet(c.street))return;
    let score=(kind==='business'?4:0)+(source==='label'?3:0)+(c.city?3:0)+(c.state?3:0)+(c.zip?5:0)+(roadRe.test(c.street)?2:0)+Math.min(c.street.length,80)/300;
    if(/\b(?:N|S|E|W|NE|NW|SE|SW)\b/.test(c.street))score+=.4;
    candidates.push({...c,idx,kind,source,score});
  };
  const labelRe=/\b(?:Business Physical Street Address|Business Street Address|Business Address|Physical Address(?:\s*\(No P\.O\. Boxes\))?|Bus\. Address|Home Address(?:\s*-Owner\s*#?\d+)?)\b/i;
  for(let i=0;i<lines.length;i++){
    const raw=String(lines[i]||''),lm=raw.match(labelRe);if(!lm)continue;
    const kind=/home address/i.test(lm[0])?'home':'business';
    let after=raw.slice((lm.index||0)+lm[0].length).replace(/^[\s:#|;\-]+/,'').trim();
    // Address and City/State/ZIP are explicit labels on one line.
    let m=cleanSpace(after).match(/^(.*?)\s+City\s*[:;]?\s*([A-Za-z .'-]+?)\s+State\s*[:;*™]?\s*([A-Za-z]{2,20})\s+(?:Zip(?:\s*Code)?|ip)\s*[:;]?\s*(\d{5}(?:-\d{4})?)/i);
    if(m){add({street:m[1],city:m[2],state:m[3],zip:m[4]},i,kind);continue;}
    // A label row can contain field headings rather than values; the following row then has 4 aligned columns.
    if(/\bCity\b.*\bState\b.*\bZip/i.test(after)||!validStreet(after)){
      for(let j=i+1;j<Math.min(lines.length,i+5);j++){
        const v=String(lines[j]||'').trim();if(!v)continue;
        const cols=v.split(/\s{2,}/).map(cleanSpace).filter(Boolean);
        if(cols.length>=4&&validStreet(cols[0])&&normState(cols[2])&&/^\d{5}/.test(cols[3])){add({street:cols[0],city:cols[1],state:cols[2],zip:cols[3]},j,kind);break;}
        const full=parseFull(v);if(full){add(full,j,kind);break;}
        if(validStreet(v)){after=v;i=i;break;}
      }
    }
    // Extract a street value embedded after the label, preserving column spacing when present.
    if(!validStreet(after)){
      const pieces=after.split(/\s{2,}/).map(cleanSpace).filter(Boolean);after=pieces.find(validStreet)||'';
    }
    let street=cleanStreet(after);if(!validStreet(street))continue;
    let city='',state='',zip='';
    // Remove a state fragment mistakenly printed at the end of the street if next row supplies locality.
    for(let j=i+1;j<Math.min(lines.length,i+5);j++){
      const v=String(lines[j]||'').trim();if(!v)continue;
      let loc=parseLocality(v);
      if(!loc){const pieces=v.split(/\s{2,}/).map(cleanSpace).filter(Boolean);for(const piece of pieces){loc=parseLocality(piece);if(loc)break;}}
      if(loc){city=loc.city;state=loc.state;zip=loc.zip;street=street.replace(new RegExp('\\s*,?\\s*'+state+'\\s*$','i'),'');break;}
      if(j===i+1&&/^(?:apt\s*)?[A-Za-z0-9#-]{1,8}$/i.test(cleanSpace(v))){street=cleanSpace(street+' '+v);continue;}
    }
    const direct=parseFull(street);if(direct)add(direct,i,kind);else add({street,city,state,zip},i,kind);
  }
  // Fallback: full standalone address lines not adjacent to a recognized label. Keep low priority.
  for(let i=0;i<lines.length;i++){const f=parseFull(lines[i]);if(f)add(f,i,'business','fallback');}
  if(!candidates.length)return'';
  // Merge matching duplicate copies to preserve a direction/unit and obtain missing locality/ZIP.
  const normStreet=v=>cleanStreet(v).toLowerCase().replace(/[^a-z0-9]+/g,' ').trim();
  for(const a of candidates)for(const b of candidates){if(a===b)continue;const na=(a.street.match(/^\d+/)||[])[0],nb=(b.street.match(/^\d+/)||[])[0];if(!na||na!==nb)continue;const ka=normStreet(a.street),kb=normStreet(b.street);if(ka===kb||ka.includes(kb)||kb.includes(ka)){if(!a.city&&b.city)a.city=b.city;if(!a.state&&b.state)a.state=b.state;if(!a.zip&&b.zip)a.zip=b.zip;}}
  candidates.forEach(c=>{c.score+=(c.city?3:0)+(c.state?3:0)+(c.zip?5:0);});
  candidates.sort((a,b)=>b.score-a.score||b.street.length-a.street.length||a.idx-b.idx);
  const b=candidates[0],locality=[b.city,b.state].filter(Boolean).join(', ')+(b.zip?' '+b.zip:'');
  return [cleanStreet(b.street),locality].filter(Boolean).join(', ').replace(/(?:,\s*){2,}/g,', ').trim();
}
function formatPhoneGroups(app){
  const mobile=[...new Set(app.mobile_phones||[])], land=[...new Set(app.landline_phones||[])].filter(v=>!mobile.includes(v));
  const other=[...new Set(app.other_phones||app.phones||[])].filter(v=>!mobile.includes(v)&&!land.includes(v));
  const parts=[]; if(mobile.length)parts.push('Mobile: '+mobile.join(' • ')); if(land.length)parts.push('Landline: '+land.join(' • ')); if(other.length)parts.push(other.join(' • '));
  return parts.join('  |  ');
}

function nearbyLabeledValue(lines,labels,maxAhead=3){
  for(const label of labels){
    const found=valueAfterFrom(lines,label,0);if(found.index<0)continue;
    const same=boundedField(found.value);if(same)return same;
    for(let j=found.index+1;j<Math.min(lines.length,found.index+1+maxAhead);j++){
      const candidate=boundedField(lines[j]);
      if(!candidate)continue;
      if(/^(?:name|title|phone|email|address|owner|signature|city|state|zip)\b/i.test(candidate))break;
      return candidate;
    }
  }
  return '';
}
function extractApplicationDOB(lines){return normalizeDOB(nearbyLabeledValue(lines,['Date of Birth','DOB','Birth Date'],3));}
function normalizeSSN(value){const d=digits(value);return d.length===9?d.slice(0,3)+'-'+d.slice(3,5)+'-'+d.slice(5):'';}
function normalizeEIN(value){const d=digits(value);return d.length===9?d.slice(0,2)+'-'+d.slice(2):'';}
function extractApplicationSSN(lines,joined){
  const near=nearbyLabeledValue(lines,['Social Security NO','Social Security Number','Social Security','SSN'],3),nv=normalizeSSN(near);if(nv)return nv;
  const m=String(joined||'').match(/(?:Social Security NO|Social Security Number|Social Security|SSN)[^\d]{0,40}(\d{3})[-\s]?(\d{2})[-\s]?(\d{4})/i);return m?m[1]+'-'+m[2]+'-'+m[3]:'';
}
function extractApplicationEIN(lines,joined){
  const near=nearbyLabeledValue(lines,['Federal EIN','Federal Tax ID','Employer Identification Number','Tax ID','EIN'],3),nv=normalizeEIN(near);if(nv)return nv;
  const m=String(joined||'').match(/(?:Federal EIN|Federal Tax ID|Employer Identification Number|Tax ID|EIN)[^\d]{0,40}(\d{2})[-\s]?(\d{7})/i);return m?m[1]+'-'+m[2]:'';
}

function extractApp(text, src) {
  const r = { kind: 'application', src, folder: folderOf(src), phones: [], mobile_phones: [], landline_phones: [], other_phones: [], emails: [], owners: [], owner_contacts: [] };
  const lines = String(text || '').split(/\n+/).map(x => String(x || '').trim()).filter(Boolean);
  const joined = lines.join('\n');
  const contactLines=applicationContactLines(lines);
  const contactJoined=contactLines.join('\n');
  r.company = applicationCompanyFromLines(lines, src);
  r.dba = cleanApplicationCompanyValue(
    valueAfterFrom(lines, 'Doing Business As', 0).value || valueAfterFrom(lines, 'DBA', 0).value
  );
  if (r.dba && r.dba.toLowerCase() === r.company.toLowerCase()) r.dba = '';
  r.owners = extractApplicationOwners(lines);
  r.owner = r.owners.join(' • ');
  r.owner_contacts = extractApplicationContacts(contactLines);
  for(const owner of r.owners){if(!r.owner_contacts.some(c=>c.name.toLowerCase()===owner.toLowerCase()))r.owner_contacts.push({name:owner,phones:[],emails:[]});}
  r.app_date = normalizeDateField(valueAfterFrom(lines, 'Application Date', 0).value || valueAfterFrom(lines, 'App Date', 0).value || valueAfterFrom(lines, 'Date of Application', 0).value);
  r.address = applicationAddressFromLines(lines);
  r.dob = extractApplicationDOB(lines);
  r.start_date = extractApplicationStartDate(lines);
  r.ssn = extractApplicationSSN(lines,joined);
  r.ein = extractApplicationEIN(lines,joined);
  const ph=extractApplicationPhones(contactLines,contactJoined); r.mobile_phones=ph.mobile; r.landline_phones=ph.landline; r.other_phones=ph.other; r.phones=ph.all;
  r.emails=[...new Set((contactJoined.match(/[a-z0-9._%+\-]+@[a-z0-9.\-]+\.[a-z]{2,}/gi)||[]).map(validContactEmail).filter(Boolean))];
  if(r.owners.length===1){let c=r.owner_contacts.find(c=>c.name.toLowerCase()===r.owners[0].toLowerCase());if(!c){c={name:r.owners[0],phones:[],emails:[]};r.owner_contacts.push(c);}c.phones=[...r.phones];c.emails=[...r.emails];r.owner_contacts=[c];}
  const revenueResult = extractApplicationRevenue(lines);
  r.revenue = revenueResult.value;
  r.revenue_source = revenueResult.source;
  return r;
}
function classify(text, filename) {
  const rawText = String(text || '');
  const low = rawText.toLowerCase();
  const base = String(filename || '').split('/').pop().toLowerCase();
  const appFilename = /(?:^|[\s_.-])(?:app|application)(?:\s*\d+)?(?:[\s_.-]|$)/i.test(base) || /use_this_app|signed[ _.-]*(?:app|application)/i.test(base) || /c5d3-marquetta\s+jones/i.test(base) || /bay\s+app/i.test(base);
  const bankFilename = /\b(?:mtd|statement|stmt|bank|jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)(?:uary|ruary|ch|il|e|y|ust|tember|ober|ember)?\b|month[ _.-]*to[ _.-]*date/i.test(base);
  const appSignals = [
    /\b(?:legal company name|legal business name|business legal name|business name|company name|bus\. name)\b/i,
    /\b(?:owner\s*\/\s*principal|owner\/principle|primary owner|owner information|merchant\/owner|ownership information|business owner information)\b/i,
    /\b(?:gross annual sales?|estimated annual revenue|average monthly revenue|gross monthly sales|total monthly sales|monthly revenue|monthly sales)\b/i,
    /\b(?:federal tax id|tax id|ein|social security|ssn|date of birth|dob)\b/i,
    /\b(?:use of proceeds|funding amount requesting|advance amount requested|business start date|state of incorporation|amount requested|loan amount requested)\b/i,
    /\b(?:owner signature|primary owner signature|merchant pre-qualification form|merchant application|authorization & signatures)\b/i
  ];
  const bankSignals = [
    /\b(?:beginning balance|ending balance|account summary|statement summary|statement period|statement date)\b/i,
    /\b(?:business checking|checking account|account number|account no\.?|account #)\b/i,
    /\b(?:deposits & credits|deposits and other credits|deposits\/other credits|total deposits)\b/i,
    /\b(?:printed from chase for business|account detail - wells fargo|member account history|statement of accounts|share suffix|account history|available balance|current balance|search results)\b/i
  ];
  const appScore=appSignals.reduce((n,re)=>n+Number(re.test(low)),0), bankScore=bankSignals.reduce((n,re)=>n+Number(re.test(low)),0);
  if (appFilename && !bankFilename) return 'application';
  if (appScore >= 3 && appScore > bankScore) return 'application';
  if (/statement|beginning balance|ending balance|account summary|statement summary|account no|account #|business checking|deposits & credits|deposits and other credits|deposits\/other credits|account detail - wells fargo|printed from chase for business|member account history|statement of accounts|share suffix|account history|available balance|current balance|search results/.test(low)) return 'bank';
  if (bankScore >= 2 || (bankFilename && bankScore >= 1)) return 'bank';
  return 'other';
}
function isMtdDocument(firstPageText, filename) {
  const fn=String(filename||'').split('/').pop();
  if(/(?:^|[^a-z])mtd(?:[^a-z]|$)|month\s*to\s*date|month-to-date/i.test(fn))return true;
  const t=String(firstPageText||'').replace(/\u00a0/g,' ');
  if(/\b(?:member account history|account history|search results)\b/i.test(t)){
    let m=t.match(/\bDATES?\s+(\d{1,2}[\/-]\d{1,2}[\/-]\d{2,4})\s+(?:THRU|THROUGH|TO|[-–])\s+(\d{1,2}[\/-]\d{1,2}[\/-]\d{2,4})/i);
    if(!m)m=t.match(/\b(?:from\s*)?(\d{1,2}[\/-]\d{1,2}[\/-]\d{2,4})\s+(?:THRU|THROUGH|TO|[-–])\s+(\d{1,2}[\/-]\d{1,2}[\/-]\d{2,4})/i);
    if(!m)m=t.match(/\bDATES?\s+(\d{1,2}[\/-]\d{1,2}[\/-]\d{2,4})\s+(?:THRU|THROUGH|TO|[-–])[\s\S]{0,220}?(\d{1,2}[\/-]\d{1,2}[\/-]\d{2,4})/i);
    if(m){const end=parseDate(m[2]);if(end){const last=new Date(end.getFullYear(),end.getMonth()+1,0).getDate();if(end.getDate()<last)return true;}}
    if(/\bcurrent balance\b|\bavailable balance\b/i.test(t))return true;
  }
  return false;
}
function folderOf(name) {
  const parts = String(name || '').split('/').filter(Boolean);
  return parts.length > 1 ? parts[parts.length - 2] : '';
}
function enoughEmbeddedText(text) {
  const s=String(text||'');
  return cleanSpace(s).replace(/[^A-Za-z0-9]/g, '').length >= EMBEDDED_TEXT_MIN_CHARS;
}

/* ===== OCR recovery rules ===== */

function ocrMoneyNums(s){ return moneyVals(String(s||'')).map(Math.abs).filter(v => v > 0 && !(v>=2020&&v<=2030)); }
function latestMtdTransactionDate(text, src){
  const source=String(src||'').toLowerCase();
  const raw=String(text||'');
  const looksMtd=/\bmtd\b|month[ _.-]*to[ _.-]*date/i.test(source) || (/\b(?:current|available) balance\b/i.test(raw) && /\b(?:date|description)\b/i.test(raw));
  if(!looksMtd)return null;
  const dates=[];
  for(const m of raw.matchAll(/\b(\d{1,2})[\/-](\d{1,2})[\/-](\d{2,4})\b/g)){
    const d=parseDate(m[0]);
    if(d && d.getFullYear()>=2020 && d.getFullYear()<=2035)dates.push(d);
  }
  for(const m of raw.matchAll(/\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+(\d{1,2}),\s*(20\d{2})\b/gi)){
    const d=parseDate(m[0]); if(d)dates.push(d);
  }
  if(!dates.length)return null;
  return new Date(Math.max(...dates.map(d=>d.getTime())));
}
function ocrStatementEnd(text, src){
  // Prefer a real OCR date/range inside the document. Filename month is only a recovery fallback.
  const rawText=String(text||'').replace(/\u00a0/g,' ');
  const baseResult=statementEnd(text,src);
  if(baseResult?.[0])return baseResult;
  let historyRange=rawText.match(/\bDATES?\s+(\d{1,2}[\/-]\d{1,2}[\/-]\d{2,4})\s+(?:THRU|THROUGH|TO|[-–])[\s\S]{0,220}?(\d{1,2}[\/-]\d{1,2}[\/-]\d{2,4})/i);
  if(historyRange){const d=parseDate(historyRange[2]);if(d)return[d,'ocr-history-range-end'];}
  const mtdDate=latestMtdTransactionDate(text,src);
  if(mtdDate)return[mtdDate,'mtd-latest-transaction-date'];
  const t=String(text||'').replace(/\u00a0/g,' '),base=String(src||'').split('/').pop().toLowerCase();
  let m=t.match(/(?:Statement|Stavernent)\s+For\s+(\d{1,2}\/\d{1,2}\/\d{2,4})\s*[-–]\s*(\d{1,2}\/\d{1,2}\/\d{2,4})/i);
  if(m){const d=parseDate(m[2]);if(d)return[d,'ocr-range-end'];}
  m=t.match(/(?:Statement\s*)?Period[\s|:.-]*((?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+\d{1,2},?\s*20\d{2})[\s|:.-]+((?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+\d{1,2},?\s*20\d{2})/i);
  if(m){const d=parseDate(m[2]);if(d)return[d,'ocr-period-range'];}
  m=t.match(/THIS\s+STATEMENT\s+(\d{1,2}\/\d{1,2}\/\d{2,4})\s+([0-9]{1,3}(?:,[0-9]{3})*\.\d{2})/i);
  if(m){const d=parseDate(m[1]);if(d)return[d,'ocr-this-statement'];}
  const mons=['jan','feb','mar','apr','may','jun','jul','aug','sep','oct','nov','dec'];
  for(let i=0;i<mons.length;i++){
    if(new RegExp('(?:^|[^a-z])'+mons[i]+'[a-z]*(?:[^a-z]|$)','i').test(base)){
      const dateHits=[...t.matchAll(/\b(\d{1,2})[\/-](\d{1,2})[\/-](\d{2,4})\b/g)];let year=null;
      for(const h of dateHits){if(Number(h[1])===i+1){year=Number(h[3]);if(year<100)year+=year>=30?1900:2000;break;}}
      if(!year){const y=(base.match(/20\d{2}/)||t.match(/20\d{2}/)||[])[0];year=y?Number(y):null;}
      if(year)return[new Date(year,i+1,0),'ocr-filename-month'];
    }
  }
  return[null,'none'];
}
function ocrDetectBank(text, src){
  const low=(String(text||'')+' '+String(src||'')).toLowerCase();
  if(/\bm&t\b|manufacturers and traders trust|mtb\.com/i.test(low))return 'M&T Bank';
  if(/santanderbank\.com|santander bank/i.test(low))return 'Santander Bank';
  if(/capital one,? n\.a\.|capital one bank|capitalone\.com/i.test(low))return 'Capital One';
  if(/parknationalbank\.com|park national bank/i.test(low))return 'Park National Bank';
  if(/routing\s*114000093/i.test(low))return 'Frost Bank';
  if(low.includes('nicolet national bank')||low.includes('nicoletbank.com'))return 'Nicolet National Bank';
  if(low.includes('horiconbank')||low.includes('horicon bank'))return 'Horicon Bank';
  if(low.includes('infirstfcu')||low.includes('infirst federal credit union')||low.includes('infirstfcu.org'))return 'InFirst Federal Credit Union';
  if(low.includes('west-tex')||low.includes('wes tex')||(/member account history/.test(low)&&/hobbs|kermit|burgess/.test(low)))return 'WesTex Community Credit Union';
  if(low.includes('indiana')&&(low.includes('members credit union')||low.includes('imcu.com')))return 'Indiana Members Credit Union';
  if(low.includes('farmers')&&(low.includes('thefarmersbank')||String(src||'').toLowerCase().includes('farmers')))return 'Farmers Bank';
  return detectBank(text,src);
}
function ocrExtractAccount(text, src){
  const acc=extractAccount(text, src);
  if(/^800586/.test(acc)) return '';
  return acc;
}
function parseOcrSummary(text, src){
  const raw=String(text||'');
  const low=raw.toLowerCase();
  const r={};
  if(low.includes('horiconbank')||low.includes('horicon bank')){
    for(const line of cleanLines(raw)){const vals=moneyVals(line).filter(v=>Math.abs(v)>0);if(vals.length>=6){r.beginning=vals[0];r.deposits=Math.abs(vals[1]);r.ending=vals[vals.length-1];r.withdrawals=Math.round((r.beginning+r.deposits-r.ending)*100)/100;return{...r,confidence:100,evidence:'Horicon OCR reconciled summary'};}}
  }
  if(low.includes('infirstfcu')||low.includes('infirst federal credit union')||low.includes('infirstfcu.org')){
    const m=raw.match(/Checking\s*:?\s*([0-9]{1,3}(?:,[0-9]{3})*\.\d{2})/i);if(m){r.ending=parseFloat(m[1].replace(/,/g,''));return{...r,confidence:92,evidence:'InFirst OCR account balance'};}
  }
  if(/west-tex|200 east austin st/i.test(low) || (/summary of your accounts/i.test(low)&&/credit union/i.test(low))){
    const top=cleanLines(raw).slice(0,45);
    const hasSummary=top.some(line=>/summary of your accounts|statement period/i.test(line));
    if(hasSummary){
      for(const line of top){
        const vals=moneyVals(line).map(Math.abs).filter(v=>v<50000000&&!(v>=2020&&v<=2030));
        if(r.deposits==null && /^\W*dep\w{2,12}\b/i.test(line)&&vals.length) r.deposits=vals[vals.length-1];
        if(r.ending==null && /ending\s+balance/i.test(line)&&vals.length) r.ending=vals[vals.length-1];
        if(r.beginning==null && /beg(?:in)?ning?\s+balance/i.test(line)&&vals.length) r.beginning=vals[vals.length-1];
        if(r.withdrawals==null && /(?:withdrawals|mithdrawals)/i.test(line)&&vals.length) r.withdrawals=vals[vals.length-1];
      }
      if(r.deposits!=null||r.ending!=null)return{...r,confidence:96,evidence:'WesTex OCR statement summary'};
    }
  }
  if(low.includes('farmers') || String(src||'').toLowerCase().includes('farmers')){
    let m=raw.match(/\b\d+\s+CREDITS\s+([0-9]{1,3}(?:,\s*[0-9]{3})*\.\d{2})/i);
    if(m) r.deposits=parseFloat(m[1].replace(/[,\s]/g,''));
    m=raw.match(/THIS\s+STATEMENT\s+\d{1,2}\/\d{1,2}\/\d{2,4}\s+([0-9]{1,3}(?:,\s*[0-9]{3})*\.\d{2}|[0-9]{4,}\.\d{2})/i);
    if(m) r.ending=parseFloat(m[1].replace(/[,\s]/g,''));
    if(r.deposits!=null || r.ending!=null) return {...r, confidence:95, evidence:'Farmers OCR summary'};
  }
  if(low.includes('imcu.com') || low.includes('members credit union') || low.includes('indiana')){
    const compact=cleanSpace(raw.replace(/\n/g,' '));
    // Deposits in OCR can be "Total Deposits for", "Dopostsfor", "Depoststor", etc.
    const depMatches=[...compact.matchAll(/(?:total|tot\w*|tata|aera|7stoal|106\s*tata)?\s*(?:d\w+\s*)?(?:depo\w*|doposts\w*|deposts\w*)\s*(?:for|or|tor|stor)?\s*[\"'$ ]*([0-9]{1,3}(?:,[0-9]{3})*\.\d{2})/ig)]
      .map(x=>parseFloat(x[1].replace(/,/g,''))).filter(v=>v>=1000 && v<10000000);
    if(depMatches.length) r.deposits=Math.max(...depMatches);
    // Ending: the business checking line usually ends with the current checking balance.
    const lines=cleanLines(raw);
    for(const line of lines){
      if(/prefer.*b.*(check|checs|bins|busnes)|preferred business checking|preferred busnes/i.test(line)){
        const vals=ocrMoneyNums(line).filter(v=>v>=100 && v<1000000);
        if(vals.length){ r.ending=vals[vals.length-1]; break; }
      }
    }
    if(r.ending==null){
      let m=compact.match(/Account\s+Balance\s+Total\s+\$?\s*([0-9]{1,3}(?:,[0-9]{3})*\.\d{2})/i);
      if(m) r.ending=parseFloat(m[1].replace(/[,\s]/g,''));
    }
    if(r.deposits!=null || r.ending!=null) return {...r, confidence:95, evidence:'IMCU OCR summary'};
  }
  return null;
}
function extractBank(text, src){
  const [date,dateSource]=ocrStatementEnd(text, src);
  const sum=parseOcrSummary(text, src);
  let r=extractBankBase(text, src);
  if(date){ r.statement_end=isoDate(date); r.month_label=MONTH_LABEL[date.getMonth()+1]; r.date_source=dateSource; }
  const bank=ocrDetectBank(text, src); if(bank) r.bank=bank;
  const acct=ocrExtractAccount(text, src); if(acct) r.account=acct;
  if(sum){
    if(sum.beginning!=null) r.beginning=sum.beginning;
    if(sum.deposits!=null) r.deposits=sum.deposits;
    if(sum.withdrawals!=null) r.withdrawals=sum.withdrawals;
    if(sum.ending!=null) r.ending=sum.ending;
    r.confidence=Math.max(r.confidence||0,sum.confidence||95);
    r.evidence=sum.evidence;
    if([r.beginning,r.deposits,r.withdrawals,r.ending].every(Number.isFinite)) r.math_diff=Math.round((r.beginning+r.deposits-r.withdrawals-r.ending)*100)/100;
  }
  // Final authority: explicit printed statement-summary totals. OCR/bank-specific
  // heuristics must not overwrite a statement's own Deposits/Credits and Ending Balance.
  {
    let combined=null, deposits=null, otherCredits=null, ending=null;
    for(const line of cleanLines(text).slice(0,140)){
      const low=line.toLowerCase(); const vals=moneyVals(line).filter(v=>Number.isFinite(v)&&Math.abs(v)<50000000&&!(Math.abs(v)>=2020&&Math.abs(v)<=2030));
      if(!vals.length)continue;
      if(/\b(?:ending|closing)\s+balance\b/.test(low)) ending=vals[vals.length-1];
      if(/^(?:total\s+)?(?:\d+\s+)?deposits?\s+(?:and|&)\s+(?:other\s+)?credits\b/i.test(line.trim()) || /^(?:total\s+)?(?:\d+\s+)?deposits?\s+(?:and|&)\s+additions\b/i.test(line.trim())) combined=Math.abs(vals[vals.length-1]);
      else if(/^(?:total\s+)?(?:\d+\s+)?deposits?\b/i.test(line.trim())&&!/deposit services|deposit identification/i.test(low)) deposits=Math.abs(vals[vals.length-1]);
      else if(/^(?:total\s+)?(?:\d+\s+)?other\s+credits\b/i.test(line.trim())) otherCredits=Math.abs(vals[vals.length-1]);
    }
    const printedDeposits=combined!=null?combined:(deposits!=null?deposits+(otherCredits||0):null);
    if(printedDeposits!=null&&ending!=null){r.deposits=printedDeposits;r.ending=ending;r.confidence=Math.max(r.confidence||0,101);r.evidence='Explicit printed statement totals';}
  }
  r.mca_hits=extractMCA(text,r.statement_end,STATE.learningRules);
  return r;
}
function buildFinal(){
  const apps = {}; const banks=[];
  for(const r of STATE.records){ if(r.kind==='application'){ const cur=apps[r.folder]; const score=x=>(x.company?5:0)+(x.owner?4:0)+(x.revenue!=null?4:0)+(x.address?3:0)+(x.phones?.length||0)+(x.emails?.length||0); if(!cur||score(r)>score(cur)) apps[r.folder]=r; } else if(r.kind==='bank') banks.push(r); }
  const folders=[]; const seenFolders=new Set();
  for(const r of STATE.records){ if(!seenFolders.has(r.folder)){ seenFolders.add(r.folder); folders.push(r.folder); } }
  const rows=[];
  for(const f of folders){
    const app=apps[f]||{}; const br=banks.filter(b=>b.folder===f);
    const completed=br.filter(b=>!b.is_mtd);
    const mtd=br.filter(b=>b.is_mtd).sort((a,b)=>String(b.statement_end).localeCompare(String(a.statement_end)))[0]||null;
    const duplicateMap={};
    const sourceScore=(rec)=>{
      const mon=rec.statement_end ? MONTH_LABEL[Number(rec.statement_end.slice(5,7))].toLowerCase() : '';
      let score=rec.confidence||0;
      if(mon && new RegExp('\\b'+mon+'[a-z]*\\b','i').test(rec.src||'')) score+=500;
      if(/app?ril|apr/i.test(rec.src||'') && mon==='mar') score-=250;
      return score;
    };
    for(const b of completed){
      const sig=[b.statement_end||'',b.account||'',b.bank||'',Math.round((b.deposits??-1)*100),Math.round((b.ending??-1)*100)].join('|');
      if(!duplicateMap[sig] || sourceScore(b)>sourceScore(duplicateMap[sig])) duplicateMap[sig]=b;
    }
    const unique=Object.values(duplicateMap).sort((a,b)=>String(b.statement_end).localeCompare(String(a.statement_end)));
    const byMonthAccount={};
    for(const b of unique){
      const mon=b.statement_end ? b.statement_end.slice(0,7) : b.src;
      const key=[mon,b.bank||'',b.account||''].join('|');
      if(!byMonthAccount[key]) byMonthAccount[key]={...b, month_key:mon, sources:[b.src], mca_hits:[...(b.mca_hits||[])]};
      else{
        const c=byMonthAccount[key]; c.sources.push(b.src);
        // Multiple files for the same month/account are usually duplicate exports or
        // overlapping statement copies. Never add their statement totals together.
        // Keep the strongest complete extraction and retain every source for provenance.
        const quality=x=>(sourceScore(x)||0)+(x.deposits!=null?40:0)+(x.ending!=null?40:0)+(x.beginning!=null?10:0);
        if(quality(b)>quality(c)){
          c.beginning=b.beginning; c.deposits=b.deposits; c.withdrawals=b.withdrawals; c.ending=b.ending;
          c.confidence=b.confidence; c.evidence=b.evidence; c.statement_end=b.statement_end; c.src=b.src; c.mca_hits=b.mca_hits;
          if(b.bank)c.bank=b.bank; if(b.account)c.account=b.account;
        }
      }
    }
    // Select one statement/account per month without silently switching accounts just because
    // another account has larger deposits. Anchor on the best latest-month statement, then
    // prefer that same account for prior months when it exists.
    const monthCandidates={};
    for(const rec of Object.values(byMonthAccount)){
      const mon=rec.month_key || (rec.statement_end?rec.statement_end.slice(0,7):rec.src);
      (monthCandidates[mon] ||= []).push(rec);
    }
    const monthKeys=Object.keys(monthCandidates).sort((a,b)=>String(b).localeCompare(String(a)));
    const pickBest=list=>list.slice().sort((a,b)=>((b.confidence||0)-(a.confidence||0)) || ((b.deposits||0)-(a.deposits||0)) || ((b.ending!=null)-(a.ending!=null)))[0];
    const months=[]; let primaryAccount='';
    for(const mon of monthKeys){
      const candidates=monthCandidates[mon].filter(m=>m.deposits!=null || m.ending!=null); if(!candidates.length)continue;
      let chosen=null;
      if(primaryAccount) chosen=pickBest(candidates.filter(m=>m.account&&m.account===primaryAccount));
      if(!chosen) chosen=pickBest(candidates);
      if(!primaryAccount&&chosen?.account) primaryAccount=chosen.account;
      months.push(chosen); if(months.length>=2)break;
    }
    const statementDeposits=months.map(m=>m.deposits).filter(v=>Number.isFinite(v)&&v>0);
    const applicationRevenue=Number.isFinite(app.revenue)&&app.revenue>0?app.revenue:null;
    const revenueValue=applicationRevenue!=null?applicationRevenue:(statementDeposits.length?statementDeposits.reduce((a,b)=>a+b,0)/statementDeposits.length:null);
    const revenueSource=applicationRevenue!=null?(app.revenue_source||'application'):(statementDeposits.length?'statement average deposits':'');
    const finalRevenue=roundUpRevenue(revenueValue);
    const approval=finalRevenue!=null&&finalRevenue>0?finalRevenue+150000:null;
    const financialParts=[];
    const financialValue = value => value == null ? 'BLANK' : fmtRound(value);
    months.forEach(m=>financialParts.push((m.month_label || (m.statement_end?MONTH_LABEL[Number(m.statement_end.slice(5,7))]:''))+' '+financialValue(m.deposits)+' • '+financialValue(m.ending)));
    if(mtd && (mtd.deposits!=null || mtd.ending!=null)) financialParts.push('MTD '+financialValue(mtd.deposits)+' • '+financialValue(mtd.ending));
    const financials=financialParts.join(' • ');
    const b0=months.find(m=>m.bank||m.account)||mtd||br[0]||{};
    const bankAcct=[b0.bank,displayAccount(b0.account)].filter(Boolean).join(' • ');
    // Use all selected-account history for cadence, without changing two-month revenue or display rules.
    const primaryBank=months[0]?.bank;
    const mcaHistory=Object.values(byMonthAccount).filter(s=>s.account&&s.account===primaryAccount&&s.bank===primaryBank);
    const mcaDetails=summarizeStatements([...months,...(mtd?[mtd]:[])],mcaHistory.length?mcaHistory:months);
    const mca=mcaDetails.map(h=>[h.company,h.payment!=null?fmtRound(h.payment):'',h.frequency||'review',h.confidence==='suspected'?'(review)':'(observed)'].filter(Boolean).join(' ')).join(' • ');
    const notes=[];
    if(mcaDetails.some(h=>h.confidence==='suspected')) notes.push('Financing findings require review; incomplete evidence is not included in verified MCA burden');
    if(br.length>months.length+(mtd?1:0)) notes.push('MCA analysis uses selected statement copies only; additional accounts or overlapping copies require review');
    if(!br.length) notes.push('No bank statements');
    if(STATE.auditRows.some(a=>a.folder===f&&a.ocr_used==='yes')) notes.push('OCR fallback used on blank PDF(s)');
    if(STATE.auditRows.some(a=>a.folder===f&&a.kind==='blank/no-text')) notes.push('Some PDFs still unreadable after OCR');
    if(months.length<2) notes.push('Less than 2 readable bank months');
    if(months.some(m=>m.deposits==null || m.ending==null)) notes.push('Partial statement totals: missing deposit or ending balance');
    if(mtd && (mtd.deposits==null || mtd.ending==null)) notes.push('Partial MTD totals');
    const sourceNames=[app.src,...months.flatMap(m=>m.sources||[m.src]),...(mtd?[mtd.src]:[])].filter(Boolean);
    const latestBalanceRecord=[...months,...(mtd?[mtd]:[])].filter(x=>x&&x.statement_end).sort((a,b)=>String(b.statement_end).localeCompare(String(a.statement_end)))[0] || null;
    const identityMismatches=statementIdentityMismatches(app, br);
    const reviewReasons=[];
    if(!app.company)reviewReasons.push('Company not confirmed by application');
    if(!app.owner)reviewReasons.push('Owner not found');
    if(finalRevenue==null||finalRevenue<=0)reviewReasons.push('Revenue not found');
    if(identityMismatches.length)reviewReasons.push('Statement identity differs from application');
    if(STATE.auditRows.some(a=>a.folder===f&&(a.kind==='read-error'||a.kind==='blank/no-text')))reviewReasons.push('Unreadable source document');
    const score=Math.min(100,(app.company?15:0)+(app.owner?10:0)+(app.address?10:0)+((app.phones||[]).length?5:0)+((app.emails||[]).length?5:0)+(finalRevenue!=null&&finalRevenue>0?15:0)+(br.length?15:0)+(months.length>=2?15:0)+(app.ssn||app.ein?10:0));
    rows.push({
      Company: app.company || companyFromFolderSource((f ? f + '/placeholder.pdf' : '')) || cleanSpace(f.replace(/_/g,' ')),
      DBA: app.dba || '',
      Owner: app.owner || '',
      Revenue: finalRevenue!=null&&finalRevenue>0?fmtRound(finalRevenue):'',
      Approval: approval!=null?fmtRound(approval):'',
      'App Date': app.app_date || '',
      Statements: financials,
      Phones: formatPhoneGroups(app),
      _mobilePhones: [...(app.mobile_phones || [])],
      _landlinePhones: [...(app.landline_phones || [])],
      _otherPhones: [...(app.other_phones || [])],
      _owners: [...(app.owners || [])],
      _ownerContacts: [...(app.owner_contacts || [])],
      _fieldSources: {
        company: app.company ? 'application' : 'folder',
        dba: app.dba ? 'application' : '',
        owner: app.owner ? 'application' : '',
        revenue: revenueSource,
        phone: (app.phones || []).length ? 'application' : '',
        email: (app.emails || []).length ? 'application' : '',
        address: app.address ? 'application' : '',
        appDate: app.app_date ? 'application' : '',
        start: app.start_date ? 'application' : '',
        statements: financials ? 'bank statement' : '',
        bank: bankAcct ? 'bank statement' : '',
        mca: mca ? 'bank statement' : ''
      },
      Emails: (app.emails || []).join(' • '),
      Address: app.address || '',
      DOB: app.dob || '',
      'Bank / Account': bankAcct,
      SSN: app.ssn || '',
      EIN: app.ein || '',
      'Start Date': app.start_date || '',
      'Last Contact / Click': '',
      _revenueValue: finalRevenue,
      _applicationSource: app.src || '',
      _statementSource: b0.src || '',
      _rawAccountNumber: b0.account || '',
      _routingNumber: (br.find(m => m.routing) || {}).routing || b0.routing || '',
      _routingSource: (br.find(m => m.routing) || {}).src || b0.src || '',
      Score: score,
      _reviewReasons: reviewReasons,
      _latestEnding: latestBalanceRecord && Number.isFinite(Number(latestBalanceRecord.ending)) ? Number(latestBalanceRecord.ending) : 0,
      _mca: mca,
      _mcaDetails: mcaDetails,
      _notes: notes.join(' · '),
      _folder: f,
      _sources: sourceNames,
      _status: 'New',
      _identityMismatches: identityMismatches,
      _statementDetails: months.map(m => ({label: shortSourceName(m.src,'bank',m.statement_end,false), date:m.statement_end, beginning:m.beginning ?? null, deposits:m.deposits ?? null, withdrawals:m.withdrawals ?? null, ending:m.ending ?? null, bank:m.bank, account:displayAccount(m.account), sources:m.sources||[m.src]})).concat(mtd ? [{label:shortSourceName(mtd.src,'mtd',mtd.statement_end,true),date:mtd.statement_end,beginning:mtd.beginning ?? null,deposits:mtd.deposits ?? null,withdrawals:mtd.withdrawals ?? null,ending:mtd.ending ?? null,bank:mtd.bank,account:displayAccount(mtd.account),sources:[mtd.src]}] : [])
    });
  }
  STATE.finalRows=rows;
}


function companyLegalParts(value) {
  const normalized = cleanSpace(value).toLowerCase().replace(/&/g, ' and ').replace(/[^a-z0-9]+/g, ' ').trim().replace(/\s+/g, ' ');
  const suffix = normalized.match(/(?:^|\s)(l l c|llc|inc|incorporated|corp|corporation|ltd|limited|l l p|llp|p l l c|pllc|l p|lp|p c|pc)$/);
  if (!suffix) return { base: normalized, suffix: '' };
  const base = normalized.slice(0, suffix.index).trim();
  if (!base) return { base: normalized, suffix: '' };
  const forms = { 'l l c':'llc', incorporated:'inc', corporation:'corp', limited:'ltd', 'l l p':'llp', 'p l l c':'pllc', 'l p':'lp', 'p c':'pc' };
  return { base, suffix: forms[suffix[1]] || suffix[1] };
}
function sameCompanyMeaning(first, second) {
  const a = companyLegalParts(first), b = companyLegalParts(second);
  return Boolean(a.base && a.base === b.base);
}
function normalizeCompanyCompare(value) {
  return companyLegalParts(value).base.replace(/[^a-z0-9]/g, '');
}
function normalizePersonCompare(value) {
  const parts = cleanSpace(value).toLowerCase().replace(/[^a-z0-9\s'-]/g, ' ').split(/\s+/).filter(Boolean);
  if (!parts.length) return '';
  return parts.length === 1 ? parts[0] : parts[0] + parts[parts.length - 1];
}
function normalizeAddressWords(value) {
  return cleanSpace(value).toLowerCase()
    .replace(/\b(street|st\.)\b/g, 'st').replace(/\b(avenue|ave\.)\b/g, 'ave')
    .replace(/\b(road|rd\.)\b/g, 'rd').replace(/\b(boulevard|blvd\.)\b/g, 'blvd')
    .replace(/\b(drive|dr\.)\b/g, 'dr').replace(/\b(lane|ln\.)\b/g, 'ln')
    .replace(/\b(court|ct\.)\b/g, 'ct').replace(/\b(parkway|pkwy\.)\b/g, 'pkwy')
    .replace(/\b(highway|hwy\.)\b/g, 'hwy').replace(/\b(suite|ste\.)\b/g, 'ste')
    .replace(/\b(place|pl\.)\b/g, 'pl').replace(/\b(circle|cir\.)\b/g, 'cir')
    .replace(/\b(terrace|ter\.)\b/g, 'ter')
    .replace(/[^a-z0-9#\s,-]/g, ' ').replace(/\s+/g, ' ').trim();
}
function parseComparableAddress(value) {
  const text = normalizeAddressWords(value);
  if (!text) return null;
  const locality = text.match(/^(.*?)(?:,\s*([^,]+?))?,?\s+([a-z]{2})\s+(\d{5})(?:-\d{4})?$/i);
  if (!locality) return null;
  const street = cleanSpace(locality[1]).match(/^(\d+[a-z]?|p\.?\s*o\.?\s*box\s*\d+)\s+(.+)$/i);
  if (!street) return null;
  const streetText = cleanSpace(street[2]);
  const unit = streetText.match(/\b(?:ste|apt|unit|#)\s*([a-z0-9-]+)\s*$/i);
  const streetName = streetText.replace(/\b(?:ste|apt|unit|#)\s*[a-z0-9-]+\s*$/i, '').trim();
  if (!streetName) return null;
  return {
    house: cleanSpace(street[1]).toLowerCase(),
    street: streetName,
    unit: unit ? cleanSpace(unit[0]).toLowerCase() : '',
    city: locality[2] ? cleanSpace(locality[2]).toLowerCase() : '',
    state: locality[3].toLowerCase(),
    zip: locality[4]
  };
}
function compareStatementAddress(applicationAddress, statementAddress) {
  const a = parseComparableAddress(applicationAddress);
  const b = parseComparableAddress(statementAddress);
  if (!a || !b) return 'unknown';
  if (a.house !== b.house) return 'different';
  if (a.street !== b.street) {
    const aw = a.street.split(' ').filter(Boolean), bw = b.street.split(' ').filter(Boolean);
    const common = aw.filter(word => bw.includes(word) && !['st','rd','hwy','ave','dr','ln','ct','blvd','pkwy','pl','cir','ter'].includes(word));
    const overlap = common.length > 0 && (aw.every(word => bw.includes(word)) || bw.every(word => aw.includes(word)));
    if (!overlap) return 'different';
    if (a.state !== b.state || a.zip !== b.zip || !a.city || !b.city || a.city !== b.city) return 'unknown';
  }
  if (a.unit && b.unit && a.unit !== b.unit) return 'different';
  if (a.state !== b.state || a.zip !== b.zip) return 'different';
  if (a.city && b.city && a.city !== b.city) return 'different';
  return 'same';
}
function normalizePhoneCompare(value) { return digits(value).slice(-10); }
function normalizeEmailCompare(value) { return cleanSpace(value).toLowerCase(); }
function extractStatementIdentity(text, src) {
  const lines = cleanLines(text).slice(0, 140);
  const bankName = detectBank(text, src);
  const bankNorm = normalizeCompanyCompare(bankName);
  const result = { company:'', owner:'', address:'', phones:[], emails:[] };
  const noise = line => {
    const low = cleanSpace(line).toLowerCase();
    const compact = normalizeCompanyCompare(line);
    return !low || /customer service|member fdic|equal housing|statement of account|account summary|page \d|routing|www\.|https?:|po box|processing center|return service|banking center|we accept|operator relay|write:?|managing your accounts|bank headquarters|corporate office/.test(low) ||
      (bankNorm && compact && (compact === bankNorm || compact.includes(bankNorm) || bankNorm.includes(compact)));
  };
  const labeled = labels => {
    for (const line of lines) {
      for (const label of labels) {
        const m = line.match(new RegExp('^\\s*' + label + '\\s*[:#-]?\\s*(.+)$', 'i'));
        if (m && cleanSpace(m[1])) return cleanSpace(m[1]);
      }
    }
    return '';
  };
  let named = labeled(['account name','account title','business name','company name','customer name']);
  if (named) {
    if (/\b(?:llc|inc\.?|corp\.?|company|co\.?|ltd\.?)\b/i.test(named) || named.split(/\s+/).length > 2) result.company = cleanCompany(named);
    else result.owner = named.replace(/[^A-Za-z'\- ]/g,'').trim();
  }
  result.owner = result.owner || labeled(['account holder','owner name','authorized signer']).replace(/[^A-Za-z'\- ]/g,'').trim();
  const labeledAddress = labeled(['business address','mailing address','customer address','address']);
  if (labeledAddress && /\d/.test(labeledAddress) && !noise(labeledAddress)) result.address = cleanAddressPart(labeledAddress);

  const streetRe = /\b\d{1,6}\s+[A-Za-z0-9.'#\- ]+\b(?:street|st\.?|avenue|ave\.?|road|rd\.?|boulevard|blvd\.?|drive|dr\.?|lane|ln\.?|court|ct\.?|parkway|pkwy\.?|highway|hwy\.?|way|place|pl\.?|circle|cir\.?|terrace|ter\.?)\b/i;
  const localityRe = /\b[A-Za-z .'-]+,?\s+[A-Z]{2}\s+\d{5}(?:-\d{4})?\b/;
  let addressIndex = -1;
  if (!result.address) {
    for (let i = 0; i < Math.min(lines.length, 100); i++) {
      if (!streetRe.test(lines[i]) || noise(lines[i])) continue;
      const prior = lines[i - 1] || '';
      if (noise(prior)) continue;
      const pieces = [cleanSpace(lines[i])];
      if (lines[i + 1] && localityRe.test(lines[i + 1])) pieces.push(cleanSpace(lines[i + 1]));
      else if (lines[i + 2] && localityRe.test(lines[i + 2])) pieces.push(cleanSpace(lines[i + 2]));
      result.address = pieces.join(', ');
      addressIndex = i;
      break;
    }
  }
  if (!result.company && addressIndex >= 0) {
    for (let i = addressIndex - 1; i >= Math.max(0, addressIndex - 4); i--) {
      const candidate = cleanSpace(lines[i]);
      if (noise(candidate) || streetRe.test(candidate) || localityRe.test(candidate) || /\d{3}[-.) ]?\d{3}/.test(candidate)) continue;
      if (!/[A-Za-z]{3}/.test(candidate) || candidate.length > 90) continue;
      const cleaned = cleanCompany(candidate);
      if (cleaned) { result.company = cleaned; break; }
    }
  }
  const contactLines = lines.filter(line => /\b(?:business|customer|account)?\s*(?:phone|telephone|mobile|email|e-mail)\b/i.test(line) && !noise(line));
  for (const line of contactLines) {
    for (const phone of line.match(/(?:\+?1[\s.\-]?)?\(?[2-9]\d{2}\)?[\s.\-]?[2-9]\d{2}[\s.\-]?\d{4}/g) || []) {
      const d = digits(phone).slice(-10); if (d.length === 10) result.phones.push('(' + d.slice(0,3) + ') ' + d.slice(3,6) + '-' + d.slice(6));
    }
    result.emails.push(...(line.match(/[a-z0-9._%+\-]+@[a-z0-9.\-]+\.[a-z]{2,}/gi) || []).map(v => v.toLowerCase()));
  }
  result.phones = [...new Set(result.phones)];
  result.emails = [...new Set(result.emails)];
  return result;
}
function statementIdentityMismatches(app, bankRecords) {
  const out = { company:[], owner:[], address:[], phone:[], email:[] };
  const add = (key, value) => { if (value && !out[key].includes(value)) out[key].push(value); };
  const appCompany = normalizeCompanyCompare(app.company || '');
  const appOwner = normalizePersonCompare(app.owner || '');
  const appAddress = cleanSpace(app.address || '');
  const appPhones = new Set((app.phones || []).map(normalizePhoneCompare).filter(Boolean));
  const appEmails = new Set((app.emails || []).map(normalizeEmailCompare).filter(Boolean));
  for (const bank of bankRecords || []) {
    const id = bank.identity || {};
    if (appCompany && id.company && normalizeCompanyCompare(id.company) && !sameCompanyMeaning(app.company || '', id.company)) add('company', id.company);
    if (appOwner && id.owner && normalizePersonCompare(id.owner) && normalizePersonCompare(id.owner) !== appOwner) add('owner', id.owner);
    if (appAddress && id.address && compareStatementAddress(appAddress, id.address) === 'different') add('address', id.address);
    for (const phone of id.phones || []) { const n = normalizePhoneCompare(phone); if (n && appPhones.size && !appPhones.has(n)) add('phone', phone); }
    for (const email of id.emails || []) { const n = normalizeEmailCompare(email); if (n && appEmails.size && !appEmails.has(n)) add('email', email); }
  }
  return out;
}
function extractBankBase(text, src) {
  const [date, dateSource] = statementEnd(text, src);
  const summary = parseSummary(text);
  return {
    kind: 'bank', folder: folderOf(src), src,
    statement_end: isoDate(date), month_label: date ? MONTH_LABEL[date.getMonth() + 1] : '', date_source: dateSource,
    bank: detectBank(text, src), account: extractAccount(text, src), routing: extractRoutingNumber(text), identity: extractStatementIdentity(text, src),
    deposits: summary.deposits, ending: summary.ending, beginning: summary.beginning, withdrawals: summary.withdrawals,
    mca_hits: [], confidence: summary.confidence || 0, evidence: summary.evidence || '', math_diff: summary.math_diff
  };
}
function processExtractedFile(f, src, text, readMeta, replaceBlank) {
  const folder = folderOf(src);
  if (readMeta?.readError) {
    STATE.auditRows.push({source_id:src,file:shortSourceName(src),folder,company:cleanSpace(folder.replace(/[_-]+/g,' ')),kind:'read-error',ocr_used:readMeta.usedOcr?'yes':'no',embedded_chars:0,ocr_chars:0,ocr_pages:0,issues:'Bad/unreadable file skipped; scan continued · '+String(readMeta.readError).slice(0,220)});
    return;
  }
  if (replaceBlank) {
    STATE.auditRows = STATE.auditRows.filter(a => !(a.source_id === src && (a.kind === 'blank/no-text' || a.kind === 'weak-text/needs-ocr')));
  }
  const weakEmbedded = !readMeta.usedOcr && readMeta.ocrStatus === 'needs-ocr';
  if (!cleanLines(text).length || weakEmbedded) {
    STATE.auditRows.push({ source_id: src, file: shortSourceName(src), folder, company: cleanSpace(folder.replace(/[_-]+/g, ' ')), kind: weakEmbedded ? 'weak-text/needs-ocr' : 'blank/no-text', ocr_used: readMeta.usedOcr ? 'yes' : 'no', embedded_chars: readMeta.embeddedChars || 0, ocr_chars: readMeta.ocrChars || 0, ocr_pages: readMeta.ocrPages || 0, issues: readMeta.usedOcr ? 'OCR tried; still no readable text' : (weakEmbedded ? 'Embedded text is too weak to trust; OCR recommended' : 'No embedded text; OCR recommended') });
    if (!readMeta.usedOcr) STATE.blankFiles.push({ file: f, src, folder, embeddedChars: readMeta.embeddedChars || 0 });
    return;
  }
  const kind = classify(text, src);
  const pageReadWarning=Array.isArray(readMeta?.pageErrors)&&readMeta.pageErrors.length?('Partial PDF read: '+readMeta.pageErrors.length+' page(s) skipped'):'';
  if (kind === 'application') {
    const r = extractApp(text, src);
    r.folder = folder;
    STATE.records.push(r);
    STATE.auditRows.push({ source_id: src, file: shortSourceName(src, 'application'), folder, kind: 'application', ocr_used: readMeta.usedOcr ? 'yes' : 'no', embedded_chars: readMeta.embeddedChars || 0, ocr_chars: readMeta.ocrChars || 0, ocr_pages: readMeta.ocrPages || 0, company: r.company, revenue: r.revenue, revenue_source: r.revenue_source, owner: r.owner, address: r.address, issues: [r.revenue == null ? 'Application revenue not found' : '',pageReadWarning].filter(Boolean).join(' · ') });
  } else if (kind === 'bank') {
    const r = extractBank(text, src);
    r.is_mtd = isMtdDocument(readMeta.firstPageText || text, src);
    STATE.records.push(r);
    const issues = [];
    if (!r.statement_end) issues.push('No date');
    if (r.deposits == null) issues.push('No deposits');
    if (r.ending == null) issues.push('No ending');
    if (!r.bank) issues.push('No bank');
    if (!r.account) issues.push('No account');
    if (pageReadWarning) issues.push(pageReadWarning);
    STATE.auditRows.push({ source_id: src, file: shortSourceName(src, r.is_mtd ? 'mtd' : 'bank', r.statement_end, r.is_mtd), folder, company: cleanSpace(folder.replace(/[_-]+/g, ' ')), kind: r.is_mtd ? 'mtd' : 'bank', ocr_used: readMeta.usedOcr ? 'yes' : 'no', embedded_chars: readMeta.embeddedChars || 0, ocr_chars: readMeta.ocrChars || 0, ocr_pages: readMeta.ocrPages || 0, bank: r.bank, account: displayAccount(r.account), statement_end: r.statement_end, beginning: r.beginning != null ? fmtRound(r.beginning) : '', deposits: r.deposits != null ? fmtRound(r.deposits) : '', withdrawals: r.withdrawals != null ? fmtRound(r.withdrawals) : '', ending: r.ending != null ? fmtRound(r.ending) : '', math_diff: Number.isFinite(Number(r.math_diff)) ? Number(r.math_diff) : '', mca_count: r.mca_hits.length, confidence: r.confidence, evidence: r.evidence, issues: issues.join(' · ') });
  } else {
    STATE.auditRows.push({ source_id: src, file: shortSourceName(src, 'other'), folder, company: cleanSpace(folder.replace(/[_-]+/g, ' ')), kind: 'other', ocr_used: readMeta.usedOcr ? 'yes' : 'no', embedded_chars: readMeta.embeddedChars || 0, ocr_chars: readMeta.ocrChars || 0, ocr_pages: readMeta.ocrPages || 0, mca_count: extractMCA(text).length, issues: 'Unrecognized' });
  }
}
/* END SCANNER CORE */
const SCANNER_BUILD_ID='2026-09-30-v44';
function resetScannerState() {
  STATE = { records: [], finalRows: [], auditRows: [], blankFiles: [], sourceFiles: {} };
  SCAN_BATCH_COUNT = 0;
}
function scanExtractedDocuments(documents, learningRules=[]) {
  resetScannerState();
  STATE.learningRules = learningRules;
  SCAN_BATCH_COUNT = 1;
  for (const document of Array.isArray(documents) ? documents : []) {
    const sourceId = String(document.source_id || document.name || 'document');
    STATE.sourceFiles[sourceId] = {
      sourceName: sourceId, name: document.name || sourceId,
      mimeType: document.mime_type || 'application/octet-stream', contentBase64: document.content_base64 || ''
    };
    const meta = document.meta && typeof document.meta === 'object' ? document.meta : {};
    processExtractedFile(null, sourceId, String(document.text || ''), {
      firstPageText: String(document.first_page_text || ''), pages: Number(meta.pages || 0),
      embeddedChars: Number(meta.embedded_chars || 0), ocrChars: Number(meta.ocr_chars || 0),
      usedOcr: Boolean(meta.used_ocr), ocrPages: Number(meta.ocr_pages || 0),
      ocrStatus: String(meta.ocr_status || 'not-needed'), readError: String(meta.read_error || ''),
      pageErrors: Array.isArray(meta.page_errors) ? meta.page_errors : []
    }, false);
  }
  buildFinal();
  return { rows: structuredClone(STATE.finalRows), auditRows: structuredClone(STATE.auditRows),
    blankCount: STATE.blankFiles.length, files: Object.values(STATE.sourceFiles).map(file => ({...file})) };
}
function scannerIdentity() {
  return { version: SCANNER_BUILD_ID, engine: 'scanner-v11-derived', source: 'Scanner-v44 extracted backend core',
    ocr: 'backend Tesseract CLI adapter', pdf: 'backend pypdfium2 adapter', pageDefaults: { regular: 8, ocr: 2 } };
}
module.exports = Object.freeze({ scanExtractedDocuments, scannerIdentity });
