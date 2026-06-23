from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    incoming_queue_url: str
    conversation_context_table: str
    agent_config_table: str
    conversation_turns_table: str
    incoming_message_buffer_table: str
    twilio_account_sid_secret_name: str
    twilio_auth_token_secret_name: str
    twilio_webhook_url: str
    classifier_model_id: str
    scheduler_role_arn: str
    session_timeout_lambda_arn: str
    orchestrator_lambda_arn: str
    scheduler_group_name: str
    session_timeout_minutes: int
    message_buffer_seconds: int

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            incoming_queue_url=os.environ.get("INCOMING_QUEUE_URL", ""),
            conversation_context_table=os.environ.get("CONVERSATION_CONTEXT_TABLE", ""),
            agent_config_table=os.environ.get("AGENT_CONFIG_TABLE", ""),
            conversation_turns_table=os.environ.get("CONVERSATION_TURNS_TABLE", ""),
            incoming_message_buffer_table=os.environ.get("INCOMING_MESSAGE_BUFFER_TABLE", ""),
            twilio_account_sid_secret_name=os.environ.get(
                "TWILIO_ACCOUNT_SID_SECRET_NAME", "twilio-account-sid"
            ),
            twilio_auth_token_secret_name=os.environ.get(
                "TWILIO_AUTH_TOKEN_SECRET_NAME", "twilio-auth-token"
            ),
            twilio_webhook_url=os.environ.get("TWILIO_WEBHOOK_URL", ""),
            classifier_model_id=os.environ.get(
                "CLASSIFIER_MODEL_ID", "us.anthropic.claude-haiku-4-5-20251001-v1:0"
            ),
            scheduler_role_arn=os.environ.get("SCHEDULER_ROLE_ARN", ""),
            session_timeout_lambda_arn=os.environ.get("SESSION_TIMEOUT_LAMBDA_ARN", ""),
            orchestrator_lambda_arn=os.environ.get("ORCHESTRATOR_LAMBDA_ARN", ""),
            scheduler_group_name=os.environ.get("SCHEDULER_GROUP_NAME", "default"),
            session_timeout_minutes=int(os.environ.get("SESSION_TIMEOUT_MINUTES", "30")),
            message_buffer_seconds=int(os.environ.get("MESSAGE_BUFFER_SECONDS", "2")),
        )
