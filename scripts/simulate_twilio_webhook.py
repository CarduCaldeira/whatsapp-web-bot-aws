#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
import hmac
import json
import subprocess
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def main() -> None:
    args = parse_args()
    webhook_url = args.webhook_url or stack_output(
        args.profile, args.region, args.stack_name, "WebhookCallbackUrl"
    )
    auth_token_secret_name = args.auth_token_secret_name or stack_output(
        args.profile, args.region, args.stack_name, "TwilioAuthTokenSecretName"
    )
    auth_token = secret_value(auth_token_secret_name, args.profile, args.region)
    params = build_params(args)
    raw_body = urlencode(params)
    signature = sign_payload(webhook_url, params, auth_token)

    status_code, response_body = post_webhook(webhook_url, raw_body, signature)
    print(
        json.dumps(
            {
                "status_code": status_code,
                "response_body": response_body,
                "webhook_url": webhook_url,
                "from": mask_phone(args.from_phone),
                "to": args.to,
                "message_sid": params["MessageSid"],
            },
            indent=2,
        )
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Send a signed Twilio WhatsApp webhook payload to API Gateway."
    )
    parser.add_argument("--profile", default="default")
    parser.add_argument("--region", default="us-east-1")
    parser.add_argument("--stack-name", default="WhatsappMultiAgentChatbotStack")
    parser.add_argument("--webhook-url", default="")
    parser.add_argument("--auth-token-secret-name", default="")
    parser.add_argument("--account-sid", default="ACLOCALTEST")
    parser.add_argument("--from-phone", required=True, help="User phone in E.164 digits.")
    parser.add_argument("--to", default="whatsapp:+14155238886")
    parser.add_argument(
        "--message",
        default="Oi, qual o horario de atendimento e quais escolas voces atendem?",
    )
    return parser.parse_args()


def build_params(args: argparse.Namespace) -> dict[str, str]:
    now = int(time.time())
    message_sid = f"SMLOCALTEST{now}"
    return {
        "MessageSid": message_sid,
        "SmsSid": message_sid,
        "SmsMessageSid": message_sid,
        "AccountSid": args.account_sid,
        "From": whatsapp_address(args.from_phone),
        "To": args.to,
        "Body": args.message,
        "NumMedia": "0",
        "NumSegments": "1",
    }


def sign_payload(webhook_url: str, params: dict[str, str], auth_token: str) -> str:
    signed = webhook_url + "".join(f"{key}{params[key]}" for key in sorted(params))
    digest = hmac.digest(auth_token.encode(), signed.encode(), "sha1")
    return base64.b64encode(digest).decode("ascii")


def post_webhook(webhook_url: str, raw_body: str, signature: str) -> tuple[int, str]:
    request = Request(
        webhook_url,
        data=raw_body.encode(),
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "X-Twilio-Signature": signature,
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=20) as response:
            return response.status, response.read().decode()
    except HTTPError as exc:
        body = exc.read().decode()
        return exc.code, body
    except URLError as exc:
        raise RuntimeError(f"Webhook request failed: {exc}") from exc


def whatsapp_address(phone: str) -> str:
    if phone.startswith("whatsapp:"):
        return phone
    if phone.startswith("+"):
        return f"whatsapp:{phone}"
    return f"whatsapp:+{phone}"


def secret_value(secret_name: str, profile: str, region: str) -> str:
    response = aws_json(
        ["secretsmanager", "get-secret-value", "--secret-id", secret_name],
        profile,
        region,
    )
    value = str(response.get("SecretString", ""))
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        return value
    if isinstance(parsed, dict) and "value" in parsed:
        return str(parsed["value"])
    return value


def stack_output(profile: str, region: str, stack_name: str, key: str) -> str:
    outputs = aws_json(
        [
            "cloudformation",
            "describe-stacks",
            "--stack-name",
            stack_name,
            "--query",
            "Stacks[0].Outputs",
        ],
        profile,
        region,
    )
    for output in outputs:
        if output["OutputKey"] == key:
            return str(output["OutputValue"])
    raise RuntimeError(f"Output not found: {key}")


def aws_json(args: list[str], profile: str, region: str) -> Any:
    command = ["aws", *args, "--profile", profile, "--region", region, "--output", "json"]
    result = subprocess.run(command, check=True, capture_output=True, text=True)
    if not result.stdout.strip():
        return {}
    return json.loads(result.stdout)


def mask_phone(phone: str) -> str:
    if len(phone) <= 4:
        return "*" * len(phone)
    return f"{'*' * (len(phone) - 4)}{phone[-4:]}"


if __name__ == "__main__":
    main()
