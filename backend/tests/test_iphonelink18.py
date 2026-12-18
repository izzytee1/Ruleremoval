"""Version 18 focused regression. No provider traffic or live data."""
import asyncio
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from zipfile import ZipFile

import pytest
from fastapi import HTTPException
from forge_backend.api import router as api
from forge_backend.models import Lead, SmsCampaignRecipient, EmailCampaignRecipient
from forge_backend.services.lead_identity import financial_fields_protected, protect_financial_fields, ProtectedFinancialError, upsert_lead_registry
from forge_backend.services.campaign_review import require_campaign_recipients, reject_partial_commit
from forge_backend.services.lead_workbook import read_lead_workbook, MAX_UPLOAD


def protected_lead(**extra):
    return Lead(external_id='L',company_name='Example',contact_name='Test',dba='',revision=1,
                revenue_source='statement',revenue_amount=500,bank_name='Test Bank',statements_json=[{'synthetic':True}],**extra)


@pytest.mark.parametrize('changes',[{'statements_json':[]},{'statement_text':'Replaced source'}])
def test_protected_financial_changes(changes):
    lead=protected_lead()
    with pytest.raises(ProtectedFinancialError): protect_financial_fields(lead,changes)
    assert lead.revenue_amount==500 and lead.bank_name=='Test Bank'


def test_unchanged_and_manual_fields_allowed():
    lead=protected_lead()
    assert financial_fields_protected(lead)
    protect_financial_fields(lead,{'bank_name':'Corrected Bank','bank_account':'1234','revenue_amount':42,'revenue_text':'42','company_name':'Updated'})
    lead=Lead(revenue_source='manual', statements_json=[], statement_text='',scanner_provenance_json={})
    assert not financial_fields_protected(lead)
    protect_financial_fields(lead,{'revenue_amount':42})


@pytest.mark.parametrize('text,amount', [("$1,250",1250.0), ("0",0.0), ("$1,000-$2,000",None), ("",None)])
def test_registry_corrects_profile_without_erasing_statement_evidence(monkeypatch, text, amount):
    from forge_backend.services import lead_identity
    lead = protected_lead(statement_text='Original statement', revenue_text='500',
                          scanner_provenance_json={'synthetic':'source'})
    db = Mock(); db.scalar = AsyncMock(return_value=lead)
    monkeypatch.setattr(lead_identity, 'upsert_contact_identities', AsyncMock())
    rows = asyncio.run(upsert_lead_registry(db, [{'external_id':'L','bank_name':'Updated bank','revenue':text}], 'actor'))
    assert rows == [lead] and lead.bank_name == 'Updated bank'
    assert lead.revenue_text == text and lead.revenue_amount == amount
    assert lead.revenue_source == ('manual' if amount is not None else '')
    assert lead.statements_json == [{'synthetic':True}] and lead.statement_text == 'Original statement'
    assert lead.scanner_provenance_json == {'synthetic':'source'}


@pytest.mark.parametrize('amount', [1, 0, None])
def test_profile_manual_correction_preserves_statement_evidence(monkeypatch, amount):
    lead=protected_lead(scanner_provenance_json={'synthetic': 'source'}, statement_text='Original evidence')
    db=Mock(); db.commit=AsyncMock()
    monkeypatch.setattr(api,'require_lead_access',AsyncMock(return_value=lead))
    monkeypatch.setattr(api,'hydrated_lead_states',AsyncMock(return_value=[{'company':'Example'}]))
    result=asyncio.run(api.update_lead_profile('L',api.LeadProfileIn(expected_revision=1,company='Example',name='Test',dba='',revenue_amount=amount,approval_amount=42,bank_name='Corrected Bank'),SimpleNamespace(id='u'),db))
    assert result['lead']['company']=='Example'
    assert lead.revision==2 and lead.revenue_source==('manual' if amount is not None else '')
    assert lead.revenue_amount==amount and lead.approval_amount==42 and lead.bank_name=='Corrected Bank'
    assert lead.statements_json==[{'synthetic':True}] and lead.statement_text=='Original evidence'
    assert lead.scanner_provenance_json['synthetic']=='source'
    corrections=lead.scanner_provenance_json['manual_profile_corrections']
    assert corrections['revenue_amount']['actor_user_id']=='u' and corrections['revenue_amount']['source']=='manual_profile'
    assert corrections['approval_amount']['actor_user_id']=='u'
    assert db.add.call_args.args[0].actor_user_id=='u'
    assert 'revenue_amount' in db.add.call_args.args[0].metadata_json['fields']
    db.commit.assert_awaited_once()


def test_profile_omits_protected_fields(monkeypatch):
    lead=protected_lead(); db=Mock(); db.commit=AsyncMock()
    monkeypatch.setattr(api,'require_lead_access',AsyncMock(return_value=lead))
    monkeypatch.setattr(api,'hydrated_lead_states',AsyncMock(return_value=[{'company':'Updated'}]))
    result=asyncio.run(api.update_lead_profile('L',api.LeadProfileIn(expected_revision=1,company='Updated',name='Test',dba='',city='Test City',approval_amount=42),SimpleNamespace(id='u'),db))
    assert result['lead']['company']=='Updated' and lead.revision==2
    assert lead.revenue_amount==500 and lead.bank_name=='Test Bank' and lead.revenue_source=='statement'
    assert lead.city=='Test City' and lead.approval_amount==42
    db.commit.assert_awaited_once()


@pytest.mark.parametrize('model', [SmsCampaignRecipient, EmailCampaignRecipient])
@pytest.mark.parametrize('recipient_id', [None, 'recipient-1'])
def test_campaign_requires_recipients_not_approval(model, recipient_id):
    campaign = SimpleNamespace(id='c')
    db = Mock(); db.scalar = AsyncMock(return_value=recipient_id)
    if recipient_id is None:
        with pytest.raises(HTTPException) as err:
            asyncio.run(require_campaign_recipients(db, campaign, model))
        assert err.value.status_code == 409
    else:
        asyncio.run(require_campaign_recipients(db, campaign, model))
    db.scalar.assert_awaited_once()


def test_partial_commit_rolls_back():
    db=Mock();db.rollback=AsyncMock()
    with pytest.raises(HTTPException) as err: asyncio.run(reject_partial_commit(db,True,[{'reason':'changed'}]))
    assert err.value.status_code==409
    db.rollback.assert_awaited_once()
    asyncio.run(reject_partial_commit(db,True,[]))
    asyncio.run(reject_partial_commit(db,False,[{'reason':'changed'}]))
    assert db.rollback.await_count==1


NS='http://schemas.openxmlformats.org/spreadsheetml/2006/main'
REL='http://schemas.openxmlformats.org/officeDocument/2006/relationships'
PKG='http://schemas.openxmlformats.org/package/2006/relationships'

def workbook(data=None,extra=None,external=False):
    content=BytesIO()
    with ZipFile(content,'w') as z:
        z.writestr('xl/workbook.xml',f'<workbook xmlns="{NS}" xmlns:r="{REL}"><sheets><sheet name="Leads" sheetId="1" r:id="r1"/></sheets></workbook>')
        z.writestr('xl/_rels/workbook.xml.rels',f'<Relationships xmlns="{PKG}"><Relationship Id="r1" Type="{REL}/worksheet" Target="worksheets/sheet1.xml"'+(' TargetMode="External"' if external else '')+'/></Relationships>')
        z.writestr('xl/worksheets/sheet1.xml',data or f'<worksheet xmlns="{NS}"><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>Company</t></is></c><c r="B1" t="inlineStr"><is><t>Revenue</t></is></c></row><row r="2"><c r="A2" t="inlineStr"><is><t>Example &amp; Co</t></is></c><c r="B2"><v>0</v></c></row></sheetData></worksheet>')
        if extra:z.writestr(*extra)
    return content.getvalue()


def test_valid_workbook_values():
    assert read_lead_workbook(workbook())==[['Company','Revenue'],['Example & Co','0']]


@pytest.mark.parametrize('raw',[b'invalid',b'0'*(MAX_UPLOAD+1),workbook(external=True),workbook(extra=('../bad','x')),workbook(extra=('xl/vbaProject.bin','bad')),workbook(f'<worksheet xmlns="{NS}"><sheetData><row r="1"><c r="A1"><f>1+1</f></c></row></sheetData></worksheet>'),workbook(f'<!DOCTYPE a [<!ENTITY x "bad">]><worksheet xmlns="{NS}"/>'),workbook(f'<worksheet xmlns="{NS}"><sheetData><row r="1"><c r="A1"/><c r="A1"/></row></sheetData></worksheet>')], ids=['invalid-zip','oversized-upload','external-relationship','traversal-entry','macro-entry','formula','doctype-entity','duplicate-cell'])
def test_unsafe_workbook_rejected(raw):
    with pytest.raises(ValueError): read_lead_workbook(raw)


def test_filter_order_contact_and_statement_predicates():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from forge_backend.models import User, LeadContactIdentity, Organization, OrganizationMembership, Role
    from forge_backend.services.lead_filters import LeadFilters, filtered_leads, ordered_leads
    engine=create_engine('sqlite://')
    for model in (User, Organization, Role, OrganizationMembership, Lead, LeadContactIdentity): model.__table__.create(engine)
    with Session(engine) as session:
        session.add(Organization(id='org', name='Synthetic', slug='synthetic'))
        session.add(Role(id='owner-role', organization_id='org', name='Owner', system_name='owner'))
        session.add(OrganizationMembership(organization_id='org', user_id='other', role_id='owner-role'))
        session.add_all([Lead(id='a',external_id='a',company_name='A',owner_user_id='rep',revenue_amount=0,statements_json=[]),Lead(id='b',external_id='b',company_name='B',owner_user_id='rep',revenue_amount=10,statements_json=[{'test':True}]),Lead(id='c',external_id='c',company_name='C',owner_user_id='rep',revenue_amount=None,statements_json=[]),Lead(id='d',external_id='d',company_name='D',owner_user_id='other',revenue_amount=99)])
        session.add_all([LeadContactIdentity(lead_id='a',kind='phone',phone_type='landline',normalized_value='+12125550100',display_value='(212) 555-0100'),LeadContactIdentity(lead_id='b',kind='phone',phone_type='landline',normalized_value='+12125550101',display_value='(212) 555-0101',invalid=True)])
        session.commit();actor=SimpleNamespace(id='rep',role='rep',_forge_organization_id='org')
        def run(**kw):
            criteria=LeadFilters(**kw);return [row.id for row in session.scalars(ordered_leads(filtered_leads(actor,criteria),criteria))]
        assert run(sort='revenue_desc')==['b','a','c']
        assert run(sort='revenue_asc')==['a','b','c']
        assert run(has_statements=True)==['b']
        assert run(has_landline=True)==['a']
        assert run(has_landline=False)==['b','c']
        assert run(q='555-0100')==['a']
    engine.dispose()
