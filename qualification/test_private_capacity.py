"""An empty, available IMAP provider must not impose a hidden 99-group campaign cap."""
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4
import pytest
from forge_backend.services import private_schedule_store as store

@pytest.mark.parametrize('count',[99,100])
def test_empty_provider_accepts_selected_private_campaign_audience(monkeypatch,count):
    writes=[]
    class Provider:
        def select(self,*args,**kwargs):return 'OK',[b'0']
        def uid(self,command,*args):
            assert command=='SEARCH'
            return 'OK',[b'']
        def append(self,*args):writes.append(args[-1]);return 'OK',[b'APPENDUID 1 1']
    @contextmanager
    def provider(*args):yield Provider()
    monkeypatch.setattr(store,'_provider',provider)
    mailbox=SimpleNamespace(id='synthetic-mailbox',owner_user_id='synthetic-owner',email_address='synthetic@example.test',imap_host='imap.example.test',login_username='synthetic@example.test')
    payload={'state':'scheduled','groups':[{'status':'pending','lead_id':f'lead-{i}','addresses':[f'test{i}@example.test']} for i in range(count)]}
    result=store._put(mailbox,'synthetic','synthetic-tenant',str(uuid4()),payload,None)
    assert result['revision']==1
    assert len(writes)==1
