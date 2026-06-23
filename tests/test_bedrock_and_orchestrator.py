from __future__ import annotations

import json

import pytest

from whatsapp_bot.bedrock_client import BedrockClient, BedrockGenerationTimeout, PromptNotFoundError
from whatsapp_bot.config import Settings
from whatsapp_bot.models import AgentConfig, AgentResponse, ConversationContext, IncomingMessage
from whatsapp_bot.orchestrator import DEFAULT_FALLBACK_MESSAGE, OrchestratorService


class Body:
    def __init__(self, data):
        self.data = data

    def read(self):
        return json.dumps(self.data).encode()


class FakeRuntime:
    def __init__(self, text="support", usage=None):
        self.calls = []
        self.text = text
        self.usage = usage or {"input_tokens": 3, "output_tokens": 4}

    def invoke_model(self, **kwargs):
        self.calls.append(kwargs)
        return {
            "body": Body(
                {
                    "content": [{"text": self.text}],
                    "usage": self.usage,
                }
            )
        }


class FakeOpenAIRuntime:
    def __init__(self, text="resposta", usage=None):
        self.calls = []
        self.text = text
        self.usage = usage or {"prompt_tokens": 5, "completion_tokens": 6}

    def invoke_model(self, **kwargs):
        self.calls.append(kwargs)
        return {
            "body": Body(
                {
                    "choices": [{"message": {"content": self.text}}],
                    "usage": self.usage,
                }
            )
        }


class FakePromptClient:
    def __init__(self, text="system"):
        self.text = text

    def get_prompt(self, **kwargs):
        return {
            "variants": [
                {"templateConfiguration": {"text": {"text": self.text}}},
            ],
            "version": "1",
        }


def agent(agent_id="support", model_id="model") -> AgentConfig:
    return AgentConfig(
        agent_id=agent_id,
        agent_version=1,
        agent_version_key=f"{agent_id}#v0000000001",
        persona_name=agent_id,
        persona_description="helps",
        prompt_arn="arn:aws:bedrock:prompt/abc:1",
        model_id=model_id,
    )


def test_classifier_uses_deterministic_payload_and_validates_agent_id():
    runtime = FakeRuntime(text="support")
    bedrock = BedrockClient(runtime, FakePromptClient(), "classifier")
    selected = bedrock.classify_intent("preciso de ajuda", [agent("support")])
    payload = json.loads(runtime.calls[0]["body"].decode())
    assert selected == "support"
    assert payload["temperature"] == 0.0
    assert payload["max_tokens"] == 50


def test_generation_payload_ends_with_user_and_uses_cache_control():
    bedrock = BedrockClient(FakeRuntime(text="resposta"), FakePromptClient(), "classifier")
    payload = bedrock.build_generation_payload(
        "system", [{"role": "assistant", "content": "ola"}], "pergunta", agent().model_params
    )
    assert payload["messages"][-1] == {"role": "user", "content": "pergunta"}
    assert payload["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert "top_p" not in payload


def test_openai_gpt_oss_generation_uses_chat_payload_and_parses_usage():
    runtime = FakeOpenAIRuntime(text="resposta gpt")
    bedrock = BedrockClient(runtime, FakePromptClient(), "classifier")
    openai_agent = agent("quote", model_id="openai.gpt-oss-120b-1:0")

    response = bedrock.generate_response(
        openai_agent,
        "system",
        openai_agent.agent_version_key,
        [{"role": "assistant", "content": "ola"}],
        "pergunta",
    )

    payload = json.loads(runtime.calls[0]["body"].decode())
    assert runtime.calls[0]["modelId"] == "openai.gpt-oss-120b-1:0"
    assert payload["messages"][0] == {"role": "system", "content": "system"}
    assert payload["messages"][-1] == {"role": "user", "content": "pergunta"}
    assert payload["top_p"] == openai_agent.model_params.top_p
    assert response.response_text == "resposta gpt"
    assert response.token_usage == {"input_tokens": 5, "output_tokens": 6}


def test_empty_prompt_raises_error():
    bedrock = BedrockClient(FakeRuntime(), FakePromptClient(text=""), "classifier")
    try:
        bedrock.fetch_prompt(agent())
    except PromptNotFoundError:
        pass
    else:
        raise AssertionError("expected PromptNotFoundError")


class FakeConversationRepo:
    def __init__(self):
        self.persisted = []
        self.updated = []
        self.created = []
        self.history_limits = []

    def get_context(self, user_phone, conversation_id):
        return None

    def build_context(self, user_phone, active_agent_id):
        conversation_id = "conv-1"
        return ConversationContext(
            user_phone=user_phone,
            conversation_id=conversation_id,
            active_agent_id=active_agent_id,
            session_status="active",
            last_activity="now",
            scheduler_name=conversation_id,
            ttl=1,
        )

    def put_context(self, context):
        self.created.append(context)

    def get_or_create_context(self, user_phone, active_agent_id):
        return self.build_context(user_phone, active_agent_id)

    def load_history(self, conversation_id, limit=10):
        self.history_limits.append((conversation_id, limit))
        return []

    def persist_turn(self, conversation_id, user_phone, user_message, agent_response):
        self.persisted.append((conversation_id, user_phone, user_message, agent_response))

    def update_active_context(self, user_phone, conversation_id, active_agent_id):
        self.updated.append((user_phone, conversation_id, active_agent_id))


class FakeAgentRepo:
    def list_enabled(self):
        return [agent("support")]


class FakeBedrock:
    def classify_intent(self, message_body, agents):
        return "support"

    def fetch_prompt(self, selected_agent):
        return "system", "1"

    def generate_response(
        self, selected_agent, system_prompt, agent_version_key, history, user_message
    ):
        return AgentResponse(
            response_text="ola",
            agent_id="support",
            model_id="model",
            latency_ms=10,
            token_usage={"input_tokens": 1, "output_tokens": 1},
            agent_version_key=agent_version_key,
        )


class TimeoutBedrock(FakeBedrock):
    def generate_response(
        self, selected_agent, system_prompt, agent_version_key, history, user_message
    ):
        raise BedrockGenerationTimeout("timed out")


class MissingPromptBedrock(FakeBedrock):
    def fetch_prompt(self, selected_agent):
        raise PromptNotFoundError("missing prompt")


class FakeTwilio:
    def __init__(self):
        self.sent = []

    def send_text_message(self, channel_sender, recipient_phone, response_text):
        self.sent.append((channel_sender, recipient_phone, response_text))
        return "twilio-sid"


class FakeScheduler:
    def __init__(self):
        self.upserts = []
        self.flushes = []

    def upsert_timeout(self, conversation_id, user_phone, channel_sender, delay_minutes):
        self.upserts.append((conversation_id, user_phone, channel_sender, delay_minutes))

    def upsert_buffer_flush(self, conversation_id, delay_seconds):
        self.flushes.append((conversation_id, delay_seconds))


class FakeBufferRepo:
    def __init__(self, incoming=None, should_schedule=True, lock_acquired=True):
        self.incoming = incoming
        self.should_schedule = should_schedule
        self.lock_acquired = lock_acquired
        self.popped = []
        self.fragments = []
        self.lock_attempts = []
        self.released = []

    def add_fragment(self, incoming):
        self.fragments.append(incoming)
        return self.should_schedule

    def acquire_processing_lock(self, conversation_id):
        self.lock_attempts.append(conversation_id)
        return self.lock_acquired

    def release_processing_lock(self, conversation_id):
        self.released.append(conversation_id)

    def pop_consolidated_message(self, conversation_id):
        self.popped.append(conversation_id)
        return self.incoming


def settings() -> Settings:
    return Settings(
        incoming_queue_url="queue",
        conversation_context_table="ctx",
        agent_config_table="agents",
        conversation_turns_table="turns",
        incoming_message_buffer_table="buffer",
        twilio_account_sid_secret_name="account-sid",
        twilio_auth_token_secret_name="auth-token",
        twilio_webhook_url="https://example.com/prod/webhook",
        classifier_model_id="classifier",
        scheduler_role_arn="role",
        session_timeout_lambda_arn="lambda",
        orchestrator_lambda_arn="orchestrator",
        scheduler_group_name="default",
        session_timeout_minutes=30,
        message_buffer_seconds=2,
    )


def test_orchestrator_happy_path_persists_schedules_and_sends():
    conversation_repo = FakeConversationRepo()
    twilio = FakeTwilio()
    scheduler = FakeScheduler()
    service = OrchestratorService(
        settings(),
        conversation_repo,
        FakeAgentRepo(),
        FakeBedrock(),
        twilio,
        scheduler,
    )
    service.process_message(
        IncomingMessage(
            conversation_id="5511",
            from_="5511",
            body="oi",
            timestamp=1,
            message_id="twilio-sid",
            channel_sender="phone",
        )
    )
    assert conversation_repo.persisted[0][2] == "oi"
    assert conversation_repo.history_limits == [("conv-1", 10)]
    assert conversation_repo.updated == [("5511", "conv-1", "support")]
    assert scheduler.upserts == [("conv-1", "5511", "phone", 30)]
    assert twilio.sent == [("phone", "5511", "ola")]


def test_orchestrator_missing_prompt_raises_without_partial_send():
    conversation_repo = FakeConversationRepo()
    twilio = FakeTwilio()
    scheduler = FakeScheduler()
    service = OrchestratorService(
        settings(),
        conversation_repo,
        FakeAgentRepo(),
        MissingPromptBedrock(),
        twilio,
        scheduler,
    )

    with pytest.raises(PromptNotFoundError):
        service.process_message(
            IncomingMessage(
                conversation_id="conv-in",
                from_="5511",
                body="oi",
                timestamp=1,
                message_id="twilio-sid",
                channel_sender="phone",
            )
        )

    assert conversation_repo.persisted == []
    assert conversation_repo.updated == []
    assert scheduler.upserts == []
    assert twilio.sent == []


def test_orchestrator_generation_timeout_sends_fallback_response():
    conversation_repo = FakeConversationRepo()
    twilio = FakeTwilio()
    service = OrchestratorService(
        settings(),
        conversation_repo,
        FakeAgentRepo(),
        TimeoutBedrock(),
        twilio,
        FakeScheduler(),
    )

    service.process_message(
        IncomingMessage(
            conversation_id="conv-in",
            from_="5511",
            body="oi",
            timestamp=1,
            message_id="twilio-sid",
            channel_sender="phone",
        )
    )

    persisted_response = conversation_repo.persisted[0][3]
    assert persisted_response.response_text == DEFAULT_FALLBACK_MESSAGE
    assert persisted_response.token_usage == {"input_tokens": 0, "output_tokens": 0}
    assert twilio.sent == [("phone", "5511", DEFAULT_FALLBACK_MESSAGE)]


class ClosedConversationRepo(FakeConversationRepo):
    def get_context(self, user_phone, conversation_id):
        return ConversationContext(
            user_phone=user_phone,
            conversation_id=conversation_id,
            active_agent_id="support",
            session_status="closed",
            last_activity="old",
            scheduler_name=conversation_id,
            ttl=1,
        )


def test_orchestrator_closed_session_reinitializes_context_before_processing():
    conversation_repo = ClosedConversationRepo()
    twilio = FakeTwilio()
    scheduler = FakeScheduler()
    service = OrchestratorService(
        settings(),
        conversation_repo,
        FakeAgentRepo(),
        FakeBedrock(),
        twilio,
        scheduler,
    )

    service.process_message(
        IncomingMessage(
            conversation_id="old-conv",
            from_="5511",
            body="oi",
            timestamp=1,
            message_id="twilio-sid",
            channel_sender="phone",
        )
    )

    assert conversation_repo.created[0].conversation_id == "conv-1"
    assert conversation_repo.created[0].session_status == "active"
    assert conversation_repo.created[0].active_agent_id == "support"
    assert conversation_repo.persisted[0][0] == "conv-1"
    assert conversation_repo.updated == [("5511", "conv-1", "support")]
    assert scheduler.upserts == [("conv-1", "5511", "phone", 30)]


def test_orchestrator_flushes_buffer_and_processes_consolidated_message():
    incoming = IncomingMessage(
        conversation_id="5511",
        from_="5511",
        body="Sim\nquero falar com vendas",
        timestamp=1,
        message_id="buffer:twilio-sid.1,twilio-sid.2",
        channel_sender="phone",
    )
    buffer_repo = FakeBufferRepo(incoming)
    conversation_repo = FakeConversationRepo()
    twilio = FakeTwilio()
    service = OrchestratorService(
        settings(),
        conversation_repo,
        FakeAgentRepo(),
        FakeBedrock(),
        twilio,
        FakeScheduler(),
        buffer_repo,
        FakeScheduler(),
    )
    service.handle({"type": "buffer_flush", "conversation_id": "5511"})
    assert buffer_repo.popped == ["5511"]
    assert buffer_repo.released == ["5511"]
    assert conversation_repo.persisted[0][2] == "Sim\nquero falar com vendas"
    assert twilio.sent == [("phone", "5511", "ola")]


def test_orchestrator_skips_flush_when_conversation_is_locked():
    buffer_repo = FakeBufferRepo(lock_acquired=False)
    conversation_repo = FakeConversationRepo()
    twilio = FakeTwilio()
    service = OrchestratorService(
        settings(),
        conversation_repo,
        FakeAgentRepo(),
        FakeBedrock(),
        twilio,
        FakeScheduler(),
        buffer_repo,
        FakeScheduler(),
    )

    service.handle({"type": "buffer_flush", "conversation_id": "5511"})

    assert buffer_repo.lock_attempts == ["5511"]
    assert buffer_repo.popped == []
    assert buffer_repo.released == []
    assert conversation_repo.persisted == []
    assert twilio.sent == []


def test_orchestrator_flushes_buffer_from_sqs_record():
    incoming = IncomingMessage(
        conversation_id="5511",
        from_="5511",
        body="Sim",
        timestamp=1,
        message_id="buffer:twilio-sid.1",
        channel_sender="phone",
    )
    buffer_repo = FakeBufferRepo(incoming)
    conversation_repo = FakeConversationRepo()
    service = OrchestratorService(
        settings(),
        conversation_repo,
        FakeAgentRepo(),
        FakeBedrock(),
        FakeTwilio(),
        FakeScheduler(),
        buffer_repo,
        FakeScheduler(),
    )

    service.handle(
        {
            "Records": [
                {
                    "body": json.dumps(
                        {"type": "buffer_flush", "conversation_id": "5511"}
                    )
                }
            ]
        }
    )

    assert buffer_repo.popped == ["5511"]
    assert conversation_repo.persisted[0][2] == "Sim"


def test_orchestrator_buffers_sqs_record_and_schedules_only_new_window():
    incoming = IncomingMessage(
        conversation_id="",
        from_="5511",
        body="Sim",
        timestamp=1,
        message_id="twilio-sid.1",
        channel_sender="phone",
    )
    buffer_repo = FakeBufferRepo(should_schedule=True)
    buffer_scheduler = FakeScheduler()
    service = OrchestratorService(
        settings(),
        FakeConversationRepo(),
        FakeAgentRepo(),
        FakeBedrock(),
        FakeTwilio(),
        FakeScheduler(),
        buffer_repo,
        buffer_scheduler,
    )

    service.handle({"Records": [{"body": json.dumps(incoming.to_dict())}]})

    assert [fragment.message_id for fragment in buffer_repo.fragments] == ["twilio-sid.1"]
    assert buffer_scheduler.flushes == [("conv-1", 2)]
    assert buffer_repo.fragments[0].conversation_id == "conv-1"


def test_orchestrator_appends_sqs_record_without_rescheduling_existing_window():
    incoming = IncomingMessage(
        conversation_id="",
        from_="5511",
        body="quero vendas",
        timestamp=2,
        message_id="twilio-sid.2",
        channel_sender="phone",
    )
    buffer_repo = FakeBufferRepo(should_schedule=False)
    buffer_scheduler = FakeScheduler()
    service = OrchestratorService(
        settings(),
        FakeConversationRepo(),
        FakeAgentRepo(),
        FakeBedrock(),
        FakeTwilio(),
        FakeScheduler(),
        buffer_repo,
        buffer_scheduler,
    )

    service.handle({"Records": [{"body": json.dumps(incoming.to_dict())}]})

    assert [fragment.message_id for fragment in buffer_repo.fragments] == ["twilio-sid.2"]
    assert buffer_scheduler.flushes == []
    assert buffer_repo.fragments[0].conversation_id == "conv-1"
