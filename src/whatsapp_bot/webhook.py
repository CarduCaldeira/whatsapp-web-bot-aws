from __future__ import annotations

import base64
import hmac
from typing import Any
from urllib.parse import parse_qs

from whatsapp_bot.config import Settings
from whatsapp_bot.logging_utils import log_event
from whatsapp_bot.models import IncomingMessage
from whatsapp_bot.queue_client import default_incoming_queue_client
from whatsapp_bot.secrets_client import default_secrets_client
from whatsapp_bot.time_utils import epoch_seconds


def response(status_code: int, body: str = "", content_type: str = "text/plain") -> dict[str, Any]:
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": content_type},
        "body": body,
    }


def raw_body_from_event(event: dict[str, Any]) -> str:
    body = event.get("body") or ""
    if event.get("isBase64Encoded"):
        return base64.b64decode(body).decode("utf-8")
    return body


def header(event: dict[str, Any], name: str) -> str:
    headers = event.get("headers") or {}
    for key, value in headers.items():
        if key.lower() == name.lower():
            return str(value)
    return ""


def twiml_response() -> dict[str, Any]:
    return response(200, '<?xml version="1.0" encoding="UTF-8"?><Response></Response>', "text/xml")


def form_params(raw_body: str) -> dict[str, str]:
    parsed = parse_qs(raw_body, keep_blank_values=True)
    return {key: values[-1] if values else "" for key, values in parsed.items()}


def validate_twilio_signature(
    webhook_url: str, params: dict[str, str], signature: str, auth_token: str
) -> bool:
    signed = webhook_url + "".join(f"{key}{params[key]}" for key in sorted(params))
    digest = hmac.digest(auth_token.encode("utf-8"), signed.encode("utf-8"), "sha1")
    expected = base64.b64encode(digest).decode("ascii")
    return hmac.compare_digest(signature, expected)


def webhook_url_from_event(event: dict[str, Any], configured_url: str = "") -> str:
    if configured_url:
        return configured_url

    request_context = event.get("requestContext") or {}
    domain_name = str(request_context.get("domainName") or "")
    path = str(event.get("path") or event.get("rawPath") or "/webhook")
    stage = str(request_context.get("stage") or "")
    if not domain_name:
        return path
    if stage and not path.startswith(f"/{stage}/"):
        path = f"/{stage}{path}"
    return f"https://{domain_name}{path}"


def normalize_twilio_payload(params: dict[str, str]) -> list[IncomingMessage]:
    body = params.get("Body", "")
    sender = params.get("From", "")
    channel_sender = params.get("To", "")
    message_id = params.get("MessageSid") or params.get("SmsMessageSid") or params.get("SmsSid")
    if not body or not sender or not channel_sender or not message_id:
        return []
    if params.get("NumMedia", "0") != "0":
        return []
    return [
        IncomingMessage(
            conversation_id="",
            from_=normalize_whatsapp_address(sender),
            body=body,
            timestamp=int(params.get("Timestamp") or epoch_seconds()),
            message_id=message_id,
            channel_sender=channel_sender,
        )
    ]


def normalize_whatsapp_address(value: str) -> str:
    return value.removeprefix("whatsapp:").removeprefix("+")


class WebhookService:
    def __init__(self, settings: Settings, secrets: Any, incoming_queue: Any):
        self.settings = settings
        self.secrets = secrets
        self.incoming_queue = incoming_queue

    def handle(self, event: dict[str, Any]) -> dict[str, Any]:
        method = (
            event.get("requestContext", {}).get("http", {}).get("method")
            or event.get("httpMethod")
            or ""
        ).upper()
        if method == "GET":
            return self.handle_get(event)
        if method == "POST":
            return self.handle_post(event)
        return response(405, "Method Not Allowed")

    def handle_get(self, event: dict[str, Any]) -> dict[str, Any]:
        log_event("webhook_get_healthcheck")
        return response(200, "OK")

    def handle_post(self, event: dict[str, Any]) -> dict[str, Any]:
        raw_body = raw_body_from_event(event)
        signature = header(event, "X-Twilio-Signature")
        auth_token = self.secrets.get_secret(self.settings.twilio_auth_token_secret_name)
        params = form_params(raw_body)

        webhook_url = webhook_url_from_event(event, self.settings.twilio_webhook_url)
        if not validate_twilio_signature(webhook_url, params, signature, auth_token):
            log_event("webhook_twilio_signature_invalid")
            return response(403, "Forbidden")

        incoming_messages = normalize_twilio_payload(params)
        for incoming in incoming_messages:
            self.incoming_queue.send(incoming)
            log_event(
                "webhook_message_enqueued",
                message_id=incoming.message_id,
                conversation_id=incoming.conversation_id,
            )

        if not incoming_messages:
            log_event("webhook_ignored_non_text_event")
        return twiml_response()


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    settings = Settings.from_env()
    service = WebhookService(
        settings,
        default_secrets_client(),
        default_incoming_queue_client(settings),
    )
    return service.handle(event)
