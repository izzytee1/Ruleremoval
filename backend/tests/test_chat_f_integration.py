import asyncio
from unittest.mock import AsyncMock
import pytest
from pydantic import ValidationError
from forge_backend.api import router
from forge_backend.api.email_campaign_router import EmailCampaignIn, EmailCampaignEdit
from forge_backend.services.email_transport import EmailRecipientsRefused

@pytest.mark.parametrize('model,base', [(router.CampaignIn, {'name':'Test','owner_user_id':'u','template_id':'t'}), (EmailCampaignIn, {'name':'Test','owner_user_id':'u','sender_user_id':'u','mailbox_id':'m','template_id':'t'}), (router.CampaignDraftUpdateIn, {}), (EmailCampaignEdit, {})])
def test_shared_schedule_contract(model, base):
    value = model(**base, timezone='UTC', min_delay_seconds=5, max_delay_seconds=10)
    assert value.timezone == 'UTC' and value.min_delay_seconds == 5 and value.max_delay_seconds == 10
    assert not {'allowed_weekdays', 'window_start', 'window_end'} & model.model_fields.keys()
    for invalid in ({'timezone':'not/a/zone'}, {'min_delay_seconds':-1}, {'max_delay_seconds':-1}):
        with pytest.raises(ValidationError):
            model(**base, **invalid)

def test_shared_refusal_classifier_marks_only_mailbox_not_found(monkeypatch):
    mark = AsyncMock(return_value=object())
    monkeypatch.setattr(router, 'mark_email_invalid', mark)
    db = AsyncMock()
    exc = EmailRecipientsRefused({'missing@example.test':(550,b'5.1.1 user unknown'), 'policy@example.test':(550,b'5.7.1 policy'), 'temp@example.test':(450,b'try later')})
    result = asyncio.run(router.refused_recipient_exception(db, exc))
    assert result.status_code == 422
    assert mark.await_count == 1 and mark.await_args.args[1] == 'missing@example.test'
    db.commit.assert_awaited_once()
