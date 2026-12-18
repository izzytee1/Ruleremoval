"""Exercise the production Node scanner module and the actual Python adapter."""
import asyncio
import json
import subprocess
from pathlib import Path

import pytest

from forge_backend.services.scanner_v44_engine import run_v44_engine, engine_rows_to_companies

ENGINE = Path(__file__).resolve().parents[2] / 'scanner_engine'


def node_checks(code, payload=None):
    result = subprocess.run(['node', '-e', "const m=require('./mca_detection.cjs'); const assert=require('node:assert/strict');\n"+code],
                            cwd=ENGINE, input=json.dumps(payload), text=True, capture_output=True, timeout=20)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout) if result.stdout.strip() else None


def test_catalog_provenance_and_all_supplied_ids():
    data = json.loads((ENGINE/'funder_directory.json').read_text())
    records = [e['supplied'] for e in data['entries'] if 'supplied' in e]
    assert len(records) == data['suppliedRecordCount'] == 52
    assert {r['id'] for r in records} == {f'MCA-{i:03}' for i in range(1,53)}
    assert all(r['verificationStatus'] == 'not-independently-verified' and r['sourceReferences'] for r in records)
    assert len({e['id'] for e in data['entries']}) == len(data['entries']) >= 499
    assert not any('virginia' in json.dumps(e.get('supplied',{})).lower() for e in data['entries'])
    assert data['researchInputs']['directoryRecords']==358
    assert data['researchInputs']['generatedCandidateRecords']==816
    assert all(not x['auto_confirm'] for x in data['researchInputs']['originatorObservations'])
    assert all(not x['autoMerge'] for e in data['entries'] for x in e.get('research',{}).get('relationships',[]))
    # Every explicitly supplied record remains represented; known processors never become aliases by association.
    node_checks("""
      for(const e of m.catalog.entries.filter(e=>e.supplied)){
        assert(e.supplied.officialName); assert(e.supplied.legalName);
        for(const d of e.supplied.claimedDebitDescriptors) assert.equal(typeof d,'string');
      }
    """)


@pytest.mark.parametrize('description,expected', [
    ('EVEREST BUS FDG ACH DEBIT','Everest Business Funding'),('EBF PARTNERS ACH DEBIT','Everest Business Funding'),
    ('ITRIA VENTURES ACH DEBIT','Biz2Credit'),('CFG Merchant Sol ACHPAYMENT','CFG Merchant Solutions'),
    ('FORWARD FIN USA ACH DEBIT','Forward Financing'),('BYZ FUNDER ACH DEBIT','ByzFunder'),
    ('CLOUD FUND ACH DEBIT','CloudFund'),('FORAFIN ACH DEBIT','Fora Financial'),
    ('FOX CAPITAL ACH DEBIT','Fox Business Funding'),('FUND KITE ACH DEBIT','FundKite'),
    ('HIGHLANDHILLCAP ACH DEBIT','Highland Hill Capital'),('LENDR ONLINE ACH DEBIT','Lendr'),
    ('RAPIDADVANCE ACH DEBIT','Rapid Finance'),('VADER MOUNTAIN ACH DEBIT','Vader Mountain Capital'),
    ('MCA FIXED PMT ACH DEBIT','Reliant Funding'),('PIRS CAP ACH DEBIT','PIRS Capital'),
    ('LEGEND ADV ACH DEBIT','Legend Funding'),('YELLOWSTONE CAPITAL ACH DEBIT','Yellowstone Capital'),
    ('RAM CAPITAL ACH DEBIT','Richmond Capital Group / RCG Advances'),('HARTFORD RECEIVABLES LLC ACH DEBIT','GoFund Advance'),
    ('SHOPIFY PAYOUT',None),('PAYPAL ACH DEBIT',None),('SQUARE INC ACH DEBIT',None),('AMZN ACH DEBIT',None),
    ('ADVANCE AUTO PARTS ACH DEBIT',None),('SLATE ACH DEBIT',None),('LEGEND ACH DEBIT',None),
    ('PAYPAL WORKING CAPITAL ACH DEBIT','PayPal Working Capital'),('NOTKAPITUS ACH DEBIT',None),
    ('Actum Processing ACH DEBIT',None),('KAPITUS EVERest BUS FDG ACH DEBIT','Ambiguous financing descriptor'),
])
def test_descriptor_matching(description, expected):
    assert node_checks("const d=JSON.parse(require('fs').readFileSync(0,'utf8')); console.log(JSON.stringify(m.matchFunder(d)?.company??null));", description) == expected


def test_amount_direction_cadence_and_unverified_aliases():
    node_checks("""
      const dates=['01/05','01/06','01/07','01/08'];
      const make=(name,opts={})=>({statement_end:'2026-01-31',bank:'Chase',account:'12345678',mca_hits:m.extractMCA('Withdrawals\\n'+dates.map(d=>`${d} ${name} 123.45`).join('\\n'),'2026-01-31'),...opts});
      const single=s=>m.summarizeStatements([s])[0];
      const trusted=single(make('BYZFUNDER MCA PAYMENT'));
      assert.equal(trusted.confidence,'high-confidence');assert.equal(trusted.product,'MCA');assert.equal(trusted.frequency,'daily');assert.equal(trusted.observedTotal,493.8);assert.equal(trusted.payment,123.45);assert.equal(trusted.monthlyTotal,null);
      for(const name of ['BYZ FUNDER MCA PAYMENT','EBF PARTNERS ACH DEBIT','PIRS CAP ACH DEBIT','MCA FIXED PAYMENT ACH DEBIT','BYZFUNDER ACH DEBIT']){const r=single(make(name));assert.equal(r.confidence,'suspected');assert.equal(r.monthlyTotal,null);}
      assert(single(make('BYZ FUNDER MCA PAYMENT')).reasonCodes.includes('alias-not-independently-verified'));
      assert(single(make('MCA FIXED PAYMENT ACH DEBIT')).reasonCodes.includes('claimed-credit-descriptor-on-debit'));
      assert.equal(m.extractMCA('Deposits\\n01/05 BYZFUNDER 1000.00','2026-01-31').length,0);
      const credits=m.extractMCA('01/05 BYZFUNDER ACH CREDIT +1000.00','2026-01-31');assert.equal(credits.length,0);
      for(const text of ['Withdrawals\\n01/05 BYZFUNDER MCA PAYMENT 123.45 1000.00','Withdrawals\\n02/30 BYZFUNDER MCA PAYMENT 100.00','01/05 BYZFUNDER 100.00','Withdrawals\\n01/05 BYZFUNDER ACH CREDIT 100.00']){
        const r=single(make('',{mca_hits:m.extractMCA(text,'2026-01-31')}));assert.equal(r.observedTotal,undefined);assert.equal(r.confidence,'suspected');
      }
      const dupe=make('BYZFUNDER MCA PAYMENT');dupe.mca_hits[0].rows.push({...dupe.mca_hits[0].rows[0]});assert.equal(single(dupe).observedTotal,undefined);
      const returned=make('BYZFUNDER MCA PAYMENT');returned.mca_hits[0].returnSeen=true;assert.equal(single(returned).observedTotal,undefined);
      assert.equal(single(make('BYZFUNDER MCA PAYMENT',{is_mtd:true})).observedTotal,undefined);
      assert.equal(single(make('BYZFUNDER MCA PAYMENT',{account:''})).observedTotal,undefined);
      assert.equal(m.inferCadence(['2026-01-01','2026-01-08','2026-01-15'].map(date=>({date}))),'weekly');
      assert.equal(m.inferCadence(['2026-01-01','2026-01-15','2026-01-29'].map(date=>({date}))),'biweekly');
      assert.equal(m.inferCadence(['2026-01-01','2026-02-01','2026-03-01'].map(date=>({date}))),'monthly');
      assert.equal(m.inferCadence([{date:'2026-01-01'}]),undefined);
    """)


def test_scanner_runner_and_adapter_keep_evidence():
    app='Business Name: Acme LLC\nOwner Name: John Smith\nMonthly Revenue: $87,001\nBusiness Address: 123 Main St Miami FL 33101'
    statement='Chase Business Checking\nAccount Number: 1234567890\nStatement Period: 01/01/2026 to 01/31/2026\nCHECKING SUMMARY\nBeginning Balance $1,000.00\nDeposits and Additions $87,500.00\nElectronic Withdrawals $88,000.00\nEnding Balance ($500.00)\nElectronic Withdrawals\n'+ '\n'.join(f'01/{d} BYZ FUNDER ACH DEBIT 123.45' for d in ['05','06','07','08'])
    docs=[{'source_id':'Acme/app.pdf','name':'app.pdf','text':app},{'source_id':'Acme/jan-statement.pdf','name':'jan-statement.pdf','text':statement}]
    row=asyncio.run(run_v44_engine(docs))['rows'][0]
    assert row['_revenueValue']==100000
    assert row['_statementDetails'][0]['deposits']==87500
    details=row['_mcaDetails']
    assert len(details)==1 and details[0]['company']=='ByzFunder'
    assert details[0]['confidence']=='suspected' and details[0]['paymentCount']==4
    assert details[0]['monthlyTotal'] is None
    assert sum(r['amount'] for r in details[0]['evidence'])==pytest.approx(493.8)
    assert all(set(r)=={'date','amount','line'} for r in details[0]['evidence'])
    assert engine_rows_to_companies([row])[0]['staged_data']['mca']==details


def test_adaptive_bank_fields_and_context():
    node_checks(r'''
      assert.equal(m.parseACH('ORIG CO NAME:ONDECK CAPITAL17 ORIG ID:882653807 A DESC DATE:260101').id,'882653807A');
      assert.equal(m.parseACH('MERK FUNDING INC DES:DAILY ID:1234567890 CO ID:MERKFU2726 CCD').id,'MERKFU2726');
      assert.equal(m.parseACH('MCA SERVICING DES:PAY ID:1234567890').id,null);
      assert.equal(m.parseACH('MCA SERVICING DES:PAY CO ID:12345').id,'12345');
      const row=m.extractMCA('Withdrawals\n01/05 120.00\nORIG CO NAME: BYZFUNDER\nORIG ID: ABC1234567\nCO ENTRY DESCR: MCA PAYMENT','2026-01-31')[0];
      assert.equal(row.rows[0].cents,12000);assert.equal(row.rows[0].originatorId,'ABC1234567');assert.equal(row.rows[0].product,'MCA');
      const fuzzy=m.matchFunder('ORIG CO NAME:BYZFUNDERR ORIG ID:ABC1234567');assert.equal(fuzzy?.aliasType,'fuzzy');assert(fuzzy.legacy);
      for(const d of ['Avalara Client T Funding','GUSTO PAYROLL','WEX HEALTH','STRIPE PAYOUT','SQUARE PAYROLL','IRS USATAXPYMT','PAYPAL TRANSFER','MICROSOFT','INTERNAL TRANSFER'])assert.equal(m.matchFunder(d),null,d);
    ''')


def test_unknown_behavior_and_credit_return_evidence():
    node_checks(r'''
      const end='2026-01-31';
      const make=(text,extra={})=>({statement_end:end,bank:'Chase',account:'12345678',mca_hits:m.extractMCA(text,end),...extra});
      const single=s=>m.summarizeStatements([s]);
      const dates=['05','06','07','08','09','12','13','14'];
      const t='Withdrawals\n'+dates.map((d,i)=>`01/${d} ACH DEBIT ZZZUNKNOWN ${100+i}.00`).join('\n');
      const result=single(make(t));assert.equal(result.length,1);assert.equal(result[0].company,'Unidentified ACH originator');assert.equal(result[0].confidence,'suspected');assert.equal(result[0].paymentCount,8);assert.equal(result[0].monthlyTotal,null);assert.equal(result[0].frequency,'daily');
      assert.equal(single(make('Withdrawals\n01/05 ACH DEBIT ZZZUNKNOWN 100.00')).length,0);
      assert.equal(single(make(t.replaceAll('ZZZUNKNOWN','GUSTO PAYROLL'))).length,0);
      const f='Deposits\n01/05 BYZFUNDER MCA FUNDING 10000.00\nWithdrawals\n01/06 BYZFUNDER MCA PAYMENT 100.00\n01/07 BYZFUNDER MCA PAYMENT 100.00\n01/08 BYZFUNDER MCA PAYMENT 100.00\n01/09 BYZFUNDER ACH RETURN R01 100.00\n01/12 BYZFUNDER MCA PAYMENT 200.00';
      const r=single(make(f))[0];assert.equal(r.fundingCredits[0].amount,10000);assert.equal(r.returnEvents[0].code,'R01');assert(r.reasonCodes.includes('possible-catch-up-payment-review'));assert(r.reasonCodes.includes('funding-credit-followed-by-debits-review'));assert.equal(r.observedTotal,undefined);assert.equal(r.confidence,'suspected');
      const mismatch=single(make(t,{beginning:100,deposits:100,withdrawals:100,ending:50}))[0];assert(mismatch.reasonCodes.includes('statement-balance-mismatch'));assert.equal(mismatch.observedTotal,undefined);
      const refs=JSON.stringify(r);assert(!refs.includes('12345678'));assert(!refs.includes('originatorId'));
    ''')


def test_history_separation_and_payment_adjustment():
    node_checks(r'''
      const make=(end,dates,account='12345678',amount=100)=>({statement_end:end,bank:'Chase',account,mca_hits:m.extractMCA('Withdrawals\n'+dates.map(d=>`${d} BYZFUNDER MCA PAYMENT ${amount}.00`).join('\n'),end)});
      const a=make('2025-11-30',['11/21','11/28']),b=make('2025-12-31',['12/05','12/12','12/19']),c=make('2026-01-31',['01/02','01/09','01/16']);
      const r=m.summarizeStatements([b],[a,b,c])[0];assert.equal(r.frequency,'weekly');assert.equal(r.paymentCount,3);assert.equal(r.observedTotal,300);
      const s=make('2026-01-31',['01/02','01/09'],'12345679');assert.equal(m.summarizeStatements([s],[a,b,s])[0].frequency,undefined);
      const e='2026-01-31', t='Withdrawals\n'+['05','06','07','08','09','12'].map((d,i)=>`01/${d} BYZFUNDER MCA PAYMENT ${i<3?100:80}.00`).join('\n');
      const q=m.summarizeStatements([{statement_end:e,bank:'Chase',account:'12345678',mca_hits:m.extractMCA(t,e)}])[0];assert(q.reasonCodes.includes('possible-payment-adjustment-review'));assert.equal(q.monthlyTotal,null);assert.equal(q.payment,null);
    ''')


def test_explicit_return_links_and_no_private_references():
    node_checks(r'''
      const end='2026-01-31', trace='123456789012345';
      const scan=text=>m.summarizeStatements([{statement_end:end,bank:'Chase',account:'12345678',mca_hits:m.extractMCA(text,end)}])[0];
      const debit=`Withdrawals\n01/05 BYZFUNDER MCA PAYMENT 100.00\nTRACE#: ${trace}\n01/06 BYZFUNDER MCA PAYMENT 100.00`;
      const ret=`Deposits\n01/07 BYZFUNDER ACH RETURN R01 100.00\nORIGINAL TRACE: ${trace}`;
      const r=scan(debit+'\n'+ret);assert.equal(r.returnEvents[0].linkedDebitLine,2);assert.equal(r.returnEvents[0].linkedDebitDate,'2026-01-05');assert.equal(r.linkedReturnTotal,100);assert.equal(r.grossDebitTotal,200);assert.equal(r.observedTotal,undefined);assert.equal(r.confidence,'suspected');assert(!JSON.stringify(r).includes(trace));assert(!JSON.stringify(r).includes('originalTrace'));
      for(const text of [ret.replace('100.00','90.00'),ret.replace('ORIGINAL TRACE','TRACE'),ret.replace('Deposits','Withdrawals'),ret+'\n01/08 BYZFUNDER ACH RETURN R01 100.00\nORIGINAL TRACE: '+trace]){const q=scan(debit+'\n'+text);assert.equal(q.linkedReturnTotal,undefined);assert.equal(q.observedTotal,undefined);}
    ''')


def test_overlapping_position_candidates_and_recurring_funding_credits():
    node_checks(r'''
      const end='2026-01-31';const scan=text=>m.summarizeStatements([{statement_end:end,bank:'Chase',account:'12345678',mca_hits:m.extractMCA(text,end)}]);
      const dates=['05','06','07','08','09'];const dual='Withdrawals\n'+dates.flatMap(d=>[`01/${d} BYZFUNDER MCA PAYMENT 100.00`,`01/${d} BYZFUNDER MCA PAYMENT 150.00`]).join('\n');
      const results=scan(dual);assert.equal(results.length,1);const r=results[0];assert.equal(r.positionCandidates.length,2);assert.equal(r.positionCandidates[0].count,5);assert.equal(r.positionCandidates[1].payment,150);assert.equal(r.observedTotal,1250);assert.equal(r.confidence,'suspected');assert.equal(r.monthlyTotal,null);
      const adjusted='Withdrawals\n'+['05','06','07','08','09','12','13','14'].map((d,i)=>`01/${d} BYZFUNDER MCA PAYMENT ${i<4?100:80}.00`).join('\n');assert.equal(scan(adjusted)[0].positionCandidates.length,0);
      const repeated='Deposits\n'+dates.map(d=>`01/${d} BYZFUNDER MCA FUNDING 1000.00`).join('\n')+'\n'+dual;
      assert(scan(repeated)[0].reasonCodes.includes('recurring-financing-credits-and-debits-review'));
      assert(!scan('Deposits\n01/05 BYZFUNDER MCA FUNDING 5000.00\n'+dual)[0].reasonCodes.includes('recurring-financing-credits-and-debits-review'));
    ''')


def test_settlement_drop_is_review_only():
    node_checks(r'''
      const end='2026-01-31';const scan=text=>m.summarizeStatements([{statement_end:end,bank:'Chase',account:'12345678',mca_hits:m.extractMCA(text,end)}]);
      const before=['02','05','06','07','08','09','12','13','14'];const after=['16','19','20','21','22','23','26','27','28'];
      const text='Deposits\n'+before.map(d=>`01/${d} STRIPE PAYOUT 1000.00`).join('\n')+'\n01/15 BYZFUNDER MCA FUNDING 10000.00\n'+after.map(d=>`01/${d} STRIPE PAYOUT 800.00`).join('\n');
      const r=scan(text);assert.equal(r.length,1);assert(r[0].reasonCodes.includes('possible-split-funding-settlement-drop-review'));assert.equal(r[0].confidence,'suspected');assert.equal(r[0].observedTotal,undefined);assert.equal(r[0].monthlyTotal,null);
      for(const v of [text.replaceAll('800.00','1000.00'),text.replace('10000.00','999.00'),text.replaceAll('STRIPE PAYOUT 800.00','SQUARE PAYOUT 800.00'),text+'\nWithdrawals\n01/29 BYZFUNDER MCA PAYMENT 100.00'])assert(!scan(v)[0].reasonCodes.includes('possible-split-funding-settlement-drop-review'));
    ''')


def test_manual_learning_exact_pair_and_conflicts():
    node_checks(r'''
      const end='2026-01-31';
      const rule={originator_name:'ZZZ Hidden Trading',originator_id:'ABC1234567',decision:'confirmed_mca',funder_name:'Verified Example Funding'};
      const text=(name='ZZZ Hidden Trading',id='ABC1234567',entry='PAYMENT')=>`Withdrawals\n01/05 100.00\nORIG CO NAME: ${name}\nORIG ID: ${id}\nCO ENTRY DESCR: ${entry}`;
      const scan=(t,rules=[])=>m.summarizeStatements([{statement_end:end,bank:'Chase',account:'12345678',mca_hits:m.extractMCA(t,end,rules)}]);
      assert.equal(scan(text()).length,0);
      const r=scan(text(),[rule])[0];assert.equal(r.company,'Verified Example Funding');assert.equal(r.confidence,'suspected');assert.equal(r.monthlyTotal,null);assert(r.reasonCodes.includes('manual-originator-confirmation-review'));assert(!JSON.stringify(r).includes('ABC1234567'));
      for(const t of [text('Other Trading'),text('ZZZ Hidden Trading','ABC1234568'),text('ZZZ Hidden Trading','12345'),text().replace('ORIG ID:','IND ID:')])assert.equal(scan(t,[rule]).length,0);
      assert.equal(scan(text(),[{...rule,decision:'revoked'}]).length,0);
      assert.equal(scan(text(),[rule,{...rule,funder_name:'Conflicting'}]).length,0);
      assert.equal(scan(text('GUSTO PAYROLL'),[{...rule,originator_name:'GUSTO PAYROLL'}]).length,0);
      const explicit=text('BYZFUNDER','ABC1234567','MCA PAYMENT');
      const conflict=scan(explicit,[{...rule,originator_name:'BYZFUNDER'}])[0];assert.equal(conflict.company,'ByzFunder');assert.equal(conflict.confidence,'suspected');assert(conflict.reasonCodes.includes('manual-originator-conflict-review'));
      const rejected=scan(explicit,[{...rule,originator_name:'BYZFUNDER',decision:'rejected_mca'}])[0];assert.equal(rejected.company,'ByzFunder');assert(rejected.reasonCodes.includes('manual-originator-rejection-review'));assert.equal(rejected.confidence,'suspected');
      const generic=scan(text('ZZZ Hidden Trading','ABC1234567','MCA PAYMENT'),[rule])[0];assert.equal(generic.company,'Verified Example Funding');assert.equal(generic.product,'unknown');
      assert.equal(scan(text()).length,0); // no process-global learning state
    ''')


def test_learning_snapshot_reaches_real_node_runner_without_changing_revenue():
    statement='Chase Business Checking\nAccount Number: 1234567890\nStatement Period: 01/01/2026 to 01/31/2026\nCHECKING SUMMARY\nBeginning Balance $1,000.00\nDeposits and Additions $87,500.00\nElectronic Withdrawals $88,000.00\nEnding Balance ($500.00)\nElectronic Withdrawals\n01/05 100.00\nORIG CO NAME: ZZZ Hidden Trading\nORIG ID: ABC1234567\nCO ENTRY DESCR: PAYMENT'
    docs=[{'source_id':'Acme/jan.pdf','name':'jan.pdf','text':statement}]
    rules=[{'originator_name':'ZZZ Hidden Trading','originator_id':'ABC1234567','decision':'confirmed_mca','funder_name':'Verified Example Funding'}]
    first=asyncio.run(run_v44_engine(docs))['rows'][0]
    learned=asyncio.run(run_v44_engine(docs,rules))['rows'][0]
    assert not first['_mcaDetails']
    assert learned['_mcaDetails'][0]['company']=='Verified Example Funding'
    assert learned['_mcaDetails'][0]['confidence']=='suspected'
    assert first['_revenueValue']==learned['_revenueValue']
    assert first['_statementDetails']==learned['_statementDetails']
    assert not asyncio.run(run_v44_engine(docs))['rows'][0]['_mcaDetails']


def test_cross_statement_returns_and_duplicate_copy_safeguards():
    node_checks(r'''
      const trace='123456789012345';
      const make=(end,t,account='12345678')=>({statement_end:end,bank:'Chase',account,mca_hits:m.extractMCA(t,end)});
      const jan=make('2026-01-31',`Withdrawals\n01/29 BYZFUNDER MCA PAYMENT 100.00\nTRACE#: ${trace}`);
      const feb=make('2026-02-28',`Deposits\n02/02 BYZFUNDER ACH RETURN R01 100.00\nORIGINAL TRACE: ${trace}`);
      const r=m.summarizeStatements([feb],[jan,feb])[0];assert.equal(r.returnEvents[0].linkedDebitDate,'2026-01-29');assert.equal(r.returnEvents[0].linkedDebitPeriod,'2026-01');assert(r.reasonCodes.includes('cross-statement-ach-return-link'));assert.equal(r.linkedReturnTotal,undefined);assert.equal(r.observedTotal,undefined);assert(!JSON.stringify(r).includes(trace));
      for(const other of [{...jan,account:'12345679'},{...jan,account:'6789'},{...jan,bank:'Other Bank'}])assert.equal(m.summarizeStatements([feb],[other,feb])[0].returnEvents[0].linkedDebitLine,undefined);
      const dup=m.summarizeStatements([feb],[jan,{...jan},feb])[0];assert.equal(dup.returnEvents[0].linkedDebitLine,undefined);assert(dup.reasonCodes.includes('overlapping-statement-copies-review'));
    ''')


def test_originator_switch_uses_identity_cadence_and_account():
    node_checks(r'''
      const make=(end,dates,name,id,account='12345678')=>({statement_end:end,bank:'Chase',account,mca_hits:m.extractMCA('Withdrawals\n'+dates.map(d=>`${d} 125.00\nORIG CO NAME: ${name}\nORIG ID: ${id}\nCO ENTRY DESCR: MCA PAYMENT`).join('\n'),end)});
      const a=make('2026-01-31',['01/27','01/28','01/29','01/30'],'BYZFUNDER','ABC1234567');
      const b=make('2026-02-28',['02/02','02/03','02/04','02/05'],'BYZ FUNDER','ABC1234567');
      const r=m.summarizeStatements([b],[a,b])[0];assert.equal(r.identityTransitionCandidates.length,1);assert.equal(r.identityTransitionCandidates[0].payment,125);assert.equal(r.confidence,'suspected');assert(r.reasonCodes.includes('possible-originator-name-switch-review'));assert(!JSON.stringify(r).includes('ABC1234567'));
      const different=make('2026-02-28',['02/02','02/03','02/04','02/05'],'BYZ FUNDER','ABC1234568');assert.equal(m.summarizeStatements([different],[a,different])[0].identityTransitionCandidates.length,0);
      const masked=make('2026-02-28',['02/02','02/03','02/04','02/05'],'BYZ FUNDER','ABC1234567','6789');assert.equal(m.summarizeStatements([masked],[a,masked])[0].identityTransitionCandidates.length,0);
    ''')


def test_holiday_cadence_and_learning_conflict():
    node_checks(r'''
      // Thanksgiving and the weekend are not missed payments. July 3, 2026 remains a Friday banking day.
      assert.equal(m.inferCadence(['2026-11-24','2026-11-25','2026-11-27','2026-11-30','2026-12-01'].map(date=>({date}))),'daily');
      assert.equal(m.inferCadence(['2026-12-22','2026-12-23','2026-12-24','2026-12-28','2026-12-29'].map(date=>({date}))),'daily');
      const text='Withdrawals\n'+['01/05','01/06','01/07','01/08'].map(d=>`${d} 125.00\nORIG CO NAME: BYZFUNDER\nORIG ID: ABC1234567\nCO ENTRY DESCR: MCA PAYMENT`).join('\n');
      const rules=[{originator_name:'BYZFUNDER',originator_id:'ABC1234567',decision:'confirmed_mca',funder_name:'ByzFunder'},{originator_name:'Different Name',originator_id:'ABC1234567',decision:'confirmed_mca',funder_name:'Different Funder'}];
      const r=m.summarizeStatements([{statement_end:'2026-01-31',bank:'Chase',account:'12345678',mca_hits:m.extractMCA(text,'2026-01-31',rules)}])[0];assert.equal(r.confidence,'suspected');assert(r.reasonCodes.includes('manual-originator-conflict-review'));
    ''')


def test_conditional_forecast_and_lifecycle_not_a_confirmed_obligation():
    node_checks(r'''
      const end='2026-01-31', dates=['20','21','22','23','26','27','28','29','30'];
      const text='Deposits\n01/16 BYZFUNDER MCA FUNDING 10000.00\nWithdrawals\n'+dates.map(d=>`01/${d} BYZFUNDER MCA PAYMENT 100.00`).join('\n');
      const s={statement_end:end,bank:'Chase',account:'12345678',beginning:0,deposits:10000,withdrawals:900,ending:9100,mca_hits:m.extractMCA(text,end)};
      const r=m.summarizeStatements([s])[0];assert.equal(r.monthlyTotal,null);assert.equal(r.observedTotal,900);assert(r.reasonCodes.includes('possible-new-funding-series-review'));assert.equal(r.conditionalForecast.period,'2026-02');assert.equal(r.conditionalForecast.paymentCount,19);assert.equal(r.conditionalForecast.amount,1900);assert.equal(r.status,undefined);
      assert.equal(m.summarizeStatements([{...s,ending:9000}])[0].conditionalForecast,undefined);
      const next={statement_end:'2026-02-28',bank:'Chase',account:'12345678',mca_hits:[]};
      const prior=m.summarizeStatements([s],[s,next])[0];assert(prior.reasonCodes.includes('not-observed-in-latest-statement-review'));assert.equal(prior.conditionalForecast,undefined);assert.equal(prior.status,undefined);
    ''')


def test_catalog_import_is_candidate_only_and_deduplicates():
    node_checks(r'''
      const {importCandidates}=require('./import_funder_candidates.cjs');
      const before=m.catalog.entries.length;
      const result=importCandidates(m.catalog,{funders:[{official_name:'ByzFunder'}, {official_name:'ZZZ Synthetic Funding',verified_originator_ids:['ABC1234567'],confidence_level:'High',ach_debit_descriptors:['SYNTHETIC']},{official_name:'ZZZ-Synthetic Funding'},{official_name:'Excluded Registry Entry',evidence_sources:['https://scc.virginia.gov/list']}]});
      assert.deepEqual(result.report,{added:1,duplicate:2,rejected:1});assert.equal(result.catalog.entries.length,before+1);assert.equal(m.catalog.entries.length,before);
      const added=result.catalog.entries.at(-1);assert.equal(added.identityStatus,'research-candidate');assert.equal(added.products.length,0);assert.equal(added.aliases.length,0);assert(!JSON.stringify(added).includes('ABC1234567'));
    ''')
