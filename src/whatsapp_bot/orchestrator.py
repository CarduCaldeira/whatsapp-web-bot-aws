from __future__ import annotations

import json
import time
from dataclasses import replace
from typing import Any

from whatsapp_bot.bedrock_client import BedrockGenerationTimeout, default_bedrock_client
from whatsapp_bot.config import Settings
from whatsapp_bot.logging_utils import log_event
from whatsapp_bot.models import AgentConfig, AgentResponse, IncomingMessage
from whatsapp_bot.repositories import default_message_buffer_repository, default_repositories
from whatsapp_bot.scheduler_client import default_buffer_scheduler_client, default_scheduler_client
from whatsapp_bot.secrets_client import default_secrets_client
from whatsapp_bot.twilio_client import default_twilio_client

DEFAULT_FALLBACK_MESSAGE = "Tive um problema para responder agora. Pode repetir sua mensagem?"


class OrchestratorService:
    def __init__(
        self,
        settings: Settings,
        conversation_repo: Any,
        agent_repo: Any,
        bedrock: Any,
        twilio: Any,
        session_scheduler: Any,
        buffer_repo: Any | None = None,
        buffer_scheduler: Any | None = None,
    ):
        self.settings = settings
        self.conversation_repo = conversation_repo
        self.agent_repo = agent_repo
        self.bedrock = bedrock
        self.twilio = twilio
        self.session_scheduler = session_scheduler
        self.buffer_repo = buffer_repo
        self.buffer_scheduler = buffer_scheduler

    def handle(self, event: dict[str, Any]) -> None:
        if event.get("type") == "buffer_flush":
            self.flush_buffer(str(event["conversation_id"]))
            return

        for record in event.get("Records", []):
            payload = json.loads(record["body"])
            if payload.get("type") == "buffer_flush":
                self.flush_buffer(str(payload["conversation_id"]))
                continue
            incoming = IncomingMessage.from_dict(payload)
            self.buffer_incoming(incoming)

    def buffer_incoming(self, incoming: IncomingMessage) -> None:
        if self.buffer_repo is None or self.buffer_scheduler is None:
            raise RuntimeError("Message buffer dependencies are not configured")

        agents = self.agent_repo.list_enabled()
        if not agents:
            raise RuntimeError("No enabled agents configured")
        context = self.conversation_repo.get_or_create_context(
            incoming.from_, agents[0].agent_id
        )
        incoming = replace(incoming, conversation_id=context.conversation_id)
        should_schedule = self.buffer_repo.add_fragment(incoming)
        if should_schedule:
            self.buffer_scheduler.upsert_buffer_flush(
                incoming.conversation_id, self.settings.message_buffer_seconds
            )
            log_event(
                "message_buffer_started",
                conversation_id=incoming.conversation_id,
                message_id=incoming.message_id,
                buffer_seconds=self.settings.message_buffer_seconds,
            )
            return

        log_event(
            "message_buffer_appended",
            conversation_id=incoming.conversation_id,
            message_id=incoming.message_id,
        )

    def flush_buffer(self, conversation_id: str) -> None:
        if self.buffer_repo is None:
            raise RuntimeError("Message buffer repository is not configured")
        if not self.buffer_repo.acquire_processing_lock(conversation_id):
            log_event("message_buffer_locked", conversation_id=conversation_id)
            return
        try:
            incoming = self.buffer_repo.pop_consolidated_message(conversation_id)
            if incoming is None:
                log_event("message_buffer_empty", conversation_id=conversation_id)
                return
            log_event(
                "message_buffer_flushed",
                conversation_id=conversation_id,
                message_id=incoming.message_id,
            )
            self.process_message(incoming)
        finally:
            self.buffer_repo.release_processing_lock(conversation_id)

    def process_message(self, incoming: IncomingMessage) -> None:
        start = time.monotonic()
        agents = self.agent_repo.list_enabled()
        if not agents:
            raise RuntimeError("No enabled agents configured")

        context = self.conversation_repo.get_context(incoming.from_, incoming.conversation_id)
        if context is None or context.session_status == "closed":
            context = self.conversation_repo.build_context(incoming.from_, agents[0].agent_id)
            self.conversation_repo.put_context(context)
            incoming = replace(incoming, conversation_id=context.conversation_id)

        selected_agent, selection_reason = self._select_agent(incoming.body, agents, context)
        system_prompt, _ = self.bedrock.fetch_prompt(selected_agent)
        history = self.conversation_repo.load_history(incoming.conversation_id, limit=10)

        try:
            agent_response = self.bedrock.generate_response(
                selected_agent,
                system_prompt,
                selected_agent.agent_version_key,
                history,
                incoming.body,
            )
        except BedrockGenerationTimeout:
            agent_response = AgentResponse(
                response_text=DEFAULT_FALLBACK_MESSAGE,
                agent_id=selected_agent.agent_id,
                model_id=selected_agent.model_id,
                latency_ms=0,
                token_usage={"input_tokens": 0, "output_tokens": 0},
                agent_version_key=selected_agent.agent_version_key,
            )

        self.conversation_repo.persist_turn(
            incoming.conversation_id, incoming.from_, incoming.body, agent_response
        )
        self.conversation_repo.update_active_context(
            incoming.from_, incoming.conversation_id, selected_agent.agent_id
        )
        self.session_scheduler.upsert_timeout(
            incoming.conversation_id,
            incoming.from_,
            incoming.channel_sender,
            self.settings.session_timeout_minutes,
        )
        message_sid = self.twilio.send_text_message(
            incoming.channel_sender,
            incoming.from_,
            agent_response.response_text,
        )
        total_latency_ms = int((time.monotonic() - start) * 1000)
        log_event(
            "conversation_turn_processed",
            conversation_id=incoming.conversation_id,
            agent_id=selected_agent.agent_id,
            agent_version=selected_agent.agent_version,
            selection_reason=selection_reason,
            latency_ms=total_latency_ms,
            token_usage=agent_response.token_usage,
            message_sid=message_sid,
        )

    def _select_agent(
        self, message_body: str, agents: list[AgentConfig], context: Any
    ) -> tuple[AgentConfig, str]:
        classified_agent_id = self.bedrock.classify_intent(message_body, agents)
        if classified_agent_id:
            return _agent_by_id(agents, classified_agent_id), "llm_classification"

        active_id = getattr(context, "active_agent_id", None)
        if active_id and any(agent.agent_id == active_id for agent in agents):
            return _agent_by_id(agents, active_id), "active_agent_fallback"
        return agents[0], "default"


def _agent_by_id(agents: list[AgentConfig], agent_id: str) -> AgentConfig:
    return next(agent for agent in agents if agent.agent_id == agent_id)


def handler(event: dict[str, Any], context: Any) -> None:
    settings = Settings.from_env()
    conversation_repo, agent_repo = default_repositories(settings)
    secrets = default_secrets_client()
    service = OrchestratorService(
        settings,
        conversation_repo,
        agent_repo,
        default_bedrock_client(settings),
        default_twilio_client(settings, secrets),
        default_scheduler_client(settings),
        default_message_buffer_repository(settings),
        default_buffer_scheduler_client(settings),
    )
    service.handle(event)
