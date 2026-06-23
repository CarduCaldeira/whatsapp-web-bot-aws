# WhatsApp Multi-Agent Chatbot

Serverless WhatsApp chatbot with AWS Lambda, API Gateway, SQS, DynamoDB, Bedrock, EventBridge Scheduler and Twilio WhatsApp.

## Local Commands

```bash
uv sync --group dev
uv run pytest
uv run ruff check src tests infra
uv run python -m compileall src infra tests
```

## CDK

```bash
uv sync --group dev
npx aws-cdk synth
npx aws-cdk bootstrap
npx aws-cdk deploy
npx aws-cdk destroy
```

Python dependencies are managed by `uv`. The CDK CLI itself is a Node tool, so use `npx aws-cdk` or an installed `cdk` binary:

```bash
uv sync --group dev
cdk synth
cdk bootstrap
cdk deploy
cdk destroy
```

In restricted environments where `$HOME/.cache` is read-only, run commands with local caches:

```bash
HOME="$PWD" UV_CACHE_DIR=.uv-cache npm_config_cache=.npm-cache uv sync --group dev
HOME="$PWD" UV_CACHE_DIR=.uv-cache npm_config_cache=.npm-cache JSII_RUNTIME_PACKAGE_CACHE="$PWD/.cache/jsii" npx aws-cdk synth
HOME="$PWD" UV_CACHE_DIR=.uv-cache JSII_RUNTIME_PACKAGE_CACHE="$PWD/.cache/jsii" uv run python infra/app.py
```

After deploy, store the Twilio credentials in AWS Secrets Manager using the secret names exported by CDK, then configure the Twilio WhatsApp Sandbox or sender webhook using the `WebhookCallbackUrl` output.

## Runtime Architecture

```mermaid
flowchart TD
    USER[Cliente no WhatsApp]
    TWILIO[Twilio WhatsApp<br/>Sandbox ou Sender]
    APIGW[API Gateway<br/>POST /webhook]
    WEBHOOK[Webhook Lambda<br/>valida assinatura Twilio]
    INCOMING[SQS Incoming Messages<br/>batch size 1]
    ORCH_BUFFER[Orchestrator Lambda<br/>buffer_incoming]
    BUFFER[DynamoDB<br/>incoming_message_buffer<br/>STATE + MSG# + LOCK]
    DELAY[SQS delayed message<br/>DelaySeconds = 2<br/>type=buffer_flush]
    ORCH_FLUSH[Orchestrator Lambda<br/>flush_buffer + lock]
    AGENTS[DynamoDB<br/>agent_config<br/>cache 60s em Lambda warm]
    BEDROCK[Amazon Bedrock<br/>classificacao + prompt cache + resposta]
    CONTEXT[DynamoDB<br/>conversation_context]
    TURNS[DynamoDB<br/>conversation_turns]
    SESSION[EventBridge Scheduler<br/>timeout 30min]
    TIMEOUT[Session Timeout Lambda<br/>fecha sessao sem mensagem]
    SECRETS[Secrets Manager<br/>Twilio Account SID/Auth Token]

    USER -->|mensagem| TWILIO
    TWILIO -->|POST form-urlencoded| APIGW
    APIGW --> WEBHOOK
    WEBHOOK -->|X-Twilio-Signature + Auth Token| SECRETS
    WEBHOOK -->|IncomingMessage| INCOMING
    INCOMING --> ORCH_BUFFER
    ORCH_BUFFER -->|cria/usa conversation_id| CONTEXT
    ORCH_BUFFER -->|grava fragmento| BUFFER
    ORCH_BUFFER -->|primeira msg da janela| DELAY
    DELAY -->|2s depois pela mesma fila| INCOMING
    INCOMING --> ORCH_FLUSH
    ORCH_FLUSH -->|acquire LOCK + consolida| BUFFER
    ORCH_FLUSH --> AGENTS
    ORCH_FLUSH --> BEDROCK
    ORCH_FLUSH -->|persiste turno| TURNS
    ORCH_FLUSH -->|atualiza agente ativo| CONTEXT
    ORCH_FLUSH -->|upsert 30min| SESSION
    ORCH_FLUSH -->|envia resposta| TWILIO
    SESSION --> TIMEOUT
    TIMEOUT -->|session_status=closed| CONTEXT
    TWILIO -->|resposta| USER
```

Important runtime behavior:

- The webhook returns `200` quickly and never waits for Bedrock.
- Short user bursts are grouped by `incoming_message_buffer`; the flush is a delayed SQS message with `DelaySeconds=2`.
- A per-conversation lock item (`sk = "LOCK"`) prevents two Lambdas from answering the same conversation at the same time.
- `agent_config` is cached for 60 seconds inside warm Lambda runtimes; Bedrock prompts are cached by `prompt_arn`.
- Session timeout runs after 30 minutes of inactivity and only marks the context as `closed`; it does not send a WhatsApp message.

## Twilio Configuration

The stack creates two Secrets Manager entries. Store the Twilio values with:

```bash
aws secretsmanager put-secret-value \
  --secret-id whatsapp-chatbot/twilio-account-sid \
  --secret-string "ACxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx" \
  --profile default \
  --region us-east-1

aws secretsmanager put-secret-value \
  --secret-id whatsapp-chatbot/twilio-auth-token \
  --secret-string "your_twilio_auth_token" \
  --profile default \
  --region us-east-1
```

Then open Twilio Console > Messaging > Try it out > Send a WhatsApp message > Sandbox settings:

- `When a message comes in`: use the CDK output `WebhookCallbackUrl`, for example `https://xxxxxxxxxx.execute-api.us-east-1.amazonaws.com/prod/webhook`.
- Method: `POST`.
- `Status callback URL`: optional; leave blank unless you want delivery status events.
- Join the sandbox from your personal WhatsApp using the `join ...` phrase shown by Twilio.

## Seed Portfolio Agents

This repository includes seed scripts that create Bedrock Prompt Management
prompts and write their versioned ARNs into the DynamoDB `agent_config` table.

Uniform store demo:

- `store-info-agent`: answers hours, location, schools, payment, pickup, delivery,
  exchange policy and general store questions.
- `quote-agent`: quotes individual school uniform items after collecting school,
  item type, size, color/model and quantity. It is instructed not to expose the
  full internal price table.

```bash
python3 scripts/seed_uniform_store_agents.py --profile default --region us-east-1
```

The uniform store seed disables previously seeded agents by adding a newer
`enabled=false` version for them. Keep existing agents enabled with:

```bash
python3 scripts/seed_uniform_store_agents.py \
  --profile default \
  --region us-east-1 \
  --keep-existing-agents
```

Online school demo:

- `sales-agent`: answers enrollment, plans, pricing and course recommendation questions.
- `support-agent`: answers student support, access, certificate and schedule questions.

```bash
python3 scripts/seed_portfolio_agents.py --profile default --region us-east-1
```

The script discovers the physical `agent_config` table name from the
`WhatsappMultiAgentChatbotStack` CloudFormation outputs. To target a specific
table manually:

```bash
python3 scripts/seed_portfolio_agents.py \
  --profile default \
  --region us-east-1 \
  --agent-config-table YOUR_AGENT_CONFIG_TABLE_NAME
```

Required secrets created by the stack:

- `whatsapp-chatbot/twilio-account-sid`
- `whatsapp-chatbot/twilio-auth-token`

Runtime environment variables are injected by CDK. The Twilio inbound `To` value is preserved as `channel_sender` through the buffer/reply flow, so replies use the same WhatsApp sender that received the message.

## Signed Webhook Simulation

To test the deployed AWS flow without using the Twilio Console, send a signed
local Twilio-style webhook payload:

```bash
python3 scripts/simulate_twilio_webhook.py \
  --profile default \
  --region us-east-1 \
  --from-phone YOUR_PERSONAL_WHATSAPP_IN_E164_DIGITS \
  --to whatsapp:+14155238886 \
  --message "Oi, qual o horario de atendimento?"
```

The script reads the webhook URL and Twilio Auth Token secret name from
CloudFormation outputs, fetches the Auth Token from Secrets Manager, signs the
payload with `X-Twilio-Signature`, and posts it to API Gateway. It masks the phone number in
its output and does not print secrets.

See `.kiro/specs/whatsapp-multi-agent-chatbot/twilio-setup.md`.
See `.kiro/specs/whatsapp-multi-agent-chatbot/dynamodb-tables.md` for the DynamoDB table schema and field reference.
