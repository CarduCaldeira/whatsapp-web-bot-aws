# Twilio WhatsApp Setup

Este guia conecta o bot deployado na AWS ao WhatsApp via Twilio. Para testes, use
o Twilio Sandbox; ele e mais simples que a configuracao direta da Meta e nao exige
WABA nem numero registrado.

## Visao Geral

Fluxo:

1. Usuario envia mensagem no WhatsApp para o Sandbox/sender da Twilio.
2. Twilio envia um `POST application/x-www-form-urlencoded` para `WebhookCallbackUrl`.
3. A Webhook Lambda valida `X-Twilio-Signature` usando o Twilio Auth Token.
4. A mensagem e normalizada para `IncomingMessage` e enviada para SQS.
5. O Orchestrator grava o fragmento no buffer e, se for a primeira mensagem da janela, cria um `buffer_flush` via SQS com `DelaySeconds = 2`.
6. O Orchestrator consolida os fragmentos, gera resposta via Bedrock e responde pela Twilio API.

```mermaid
flowchart LR
    USER[WhatsApp do usuario]
    TWILIO[Twilio Sandbox/Sender]
    API[API Gateway<br/>POST /webhook]
    WEBHOOK[Webhook Lambda<br/>valida assinatura]
    SQS[SQS Incoming]
    BUFFER[DynamoDB<br/>incoming_message_buffer]
    DELAY[SQS Delay 2s<br/>buffer_flush]
    ORCH[Orchestrator Lambda]
    BEDROCK[Bedrock<br/>classifica + responde]
    DDB[DynamoDB<br/>contexto + historico]

    USER --> TWILIO
    TWILIO --> API
    API --> WEBHOOK
    WEBHOOK --> SQS
    SQS --> ORCH
    ORCH --> BUFFER
    ORCH --> DELAY
    DELAY --> SQS
    ORCH --> BEDROCK
    ORCH --> DDB
    ORCH --> TWILIO
    TWILIO --> USER
```

## 1. Pegar Credenciais Da Twilio

No Twilio Console:

1. Abra `Account > API keys & tokens` ou a pagina inicial do projeto.
2. Copie:
   - `Account SID`
   - `Auth Token`

Esses valores vao para AWS Secrets Manager.

## 2. Preencher Secrets Na AWS

Depois do deploy CDK, o stack cria:

- `whatsapp-chatbot/twilio-account-sid`
- `whatsapp-chatbot/twilio-auth-token`

Atualize com:

```bash
aws secretsmanager put-secret-value \
  --secret-id whatsapp-chatbot/twilio-account-sid \
  --secret-string "SEU_TWILIO_ACCOUNT_SID" \
  --profile default \
  --region us-east-1

aws secretsmanager put-secret-value \
  --secret-id whatsapp-chatbot/twilio-auth-token \
  --secret-string "SEU_TWILIO_AUTH_TOKEN" \
  --profile default \
  --region us-east-1
```

Se quiser confirmar os outputs do stack antes de configurar a Twilio:

```bash
aws cloudformation describe-stacks \
  --stack-name WhatsappMultiAgentChatbotStack \
  --query "Stacks[0].Outputs" \
  --profile default \
  --region us-east-1
```

Os valores sensiveis ficam somente nos secrets. O codigo recebe apenas os nomes
dos secrets por variaveis de ambiente criadas pelo CDK.

## 3. Configurar Sandbox Do WhatsApp

No Twilio Console:

1. Acesse `Messaging > Try it out > Send a WhatsApp message`.
2. Abra o `WhatsApp Sandbox`.
3. Siga a instrucao para entrar no Sandbox:
   - envie a frase indicada pela Twilio para o numero do Sandbox;
   - normalmente o numero e `+1 415 523 8886`, mas confirme no seu Console.
4. Depois que seu WhatsApp entrar no Sandbox, ele pode trocar mensagens com o bot.

## 4. Configurar Webhook Da Twilio

No Sandbox:

1. Encontre `When a message comes in`.
2. Cole o output `WebhookCallbackUrl` do CDK, por exemplo:

```text
https://xxxxxxxxxx.execute-api.us-east-1.amazonaws.com/prod/webhook
```

3. Selecione o metodo `POST`.
4. Deixe `Status callback URL` vazio, a menos que voce queira eventos de status de entrega.
5. Salve.

A Lambda responde com TwiML vazio:

```xml
<?xml version="1.0" encoding="UTF-8"?><Response></Response>
```

O processamento real acontece de forma assincrona via SQS.
O retorno da resposta normalmente acontece alguns segundos depois, porque o bot
agrupa mensagens por 2 segundos antes de chamar o Bedrock.

## 5. Testar Pelo WhatsApp

No seu WhatsApp pessoal, mande uma mensagem para o numero Sandbox da Twilio:

```text
oi, voces atendem quais escolas?
```

O bot deve responder depois de alguns segundos.

## 6. Testar Sem O Console Da Twilio

Tambem existe um simulador local que assina o payload como a Twilio:

```bash
python3 scripts/simulate_twilio_webhook.py \
  --profile default \
  --region us-east-1 \
  --from-phone 5548999999999 \
  --to whatsapp:+14155238886 \
  --message "Oi, qual o horario de atendimento?"
```

Esse teste valida o webhook, fila, buffer, Bedrock e chamada de envio. Se o
`--from-phone` informado ja tiver entrado no Sandbox, a resposta pode chegar no
WhatsApp real. Caso contrario, o webhook ainda aceita a mensagem, mas a Twilio
pode rejeitar o envio de resposta por falta de participacao no Sandbox.

## 7. Producao

Para producao, registre um WhatsApp Sender na Twilio. A Twilio permite usar um
numero Twilio ou um numero seu, desde que o numero seja compativel e consiga
receber OTP por SMS ou chamada. Para sair de Sandbox e operar em producao, ainda
pode ser necessario concluir verificacao de negocio da Meta, porque a Twilio usa
a WhatsApp Business Platform por baixo.

## Checklist

- [ ] Deploy CDK concluido.
- [ ] `whatsapp-chatbot/twilio-account-sid` preenchido.
- [ ] `whatsapp-chatbot/twilio-auth-token` preenchido.
- [ ] `WebhookCallbackUrl` configurado no Twilio Sandbox.
- [ ] Seu WhatsApp entrou no Sandbox.
- [ ] Agentes populados em `agent_config`.
- [ ] Teste feito enviando mensagem real para o numero Sandbox.

## Troubleshooting

### Webhook Retorna 403

Provavel causa: a URL configurada no Twilio Sandbox nao bate exatamente com a
URL publica chamada pela Twilio, ou o Auth Token no Secrets Manager esta
incorreto. Confira tambem se o metodo esta como `POST`.

### Webhook Chega, Mas Nao Responde

Verifique logs do Orchestrator:

- `twilio_api_send_failed`: erro no envio via Twilio.
- erro de Bedrock: problema de modelo, prompt ou permissao.
- DLQ com mensagens: a Lambda falhou apos retries.

### Mensagem Nao Chega No WhatsApp

No Sandbox, o usuario precisa ter entrado no Sandbox antes. Se a sessao expirar,
repita o comando/frase de entrada mostrado no Twilio Console.

### Resposta Demora Muito

O fluxo esperado tem pelo menos 2 segundos de buffer antes da chamada ao
Bedrock. Se passar muito de 10 segundos, verifique:

- logs `message_buffer_started`, `message_buffer_flushed` e `conversation_turn_processed`;
- se ha mensagens presas na SQS ou DLQ;
- latencia do Bedrock;
- erro `message_buffer_locked`, que indica concorrencia evitada por lock.
