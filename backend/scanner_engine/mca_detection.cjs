'use strict';
const catalog = require('./funder_directory.json');
const normalize = value => String(value || '').normalize('NFKC').toLowerCase().replace(/[^a-z0-9]+/g,' ').trim();
const aliases = new Map();
const generic=/\b(?:merchant cash advance|mca (?:payment|debit|remittance)|receivables purchase|future receivables|revenue based financing|business loan payment)\b/;
const mcaProduct=/\b(?:merchant cash advance|mca (?:payment|debit|remittance)|receivables purchase)\b/;
const repayment=/\b(?:payment|repayment|repay|remittance|loan|capital debit|ach debit|withdrawal|debit)\b/;
const financingContext=/\b(?:merchant cash advance|mca|receivables purchase|future receivables|revenue based financing|business loan|loan payment|loan repayment|working capital|capital repayment)\b/;
const ordinary=/\b(?:payroll|insurance premium|utility bill|rent payment|credit card payment|crcardpmt|card pmt|service fee|service charge|processing fee|merchant payout|shopify payout|stripe payout|paypal transfer|internal transfer|advance auto|capital one|amazon marketplace|amazon prime|square payroll)\b/;
const reversal=/\b(?:return(?:ed)?|reversal|reversed|refund|nsf|dishonored|chargeback|r(?:01|02|07|08|09|10|11|29))\b/;
const ach=/\b(?:ach|ccd|ctx|web|ppd|tel|orig co|co id|eft|electronic debit|auto debit)\b/;
const fundingCredit=/\b(?:funding proceeds|funding deposit|advance proceeds|loan proceeds|merchant cash advance|mca funding|receivables purchase|disbursement)\b/;
const ordinaryContext=/\b(?:avalara|usataxpymt|eftps|taxfiling|taxautopay|sales tax|state tax|irs|gusto|adp|paychex|trinet|rippling|justworks|wex health|wex inc|fleetcor|daily sweep|online transfer|internal transfer|gap visa|synchrony|woopayments|merchant service fee|microsoft|utility|insurance|payroll|rent payment)\b/;
const processorNames=new Set(catalog.researchInputs.processorCandidates.map(normalize));
const processorPrefixLength=Math.max(0,...[...processorNames].map(p=>p.split(' ').length));
const observedIds=new Map();
for(const observation of catalog.researchInputs.originatorObservations){
  const key=String(observation.originator_id||'').replace(/\s/g,'').toUpperCase();
  if(!key)continue;
  const list=observedIds.get(key)||[];list.push(observation);observedIds.set(key,list);
}
// Parse only explicit originator fields. Bare transaction/individual/trace IDs are not company IDs.
function parseACH(description){
  const raw=String(description||'').normalize('NFKC');
  const chase=raw.match(/\bORIG\s+CO\s+NAME\s*:\s*(.+?)(?=\s+(?:ORIG\s+ID|DESC\s+DATE|CO\s+ENTRY\s+DESCR|SEC|TRACE\s*#|IND\s+NAME|IND\s+ID)\s*[:#]?|$)/i);
  const bofa=raw.match(/^\s*(.+?)\s+DES\s*:/i);
  const name=chase?.[1]||bofa?.[1]||null;
  const match=raw.match(/\b(?:ORIG\s*ID|CO\s*ID)\s*[:#-]\s*(\d{9}\s+[A-Z](?=\s|$)|[A-Z0-9]{1,10}(?=\s|$|[;,]))/i);
  const id=match?match[1].replace(/\s/g,'').toUpperCase():null;
  const entry=raw.match(/\b(?:CO\s+ENTRY\s+DESCR|DES)\s*:\s*(.+?)(?=\s+(?:SEC|TRACE\s*#|IND\s+NAME|IND\s+ID|INDN|CO\s+ID|ID|ORIG\s+ID)\s*[:#]?|$)/i)?.[1]||'';
  const core=normalize(name||raw.replace(/^(?:electronic\/ach\s+debit|recurring\s+payment\s+tr\s+date\s+\d{1,2}\/\d{1,2}|ach\s+debit)\s*/i,'').replace(/\b(?:trace\s*#?|trn|ind\s*id|indn|ind\s*name|orig\s*id|co\s*id)\s*[:#].*$/i,''));
  const words=core.split(' ');let isProcessor=false;for(let n=1;n<=Math.min(words.length,processorPrefixLength);n++){if(processorNames.has(words.slice(0,n).join(' '))){isProcessor=true;break;}}
  const known=(observedIds.get(id)||[]).filter(x=>normalize(x.originator_name)===normalize(name||core));
  // Explicit original-entry references are distinct from the trace of the current entry.
  const originalTrace=raw.match(/\b(?:ORIG(?:INAL)?\s+TRACE(?:\s+(?:NO|NUMBER))?|ORIGINAL\s+ENTRY\s+TRACE(?:\s+NUMBER)?)\s*(?:#\s*:?)?\s*:?\s*(\d{15})(?!\d)/i)?.[1]||null;
  const trace=raw.replace(/\b(?:ORIG(?:INAL)?\s+TRACE(?:\s+(?:NO|NUMBER))?|ORIGINAL\s+ENTRY\s+TRACE(?:\s+NUMBER)?)\s*(?:#\s*:?)?\s*:?\s*\d{15}(?!\d)/gi,'').match(/\bTRACE(?:\s+(?:NO|NUMBER))?\s*(?:#\s*:?)?\s*:?\s*(\d{15})(?!\d)/i)?.[1]||null;
  return {name,core,id,entry,isProcessor,known,trace,originalTrace};
}
// Broad processor names and ambiguous common words never establish a financing match by themselves.
const contextOnly=new Set(['paypal','paypal inc','pypl','shopify','square inc','block inc','amzn','amazon payments','square','stripe','everest','samson','slate','reliant','vader','legend','simply','splash','accord','spartan','ram','ebf','sfs','b2c','vcg','tmr','ysc','rcg','vox','pirs','go fund','gofund']);
for (const entry of catalog.entries) {
  const supplied=entry.supplied||{};
  const debits=new Set((supplied.claimedDebitDescriptors||[]).map(normalize));
  const credits=new Set((supplied.claimedCreditDescriptors||[]).map(normalize));
  const sources=[
    [[entry.company,...entry.aliases],entry.identityStatus==='first-party'?'identity':'candidate'],
    [entry.legacyAliases,'legacy'],
    [[supplied.officialName,supplied.legalName,...(supplied.identityAliases||[]),...(supplied.claimedBankDescriptors||[]),...(supplied.claimedDebitDescriptors||[]),...(supplied.claimedCreditDescriptors||[])],'supplied'],
    [supplied.unverifiedAliases||[],'unverified'],
    [[...(entry.research?.candidateNames||[]),...(entry.research?.generatedAliases||[]),...(entry.research?.guideDescriptors||[])],'research']
  ];
  const rank={identity:4,supplied:3,unverified:2,legacy:1,candidate:0,research:0};
  for (const [names,kind] of sources) for (const name of names) {
    const key=normalize(name); if (key.length<3) continue;
    const bucket=aliases.get(key)||new Map(), previous=bucket.get(entry.id);
    const match={entry,kind,creditOnly:credits.has(key)&&!debits.has(key),contextOnly:key.length<4||contextOnly.has(key)||((kind==='research'||entry.identityStatus==='research-candidate')&&(!key.includes(' ')&&key.length<7||processorNames.has(key)))};
    if (!previous||rank[kind]>rank[previous.kind]) bucket.set(entry.id,match);
    aliases.set(key,bucket);
  }
}
const index=new Map();
for(const [key,bucket] of aliases){const token=key.split(' ')[0];const items=index.get(token)||[];items.push([key,bucket]);index.set(token,items);}
const fuzzyIndex=new Map();
for(const [key,bucket] of aliases){
  const compact=key.replace(/ /g,'');if(compact.length<9||compact.length>40||bucket.size!==1)continue;
  const candidate=[...bucket.values()][0];if(candidate.contextOnly||candidate.kind==='research'||candidate.kind==='unverified'||candidate.creditOnly)continue;
  const list=fuzzyIndex.get(compact.length)||[];list.push({compact,candidate});fuzzyIndex.set(compact.length,list);
}
function oneEdit(a,b){
  if(Math.abs(a.length-b.length)>1)return false;
  if(a.length>b.length)[a,b]=[b,a];
  let i=0,j=0,edits=0;
  while(i<a.length&&j<b.length){if(a[i]===b[j]){i++;j++;continue;}if(++edits>1)return false;if(a.length===b.length)i++;j++;}
  return edits+(j<b.length?1:0)===1;
}
function matchFunder(description,fields=parseACH(description)) {
  const normalized=fields.name?normalize(`${fields.name} ${fields.entry}`):normalize(description), padded=` ${normalized} `, context=financingContext.test(normalized);
  if((ordinary.test(normalized)||ordinaryContext.test(normalized))&&!mcaProduct.test(normalized))return null;
  if(fields.isProcessor&&!mcaProduct.test(normalized))return null;
  const matches=[];
  for(const [key,bucket] of [...new Set(normalized.split(' '))].flatMap(t=>index.get(t)||[])){
    if(![...bucket.values()].some(m=>!m.contextOnly||context))continue;
    const needle=` ${key} `;
    for(let offset=padded.indexOf(needle);offset!==-1;offset=padded.indexOf(needle,offset+1))matches.push({key,bucket,start:offset+1,end:offset+1+key.length});
  }
  if(matches.length){
    // Discard only overlapping substrings, not a separate mention of another entity.
    const choices=new Map();
    for(const occurrence of matches){
      const {key,bucket,start,end}=occurrence;
      if(matches.some(m=>m.key.length>key.length&&m.start<=start&&m.end>=end))continue;
      for(const [id,match] of bucket){if(match.contextOnly&&!context)continue;const prev=choices.get(id);if(!prev||prev.key.length<key.length)choices.set(id,{...match,key});}
    }
    // A new unverified alias cannot override an existing exact catalog match.
    const original=[...choices].filter(([,m])=>m.entry.identityStatus!=='research-candidate'&&m.kind!=='research');
    if(original.length===1&&[...choices.values()].every(m=>m.key===original[0][1].key||m.entry.identityStatus==='research-candidate'&&m.key.length<original[0][1].key.length)){choices.clear();choices.set(...original[0]);}
    if(choices.size!==1)return {company:'Ambiguous financing descriptor',key:'ambiguous',legacy:true,ambiguous:true,products:[]};
    const {entry,kind,creditOnly,contextOnly:ambiguousAlias}=choices.values().next().value;
    return {company:entry.company,key:entry.id,legacy:kind!=='identity'||creditOnly||ambiguousAlias,identity:entry.identityStatus,products:entry.products,aliasType:kind,creditOnly,ambiguousAlias};
  }
  if(fields.name){
    const key=normalize(fields.name).replace(/ /g,'');
    if(key.length>=9&&key.length<=40){
      const found=new Map();for(const len of [key.length-1,key.length,key.length+1])for(const {compact,candidate} of fuzzyIndex.get(len)||[])if(oneEdit(key,compact))found.set(candidate.entry.id,candidate.entry);
      if(found.size===1){const entry=found.values().next().value;return {company:entry.company,key:entry.id,legacy:true,identity:entry.identityStatus,products:entry.products,aliasType:'fuzzy'};}
    }
  }
  if(generic.test(normalized))return {company:'Unidentified financing',key:`unknown:${normalized.replace(/\b\d+\b/g,'').replace(/\s+/g,' ').trim()}`,legacy:true,products:[]};
  return null;
}
const datePrefix=/^\s*(?:(\d{4})-(\d{2})-(\d{2})|(\d{1,2})[/-](\d{1,2})(?:[/-](\d{4}|\d{2}))?)\s+/;
function day(iso){if(!/^\d{4}-\d{2}-\d{2}$/.test(iso||''))return null;const d=new Date(`${iso}T00:00:00Z`);return Number.isFinite(d.getTime())&&d.toISOString().slice(0,10)===iso?d.getTime()/86400000:null;}
function dateOf(match,end){const endDay=day(end);if(endDay===null)return null;let year=match[1]||match[6]||end.slice(0,4);if(year.length===2)year=`20${year}`;let m=match[2]||match[4],d=match[3]||match[5];let result=`${year}-${m.padStart(2,'0')}-${d.padStart(2,'0')}`;if(!match[1]&&!match[6]&&day(result)>endDay)result=`${Number(year)-1}-${m.padStart(2,'0')}-${d.padStart(2,'0')}`;const actual=day(result);return actual!==null&&actual<=endDay&&actual>=endDay-62?result:null;}
// Strict amount grammar; references and dates cannot be mistaken for dollars.
const amountPattern=/(?<![\w./])(?:\(\s*\$?(?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2}\s*\)|[-+]?\s*\$?(?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2})(?![\w./])/g;
function parseAmount(value){const compact=value.replace(/[$,\s()]/g,'');const n=Number(compact);if(!Number.isFinite(n)||Math.abs(n)>1e9)return null;return {cents:Math.round(Math.abs(n)*100),sign:/[-(]/.test(value)?'debit':/^\s*\+/.test(value)?'credit':null};}
function learningIndex(rules){
  const index=new Map();
  for(const r of Array.isArray(rules)?rules:[]){
    const name=normalize(r?.originator_name), id=String(r?.originator_id||'').toUpperCase();
    if(name.length<3||!/[a-z]/.test(name)||!/^[A-Z0-9]{10}$/.test(id)||/^XX/.test(id)||!['confirmed_mca','rejected_mca'].includes(r?.decision))continue;
    if(r.decision==='confirmed_mca'&&(!r.funder_name||typeof r.funder_name!=='string'))continue;
    const key=`${name}:${id}`;
    // Conflicting snapshot entries are ignored instead of guessing precedence.
    if(index.has(key))index.set(key,null);else index.set(key,r);
  }
  const identities=new Map();
  for(const r of index.values())if(r){const id=String(r.originator_id).toUpperCase(), label=r.decision==='rejected_mca'?'rejected':normalize(r.funder_name);const set=identities.get(id)||new Set();set.add(label);identities.set(id,set);}
  for(const [key,r] of index)if(r&&identities.get(String(r.originator_id).toUpperCase())?.size>1)index.set(key,{...r,sharedIdentityConflict:true});
  return index;
}
function extractMCA(text, statementEnd, learningRules=[]) {
  const learned=learningIndex(learningRules);
  const hits=new Map(), settlements=[];let section=null,balanceColumn=false;
  const lines=String(text||'').split(/\r?\n/);
  for(let i=0;i<lines.length;i++){
    let line=lines[i].trim();if(!line)continue;
    const sourceLine=i+1, transactionLine=line;
    // Attach only explicitly labelled ACH continuation lines to a dated transaction.
    if(datePrefix.test(line)){let continuations=0;while(continuations++<12&&i+1<lines.length&&/^\s*(?:ORIG\s+(?:CO\s+NAME|ID)|DESC\s+DATE|CO\s+ENTRY\s+DESCR|SEC|TRACE\s*#|ORIG(?:INAL)?\s+TRACE(?:\s+(?:NO|NUMBER))?|IND\s+(?:NAME|ID)|INDN|CO\s+ID|DES)\s*[:#]/i.test(lines[i+1]))line+=' '+lines[++i].trim();}
    const norm=normalize(line);
    if(/^(?:electronic withdrawals|withdrawals(?: and other debits)?|ach debits|debits|checks paid|other withdrawals|payments and withdrawals)$/.test(norm)){section='debit';balanceColumn=false;continue;}
    if(/^(?:deposits(?: and additions| and other credits| and credits)?|electronic deposits|ach credits|credits|other credits)$/.test(norm)){section='credit';balanceColumn=false;continue;}
    if(/^(?:date|posting date) (?:description|transaction description|transaction|details) (?:amount|debit|credit) (?:running )?balance$/.test(norm)){balanceColumn=true;continue;}
    if(/^(?:total |ending balance|closing balance|beginning balance|opening balance|account summary|statement summary|daily balance|fees|page \d)/.test(norm)){section=null;balanceColumn=false;continue;}
    const dm=line.match(datePrefix), description=dm?line.slice(dm[0].length):line;
    const amountText=dm?transactionLine.slice(dm[0].length):transactionLine;
    const amounts=[...amountText.matchAll(amountPattern)];
    const token=amounts.length===1?amounts[0]:balanceColumn&&amounts.length===2?amounts[0]:null;
    const amount=token?parseAmount(token[0]):null;
    // Remove monetary columns, never ACH identifiers, before identifying the counterparty.
    const identityText=token?amountText.replace(amountPattern,' ').trim()+' '+description.slice(amountText.length).trim():description;
    const normalized=normalize(description), fields=parseACH(identityText);let match=matchFunder(identityText,fields);
    const classificationText=fields.name?normalize(`${fields.name} ${fields.entry}`):normalized;
    const excluded=(ordinary.test(classificationText)||ordinaryContext.test(classificationText)||/\b(?:paypal|stripe|square|shopify|toast|amazon payments|merchant service|cardconnect)\b/.test(classificationText)&&!financingContext.test(classificationText))&&!mcaProduct.test(classificationText);
    if(!match&&dm&&!excluded&&ach.test(normalized)&&fields.core){
      // Unknown ACH activity is only reported after a repeat pattern, never from one generic debit.
      const core=fields.name?normalize(fields.name):fields.core.replace(/\b(?:ach|ccd|ctx|web|ppd|tel|eft|debit|credit|withdrawal|payment|pmt|recurring)\b|\b\d+(?: \d+)?\b/g,' ').replace(/\s+/g,' ').trim();
      if(core.length>=3)match={company:'Unidentified ACH originator',key:`unknown:${core}:${fields.id||''}`,legacy:true,products:[],behaviorOnly:true};
    }
    // Exact explicit ACH name + complete ID only; no substring or ID-only learning.
    const rule=fields.name&&fields.id?learned.get(`${normalize(fields.name)}:${fields.id}`):null;
    const unidentified=!match||match.behaviorOnly||match.key.startsWith('unknown:');
    const learnedConflict=!!(rule?.sharedIdentityConflict||rule?.decision==='confirmed_mca'&&(excluded||fields.isProcessor||!unidentified&&normalize(match.company)!==normalize(rule.funder_name)));
    if(rule?.decision==='confirmed_mca'&&!learnedConflict&&unidentified){
      match={company:rule.funder_name,key:`unknown:learned:${normalize(fields.name)}:${fields.id}`,legacy:true,products:[],aliasType:'manual-learning'};
    }
    const isReturn=reversal.test(classificationText);
    const date=dm?dateOf(dm,statementEnd):null;
    const explicit=/\b(?:ach debit|electronic debit|auto debit|withdrawal|withdrawals)\b/.test(normalized)?'debit':/\b(?:ach credit|electronic credit|funding deposit|direct deposit)\b/.test(normalized)?'credit':null;
    const indicators=[amount?.sign,explicit,section].filter(Boolean),direction=indicators.length&&indicators.every(x=>x===indicators[0])?indicators[0]:null;
    // Ordinary settlement credits are not funders. Keep only local, dated, explicitly labelled evidence.
    const settlement=classificationText.match(/\b(stripe|square|toast|shopify|paypal|clover|worldpay|fiserv|elavon|cardconnect)\s+(?:merchant\s+)?(?:payout|settlement|card settlement|card sales deposit)\b/);
    if(date&&amount?.cents&&direction==='credit'&&!isReturn&&settlement&&!financingContext.test(classificationText))settlements.push({date,cents:amount.cents,processor:settlement[1]});
    if(!match)continue;
    // No ordinary processor activity inferred as financing from the processor brand.
    if(!dm&&!generic.test(normalized)&&!repayment.test(normalized)&&!isReturn)continue;
    if(direction==='credit'&&!isReturn&&!fundingCredit.test(normalized))continue;
    const group=hits.get(match.key)||{match,rows:[],credits:[],returns:[],unresolved:false,returnSeen:false};hits.set(match.key,group);
    if(isReturn){group.returnSeen=true;const code=classificationText.match(/\br(?:01|02|07|08|09|10|11|29)\b/)?.[0]?.toUpperCase();group.returns.push({date,code,line:sourceLine,cents:amount?.cents,direction,originalTrace:fields.originalTrace,originatorId:fields.id});continue;}
    if(direction==='credit'){if(date&&amount?.cents)group.credits.push({date,cents:amount.cents,line:sourceLine});continue;}
    if(!date||!amount||!amount.cents||direction!=='debit'){group.unresolved=true;continue;}
    const product=mcaProduct.test(classificationText)?'MCA':/\brevenue based financing\b/.test(classificationText)?'RBF':/\b(?:business loan|loan payment|loan repayment)\b/.test(classificationText)?'loan':'unknown';
    // Only safe transaction evidence is persisted. Raw bank descriptions/account identifiers stay in original document.
    group.rows.push({learningDecision:rule?.decision,learningConflict:learnedConflict,date,cents:amount.cents,line:sourceLine,trace:fields.trace,product,originatorId:fields.id,originatorName:fields.name?normalize(fields.name):null,observedId:fields.known.length>0,processor:fields.isProcessor,repayment:repayment.test(classificationText)||generic.test(classificationText)||explicit==='debit',trustedIdentity:!match.legacy,aliasType:match.aliasType,creditOnly:!!match.creditOnly});
  }
  // A funding credit followed by lower settlement deposits is only a review signal.
  // Require a single funding credit, no observed repayment, and comparable actual weekdays.
  for(const group of hits.values())if(group.credits.length===1&&!group.rows.length&&!group.returnSeen&&!group.unresolved&&group.credits[0].cents>=1000000){
    const credit=group.credits[0], pivot=day(credit.date), byProcessor=new Map();
    for(const row of settlements){const d=day(row.date);if(!d||d===pivot||Math.abs(d-pivot)>21)continue;const weekday=new Date(d*86400000).getUTCDay();if(weekday===0||weekday===6)continue;const dates=byProcessor.get(row.processor)||new Map();dates.set(d,(dates.get(d)||0)+row.cents);byProcessor.set(row.processor,dates);}
    for(const dates of byProcessor.values()){
      const pairs=[];for(const [d,before] of dates)if(d<pivot&&d>=pivot-14){const afterDay=d+14;if(afterDay>pivot&&dates.has(afterDay))pairs.push([before,dates.get(afterDay)]);}
      if(pairs.length<8)continue;
      const before=pairs.reduce((n,p)=>n+p[0],0),after=pairs.reduce((n,p)=>n+p[1],0);
      if(before>0&&after/before<=0.9&&pairs.filter(([b,a])=>a<b).length>=Math.ceil(pairs.length*0.75)){group.settlementDropReview=true;break;}
    }
  }
  return [...hits.values()];
}
// US Reserve Bank standard holidays. Saturday holidays do not close Friday;
// Sunday holidays are observed Monday. Source: https://www.frbservices.org/about/holiday-schedules/
// This is a settlement-calendar heuristic, not a guarantee of bank posting dates.
const holidayCache=new Map();
function bankingHolidays(year){
  if(holidayCache.has(year))return holidayCache.get(year);
  const holidays=new Set(), date=(month,d)=>Date.UTC(year,month-1,d)/86400000, weekday=d=>new Date(d*86400000).getUTCDay();
  const fixed=(m,d)=>{const n=date(m,d);holidays.add(n+(weekday(n)===0?1:0));};
  const nth=(m,w,n)=>{const first=date(m,1);holidays.add(first+(w-weekday(first)+7)%7+7*(n-1));};
  fixed(1,1);nth(1,1,3);nth(2,1,3);const may=date(5,31);holidays.add(may-(weekday(may)+6)%7);
  if(year>=2022)fixed(6,19);fixed(7,4);nth(9,1,1);nth(10,1,2);fixed(11,11);nth(11,4,4);fixed(12,25);
  holidayCache.set(year,holidays);return holidays;
}
function bankingDay(d){const date=new Date(d*86400000), w=date.getUTCDay();return w!==0&&w!==6&&!bankingHolidays(date.getUTCFullYear()).has(d);}
function businessDistance(a,b){if(!Number.isInteger(a)||!Number.isInteger(b)||b<a)return Infinity;let count=0;for(let d=a+1;d<=b;d++)if(bankingDay(d))count++;return count;}
function inferCadence(rows){
  const dates=[...new Set(rows.map(r=>r.date))].sort(),days=dates.map(day);if(days.length<3||days.some(d=>d===null))return undefined;
  const gaps=days.slice(1).map((d,i)=>d-days[i]);const span=days.at(-1)-days[0];
  const share=fn=>gaps.filter(fn).length/gaps.length;
  if(days.length>=4&&span>=3&&share((g,i)=>g>=1&&(g<=3||g<=5&&businessDistance(days[i],days[i+1])===1))>=0.8&&days.every((d,i)=>!i||d-days[i-1]<=5&&businessDistance(days[i-1],d)<=2))return 'daily';
  if(span>=12&&share(g=>g>=6&&g<=8)>=0.8)return 'weekly';
  if(span>=26&&share(g=>g>=13&&g<=15)>=0.8)return 'biweekly';
  if(span>=26&&share(g=>g>=13&&g<=17)>=0.8&&dates.some(d=>/-(?:01|15|16|30|31)$/.test(d)))return 'semimonthly';
  if(span>=54&&share(g=>g>=27&&g<=33)>=0.8)return 'monthly';
  return 'irregular';
}
// Exact original trace, unique debit and unique claim, same account and same funder group.
// History is restricted to non-duplicated complete statement months. No automatic netting.
function linkReturns(group,rows,prior){
  const events=group.returns||[], byTrace=new Map(), claims=new Map();
  const sourceRows=prior?.rows||rows, sourceReturns=prior?.returns||events;
  for(const row of sourceRows)if(row.trace){const list=byTrace.get(row.trace)||[];list.push(row);byTrace.set(row.trace,list);}
  for(const event of sourceReturns)if(event.originalTrace)claims.set(event.originalTrace,(claims.get(event.originalTrace)||0)+1);
  return events.map(event=>{
    const candidates=byTrace.get(event.originalTrace)||[], row=candidates[0];
    const linked=event.direction==='credit'&&day(event.date)!==null&&event.cents>0&&candidates.length===1&&claims.get(event.originalTrace)===1&&row.date<event.date&&row.cents===event.cents&&(!event.originatorId||!row.originatorId||event.originatorId===row.originatorId);
    return {date:event.date,code:event.code,line:event.line,amount:event.cents?event.cents/100:undefined,linkedDebitLine:linked?row.line:undefined,linkedDebitDate:linked?row.date:undefined,linkedDebitPeriod:linked?row.date.slice(0,7):undefined};
  });
}
// Compare observed name streams with the same exact full ID. An amount alone is never a link.
function identityTransitions(rows){
  const groups=new Map();
  for(const r of rows){if(!r.originatorName||!/^[A-Z0-9]{10}$/.test(r.originatorId||'')||/^XX/.test(r.originatorId)||r.processor||r.learningConflict||r.learningDecision==='rejected_mca')continue;
    const key=JSON.stringify([r.originatorId,r.originatorName,r.cents]);const list=groups.get(key)||[];list.push(r);groups.set(key,list);}
  const byId=new Map();for(const list of groups.values()){list.sort((a,b)=>a.date.localeCompare(b.date));const cadence=inferCadence(list);const key=list[0].originatorId, all=byId.get(key)||[];all.push({list,cadence});byId.set(key,all);}
  const result=[];for(const all of byId.values()){if(all.length!==2)continue;all.sort((a,b)=>a.list[0].date.localeCompare(b.list[0].date));const [a,b]=all, first=a.list[0], last=a.list.at(-1), next=b.list[0];
    if(!a.cadence||a.cadence==='irregular'||!b.cadence||b.cadence==='irregular'||first.originatorName===next.originatorName||first.cents!==next.cents||a.cadence!==b.cadence||last.date>=next.date)continue;
    const gap=day(next.date)-day(last.date);if(a.cadence==='daily'?businessDistance(day(last.date),day(next.date))>2||gap>5:a.cadence==='weekly'?gap>9:gap>35)continue;
    result.push({originatorId:first.originatorId,priorName:first.originatorName,newName:next.originatorName,lastPriorDate:last.date,firstNewDate:next.date,payment:first.cents/100,frequency:a.cadence});if(result.length>=20)break;
  }return result;
}
function positionCandidates(rows){
  // Subseries are evidence inside the parent observation, not additional obligations.
  const buckets=new Map();
  for(const row of rows){const key=JSON.stringify([row.originatorId||null,row.cents]);const list=buckets.get(key)||[];list.push(row);buckets.set(key,list);}
  const candidates=[...buckets.values()].filter(list=>{const cadence=inferCadence(list);return list.length>=3&&cadence&&cadence!=='irregular'&&new Set(list.map(r=>r.date)).size===list.length;});
  // Bound candidate comparison to protect large batch scans; never manufacture positions.
  if(candidates.length>100)return [];
  const dates=candidates.map(list=>new Set(list.map(r=>r.date)));
  const overlapping=candidates.filter((a,i)=>dates.some((b,j)=>i!==j&&a.filter(r=>b.has(r.date)).length>=2));
  return overlapping.slice(0,20).map((list,i)=>({candidate:i+1,payment:list[0].cents/100,frequency:inferCadence(list),count:list.length,firstPayment:list[0].date,lastPayment:list.at(-1).date,evidence:list.slice(0,100).map(r=>({date:r.date,amount:r.cents/100,line:r.line}))}));
}
function conditionalForecast(rows,frequency,statement){
  const end=day(statement.statement_end), last=day(rows.at(-1)?.date), dt=new Date(end*86400000);
  if(end===null||last===null||dt.getUTCDate()!==new Date(Date.UTC(dt.getUTCFullYear(),dt.getUTCMonth()+1,0)).getUTCDate())return undefined;
  const firstNext=Date.UTC(dt.getUTCFullYear(),dt.getUTCMonth()+1,1)/86400000, lastNext=Date.UTC(dt.getUTCFullYear(),dt.getUTCMonth()+2,0)/86400000;
  const nextPeriod=new Date(firstNext*86400000).toISOString().slice(0,7);
  let count=0;
  if(frequency==='daily'){
    if(rows.length<8||businessDistance(last,end)>2)return undefined;
    for(let d=firstNext;d<=lastNext;d++)if(bankingDay(d))count++;
  }else if(frequency==='weekly'||frequency==='biweekly'){
    const step=frequency==='weekly'?7:14;
    if(rows.length<3||end-last>=step+2)return undefined;
    // Keep scheduled weekday anchored to the observed date; adjust a holiday to next banking day.
    for(let d=last+step;d<=lastNext;d+=step){let posting=d;while(!bankingDay(posting))posting++;if(posting>=firstNext&&posting<=lastNext)count++;}
  }else return undefined;
  const cents=rows[0].cents*count;if(!count||!Number.isSafeInteger(cents))return undefined;
  return {period:nextPeriod,amount:cents/100,paymentCount:count,basis:'fixed-schedule-if-continues'};
}
function summarizeStatements(statements,historyStatements=statements){
  // Cross-period cadence requires a bank and complete account identifier. Last-four masks never establish continuity.
  const history=new Map(), accountMonths=new Map(), accountRows=new Map();
  const accountKey=s=>s.bank&&/^\d{5,20}$/.test(s.account||'')?JSON.stringify([s.bank,s.account]):null;
  const completeHistory=[...new Set([...historyStatements,...statements])].filter(s=>!s.is_mtd&&day(s.statement_end)!==null&&accountKey(s));
  for(const s of completeHistory){const key=accountKey(s), months=accountMonths.get(key)||new Map(), period=s.statement_end.slice(0,7);months.set(period,(months.get(period)||0)+1);accountMonths.set(key,months);}
  const duplicateAccount=s=>[...(accountMonths.get(accountKey(s))?.values()||[])].some(n=>n>1);
  const usableHistory=completeHistory.filter(s=>!duplicateAccount(s));
  for(const s of usableHistory){const key=accountKey(s), list=accountRows.get(key)||[];for(const g of s.mca_hits||[])if(!g.unresolved&&!g.returnSeen&&!g.match.ambiguous)list.push(...g.rows.filter(r=>r.date.startsWith(s.statement_end.slice(0,7))));accountRows.set(key,list);}
  const switches=new Map([...accountRows].map(([key,rows])=>[key,identityTransitions(rows)]));
  const historyKey=(statement,group)=>statement.bank&&/^\d{5,20}$/.test(statement.account||'')&&!group.match.ambiguous ? JSON.stringify([statement.bank,statement.account,group.match.key]) : null;
  for(const statement of usableHistory)for(const group of statement.mca_hits||[]){
    const key=historyKey(statement,group);if(!key)continue;
    const entry=history.get(key)||{rows:[],credits:[],returns:[],returnSeen:false,unresolved:false};history.set(key,entry);
    entry.rows.push(...group.rows.filter(r=>r.date.startsWith(String(statement.statement_end||'').slice(0,7))));
    entry.credits.push(...(group.credits||[]).filter(r=>r.date?.startsWith(statement.statement_end.slice(0,7))));entry.returns.push(...(group.returns||[]));
    entry.returnSeen ||= group.returnSeen;entry.unresolved ||= group.unresolved;
  }
  const observations=[];
  for(const statement of statements){
    const period=day(statement.statement_end)!==null?statement.statement_end.slice(0,7):undefined;
    for(const group of statement.mca_hits||[]){
      const {match}=group;
      // No guessed cross-month allocation, overlapping statement copies or partial MTD in monthly burden.
      const rows=group.rows.filter(r=>period&&r.date.startsWith(period)).sort((a,b)=>a.date.localeCompare(b.date)||a.line-b.line);
      const distinct=new Set(rows.map(r=>`${r.date}:${r.cents}`));
      const ambiguous=distinct.size!==rows.length;
      const prior=history.get(historyKey(statement,group));
      const returnEvents=linkReturns(group,rows,statement.is_mtd?undefined:prior);
      const linkedReturns=returnEvents.filter(e=>e.linkedDebitLine!==undefined);
      const unresolvedReturn=group.returnSeen||!!prior?.returnSeen;
      const balanceMismatch=[statement.beginning,statement.deposits,statement.withdrawals,statement.ending].every(Number.isFinite)&&Math.abs(Math.round((statement.beginning+statement.deposits-statement.withdrawals-statement.ending)*100))>1;
      const incomplete=duplicateAccount(statement)||group.unresolved||unresolvedReturn||ambiguous||balanceMismatch||!period||statement.is_mtd||rows.length!==group.rows.length||!statement.account;
      const cadenceRows=prior&&!prior.unresolved&&!prior.returnSeen?prior.rows:rows;
      const frequency=inferCadence(cadenceRows);
      const idCount=new Set(cadenceRows.map(r=>r.originatorId).filter(Boolean)).size;
      const transitions=(switches.get(accountKey(statement))||[]).filter(t=>rows.some(r=>r.originatorId===t.originatorId&&r.cents===Math.round(t.payment*100)&&((r.originatorName===t.priorName&&r.date===t.lastPriorDate)||(r.originatorName===t.newName&&r.date===t.firstNewDate))));
      if(match.behaviorOnly&&!transitions.length&&!(frequency==='daily'&&new Set(cadenceRows.map(r=>r.date)).size>=8||frequency==='weekly'&&new Set(cadenceRows.map(r=>r.date)).size>=3||frequency==='biweekly'&&new Set(cadenceRows.map(r=>r.date)).size>=3||frequency==='monthly'&&new Set(cadenceRows.map(r=>r.date)).size>=3)&&!group.credits?.length)continue;
      const learningConflict=rows.some(r=>r.learningConflict||r.learningDecision==='rejected_mca');
      const strong=!learningConflict&&match.identity==='first-party'&&!match.ambiguous&&rows.length>=1&&cadenceRows.length>=3&&frequency&&frequency!=='irregular'&&cadenceRows.every(r=>r.repayment&&r.trustedIdentity)&&!incomplete&&idCount<=1;
      // Product classification needs transaction-specific evidence plus known compatible product.
      const types=new Set(rows.map(r=>r.product));let product=types.size===1?[...types][0]:'unknown';
      if(product==='MCA'&&!match.products.includes('mca'))product='unknown';
      if(product==='RBF'&&!match.products.includes('rbf'))product='unknown';
      if(product==='loan'&&!match.products.includes('loan'))product='unknown';
      const values=rows.map(r=>r.cents);const uniform=values.length&&values.every(v=>v===values[0]);
      const reasonCodes=[...(duplicateAccount(statement)?['overlapping-statement-copies-review']:[]),...(match.behaviorOnly?['recurring-ach-review']:[]),...(idCount>1?['multiple-originator-ids-review']:[]),...(rows.some(r=>r.observedId)?['public-originator-id-observation']:[]),...(rows.some(r=>r.processor)?['shared-processor-review']:[]),...(balanceMismatch?['statement-balance-mismatch']:[]),...(group.credits?.length?['possible-funding-credit-review']:[]),...(group.settlementDropReview?['possible-split-funding-settlement-drop-review']:[]),...(group.returns||[]).filter(r=>r.code).map(r=>`ach-return-${r.code}`),...(!strong||product==='unknown'?['review-required']:[]),...(rows.some(r=>!r.trustedIdentity)?['alias-not-independently-verified']:[]),...(rows.some(r=>r.creditOnly)?['claimed-credit-descriptor-on-debit']:[]),...(group.unresolved?['unresolved-row']:[]),...(unresolvedReturn?['unresolved-return']:[]),...(ambiguous?['same-day-identical-debits']:[]),...(!statement.account?['account-unverified']:[]),...(statement.is_mtd?['partial-period']:[]),...(rows.length!==group.rows.length?['outside-statement-month']:[]),...(product==='unknown'?['product-unverified']:[]),...(!uniform&&rows.length?['variable-payments-or-multiple-positions']:[])];
      const allRows=prior?.rows||rows;
      const creditLead=(prior?.credits||group.credits||[]).some(c=>allRows.some(r=>day(r.date)>day(c.date)&&businessDistance(day(c.date),day(r.date))<=5));
      const catchUp=(prior?.returns||group.returns||[]).some(e=>e.date&&['R01','R09'].includes(e.code)&&allRows.some(r=>day(r.date)>day(e.date)&&businessDistance(day(e.date),day(r.date))<=3&&allRows.some(p=>day(p.date)<day(e.date)&&r.cents===2*p.cents)));
      if(creditLead)reasonCodes.push('funding-credit-followed-by-debits-review');
      if(catchUp)reasonCodes.push('possible-catch-up-payment-review');
      if(linkedReturns.length)reasonCodes.push('explicit-ach-return-link');
      if(linkedReturns.some(r=>r.linkedDebitPeriod!==period))reasonCodes.unshift('cross-statement-ach-return-link');
      if(transitions.length)reasonCodes.unshift('possible-originator-name-switch-review');
      const creditDates=new Set((prior?.credits||group.credits||[]).map(c=>c.date));
      const debitDates=allRows.map(r=>r.date).sort();
      const creditCadence=inferCadence(prior?.credits||group.credits||[]);
      if(creditDates.size>=3&&creditCadence&&creditCadence!=='irregular'&&frequency&&frequency!=='irregular'&&allRows.length>=3&&[...creditDates].some(d=>d>=debitDates[0]&&d<=debitDates.at(-1)))reasonCodes.push('recurring-financing-credits-and-debits-review');
      if(rows.some(r=>r.learningDecision==='confirmed_mca'))reasonCodes.unshift('manual-originator-confirmation-review');
      if(rows.some(r=>r.learningDecision==='rejected_mca'))reasonCodes.unshift('manual-originator-rejection-review');
      if(rows.some(r=>r.learningConflict))reasonCodes.unshift('manual-originator-conflict-review');
      if(rows.some(r=>r.aliasType==='fuzzy'))reasonCodes.push('fuzzy-originator-match-review');
      const sameDay=new Map();for(const r of rows){const amounts=sameDay.get(r.date)||new Set();amounts.add(r.cents);sameDay.set(r.date,amounts);}
      const candidates=positionCandidates(rows);
      if(candidates.length||[...sameDay.values()].filter(v=>v.size>1).length>=2)reasonCodes.push('possible-overlapping-positions-review');
      const chronological=[...allRows].sort((a,b)=>a.date.localeCompare(b.date));
      if(chronological.length>=6){const first=chronological[0].cents,last=chronological.at(-1).cents;const split=chronological.findIndex(r=>r.cents!==first);if(first!==last&&split>=3&&chronological.length-split>=3&&chronological.slice(split).every(r=>r.cents===last))reasonCodes.push('possible-payment-adjustment-review');}
      if(creditLead&&frequency&&frequency!=='irregular'&&allRows.length>=3){
        const earliest=allRows.map(r=>r.date).sort()[0];
        if((prior?.credits||group.credits||[]).some(c=>c.date<earliest&&businessDistance(day(c.date),day(earliest))<=5))reasonCodes.push('possible-new-funding-series-review');
      }
      const latestPeriod=[...(accountMonths.get(accountKey(statement))?.keys()||[])].sort().at(-1);
      // No automatic payoff: absence from a later selected month is an observation, not a closed position.
      if(period&&latestPeriod&&period<latestPeriod&&rows.length>=3&&frequency&&frequency!=='irregular'&&prior&&!prior.unresolved&&!prior.returnSeen&&usableHistory.some(s=>accountKey(s)===accountKey(statement)&&s.statement_end.startsWith(latestPeriod)&&!(s.mca_hits||[]).some(g=>g.match.key===match.key)))reasonCodes.push('not-observed-in-latest-statement-review');
      const forecast=strong&&product==='MCA'&&uniform&&period===latestPeriod&&!transitions.length&&!reasonCodes.some(code=>['possible-overlapping-positions-review','recurring-financing-credits-and-debits-review','possible-payment-adjustment-review'].includes(code))&&accountKey(statement)&&[statement.beginning,statement.deposits,statement.withdrawals,statement.ending].every(Number.isFinite)?conditionalForecast(rows,frequency,statement):undefined;
      const signalScore=Math.min(100,(match.behaviorOnly?0:match.legacy?20:35)+(product==='MCA'?25:0)+(frequency&&frequency!=='irregular'?25:0)+(rows.some(r=>r.observedId)?10:0)+(group.credits?.length?5:0));
      observations.push({signalScore,conditionalForecast:forecast,identityTransitionCandidates:transitions.map(({lastPriorDate,firstNewDate,payment,frequency})=>({lastPriorDate,firstNewDate,payment,frequency})),fundingCredits:(group.credits||[]).slice(0,100).map(r=>({date:r.date,amount:r.cents/100,line:r.line})),returnEvents:returnEvents.slice(0,100),positionCandidates:candidates,grossDebitTotal:linkedReturns.some(e=>e.linkedDebitPeriod===period)&&rows.length?rows.reduce((sum,r)=>sum+r.cents,0)/100:undefined,linkedReturnTotal:linkedReturns.some(e=>e.linkedDebitPeriod===period)?linkedReturns.filter(e=>e.linkedDebitPeriod===period).reduce((sum,r)=>sum+Math.round(r.amount*100),0)/100:undefined,company:match.company,product,confidence:strong&&product!=='unknown'&&!transitions.length&&!reasonCodes.includes('possible-overlapping-positions-review')&&!reasonCodes.includes('recurring-financing-credits-and-debits-review')?'high-confidence':'suspected',period:statement.is_mtd?undefined:period,payment:uniform?values[0]/100:null,frequency,paymentCount:rows.length||undefined,monthlyTotal:null,paymentMinimum:values.length?values.reduce((a,b)=>Math.min(a,b),Infinity)/100:undefined,paymentMaximum:values.length?values.reduce((a,b)=>Math.max(a,b),0)/100:undefined,observedTotal:!incomplete&&rows.length?values.reduce((a,b)=>a+b,0)/100:undefined,firstPayment:rows[0]?.date,lastPayment:rows.at(-1)?.date,sourceLabel:statement.is_mtd?'MTD':period||'Undated statement',catalogId:match.ambiguous||match.key.startsWith('unknown:')?undefined:match.key,reasonCodes:[...new Set(reasonCodes)],evidence:rows.slice(0,100).map(r=>({date:r.date,amount:r.cents/100,line:r.line})),evidenceTruncated:rows.length>100});
    }
  }
  return observations;
}
module.exports={extractMCA,summarizeStatements,matchFunder,inferCadence,parseACH,catalog,normalize};
