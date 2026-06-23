from __future__ import annotations

from typing import Any

from whatsapp_bot.config import Settings
from whatsapp_bot.logging_utils import log_error, log_event
from whatsapp_bot.repositories import default_repositories

TIMEOUT_MESSAGE = "Sua sessao foi encerrada por inatividade."


class SessionTimeoutService:
    def __init__(self, conversation_repo: Any):
        self.conversation_repo = conversation_repo

    def handle(self, event: dict[str, Any]) -> None:
        conversation_id = str(event["conversation_id"])
        user_phone = str(event["user_phone"])
        try:
            self.conversation_repo.close_session(user_phone, conversation_id)
            log_event(
                "conversation_session_closed",
                conversation_id=conversation_id,
                user_phone=user_phone,
            )
        except Exception:
            log_error(
                "session_timeout_failed",
                conversation_id=conversation_id,
                user_phone=user_phone,
            )
            raise


def handler(event: dict[str, Any], context: Any) -> None:
    settings = Settings.from_env()
    conversation_repo, _ = default_repositories(settings)
    SessionTimeoutService(conversation_repo).handle(event)
