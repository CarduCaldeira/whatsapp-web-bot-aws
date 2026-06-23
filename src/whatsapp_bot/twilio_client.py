from __future__ import annotations

import json
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from whatsapp_bot.logging_utils import log_event


class TwilioApiError(RuntimeError):
    pass


class TwilioClient:
    def __init__(self, account_sid: str, auth_token: str):
        self.account_sid = account_sid
        self.auth_token = auth_token

    def send_text_message(
        self, channel_sender: str, recipient_phone: str, response_text: str
    ) -> str:
        url = f"https://api.twilio.com/2010-04-01/Accounts/{self.account_sid}/Messages.json"
        payload = urlencode(
            {
                "From": channel_sender,
                "To": whatsapp_address(recipient_phone),
                "Body": response_text,
            }
        ).encode("utf-8")
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                request = Request(
                    url,
                    data=payload,
                    headers={
                        "Authorization": basic_auth_header(
                            self.account_sid, self.auth_token
                        ),
                        "Content-Type": "application/x-www-form-urlencoded",
                    },
                    method="POST",
                )
                with urlopen(request, timeout=10) as response:
                    data = json.loads(response.read().decode("utf-8"))
                    return str(data.get("sid", ""))
            except HTTPError as exc:
                last_error = _http_error_details(exc)
                if attempt < 2:
                    time.sleep(0.25 * (2**attempt))
            except (URLError, TimeoutError) as exc:
                last_error = exc
                if attempt < 2:
                    time.sleep(0.25 * (2**attempt))
        log_event(
            "twilio_api_send_failed",
            channel_sender=channel_sender,
            attempts=3,
            error=last_error,
        )
        raise TwilioApiError(str(last_error))


def _http_error_details(exc: HTTPError) -> str:
    try:
        body = exc.read().decode("utf-8")
    except Exception:
        body = ""
    if not body:
        return str(exc)
    return f"{exc} body={body[:1000]}"


def whatsapp_address(phone: str) -> str:
    if phone.startswith("whatsapp:"):
        return phone
    if phone.startswith("+"):
        return f"whatsapp:{phone}"
    return f"whatsapp:+{phone}"


def basic_auth_header(account_sid: str, auth_token: str) -> str:
    import base64

    token = base64.b64encode(f"{account_sid}:{auth_token}".encode()).decode(
        "ascii"
    )
    return f"Basic {token}"


def default_twilio_client(settings: Any, secrets: Any) -> TwilioClient:
    return TwilioClient(
        secrets.get_secret(settings.twilio_account_sid_secret_name),
        secrets.get_secret(settings.twilio_auth_token_secret_name),
    )
