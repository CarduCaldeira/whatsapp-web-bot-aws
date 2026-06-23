from __future__ import annotations

import time
from typing import Any

from whatsapp_bot.models import (
    AgentConfig,
    AgentResponse,
    ConversationContext,
    ConversationTurn,
    IncomingMessage,
    MessageBufferFragment,
    MessageBufferState,
)
from whatsapp_bot.time_utils import isoformat, sortable_id, ttl_seconds


class ConversationRepository:
    def __init__(self, context_table: Any, turns_table: Any):
        self.context_table = context_table
        self.turns_table = turns_table

    def get_context(self, user_phone: str, conversation_id: str) -> ConversationContext | None:
        response = self.context_table.get_item(
            Key={"user_phone": user_phone, "conversation_id": conversation_id}
        )
        return ConversationContext.from_item(response.get("Item"))

    def get_active_context(self, user_phone: str) -> ConversationContext | None:
        response = self.context_table.query(
            KeyConditionExpression="user_phone = :phone",
            ExpressionAttributeValues={":phone": user_phone},
            ScanIndexForward=False,
            Limit=1,
        )
        items = response.get("Items", [])
        if not items:
            return None
        context = ConversationContext.from_item(items[0])
        if context is None or context.session_status != "active":
            return None
        return context

    def put_context(self, context: ConversationContext) -> None:
        self.context_table.put_item(Item=context.to_item())

    def build_context(self, user_phone: str, active_agent_id: str) -> ConversationContext:
        now = isoformat()
        conversation_id = sortable_id()
        return ConversationContext(
            user_phone=user_phone,
            conversation_id=conversation_id,
            active_agent_id=active_agent_id,
            session_status="active",
            last_activity=now,
            scheduler_name=conversation_id,
            ttl=ttl_seconds(hours=24),
        )

    def get_or_create_context(self, user_phone: str, active_agent_id: str) -> ConversationContext:
        context = self.get_active_context(user_phone)
        if context is not None:
            return context
        context = self.build_context(user_phone, active_agent_id)
        self.put_context(context)
        return context

    def update_active_context(
        self, user_phone: str, conversation_id: str, active_agent_id: str
    ) -> ConversationContext:
        context = ConversationContext(
            user_phone=user_phone,
            conversation_id=conversation_id,
            active_agent_id=active_agent_id,
            session_status="active",
            last_activity=isoformat(),
            scheduler_name=conversation_id,
            ttl=ttl_seconds(hours=24),
        )
        self.put_context(context)
        return context

    def close_session(self, user_phone: str, conversation_id: str) -> None:
        current = self.get_context(user_phone, conversation_id)
        if current is None:
            return
        closed = ConversationContext(
            user_phone=current.user_phone,
            conversation_id=current.conversation_id,
            active_agent_id=current.active_agent_id,
            session_status="closed",
            last_activity=isoformat(),
            scheduler_name=current.scheduler_name,
            ttl=ttl_seconds(hours=24),
        )
        self.put_context(closed)

    def load_history(self, conversation_id: str, limit: int = 20) -> list[dict[str, str]]:
        response = self.turns_table.query(
            KeyConditionExpression="conversation_id = :cid",
            ExpressionAttributeValues={":cid": conversation_id},
            ScanIndexForward=False,
            Limit=limit,
        )
        items = list(reversed(response.get("Items", [])))
        return [{"role": item["role"], "content": item["content"]} for item in items]

    def persist_turn(
        self,
        conversation_id: str,
        user_phone: str,
        user_message: str,
        agent_response: AgentResponse,
    ) -> None:
        now = isoformat()
        ttl = ttl_seconds(days=30)
        user_id = sortable_id()
        assistant_id = sortable_id()
        self.turns_table.put_item(
            Item=ConversationTurn.user(
                conversation_id=conversation_id,
                turn_id=user_id,
                user_phone=user_phone,
                content=user_message,
                timestamp=now,
                ttl=ttl,
            ).to_item()
        )
        self.turns_table.put_item(
            Item=ConversationTurn.assistant(
                conversation_id=conversation_id,
                turn_id=assistant_id,
                user_phone=user_phone,
                content=agent_response.response_text,
                agent_id=agent_response.agent_id,
                model_id=agent_response.model_id,
                agent_version_key=agent_response.agent_version_key,
                token_usage=agent_response.token_usage,
                latency_ms=agent_response.latency_ms,
                timestamp=now,
                ttl=ttl,
            ).to_item()
        )


class AgentConfigRepository:
    def __init__(self, table: Any, cache_ttl_seconds: int = 60):
        self.table = table
        self.cache_ttl_seconds = cache_ttl_seconds
        self._cache: list[AgentConfig] | None = None
        self._cache_loaded_at = 0.0

    def list_enabled(self) -> list[AgentConfig]:
        agents = self._load()
        return [agent for agent in agents if agent.enabled]

    def _load(self) -> list[AgentConfig]:
        now = time.monotonic()
        if self._cache is not None and now - self._cache_loaded_at < self.cache_ttl_seconds:
            return self._cache
        response = self.table.scan()
        agents = _latest_agent_versions(
            [AgentConfig.from_item(item) for item in response.get("Items", [])]
        )
        self._cache = agents
        self._cache_loaded_at = now
        return agents


def _latest_agent_versions(agents: list[AgentConfig]) -> list[AgentConfig]:
    latest_by_agent_id: dict[str, AgentConfig] = {}
    for agent in agents:
        current = latest_by_agent_id.get(agent.agent_id)
        if current is None or agent.agent_version > current.agent_version:
            latest_by_agent_id[agent.agent_id] = agent
    return list(latest_by_agent_id.values())


def _is_conditional_check_failed(exc: Exception) -> bool:
    response = getattr(exc, "response", {})
    error = response.get("Error", {}) if isinstance(response, dict) else {}
    return error.get("Code") == "ConditionalCheckFailedException"


class MessageBufferRepository:
    def __init__(self, table: Any):
        self.table = table

    def acquire_processing_lock(self, conversation_id: str) -> bool:
        try:
            self.table.put_item(
                Item={
                    "conversation_id": conversation_id,
                    "sk": "LOCK",
                    "acquired_at": isoformat(),
                    "ttl": ttl_seconds(minutes=5),
                },
                ConditionExpression=(
                    "attribute_not_exists(conversation_id) AND attribute_not_exists(sk)"
                ),
            )
            return True
        except Exception as exc:
            if _is_conditional_check_failed(exc):
                return False
            raise

    def release_processing_lock(self, conversation_id: str) -> None:
        self.table.delete_item(Key={"conversation_id": conversation_id, "sk": "LOCK"})

    def add_fragment(self, incoming: IncomingMessage) -> bool:
        now = isoformat()
        ttl = ttl_seconds(hours=1)
        self.table.put_item(
            Item=MessageBufferFragment.from_incoming(incoming, now, ttl).to_item()
        )
        try:
            self.table.put_item(
                Item=MessageBufferState.from_incoming(incoming, now, ttl).to_item(),
                ConditionExpression=(
                    "attribute_not_exists(conversation_id) AND attribute_not_exists(sk)"
                ),
            )
            return True
        except Exception as exc:
            if _is_conditional_check_failed(exc):
                return False
            raise

    def pop_consolidated_message(self, conversation_id: str) -> IncomingMessage | None:
        response = self.table.query(
            KeyConditionExpression="conversation_id = :cid",
            ExpressionAttributeValues={":cid": conversation_id},
        )
        items = response.get("Items", [])
        state_item = next((item for item in items if item.get("sk") == "STATE"), None)
        fragments = sorted(
            (
                MessageBufferFragment.from_item(item)
                for item in items
                if str(item.get("sk", "")).startswith("MSG#")
            ),
            key=lambda fragment: fragment.sk,
        )
        if not state_item or not fragments:
            return None

        state = MessageBufferState.from_item(state_item)
        body = "\n".join(fragment.body for fragment in fragments)
        first = fragments[0]
        message_ids = [fragment.message_id for fragment in fragments]
        incoming = IncomingMessage(
            conversation_id=conversation_id,
            from_=state.recipient_phone,
            body=body,
            timestamp=first.timestamp,
            message_id="buffer:" + ",".join(message_ids),
            channel_sender=state.channel_sender,
        )
        self.delete_buffer(conversation_id, items)
        return incoming

    def delete_buffer(self, conversation_id: str, items: list[dict[str, Any]]) -> None:
        for item in items:
            self.table.delete_item(Key={"conversation_id": conversation_id, "sk": item["sk"]})


def default_repositories(settings: Any) -> tuple[ConversationRepository, AgentConfigRepository]:
    import boto3

    key = (
        settings.conversation_context_table,
        settings.conversation_turns_table,
        settings.agent_config_table,
    )
    if key in _repositories_cache:
        return _repositories_cache[key]

    dynamodb = boto3.resource("dynamodb")
    repositories = (
        ConversationRepository(
            dynamodb.Table(settings.conversation_context_table),
            dynamodb.Table(settings.conversation_turns_table),
        ),
        AgentConfigRepository(dynamodb.Table(settings.agent_config_table)),
    )
    _repositories_cache[key] = repositories
    return repositories


def default_message_buffer_repository(settings: Any) -> MessageBufferRepository:
    import boto3

    if settings.incoming_message_buffer_table in _message_buffer_repository_cache:
        return _message_buffer_repository_cache[settings.incoming_message_buffer_table]

    dynamodb = boto3.resource("dynamodb")
    repository = MessageBufferRepository(dynamodb.Table(settings.incoming_message_buffer_table))
    _message_buffer_repository_cache[settings.incoming_message_buffer_table] = repository
    return repository


_repositories_cache: dict[
    tuple[str, str, str], tuple[ConversationRepository, AgentConfigRepository]
] = {}
_message_buffer_repository_cache: dict[str, MessageBufferRepository] = {}
