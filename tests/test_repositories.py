from __future__ import annotations

from whatsapp_bot.models import (
    AgentConfig,
    AgentResponse,
    ConversationTurn,
    IncomingMessage,
    MessageBufferFragment,
    MessageBufferState,
)
from whatsapp_bot.repositories import (
    AgentConfigRepository,
    ConversationRepository,
    MessageBufferRepository,
)


class FakeTable:
    def __init__(self, items=None):
        self.items = items or []
        self.puts = []
        self.scans = 0

    def get_item(self, Key):
        for item in self.items:
            if all(item.get(key) == value for key, value in Key.items()):
                return {"Item": item}
        return {}

    def put_item(self, Item, **kwargs):
        if "ConditionExpression" in kwargs and self.get_item(Key=_key_for(Item)).get("Item"):
            raise ConditionalCheckFailed()
        key = _key_for(Item)
        self.items = [
            item
            for item in self.items
            if not all(item.get(key_name) == value for key_name, value in key.items())
        ]
        self.puts.append(Item)
        self.items.append(Item)

    def delete_item(self, Key):
        self.items = [
            item
            for item in self.items
            if not all(item.get(key) == value for key, value in Key.items())
        ]

    def query(self, **kwargs):
        values = kwargs.get("ExpressionAttributeValues", {})
        expected_id = values.get(":cid")
        expected_phone = values.get(":phone")
        limit = kwargs.get("Limit")
        items = list(self.items)
        if expected_id is not None:
            key_name = (
                "conversation_id"
                if any("conversation_id" in item for item in items)
                else "agent_id"
            )
            items = [item for item in items if item.get(key_name) == expected_id]
        if expected_phone is not None:
            items = [item for item in items if item.get("user_phone") == expected_phone]
        if kwargs.get("ScanIndexForward") is False:
            items = list(reversed(items))
        if limit:
            items = items[:limit]
        return {"Items": items}

    def scan(self):
        self.scans += 1
        return {"Items": list(self.items)}


class ConditionalCheckFailed(Exception):
    response = {"Error": {"Code": "ConditionalCheckFailedException"}}


def _key_for(item):
    if "conversation_id" in item:
        if "user_phone" in item and "sk" not in item and "turn_id" not in item:
            return {
                "user_phone": item["user_phone"],
                "conversation_id": item["conversation_id"],
            }
        key = {"conversation_id": item["conversation_id"]}
        if "sk" in item:
            key["sk"] = item["sk"]
        if "turn_id" in item:
            key["turn_id"] = item["turn_id"]
        return key
    return {"agent_id": item["agent_id"], "agent_version_key": item["agent_version_key"]}


def test_context_missing_builds_active_context_with_first_agent():
    repo = ConversationRepository(FakeTable(), FakeTable())
    context = repo.build_context("5511", "support")
    assert context.session_status == "active"
    assert context.active_agent_id == "support"
    assert context.user_phone == "5511"
    assert context.scheduler_name == context.conversation_id


def test_corrupt_context_returns_none():
    repo = ConversationRepository(
        FakeTable([{"user_phone": "5511", "conversation_id": "conv-1"}]), FakeTable()
    )
    assert repo.get_context("5511", "conv-1") is None


def test_update_active_context_sets_active_session_and_last_activity():
    table = FakeTable()
    repo = ConversationRepository(table, FakeTable())

    context = repo.update_active_context("5511", "conv-1", "support")

    assert context.user_phone == "5511"
    assert context.conversation_id == "conv-1"
    assert context.active_agent_id == "support"
    assert context.session_status == "active"
    assert context.last_activity.endswith("Z")
    assert table.get_item(Key={"user_phone": "5511", "conversation_id": "conv-1"})[
        "Item"
    ] == context.to_item()


def test_close_session_preserves_active_agent_id_and_context_item():
    context_table = FakeTable()
    repo = ConversationRepository(context_table, FakeTable())
    context = repo.build_context("5511", "support")
    repo.put_context(context)

    repo.close_session("5511", context.conversation_id)

    closed = repo.get_context("5511", context.conversation_id)
    assert closed is not None
    assert closed.session_status == "closed"
    assert closed.active_agent_id == "support"


def test_agent_config_filters_enabled_agents():
    table = FakeTable(
        [
            {
                "agent_version_key": "enabled#v0000000001",
                "agent_id": "enabled",
                "agent_version": 1,
                "persona_description": "ok",
                "prompt_arn": "arn:prompt:1",
                "enabled": True,
            },
            {
                "agent_version_key": "disabled#v0000000001",
                "agent_id": "disabled",
                "agent_version": 1,
                "persona_description": "no",
                "prompt_arn": "arn:prompt:2",
                "enabled": False,
            },
        ]
    )
    agents = AgentConfigRepository(table).list_enabled()
    assert [agent.agent_id for agent in agents] == ["enabled"]


def test_agent_config_returns_latest_version_per_agent():
    table = FakeTable(
        [
            {
                "agent_version_key": "support#v0000000001",
                "agent_id": "support",
                "agent_version": 1,
                "persona_description": "old",
                "prompt_arn": "arn:prompt:1",
                "enabled": True,
            },
            {
                "agent_version_key": "support#v0000000002",
                "agent_id": "support",
                "agent_version": 2,
                "persona_description": "new",
                "prompt_arn": "arn:prompt:2",
                "enabled": True,
            },
        ]
    )
    agents = AgentConfigRepository(table).list_enabled()
    assert len(agents) == 1
    assert agents[0].agent_id == "support"
    assert agents[0].agent_version == 2
    assert agents[0].prompt_arn == "arn:prompt:2"


def test_agent_config_cache_reuses_scan_until_ttl_expires(monkeypatch):
    now = 100.0
    monkeypatch.setattr("whatsapp_bot.repositories.time.monotonic", lambda: now)
    table = FakeTable(
        [
            {
                "agent_version_key": "support#v0000000001",
                "agent_id": "support",
                "agent_version": 1,
                "persona_description": "support",
                "prompt_arn": "arn:prompt:1",
                "enabled": True,
            },
        ]
    )
    repo = AgentConfigRepository(table, cache_ttl_seconds=60)

    assert [agent.agent_id for agent in repo.list_enabled()] == ["support"]
    table.items.append(
        {
            "agent_version_key": "sales#v0000000001",
            "agent_id": "sales",
            "agent_version": 1,
            "persona_description": "sales",
            "prompt_arn": "arn:prompt:2",
            "enabled": True,
        }
    )
    assert [agent.agent_id for agent in repo.list_enabled()] == ["support"]
    assert table.scans == 1

    now = 161.0

    assert {agent.agent_id for agent in repo.list_enabled()} == {"support", "sales"}
    assert table.scans == 2


def test_agent_config_latest_disabled_removes_agent():
    table = FakeTable(
        [
            {
                "agent_version_key": "support#v0000000001",
                "agent_id": "support",
                "agent_version": 1,
                "persona_description": "old",
                "prompt_arn": "arn:prompt:1",
                "enabled": True,
            },
            {
                "agent_version_key": "support#v0000000002",
                "agent_id": "support",
                "agent_version": 2,
                "persona_description": "new",
                "prompt_arn": "arn:prompt:2",
                "enabled": False,
            },
        ]
    )
    assert AgentConfigRepository(table).list_enabled() == []


def test_persist_turn_writes_user_and_assistant_items():
    turns = FakeTable()
    repo = ConversationRepository(FakeTable(), turns)
    repo.persist_turn(
        "conv-1",
        "5511",
        "oi",
        AgentResponse(
            response_text="ola",
            agent_id="support",
            model_id="model",
            latency_ms=12,
            token_usage={"input_tokens": 1, "output_tokens": 2},
            agent_version_key="support#v0000000001",
        ),
    )
    assert len(turns.puts) == 2
    assert turns.puts[0]["conversation_id"] == "conv-1"
    assert turns.puts[0]["user_phone"] == "5511"
    assert turns.puts[0]["role"] == "user"
    assert turns.puts[1]["role"] == "assistant"
    assert turns.puts[1]["agent_id"] == "support"
    assert turns.puts[1]["agent_version_key"] == "support#v0000000001"
    assert "prompt_version_id" not in turns.puts[1]


def test_history_returns_latest_twenty_in_chronological_order():
    items = [
        {"conversation_id": "5511", "turn_id": f"{i:02}", "role": "user", "content": str(i)}
        for i in range(25)
    ]
    repo = ConversationRepository(FakeTable(), FakeTable(items))
    history = repo.load_history("5511")
    assert len(history) == 20
    assert history[0]["content"] == "5"
    assert history[-1]["content"] == "24"


def test_agent_config_from_item_defaults_model_params():
    agent = AgentConfig.from_item(
        {
            "agent_version_key": "support#v0000000001",
            "agent_id": "support",
            "agent_version": 1,
            "persona_description": "support",
            "prompt_arn": "arn",
        }
    )
    assert agent.model_params.max_tokens == 1024
    assert agent.model_params.temperature == 0.7


def test_conversation_turn_models_write_expected_items():
    user_turn = ConversationTurn.user(
        conversation_id="conv-1",
        turn_id="turn-1",
        user_phone="5511",
        content="oi",
        timestamp="now",
        ttl=123,
    )
    assistant_turn = ConversationTurn.assistant(
        conversation_id="conv-1",
        turn_id="turn-2",
        user_phone="5511",
        content="ola",
        agent_id="support",
        model_id="model",
        agent_version_key="support#v0000000001",
        token_usage={"input_tokens": 1, "output_tokens": 2},
        latency_ms=10,
        timestamp="now",
        ttl=123,
    )

    assert user_turn.to_item() == {
        "conversation_id": "conv-1",
        "turn_id": "turn-1",
        "user_phone": "5511",
        "role": "user",
        "content": "oi",
        "timestamp": "now",
        "ttl": 123,
    }
    assert assistant_turn.to_item()["agent_version_key"] == "support#v0000000001"
    assert assistant_turn.to_item()["token_usage"] == {
        "input_tokens": 1,
        "output_tokens": 2,
    }


def test_message_buffer_models_round_trip_items():
    incoming = IncomingMessage(
        conversation_id="conv-1",
        from_="5511",
        body="oi",
        timestamp=2,
        message_id="twilio-sid.2",
        channel_sender="phone",
    )
    fragment = MessageBufferFragment.from_incoming(incoming, "now", 123)
    state = MessageBufferState.from_incoming(incoming, "now", 123)

    assert MessageBufferFragment.from_item(fragment.to_item()) == fragment
    assert MessageBufferState.from_item(state.to_item()) == state
    assert fragment.sk == "MSG#0000000000002#twilio-sid.2"
    assert state.sk == "STATE"


def test_message_buffer_processing_lock_is_conditional_and_releasable():
    table = FakeTable()
    repo = MessageBufferRepository(table)

    assert repo.acquire_processing_lock("conv-1") is True
    assert repo.acquire_processing_lock("conv-1") is False
    assert table.get_item(Key={"conversation_id": "conv-1", "sk": "LOCK"}).get("Item")

    repo.release_processing_lock("conv-1")

    assert table.get_item(Key={"conversation_id": "conv-1", "sk": "LOCK"}) == {}


def test_message_buffer_consolidates_fragments_and_deletes_items():
    table = FakeTable()
    repo = MessageBufferRepository(table)
    first_needs_schedule = repo.add_fragment(
        IncomingMessage(
            conversation_id="5511",
            from_="5511",
            body="quero falar com vendas",
            timestamp=2,
            message_id="twilio-sid.2",
            channel_sender="phone",
        )
    )
    second_needs_schedule = repo.add_fragment(
        IncomingMessage(
            conversation_id="5511",
            from_="5511",
            body="Sim",
            timestamp=1,
            message_id="twilio-sid.1",
            channel_sender="phone",
        )
    )

    incoming = repo.pop_consolidated_message("5511")

    assert first_needs_schedule is True
    assert second_needs_schedule is False
    assert incoming is not None
    assert incoming.body == "Sim\nquero falar com vendas"
    assert incoming.message_id == "buffer:twilio-sid.1,twilio-sid.2"
    assert table.items == []
