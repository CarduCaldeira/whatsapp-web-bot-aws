from __future__ import annotations

import json
from urllib.error import HTTPError
from urllib.parse import parse_qs

import pytest

from whatsapp_bot.scheduler_client import (
    SchedulerClient,
    SqsBufferSchedulerClient,
    _safe_schedule_name,
)
from whatsapp_bot.session_timeout import SessionTimeoutService
from whatsapp_bot.twilio_client import TwilioApiError, TwilioClient


def test_safe_schedule_name_strips_invalid_characters():
    assert _safe_schedule_name("+55 11/999") == "-55-11-999"


class FakeRepo:
    def __init__(self):
        self.closed = []

    def close_session(self, user_phone, conversation_id):
        self.closed.append((user_phone, conversation_id))


class FakeTwilio:
    def __init__(self):
        self.sent = []

    def send_text_message(self, channel_sender, recipient_phone, response_text):
        self.sent.append((channel_sender, recipient_phone, response_text))


class FailingRepo:
    def close_session(self, user_phone, conversation_id):
        raise RuntimeError("close failed")


def test_session_timeout_closes_context_without_sending_message():
    repo = FakeRepo()
    twilio = FakeTwilio()
    service = SessionTimeoutService(repo)
    service.handle(
        {
            "conversation_id": "conv-1",
            "user_phone": "5511",
            "channel_sender": "phone",
        }
    )
    assert twilio.sent == []
    assert repo.closed == [("5511", "conv-1")]


def test_session_timeout_propagates_close_error():
    service = SessionTimeoutService(FailingRepo())

    with pytest.raises(RuntimeError, match="close failed"):
        service.handle(
            {
                "conversation_id": "conv-1",
                "user_phone": "5511",
                "channel_sender": "phone",
            }
        )


class Response:
    def __init__(self, data):
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def read(self):
        return json.dumps(self.data).encode("utf-8")


def http_error(status=500):
    return HTTPError("https://example.com", status, "error", hdrs=None, fp=None)


def test_twilio_client_sends_required_payload_and_retries_http_errors(monkeypatch):
    calls = []

    def fake_urlopen(request, timeout):
        calls.append((request, timeout))
        if len(calls) < 3:
            raise http_error()
        return Response({"sid": "SM111"})

    monkeypatch.setattr("whatsapp_bot.twilio_client.urlopen", fake_urlopen)
    monkeypatch.setattr("whatsapp_bot.twilio_client.time.sleep", lambda seconds: None)

    message_sid = TwilioClient("AC111", "secret").send_text_message(
        "whatsapp:+14155238886", "5511", "ola"
    )

    assert message_sid == "SM111"
    assert len(calls) == 3
    request, timeout = calls[-1]
    payload = parse_qs(request.data.decode("utf-8"))
    assert request.full_url == "https://api.twilio.com/2010-04-01/Accounts/AC111/Messages.json"
    assert request.get_method() == "POST"
    assert timeout == 10
    assert request.headers["Content-type"] == "application/x-www-form-urlencoded"
    assert payload == {
        "From": ["whatsapp:+14155238886"],
        "To": ["whatsapp:+5511"],
        "Body": ["ola"],
    }


def test_twilio_client_raises_after_three_failed_http_attempts(monkeypatch):
    calls = []

    def fake_urlopen(request, timeout):
        calls.append((request, timeout))
        raise http_error(400)

    monkeypatch.setattr("whatsapp_bot.twilio_client.urlopen", fake_urlopen)
    monkeypatch.setattr("whatsapp_bot.twilio_client.time.sleep", lambda seconds: None)

    with pytest.raises(TwilioApiError):
        TwilioClient("AC111", "secret").send_text_message(
            "whatsapp:+14155238886", "5511", "ola"
        )

    assert len(calls) == 3


class FakeSchedulerApi:
    def __init__(self, update_raises=False):
        self.update_raises = update_raises
        self.updated = []
        self.created = []

    def update_schedule(self, **params):
        self.updated.append(params)
        if self.update_raises:
            raise RuntimeError("missing schedule")

    def create_schedule(self, **params):
        self.created.append(params)


def test_scheduler_timeout_updates_existing_schedule():
    api = FakeSchedulerApi()
    scheduler = SchedulerClient(api, "role-arn", "timeout-lambda-arn", "group")

    scheduler.upsert_timeout("conv-1", "5511", "phone", 30)

    assert api.created == []
    assert len(api.updated) == 1
    params = api.updated[0]
    assert params["Name"] == "conv-1"
    assert params["GroupName"] == "group"
    assert params["FlexibleTimeWindow"] == {"Mode": "OFF"}
    assert params["Target"]["Arn"] == "timeout-lambda-arn"
    assert params["Target"]["RoleArn"] == "role-arn"
    assert json.loads(params["Target"]["Input"]) == {
        "conversation_id": "conv-1",
        "user_phone": "5511",
        "channel_sender": "phone",
    }
    assert params["ScheduleExpression"].startswith("at(")
    assert params["ActionAfterCompletion"] == "DELETE"


class FakeSqsApi:
    def __init__(self):
        self.sent = []

    def send_message(self, **params):
        self.sent.append(params)


def test_sqs_buffer_flush_sends_delayed_message():
    api = FakeSqsApi()
    scheduler = SqsBufferSchedulerClient(api, "queue-url")

    scheduler.upsert_buffer_flush("conv-1", 6)

    assert api.sent == [
        {
            "QueueUrl": "queue-url",
            "MessageBody": json.dumps(
                {
                    "type": "buffer_flush",
                    "conversation_id": "conv-1",
                }
            ),
            "DelaySeconds": 6,
        }
    ]


def test_sqs_buffer_flush_caps_delay_at_sqs_limit():
    api = FakeSqsApi()
    scheduler = SqsBufferSchedulerClient(api, "queue-url")

    scheduler.upsert_buffer_flush("conv-1", 999)

    assert json.loads(api.sent[0]["MessageBody"]) == {
        "type": "buffer_flush",
        "conversation_id": "conv-1",
    }
    assert api.sent[0]["DelaySeconds"] == 900
