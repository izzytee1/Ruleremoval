"""Exercise the real lead status service without network or database writes."""
import asyncio
from unittest.mock import Mock

import pytest

from forge_backend.models import Lead
from forge_backend.services.lead_identity import mark_inbound_response, mark_outbound_attempt, mark_email_open


@pytest.mark.parametrize('channel', ['sms', 'whatsapp', 'email'])
@pytest.mark.parametrize('before, expected', [('new', 'engaging'), ('attempted', 'engaging'), ('engaging', 'engaging'), ('contract', 'contract'), ('closed', 'closed'), ('ignore', 'ignore')])
def test_reply_status(channel, before, expected):
    lead = Lead(id='test-lead', external_id='test-external', status=before)
    db = Mock()
    assert asyncio.run(mark_inbound_response(db, lead, 'test-rep', channel, 'Thank you for the information')) == expected
    assert lead.attempted is True
    assert lead.last_activity_type == f'{channel}_reply_received'
    db.add.assert_called_once()


@pytest.mark.parametrize('channel', ['call', 'sms', 'whatsapp', 'email'])
@pytest.mark.parametrize('before, expected', [('new', 'attempted'), ('attempted', 'attempted'), ('engaging', 'engaging'), ('contract', 'contract'), ('closed', 'closed'), ('ignore', 'ignore')])
def test_outreach_status(channel, before, expected):
    lead = Lead(id='test-lead', external_id='test-external', status=before)
    db = Mock()
    asyncio.run(mark_outbound_attempt(db, lead, 'test-rep', channel))
    assert lead.status == expected and lead.attempted is True
    assert lead.last_activity_type == f'{channel}_attempted'
    db.add.assert_called_once()


@pytest.mark.parametrize('before, expected', [('new', 'attempted'), ('attempted', 'attempted'), ('engaging', 'engaging'), ('contract', 'contract'), ('closed', 'closed'), ('ignore', 'ignore')])
def test_open_is_not_a_reply(before, expected):
    lead = Lead(id='test-lead', external_id='test-external', status=before)
    asyncio.run(mark_email_open(Mock(), lead, 'test-rep'))
    assert lead.status == expected and lead.email_opened is True
