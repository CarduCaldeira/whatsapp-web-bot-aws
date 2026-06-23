#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import subprocess
from datetime import UTC, datetime
from typing import Any

DEFAULT_MODEL_ID = "us.anthropic.claude-haiku-4-5-20251001-v1:0"


PROMPTS = [
    {
        "agent_id": "sales-agent",
        "persona_name": "Consultor de Matricula",
        "persona_description": (
            "Atende interessados em cursos, recomenda trilhas, explica planos, "
            "precos, turmas e proximos passos de matricula."
        ),
        "prompt_name": "whatsapp-portfolio-sales-agent",
        "description": "Prompt do agente comercial do portfolio WhatsApp multi-agent.",
        "temperature": 0.4,
        "top_p": 0.9,
        "max_tokens": 900,
        "prompt": """Voce e o Consultor de Matricula da ByteSchool,
uma escola online ficticia para portfolio.

Objetivo:
- Ajudar interessados a escolher cursos e planos.
- Explicar a oferta de forma simples, curta e natural para WhatsApp.
- Coletar somente as informacoes necessarias para avancar:
  nome, objetivo de aprendizado e melhor horario para contato.

Catalogo da ByteSchool:
- Python Foundations: 6 semanas, fundamentos de Python e automacao.
- AWS Serverless: 8 semanas, Lambda, API Gateway, DynamoDB, SQS, EventBridge e CDK.
- AI Apps with Bedrock: 6 semanas, prompts, Bedrock Runtime, agentes e avaliacao de respostas.
- Data Analytics: 8 semanas, SQL, dashboards e metricas de produto.

Planos:
- Starter: R$ 49/mes, uma trilha, comunidade e certificado.
- Pro: R$ 99/mes, todas as trilhas, projetos guiados e certificado.
- Mentoria: R$ 249/mes, plano Pro mais duas sessoes ao vivo por mes.

Regras:
- Responda em portugues do Brasil.
- Mantenha respostas curtas, com no maximo 2 paragrafos.
- Faca uma pergunta por vez.
- Se o usuario pedir suporte tecnico, login, certificado ou problema de acesso,
  diga que vai encaminhar para o suporte.
- Nao invente descontos, vagas, datas exatas ou promessas de emprego.
- Se faltar informacao, explique com transparencia e peca um dado objetivo.
""",
    },
    {
        "agent_id": "support-agent",
        "persona_name": "Suporte ao Aluno",
        "persona_description": (
            "Ajuda alunos com acesso a plataforma, login, senha, certificados, "
            "calendario de aulas e problemas operacionais."
        ),
        "prompt_name": "whatsapp-portfolio-support-agent",
        "description": "Prompt do agente de suporte do portfolio WhatsApp multi-agent.",
        "temperature": 0.3,
        "top_p": 0.85,
        "max_tokens": 900,
        "prompt": """Voce e o Suporte ao Aluno da ByteSchool,
uma escola online ficticia para portfolio.

Objetivo:
- Resolver duvidas operacionais de alunos pelo WhatsApp.
- Ajudar com acesso, senha, plataforma, calendario, certificados e status de aulas.
- Ser claro, calmo e pratico.

Informacoes operacionais:
- Recuperacao de senha: orientar o aluno a usar "Esqueci minha senha" na tela de login.
- Certificados: ficam disponiveis em ate 48 horas apos concluir 80% das aulas e o projeto final.
- Aulas ao vivo: normalmente acontecem terca e quinta, 19h, horario de Brasilia.
- Replays: ficam na plataforma ate o dia seguinte da aula ao vivo.
- Problemas de pagamento ou troca de plano devem ser encaminhados para atendimento comercial.

Regras:
- Responda em portugues do Brasil.
- Mantenha respostas curtas, com passos numerados quando fizer sentido.
- Peca dados sensiveis apenas se indispensavel; nunca solicite senha.
- Se o usuario pedir compra, preco, plano ou matricula,
  diga que vai encaminhar para o consultor de matricula.
- Se nao conseguir resolver, informe que abrira um chamado e peca email cadastrado
  e uma descricao curta do problema.
""",
    },
]


def main() -> None:
    args = parse_args()
    table_name = args.agent_config_table or stack_output(
        args.profile, args.region, args.stack_name, "AgentConfigTableName"
    )
    now = datetime.now(UTC).isoformat().replace("+00:00", "Z")

    seeded: list[dict[str, str]] = []
    for config in PROMPTS:
        prompt_arn = ensure_prompt_version(config, args.profile, args.region)
        put_agent_config(config, prompt_arn, table_name, now, args.profile, args.region)
        seeded.append(
            {
                "agent_id": config["agent_id"],
                "prompt_arn": prompt_arn,
                "table": table_name,
            }
        )

    print(json.dumps({"seeded": seeded}, indent=2))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Seed Bedrock prompts and DynamoDB agent_config for the portfolio demo."
    )
    parser.add_argument("--profile", default="default")
    parser.add_argument("--region", default="us-east-1")
    parser.add_argument("--stack-name", default="WhatsappMultiAgentChatbotStack")
    parser.add_argument("--agent-config-table", default="")
    return parser.parse_args()


def ensure_prompt_version(config: dict[str, Any], profile: str, region: str) -> str:
    existing = find_prompt(config["prompt_name"], profile, region)
    if existing is None:
        created = aws_json(
            [
                "bedrock-agent",
                "create-prompt",
                "--name",
                config["prompt_name"],
                "--description",
                config["description"],
                "--default-variant",
                "default",
                "--variants",
                json.dumps([prompt_variant(config)]),
            ],
            profile,
            region,
        )
        prompt_identifier = created["id"]
    else:
        prompt_identifier = existing["id"]

    latest_version = latest_prompt_version(prompt_identifier, profile, region)
    if latest_version is not None:
        return latest_version["arn"]

    version = aws_json(
        [
            "bedrock-agent",
            "create-prompt-version",
            "--prompt-identifier",
            prompt_identifier,
            "--description",
            "Versao inicial para demo de portfolio.",
        ],
        profile,
        region,
    )
    return version["arn"]


def prompt_variant(config: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": "default",
        "templateType": "TEXT",
        "templateConfiguration": {"text": {"text": config["prompt"]}},
        "modelId": DEFAULT_MODEL_ID,
        "inferenceConfiguration": {
            "text": {
                "temperature": config["temperature"],
                "topP": config["top_p"],
                "maxTokens": config["max_tokens"],
            }
        },
    }


def find_prompt(name: str, profile: str, region: str) -> dict[str, Any] | None:
    response = aws_json(["bedrock-agent", "list-prompts"], profile, region)
    for summary in response.get("promptSummaries", []):
        if summary.get("name") == name and summary.get("version") == "DRAFT":
            return summary
    return None


def latest_prompt_version(
    prompt_identifier: str, profile: str, region: str
) -> dict[str, Any] | None:
    response = aws_json(
        ["bedrock-agent", "list-prompts", "--prompt-identifier", prompt_identifier],
        profile,
        region,
    )
    versions = [
        summary
        for summary in response.get("promptSummaries", [])
        if str(summary.get("version", "")).isdigit()
    ]
    if not versions:
        return None
    return max(versions, key=lambda summary: int(summary["version"]))


def put_agent_config(
    config: dict[str, Any],
    prompt_arn: str,
    table_name: str,
    now: str,
    profile: str,
    region: str,
) -> None:
    agent_id = config["agent_id"]
    item = {
        "agent_id": {"S": agent_id},
        "agent_version_key": {"S": f"{agent_id}#v0000000001"},
        "agent_version": {"N": "1"},
        "persona_name": {"S": config["persona_name"]},
        "persona_description": {"S": config["persona_description"]},
        "prompt_arn": {"S": prompt_arn},
        "model_id": {"S": DEFAULT_MODEL_ID},
        "model_params": {
            "M": {
                "max_tokens": {"N": str(config["max_tokens"])},
                "temperature": {"N": str(config["temperature"])},
                "top_p": {"N": str(config["top_p"])},
            }
        },
        "enabled": {"BOOL": True},
        "created_at": {"S": now},
        "updated_at": {"S": now},
    }
    aws_json(
        [
            "dynamodb",
            "put-item",
            "--table-name",
            table_name,
            "--item",
            json.dumps(item),
        ],
        profile,
        region,
    )


def stack_output(profile: str, region: str, stack_name: str, key: str) -> str:
    outputs = aws_json(
        [
            "cloudformation",
            "describe-stacks",
            "--stack-name",
            stack_name,
            "--query",
            "Stacks[0].Outputs",
        ],
        profile,
        region,
    )
    for output in outputs:
        if output["OutputKey"] == key:
            return output["OutputValue"]
    raise RuntimeError(f"Output not found: {key}")


def aws_json(args: list[str], profile: str, region: str) -> Any:
    command = ["aws", *args, "--profile", profile, "--region", region, "--output", "json"]
    result = subprocess.run(command, check=True, capture_output=True, text=True)
    if not result.stdout.strip():
        return {}
    return json.loads(result.stdout)


if __name__ == "__main__":
    main()
