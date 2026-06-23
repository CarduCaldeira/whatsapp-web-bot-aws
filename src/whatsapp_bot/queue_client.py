from __future__ import annotations

import json
from typing import Any

from whatsapp_bot.models import IncomingMessage


class IncomingQueueClient:
    def __init__(self, client: Any, queue_url: str):
        self.client = client
        self.queue_url = queue_url

    def send(self, incoming: IncomingMessage) -> None:
        self.client.send_message(
            QueueUrl=self.queue_url,
            MessageBody=json.dumps(incoming.to_dict()),
        )


def default_incoming_queue_client(settings: Any) -> IncomingQueueClient:
    import boto3

    return IncomingQueueClient(boto3.client("sqs"), settings.incoming_queue_url)
