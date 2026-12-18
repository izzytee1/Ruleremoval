from datetime import datetime, timezone
from types import SimpleNamespace

from forge_backend.services.campaign_engine import next_delay_seconds, normalize_engine_device
from forge_backend.services.lead_identity import message_requests_unsubscribe, normalize_email, normalize_phone, normalize_status
from forge_backend.services.mail_sync import parse_mail_timestamp, sanitize_incoming_html
from forge_backend.core.request_security import client_key


def test_optional_campaign_delay():
    campaign = SimpleNamespace(
        timezone="America/New_York",
        allowed_weekdays=[0, 1, 2, 3, 4, 5, 6],
        window_start="00:00",
        window_end="23:59",
        min_delay_seconds=60,
        max_delay_seconds=180,
    )
    assert next_delay_seconds(SimpleNamespace(min_delay_seconds=0,max_delay_seconds=0)) == 0
    assert 60 <= next_delay_seconds(campaign) <= 180


def test_mail_helpers():
    assert parse_mail_timestamp("Mon, 03 Aug 2026 12:00:00 +0000").tzinfo is not None
    assert parse_mail_timestamp("Mon, 03 Aug 2026 12:00:00").tzinfo is timezone.utc
    assert parse_mail_timestamp(None) is None


def test_lead_identity_normalization_and_unsubscribe_detection():
    assert normalize_status("Engaged") == "engaging"
    assert normalize_status("Do Not Engage") == "ignore"
    assert normalize_phone("+1 (202) 000-0000") == "+12020000000"
    assert normalize_email(" A@B.C ") == "a@b.c"
    assert message_requests_unsubscribe("STOP")
    assert message_requests_unsubscribe("Please unsubscribe me")
    assert not message_requests_unsubscribe("Please call me tomorrow")



def test_incoming_html_removes_active_content_and_remote_images():
    source = '<div onclick="run()"><script>run()</script><iframe src="x"></iframe><img src="https://remote.invalid/pixel" width="1" height="1"><a href="javascript:run()">Open</a><a href=JaVaScRiPt:run()>Again</a>Safe</div>'
    sanitized, blocked = sanitize_incoming_html(source)
    lowered = sanitized.lower()
    assert blocked == 1
    assert "script" not in lowered
    assert "iframe" not in lowered
    assert "onclick" not in lowered
    assert "javascript:" not in lowered
    assert "remote image blocked" in lowered
    assert "safe" in lowered


def test_rate_limit_identity_ignores_spoofed_forwarding_headers():
    request = SimpleNamespace(
        client=SimpleNamespace(host="127.0.0.1"),
        headers={"x-forwarded-for": "203.0.113.50"},
    )
    assert client_key(request) == "127.0.0.1"


def test_engine_device_normalization():
    row = normalize_engine_device({"id": "dev-1", "name": "Phone", "bluetoothConnectionStatus": "Connected", "selected": True, "sendCount": 2})
    assert row == {"id": "dev-1", "name": "Phone", "connected": True, "selected": True, "send_count": 2, "bluetooth_address": "", "paired": False}


def test_incoming_mail_blocks_all_automatic_external_resource_paths():
    source = ('<base href="https://tracker.invalid/">'
              '<meta http-equiv="refresh" content="0;url=https://tracker.invalid/">'
              '<link rel="stylesheet" href="https://tracker.invalid/a.css">'
              '<style>@import "https://tracker.invalid/a.css";</style>'
              '<div style="background:url(https://tracker.invalid/p)">Visible'
              '<picture><source srcset="https://tracker.invalid/x"><img srcset="https://tracker.invalid/y"></picture>'
              '<svg><image href="https://tracker.invalid/z"/></svg>'
              '<video poster="https://tracker.invalid/v"><source src="https://tracker.invalid/w"></video>'
              '<a href="https://tracker.invalid/link" ping="https://tracker.invalid/ping">Link text</a>'
              '<img src="&#104;ttps://tracker.invalid/pixel" onerror="bad()">'
              '&lt;img src=evil&gt;</div>')
    safe, blocked = sanitize_incoming_html(source)
    assert blocked == 2
    assert "tracker.invalid" not in safe
    assert "Visible" in safe and "Link text" in safe
    assert "&lt;img src=evil&gt;" in safe
    for forbidden in ("<img", "<svg", "<video", "<source", "<a ", "style=", "srcset=", "onerror=", "ping="):
        assert forbidden not in safe.lower()
