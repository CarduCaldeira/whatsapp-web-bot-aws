from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

Role = Literal["user", "assistant"]


@dataclass(frozen=True)
class IncomingMessage:
    conversation_id: str
    from_: str
    body: str
    timestamp: int
    message_id: str
    channel_sender: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "conversation_id": self.conversation_id,
            "from": self.from_,
            "body": self.body,
            "timestamp": self.timestamp,
            "message_id": self.message_id,
            "channel_sender": self.channel_sender,
        }

    @classmethod
    def from_dict(cls, item: dict[str, Any]) -> IncomingMessage:
        return cls(
            conversation_id=str(item["conversation_id"]),
            from_=str(item.get("from", item["conversation_id"])),
            body=str(item["body"]),
            timestamp=int(item["timestamp"]),
            message_id=str(item["message_id"]),
            channel_sender=str(item.get("channel_sender", item.get("phone_number_id", ""))),
        )


@dataclass(frozen=True)
class ModelParams:
    max_tokens: int = 1024
    temperature: float = 0.7
    top_p: float = 0.9

    @classmethod
    def from_dict(cls, item: dict[str, Any] | None) -> ModelParams:
        item = item or {}
        return cls(
            max_tokens=int(item.get("max_tokens", 1024)),
            temperature=float(item.get("temperature", 0.7)),
            top_p=float(item.get("top_p", 0.9)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
            "top_p": self.top_p,
        }


@dataclass(frozen=True)
class AgentConfig:
    agent_id: str
    agent_version: int
    agent_version_key: str
    persona_name: str
    persona_description: str
    prompt_arn: str
    model_id: str
    model_params: ModelParams = field(default_factory=ModelParams)
    enabled: bool = True
    created_at: str = ""
    updated_at: str = ""

    @classmethod
    def from_item(cls, item: dict[str, Any]) -> AgentConfig:
        return cls(
            agent_id=str(item["agent_id"]),
            agent_version=int(item.get("agent_version", 1)),
            agent_version_key=str(
                item.get(
                    "agent_version_key",
                    f"{item['agent_id']}#v{int(item.get('agent_version', 1)):010d}",
                )
            ),
            persona_name=str(item.get("persona_name", item["agent_id"])),
            persona_description=str(item.get("persona_description", "")),
            prompt_arn=str(item.get("prompt_arn", "")),
            model_id=str(
                item.get("model_id", "us.anthropic.claude-haiku-4-5-20251001-v1:0")
            ),
            model_params=ModelParams.from_dict(item.get("model_params")),
            enabled=bool(item.get("enabled", True)),
            created_at=str(item.get("created_at", "")),
            updated_at=str(item.get("updated_at", "")),
        )


@dataclass(frozen=True)
class ConversationContext:
    user_phone: str
    conversation_id: str
    active_agent_id: str
    session_status: Literal["active", "closed"]
    last_activity: str
    scheduler_name: str
    ttl: int

    @classmethod
    def from_item(cls, item: dict[str, Any] | None) -> ConversationContext | None:
        if not item:
            return None
        try:
            status = item["session_status"]
            if status not in {"active", "closed"}:
                return None
            return cls(
                user_phone=str(item["user_phone"]),
                conversation_id=str(item["conversation_id"]),
                active_agent_id=str(item["active_agent_id"]),
                session_status=status,
                last_activity=str(item["last_activity"]),
                scheduler_name=str(item["scheduler_name"]),
                ttl=int(item["ttl"]),
            )
        except (KeyError, TypeError, ValueError):
            return None

    def to_item(self) -> dict[str, Any]:
        return {
            "user_phone": self.user_phone,
            "conversation_id": self.conversation_id,
            "active_agent_id": self.active_agent_id,
            "session_status": self.session_status,
            "last_activity": self.last_activity,
            "scheduler_name": self.scheduler_name,
            "ttl": self.ttl,
        }


@dataclass(frozen=True)
class ConversationTurn:
    conversation_id: str
    turn_id: str
    user_phone: str
    role: Role
    content: str
    timestamp: str
    ttl: int
    agent_id: str = ""
    model_id: str = ""
    agent_version_key: str = ""
    token_usage: dict[str, int] = field(default_factory=dict)
    latency_ms: int = 0

    @classmethod
    def user(
        cls,
        conversation_id: str,
        turn_id: str,
        user_phone: str,
        content: str,
        timestamp: str,
        ttl: int,
    ) -> ConversationTurn:
        return cls(
            conversation_id=conversation_id,
            turn_id=turn_id,
            user_phone=user_phone,
            role="user",
            content=content,
            timestamp=timestamp,
            ttl=ttl,
        )

    @classmethod
    def assistant(
        cls,
        conversation_id: str,
        turn_id: str,
        user_phone: str,
        content: str,
        agent_id: str,
        model_id: str,
        agent_version_key: str,
        token_usage: dict[str, int],
        latency_ms: int,
        timestamp: str,
        ttl: int,
    ) -> ConversationTurn:
        return cls(
            conversation_id=conversation_id,
            turn_id=turn_id,
            user_phone=user_phone,
            role="assistant",
            content=content,
            agent_id=agent_id,
            model_id=model_id,
            agent_version_key=agent_version_key,
            token_usage=token_usage,
            latency_ms=latency_ms,
            timestamp=timestamp,
            ttl=ttl,
        )

    def to_item(self) -> dict[str, Any]:
        item: dict[str, Any] = {
            "conversation_id": self.conversation_id,
            "turn_id": self.turn_id,
            "user_phone": self.user_phone,
            "role": self.role,
            "content": self.content,
            "timestamp": self.timestamp,
            "ttl": self.ttl,
        }
        if self.role == "assistant":
            item.update(
                {
                    "agent_id": self.agent_id,
                    "model_id": self.model_id,
                    "agent_version_key": self.agent_version_key,
                    "token_usage": self.token_usage,
                    "latency_ms": self.latency_ms,
                }
            )
        return item


@dataclass(frozen=True)
class MessageBufferFragment:
    conversation_id: str
    sk: str
    user_phone: str
    message_id: str
    body: str
    timestamp: int
    received_at: str
    ttl: int

    @classmethod
    def from_incoming(
        cls, incoming: IncomingMessage, received_at: str, ttl: int
    ) -> MessageBufferFragment:
        return cls(
            conversation_id=incoming.conversation_id,
            sk=f"MSG#{incoming.timestamp:013d}#{incoming.message_id}",
            user_phone=incoming.from_,
            message_id=incoming.message_id,
            body=incoming.body,
            timestamp=incoming.timestamp,
            received_at=received_at,
            ttl=ttl,
        )

    @classmethod
    def from_item(cls, item: dict[str, Any]) -> MessageBufferFragment:
        return cls(
            conversation_id=str(item["conversation_id"]),
            sk=str(item["sk"]),
            user_phone=str(item["user_phone"]),
            message_id=str(item["message_id"]),
            body=str(item["body"]),
            timestamp=int(item["timestamp"]),
            received_at=str(item["received_at"]),
            ttl=int(item["ttl"]),
        )

    def to_item(self) -> dict[str, Any]:
        return {
            "conversation_id": self.conversation_id,
            "sk": self.sk,
            "user_phone": self.user_phone,
            "message_id": self.message_id,
            "body": self.body,
            "timestamp": self.timestamp,
            "received_at": self.received_at,
            "ttl": self.ttl,
        }


@dataclass(frozen=True)
class MessageBufferState:
    conversation_id: str
    user_phone: str
    channel_sender: str
    recipient_phone: str
    window_started_at: str
    scheduler_name: str
    ttl: int
    sk: str = "STATE"

    @classmethod
    def from_incoming(
        cls, incoming: IncomingMessage, window_started_at: str, ttl: int
    ) -> MessageBufferState:
        return cls(
            conversation_id=incoming.conversation_id,
            user_phone=incoming.from_,
            channel_sender=incoming.channel_sender,
            recipient_phone=incoming.from_,
            window_started_at=window_started_at,
            scheduler_name=f"buffer-{incoming.conversation_id}",
            ttl=ttl,
        )

    @classmethod
    def from_item(cls, item: dict[str, Any]) -> MessageBufferState:
        return cls(
            conversation_id=str(item["conversation_id"]),
            sk=str(item.get("sk", "STATE")),
            user_phone=str(item["user_phone"]),
            channel_sender=str(item["channel_sender"]),
            recipient_phone=str(item["recipient_phone"]),
            window_started_at=str(item["window_started_at"]),
            scheduler_name=str(item["scheduler_name"]),
            ttl=int(item["ttl"]),
        )

    def to_item(self) -> dict[str, Any]:
        return {
            "conversation_id": self.conversation_id,
            "sk": self.sk,
            "user_phone": self.user_phone,
            "channel_sender": self.channel_sender,
            "recipient_phone": self.recipient_phone,
            "window_started_at": self.window_started_at,
            "scheduler_name": self.scheduler_name,
            "ttl": self.ttl,
        }


@dataclass(frozen=True)
class AgentResponse:
    response_text: str
    agent_id: str
    model_id: str
    latency_ms: int
    token_usage: dict[str, int]
    agent_version_key: str
