from __future__ import annotations

import json
import time
from typing import Any

from whatsapp_bot.models import AgentConfig, AgentResponse, ModelParams


class PromptNotFoundError(RuntimeError):
    pass


class BedrockGenerationTimeout(RuntimeError):
    pass


class BedrockClient:
    def __init__(self, runtime_client: Any, agent_client: Any, classifier_model_id: str):
        self.runtime_client = runtime_client
        self.agent_client = agent_client
        self.classifier_model_id = classifier_model_id
        self._prompt_cache: dict[str, tuple[str, str]] = {}

    def classify_intent(self, message_body: str, agents: list[AgentConfig]) -> str | None:
        descriptions = "\n".join(
            f"agent_id: {agent.agent_id} | {agent.persona_description}" for agent in agents
        )
        prompt = (
            "Selecione o agent_id mais adequado para a mensagem do usuario.\n\n"
            f"Agentes:\n{descriptions}\n\n"
            f"Mensagem do usuario:\n{message_body}\n\n"
            "Retorne somente o agent_id."
        )
        payload = {
            "anthropic_version": "bedrock-2023-05-31",
            "system": "Voce e um roteador de intencoes. Retorne apenas o agent_id mais adequado.",
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": 50,
            "temperature": 0.0,
        }
        try:
            response = self.runtime_client.invoke_model(
                modelId=self.classifier_model_id,
                body=json.dumps(payload).encode("utf-8"),
                contentType="application/json",
                accept="application/json",
            )
            text = _read_bedrock_text(response)
        except Exception:
            return None

        valid_ids = {agent.agent_id for agent in agents}
        candidate = text.strip().strip('"').strip("'")
        return candidate if candidate in valid_ids else None

    def fetch_prompt(self, agent: AgentConfig) -> tuple[str, str]:
        if agent.prompt_arn in self._prompt_cache:
            return self._prompt_cache[agent.prompt_arn]

        response = self.agent_client.get_prompt(promptIdentifier=agent.prompt_arn)
        variants = response.get("variants") or []
        if not variants:
            raise PromptNotFoundError(agent.prompt_arn)
        text = (
            variants[0]
            .get("templateConfiguration", {})
            .get("text", {})
            .get("text", "")
        )
        if not text:
            raise PromptNotFoundError(agent.prompt_arn)

        version = _extract_prompt_version(agent.prompt_arn, response)
        self._prompt_cache[agent.prompt_arn] = (text, version)
        return text, version

    def build_generation_payload(
        self,
        system_prompt: str,
        history: list[dict[str, str]],
        user_message: str,
        model_params: ModelParams,
    ) -> dict[str, Any]:
        messages = [*history, {"role": "user", "content": user_message}]
        return {
            "anthropic_version": "bedrock-2023-05-31",
            "system": [
                {
                    "type": "text",
                    "text": system_prompt,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            "messages": messages,
            "max_tokens": model_params.max_tokens,
            "temperature": model_params.temperature,
        }

    def build_openai_generation_payload(
        self,
        system_prompt: str,
        history: list[dict[str, str]],
        user_message: str,
        model_params: ModelParams,
    ) -> dict[str, Any]:
        messages = [
            {"role": "system", "content": system_prompt},
            *history,
            {"role": "user", "content": user_message},
        ]
        return {
            "messages": messages,
            "max_tokens": model_params.max_tokens,
            "temperature": model_params.temperature,
            "top_p": model_params.top_p,
        }

    def generate_response(
        self,
        agent: AgentConfig,
        system_prompt: str,
        agent_version_key: str,
        history: list[dict[str, str]],
        user_message: str,
    ) -> AgentResponse:
        if _is_openai_gpt_oss_model(agent.model_id):
            payload = self.build_openai_generation_payload(
                system_prompt, history, user_message, agent.model_params
            )
        else:
            payload = self.build_generation_payload(
                system_prompt, history, user_message, agent.model_params
            )
        start = time.monotonic()
        try:
            response = self.runtime_client.invoke_model(
                modelId=agent.model_id,
                body=json.dumps(payload).encode("utf-8"),
                contentType="application/json",
                accept="application/json",
            )
        except TimeoutError as exc:
            raise BedrockGenerationTimeout(str(exc)) from exc
        latency_ms = int((time.monotonic() - start) * 1000)
        body = _read_json_body(response)
        text = _content_text(body)
        usage = _usage_tokens(body)
        return AgentResponse(
            response_text=text,
            agent_id=agent.agent_id,
            model_id=agent.model_id,
            latency_ms=latency_ms,
            token_usage=usage,
            agent_version_key=agent_version_key,
        )


def _read_json_body(response: dict[str, Any]) -> dict[str, Any]:
    body = response.get("body")
    if hasattr(body, "read"):
        raw = body.read()
    else:
        raw = body or b"{}"
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    return json.loads(raw)


def _content_text(body: dict[str, Any]) -> str:
    choices = body.get("choices", [])
    if isinstance(choices, list) and choices:
        first = choices[0]
        if isinstance(first, dict):
            message = first.get("message", {})
            if isinstance(message, dict) and message.get("content") is not None:
                return str(message["content"]).strip()
            if first.get("text") is not None:
                return str(first["text"]).strip()

    content = body.get("content", [])
    if isinstance(content, list):
        parts = [part.get("text", "") for part in content if isinstance(part, dict)]
        return "".join(parts).strip()
    return str(content).strip()


def _usage_tokens(body: dict[str, Any]) -> dict[str, int]:
    usage = body.get("usage") or {}
    return {
        "input_tokens": int(usage.get("input_tokens", usage.get("prompt_tokens", 0))),
        "output_tokens": int(
            usage.get("output_tokens", usage.get("completion_tokens", 0))
        ),
    }


def _read_bedrock_text(response: dict[str, Any]) -> str:
    return _content_text(_read_json_body(response))


def _extract_prompt_version(prompt_arn: str, response: dict[str, Any]) -> str:
    if ":" in prompt_arn.rsplit("/", 1)[-1]:
        return prompt_arn.rsplit(":", 1)[-1]
    return str(response.get("version") or response.get("id") or "unknown")


def _is_openai_gpt_oss_model(model_id: str) -> bool:
    return model_id.startswith("openai.gpt-oss")


def default_bedrock_client(settings: Any) -> BedrockClient:
    import boto3

    if settings.classifier_model_id in _bedrock_client_cache:
        return _bedrock_client_cache[settings.classifier_model_id]

    client = BedrockClient(
        boto3.client("bedrock-runtime"),
        boto3.client("bedrock-agent"),
        settings.classifier_model_id,
    )
    _bedrock_client_cache[settings.classifier_model_id] = client
    return client


_bedrock_client_cache: dict[str, BedrockClient] = {}
