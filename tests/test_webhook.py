from __future__ import annotations

import base64
import hmac
from urllib.parse import urlencode

from whatsapp_bot.config import Settings
from whatsapp_bot.secrets_client import SecretsClient
from whatsapp_bot.webhook import (
    WebhookService,
    form_params,
    normalize_twilio_payload,
    validate_twilio_signature,
    webhook_url_from_event,
)

WEBHOOK_URL = "https://example.com/prod/webhook"


class FakeSecrets:
    def __init__(self, values):
        self.values = values

    def get_secret(self, name, use_cache=True):
        return self.values[name]


class FakeQueue:
    def __init__(self):
        self.sent = []

    def send(self, incoming):
        self.sent.append(incoming)


def settings() -> Settings:
    return Settings(
        incoming_queue_url="queue-url",
        conversation_context_table="ctx",
        agent_config_table="agents",
        conversation_turns_table="turns",
        incoming_message_buffer_table="buffer",
        twilio_account_sid_secret_name="account-sid",
        twilio_auth_token_secret_name="auth-token",
        twilio_webhook_url=WEBHOOK_URL,
        classifier_model_id="haiku",
        scheduler_role_arn="role",
        session_timeout_lambda_arn="lambda",
        orchestrator_lambda_arn="orchestrator",
        scheduler_group_name="default",
        session_timeout_minutes=30,
        message_buffer_seconds=2,
    )


def text_params() -> dict[str, str]:
    return {
        "MessageSid": "SM111",
        "SmsSid": "SM111",
        "SmsMessageSid": "SM111",
        "AccountSid": "AC111",
        "From": "whatsapp:+5511999999999",
        "To": "whatsapp:+14155238886",
        "Body": "oi",
        "Timestamp": "1710000000",
        "NumMedia": "0",
        "NumSegments": "1",
    }


def raw_body(params: dict[str, str]) -> str:
    return urlencode(params)


def signature(params: dict[str, str], auth_token: str = "secret") -> str:
    signed = WEBHOOK_URL + "".join(f"{key}{params[key]}" for key in sorted(params))
    digest = hmac.digest(auth_token.encode(), signed.encode(), "sha1")
    return base64.b64encode(digest).decode("ascii")


def test_twilio_signature_validation_accepts_valid_signature():
    params = text_params()
    assert validate_twilio_signature(WEBHOOK_URL, params, signature(params), "secret")


def test_form_params_decodes_urlencoded_body():
    params = form_params(raw_body({"Body": "olá mundo", "From": "whatsapp:+5511"}))
    assert params == {"Body": "olá mundo", "From": "whatsapp:+5511"}


def test_webhook_url_from_api_gateway_rest_event():
    event = {
        "path": "/webhook",
        "requestContext": {
            "domainName": "abc.execute-api.us-east-1.amazonaws.com",
            "stage": "prod",
        },
    }
    assert webhook_url_from_event(event) == "https://abc.execute-api.us-east-1.amazonaws.com/prod/webhook"


def test_normalize_text_payload_preserves_fields():
    [incoming] = normalize_twilio_payload(text_params())
    assert incoming.conversation_id == ""
    assert incoming.from_ == "5511999999999"
    assert incoming.body == "oi"
    assert incoming.timestamp == 1710000000
    assert incoming.message_id == "SM111"
    assert incoming.channel_sender == "whatsapp:+14155238886"


def test_get_webhook_returns_healthcheck_ok():
    service = WebhookService(settings(), FakeSecrets({}), FakeQueue())
    result = service.handle({"httpMethod": "GET"})
    assert result["statusCode"] == 200
    assert result["body"] == "OK"


def test_post_webhook_enqueues_valid_text_message():
    params = text_params()
    queue = FakeQueue()
    service = WebhookService(settings(), FakeSecrets({"auth-token": "secret"}), queue)
    result = service.handle(
        {
            "httpMethod": "POST",
            "headers": {"X-Twilio-Signature": signature(params)},
            "body": raw_body(params),
        }
    )
    assert result["statusCode"] == 200
    assert result["headers"]["Content-Type"] == "text/xml"
    assert len(queue.sent) == 1
    assert queue.sent[0].message_id == "SM111"


def test_post_webhook_rejects_invalid_signature_without_buffering():
    queue = FakeQueue()
    service = WebhookService(settings(), FakeSecrets({"auth-token": "secret"}), queue)
    result = service.handle(
        {
            "httpMethod": "POST",
            "headers": {"X-Twilio-Signature": "bad"},
            "body": raw_body(text_params()),
        }
    )
    assert result["statusCode"] == 403
    assert queue.sent == []


def test_post_webhook_rejects_missing_signature_without_buffering():
    queue = FakeQueue()
    service = WebhookService(settings(), FakeSecrets({"auth-token": "secret"}), queue)
    result = service.handle(
        {
            "httpMethod": "POST",
            "headers": {},
            "body": raw_body(text_params()),
        }
    )
    assert result["statusCode"] == 403
    assert queue.sent == []


def test_post_webhook_ignores_media_events_with_200():
    params = {**text_params(), "NumMedia": "1", "MediaUrl0": "https://example.com/image.jpg"}
    queue = FakeQueue()
    service = WebhookService(settings(), FakeSecrets({"auth-token": "secret"}), queue)
    result = service.handle(
        {
            "httpMethod": "POST",
            "headers": {"X-Twilio-Signature": signature(params)},
            "body": raw_body(params),
        }
    )
    assert result["statusCode"] == 200
    assert queue.sent == []


def test_secrets_client_accepts_plain_and_json_secret_values():
    class Client:
        def __init__(self):
            self.values = {
                "plain": {"SecretString": "abc"},
                "json": {"SecretString": '{"value":"xyz"}'},
            }

        def get_secret_value(self, SecretId):
            return self.values[SecretId]

    client = SecretsClient(Client())
    assert client.get_secret("plain") == "abc"
    assert client.get_secret("json") == "xyz"
