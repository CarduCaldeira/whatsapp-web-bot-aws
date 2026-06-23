from __future__ import annotations

import json
from typing import Any

from whatsapp_bot.time_utils import scheduler_at


class SchedulerClient:
    def __init__(
        self,
        client: Any,
        role_arn: str,
        target_arn: str,
        group_name: str = "default",
    ):
        self.client = client
        self.role_arn = role_arn
        self.target_arn = target_arn
        self.group_name = group_name

    def upsert_timeout(
        self,
        conversation_id: str,
        user_phone: str,
        channel_sender: str,
        delay_minutes: int,
    ) -> None:
        payload = json.dumps(
            {
                "conversation_id": conversation_id,
                "user_phone": user_phone,
                "channel_sender": channel_sender,
            }
        )
        params = {
            "Name": _safe_schedule_name(conversation_id),
            "GroupName": self.group_name,
            "ScheduleExpression": scheduler_at(delay_minutes),
            "FlexibleTimeWindow": {"Mode": "OFF"},
            "Target": {
                "Arn": self.target_arn,
                "RoleArn": self.role_arn,
                "Input": payload,
            },
            "ActionAfterCompletion": "DELETE",
        }
        try:
            self.client.update_schedule(**params)
        except Exception:
            self.client.create_schedule(**params)

    def upsert_buffer_flush(self, conversation_id: str, delay_seconds: int) -> None:
        raise NotImplementedError("Use SqsBufferSchedulerClient for short buffer flushes")


class SqsBufferSchedulerClient:
    def __init__(self, client: Any, queue_url: str):
        self.client = client
        self.queue_url = queue_url

    def upsert_buffer_flush(self, conversation_id: str, delay_seconds: int) -> None:
        payload = json.dumps({"type": "buffer_flush", "conversation_id": conversation_id})
        self.client.send_message(
            QueueUrl=self.queue_url,
            MessageBody=payload,
            DelaySeconds=max(0, min(int(delay_seconds), 900)),
        )


def _safe_schedule_name(conversation_id: str, prefix: str = "") -> str:
    value = "".join(ch if ch.isalnum() or ch in "-_." else "-" for ch in conversation_id)
    return f"{prefix}{value}"[:64]


def default_scheduler_client(settings: Any) -> SchedulerClient:
    import boto3

    return SchedulerClient(
        boto3.client("scheduler"),
        settings.scheduler_role_arn,
        settings.session_timeout_lambda_arn,
        settings.scheduler_group_name,
    )


def default_buffer_scheduler_client(settings: Any) -> SqsBufferSchedulerClient:
    import boto3

    return SqsBufferSchedulerClient(boto3.client("sqs"), settings.incoming_queue_url)
