# Design Document: WhatsApp Multi-Agent Chatbot

## Visão Geral

Sistema de chatbot para WhatsApp que suporta múltiplos agentes de IA dentro de uma mesma conversa, onde cada agente representa uma persona distinta com comportamento, tom e capacidades configuráveis. A integração com o WhatsApp é feita via **WhatsApp Business API (Twilio)** — a Twilio envia mensagens recebidas ao sistema via webhook HTTP, e o sistema envia respostas diretamente à API da Twilio.

A orquestração ocorre inteiramente na AWS com arquitetura **100% serverless** (Lambda + API Gateway + SQS + DynamoDB), com apenas duas Lambdas no caminho crítico. A **Webhook Lambda** valida eventos da Twilio e publica mensagens normalizadas no SQS; a **Orchestrator Lambda** consome a fila, grava fragmentos no buffer, agenda o flush curto usando uma mensagem SQS com `DelaySeconds = 2` e depois consolida mensagens fracionadas para executar todo o ciclo num único runtime: classifica intenção via LLM, busca prompt versionado no Bedrock Prompt Management, gera resposta, persiste contexto e envia a resposta ao usuário. A arquitetura prioriza baixo custo operacional (sem gestão de containers), resposta ao webhook em menos de 5 segundos (requisito da Twilio), buffer assíncrono via SQS, timeout de sessão via EventBridge Scheduler e infraestrutura AWS 100% reprodutível via Infrastructure as Code.

---

## High-Level Design

### Arquitetura Geral na AWS

```mermaid
graph TD
    TWILIO[Twilio / WhatsApp<br/>api.twilio.com]
    APIGW[API Gateway REST<br/>POST /webhook<br/>GET /webhook]
    WH_LAMBDA[Webhook Lambda<br/>Validação + SQS]
    DYNAMO_BUFFER[DynamoDB<br/>incoming_message_buffer]
    SQS_IN[SQS - Incoming Messages<br/>+ DLQ]
    SQS_DELAY[SQS delayed message<br/>DelaySeconds = 2<br/>type=buffer_flush]
    ORCH[Orchestrator Lambda<br/>Classificação + Geração + Envio]
    BEDROCK_CLASS[Amazon Bedrock<br/>Haiku — Classificação de Intenção]
    BEDROCK_PM[Bedrock Prompt Management<br/>System Prompts Versionados]
    BEDROCK_GEN[Amazon Bedrock<br/>Haiku / Sonnet — Geração de Resposta]
    DYNAMO_CTX[DynamoDB<br/>conversation_context]
    DYNAMO_CFG[DynamoDB<br/>agent_config]
    DYNAMO_TURNS[DynamoDB<br/>conversation_turns]
    SECRETS[Secrets Manager<br/>Twilio Account SID + Auth Token]
    EB_SCHEDULER[EventBridge Scheduler<br/>Session Timeout — 30min]
    SESSION_LAMBDA[Session Timeout Lambda<br/>Fechamento silencioso]
    CW[CloudWatch Logs + Metrics + Alarms]

    TWILIO -->|POST /webhook nova mensagem| APIGW
    TWILIO -->|GET /webhook healthcheck opcional| APIGW
    APIGW --> WH_LAMBDA
    WH_LAMBDA -->|Valida X-Twilio-Signature| WH_LAMBDA
    WH_LAMBDA -->|Enfileira mensagem| SQS_IN
    WH_LAMBDA -->|HTTP 200 + TwiML vazio| TWILIO
    SQS_IN -->|Trigger batch size 1| ORCH
    ORCH -->|Grava fragmento| DYNAMO_BUFFER
    ORCH -->|Se nova janela, envia buffer_flush com delay 2s| SQS_DELAY
    SQS_DELAY -->|Reentra na mesma fila| SQS_IN
    ORCH -->|LOCK + Query + limpa buffer| DYNAMO_BUFFER
    ORCH -->|GET contexto| DYNAMO_CTX
    ORCH -->|GET/Cache agent configs 60s| DYNAMO_CFG
    ORCH -->|Classifica intenção| BEDROCK_CLASS
    ORCH -->|GetPrompt via ARN<br/>cache por prompt_arn| BEDROCK_PM
    ORCH -->|InvokeModel com prompt + histórico| BEDROCK_GEN
    ORCH -->|Persiste turno + contexto| DYNAMO_CTX
    ORCH -->|Persiste turno auditoria| DYNAMO_TURNS
    ORCH -->|UPSERT schedule 30min| EB_SCHEDULER
    ORCH -->|GET credentials| SECRETS
    ORCH -->|POST /Messages.json| TWILIO
    EB_SCHEDULER -->|Dispara após 30min inatividade| SESSION_LAMBDA
    SESSION_LAMBDA -->|Atualiza session_status=closed sem mensagem| DYNAMO_CTX
    WH_LAMBDA --> CW
    ORCH --> CW
    SESSION_LAMBDA --> CW
```

### Fluxo de Mensagens

```mermaid
sequenceDiagram
    participant TWILIO as Twilio / WhatsApp
    participant APIGW as API Gateway
    participant WH as Webhook Lambda
    participant SQS as SQS Incoming
    participant SQSD as SQS Delay 2s
    participant EB as EventBridge Scheduler Timeout
    participant ORCH as Orchestrator Lambda
    participant BDCLASS as Bedrock Haiku (Classificação)
    participant BDPM as Bedrock Prompt Management
    participant BDGEN as Bedrock (Geração)
    participant DDB as DynamoDB
    participant SM as Secrets Manager

    TWILIO->>APIGW: POST /webhook form-urlencoded
    APIGW->>WH: Trigger síncrono
    WH->>WH: Valida X-Twilio-Signature
    WH->>SQS: SendMessage IncomingMessage
    WH-->>TWILIO: HTTP 200 TwiML vazio (< 1s)

    SQS->>ORCH: Trigger batch size 1
    ORCH->>DDB: Query conversation_context[user_phone] para obter/criar conversa ativa
    ORCH->>DDB: PutItem incoming_message_buffer (MSG#...)
    ORCH->>DDB: PutItem STATE se janela nova
    ORCH->>SQSD: SendMessage type=buffer_flush com DelaySeconds=2 somente na primeira mensagem da janela

    SQSD->>SQS: Mensagem atrasada volta para a mesma fila
    SQS->>ORCH: Trigger buffer_flush com conversation_id
    ORCH->>DDB: PutItem LOCK condicional em incoming_message_buffer
    ORCH->>DDB: Query incoming_message_buffer[conversation_id]
    ORCH->>ORCH: Consolida fragmentos em uma mensagem
    ORCH->>DDB: Delete STATE + MSG#...; libera LOCK ao final
    ORCH->>DDB: GetItem conversation_context[user_phone + conversation_id]
    ORCH->>DDB: Scan/Cache agent_config por 60s e selecionar ultima versao habilitada por agent_id
    ORCH->>BDCLASS: InvokeModel Haiku (mensagem + descrições dos agentes)
    BDCLASS-->>ORCH: agent_id selecionado
    ORCH->>BDPM: GetPrompt (prompt_arn + versão), com cache em runtime warm
    BDPM-->>ORCH: system prompt versionado
    ORCH->>BDGEN: InvokeModel (system prompt + histórico + mensagem)
    BDGEN-->>ORCH: resposta gerada
    ORCH->>DDB: UpdateItem — persiste turno + atualiza active_agent_id + session_status
    ORCH->>DDB: PutItem conversation_turns (role=user + role=assistant)
    ORCH->>EB: UPSERT schedule nome=conversation_id delay=30min
    ORCH->>SM: GetSecretValue TWILIO_ACCOUNT_SID e TWILIO_AUTH_TOKEN
    ORCH->>TWILIO: POST /2010-04-01/Accounts/{AccountSid}/Messages.json
    TWILIO-->>ORCH: sid SM...
```

### Healthcheck do Webhook da Twilio

```mermaid
sequenceDiagram
    participant TWILIO as Twilio
    participant APIGW as API Gateway
    participant WH as Webhook Lambda

    TWILIO->>APIGW: GET /webhook
    APIGW->>WH: Trigger GET
    WH->>WH: Registra healthcheck
    WH-->>TWILIO: HTTP 200 OK
```

### Componentes Principais

#### Infrastructure as Code
- Toda a estrutura AWS do projeto é definida por IaC versionado no repositório
- A implementação usará AWS CDK em Python para manter a infraestrutura no mesmo ecossistema das Lambdas
- Recursos provisionados via IaC: API Gateway, Lambdas, SQS, DLQ, DynamoDB, EventBridge Scheduler, IAM, CloudWatch, SNS opcional e Secrets Manager
- Integrações provisionadas via IaC: rotas do API Gateway, triggers Lambda, permissões IAM, TTLs DynamoDB, alarmes, políticas de retry/DLQ e variáveis de ambiente não secretas
- Secrets Manager terá os containers/nomes de secrets criados por IaC; os valores sensíveis (`TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`) são inseridos ou rotacionados por processo seguro fora do template versionado
- Configuração manual no console AWS não faz parte do caminho suportado de reprodução do ambiente

#### API Gateway (REST)
- Endpoint público HTTPS para receber chamadas da Twilio
- `GET /webhook` — healthcheck simples
- `POST /webhook` — recebimento de mensagens e status updates

#### Webhook Lambda
- Único ponto de entrada para eventos da Twilio
- **GET**: retorna HTTP 200 para healthcheck
- **POST**: valida assinatura `X-Twilio-Signature` usando `TWILIO_AUTH_TOKEN`
- Normaliza o payload da Twilio para estrutura interna `IncomingMessage`
- Enfileira no SQS e retorna HTTP 200 imediatamente (< 1s)
- Ignora silenciosamente eventos que não são mensagens de texto (status updates, etc.)

#### SQS — Incoming Messages
- Desacopla o webhook do processamento de IA
- Garante at-least-once delivery e absorve picos de volume
- Também transporta o evento interno `buffer_flush` usando `DelaySeconds = 2`
- `VisibilityTimeout`: 180s (3 min para processamento completo)
- `MessageRetentionPeriod`: 86400s (1 dia)
- Dead Letter Queue (DLQ) após 3 tentativas com falha
- Alarm CloudWatch em `ApproximateNumberOfMessagesNotVisible > 100`

#### Orchestrator Lambda
- Disparada pelo SQS (batch size 1) para gravar fragmentos no buffer
- Disparada pela mesma fila SQS com `type = "buffer_flush"` para consolidar a janela e executar o ciclo de IA num único runtime
- Timeout configurado para **30s** (classificação ~400ms + geração ~2s + I/O = margem confortável)
- **Passo 1**: Em evento SQS, grava o fragmento `MSG#...` no buffer da conversa
- **Passo 2**: Se a janela ainda não existir, cria `STATE` e publica `buffer_flush` na SQS com `DelaySeconds = 2`
- **Passo 3**: Em evento `buffer_flush`, tenta criar o item `LOCK` da conversa para evitar processamento concorrente
- **Passo 4**: Com o lock adquirido, consolida os fragmentos e limpa `STATE` + `MSG#...` do buffer
- **Passo 5**: Carrega `ConversationContext` e lista de `AgentConfig` do DynamoDB
- **Passo 6**: Se `session_status = "closed"`, reinicializa `ConversationContext` e inicia nova conversa
- **Passo 7**: Classifica intenção via Bedrock Haiku passando a mensagem + `persona_description` de cada agente
- **Passo 8**: Busca system prompt versionado via `bedrock-agent:GetPrompt` usando o `prompt_arn` do agente selecionado
- **Passo 9**: Invoca modelo do agente (Bedrock) com system prompt + janela de histórico + mensagem atual
- **Passo 10**: Persiste dois itens em `conversation_turns` (role=user e role=assistant) e atualiza `ConversationContext`
- **Passo 11**: Faz UPSERT do schedule no EventBridge Scheduler (nome = `conversation_id`, delay = 30min)
- **Passo 12**: Envia resposta ao usuário via Twilio API
- **Cache**: mantém `AgentConfig` por 60 segundos e prompts por `prompt_arn` em runtimes Lambda quentes

#### EventBridge Scheduler
- Cada conversa ativa tem um schedule com nome igual ao `conversation_id`
- A Orchestrator Lambda faz UPSERT a cada mensagem processada (sobrescreve o timer anterior)
- Após 30 minutos sem nova mensagem, dispara a Session Timeout Lambda
- Garante que o timer sempre reflita a última atividade da conversa
- Não é usado para o buffer curto de mensagens; esse buffer usa SQS delayed message

#### Session Timeout Lambda
- Invocada pelo EventBridge Scheduler após 30 minutos de inatividade
- Recebe `conversation_id` e `user_phone` como parâmetros do schedule
- Atualiza `session_status` para `"closed"` no `ConversationContext` do DynamoDB
- Não remove o contexto — mantém `active_agent_id` para eventual retomada
- Não envia mensagem ao usuário; o encerramento por inatividade é silencioso

#### Amazon Bedrock — Classificação de Intenção
- Modelo: Claude 3 Haiku (baixo custo, latência ~400ms)
- Recebe: mensagem do usuário + lista de agentes com `agent_id` e `persona_description`
- Retorna: `agent_id` do agente mais adequado
- Invocado a cada mensagem recebida para selecionar o agente mais adequado

#### Amazon Bedrock Prompt Management
- Armazena e versiona os system prompts de cada agente
- Cada `AgentConfig` contém `prompt_arn` apontando para o prompt versionado
- A Orchestrator Lambda chama `bedrock-agent:GetPrompt` com o ARN para obter o prompt
- Permite A/B test e rollback de prompts sem nenhum deploy de código

#### Amazon Bedrock — Geração de Resposta
- Claude 3 Haiku, Sonnet ou 3.5 Sonnet conforme `model_id` configurado por agente
- Recebe system prompt (do Bedrock PM) + histórico (sliding window de 10 mensagens) + mensagem atual
- Retorna resposta textual

### Modelos de Dados

#### Tabela: `conversation_context`

```
PK: user_phone (String)       → numero E.164 do usuario, ex: "5511999999999"
SK: conversation_id (String)  → id especifico da conversa/sessao
Atributos:
  active_agent_id : String
  session_status  : String          → "active" | "closed"
  last_activity   : String          → ISO8601
  scheduler_name  : String          → nome do schedule no EventBridge
  ttl             : Number          → epoch Unix para expiração DynamoDB (24h de inatividade)
```

#### Tabela: `agent_config`

```
PK: agent_id (String)            → ex: "support-agent", "sales-agent"
SK: agent_version_key (String)   → ex: "support-agent#v0000000002"
Atributos:
  agent_version       : Number    → versao monotonicamente crescente do agente
  persona_name        : String
  persona_description : String    → texto curto usado pelo classificador LLM
  prompt_arn          : String    → ARN do prompt no Bedrock Prompt Management
  model_id            : String    → ex: "us.anthropic.claude-haiku-4-5-20251001-v1:0"
  model_params        : Map       → temperature, max_tokens, top_p
  enabled             : Boolean
  created_at          : String    → ISO8601
  updated_at          : String    → ISO8601
```

Cada alteracao de prompt/configuracao cria um novo item com o mesmo `agent_id`,
mas com `agent_version` maior e `agent_version_key` diferente. O Orchestrator
carrega as configuracoes, escolhe a maior `agent_version` por `agent_id` e usa
apenas as versoes mais recentes habilitadas.

#### Tabela: `conversation_turns` (fonte da verdade do histórico)

Cada turno é representado por DOIS itens separados na tabela:

**Item role="user":**
```
PK: conversation_id (String)
SK: turn_id (String)             → ULID (ordenação cronológica)
Atributos:
  role      : String             → "user"
  content   : String             → texto da mensagem do usuário
  timestamp : String             → ISO8601
TTL: 2592000 (30 dias)
```

**Item role="assistant":**
```
PK: conversation_id (String)
SK: turn_id (String)             → ULID (ordenação cronológica, posterior ao user do mesmo turno)
Atributos:
  role             : String      → "assistant"
  content          : String      → resposta gerada pelo agente
  agent_id         : String
  model_id         : String
  agent_version_key: String      → referencia a versao usada na tabela agent_config
  token_usage      : Map         → input_tokens, output_tokens
  latency_ms       : Number
  timestamp        : String      → ISO8601
TTL: 2592000 (30 dias)
```

**Consulta para montar histórico:** `Query(conversation_id, ScanIndexForward=false, Limit=10)` retorna os 10 itens mais recentes (= aproximadamente 5 turnos completos); inverter a lista para ordem cronológica antes de usar.

### Estratégia de Orquestração entre Agentes

Dois mecanismos de seleção/troca de agente:

1. **Classificação por LLM**: a Orchestrator Lambda invoca Bedrock Haiku passando a mensagem e a `persona_description` de cada agente habilitado. O modelo retorna o `agent_id` mais adequado. É o único mecanismo de roteamento.

2. **Fallback**: mantém o `active_agent_id` atual. Se não houver agente ativo, usa o primeiro agente habilitado do config.

---

## Low-Level Design

### Fluxo de Processamento da Orchestrator Lambda

```mermaid
flowchart TD
    START([Evento recebido])
    EVENT_TYPE{Tipo do evento?}
    BUFFER_MSG[Gravar fragmento MSG#...<br/>em incoming_message_buffer]
    NEW_WINDOW{Criou STATE<br/>da janela?}
    SCHEDULE_FLUSH[Enviar buffer_flush para SQS<br/>com DelaySeconds = 2]
    WAIT_FLUSH([Aguardar flush])
    LOCK[Adquirir LOCK da conversa<br/>sk = LOCK]
    LOCK_OK{Lock adquirido?}
    QUERY_BUFFER[Consultar fragmentos da conversa]
    CONSOLIDATE[Consolidar corpos em uma mensagem]
    CLEAN_BUFFER[Apagar STATE + MSG#...<br/>e liberar LOCK]
    LOAD_CTX[Carregar ConversationContext do DynamoDB]
    LOAD_CFG[Carregar AgentConfigs do DynamoDB]
    CHECK_SESSION{session_status<br/>igual closed?}
    REINIT[Reinicializar ConversationContext<br/>session_status igual active]
    LLM_CLASS[Classificar intencao via<br/>Bedrock Haiku e persona_descriptions]
    LLM_RESULT{agent_id<br/>retornado?}
    DEFAULT[Manter active_agent_id atual<br/>ou usar primeiro agente habilitado]
    FETCH_PROMPT[Buscar system prompt<br/>Bedrock Prompt Management<br/>via prompt_arn]
    INVOKE_MODEL[Invocar modelo do agente<br/>Bedrock: system + histórico + mensagem]
    PERSIST[Persistir 2 itens em conversation_turns<br/>role=user + role=assistant<br/>Atualizar ConversationContext]
    UPSERT_SCHED[UPSERT schedule EventBridge<br/>nome=conversation_id delay=30min]
    SEND[Enviar resposta via Twilio API]
    END_OK([Turno concluído])

    START --> EVENT_TYPE
    EVENT_TYPE -->|SQS| BUFFER_MSG
    BUFFER_MSG --> NEW_WINDOW
    NEW_WINDOW -->|Sim| SCHEDULE_FLUSH
    NEW_WINDOW -->|Não| WAIT_FLUSH
    SCHEDULE_FLUSH --> WAIT_FLUSH
    EVENT_TYPE -->|buffer_flush| LOCK
    LOCK --> LOCK_OK
    LOCK_OK -->|Não| END_OK
    LOCK_OK -->|Sim| QUERY_BUFFER
    QUERY_BUFFER --> CONSOLIDATE
    CONSOLIDATE --> CLEAN_BUFFER
    CLEAN_BUFFER --> LOAD_CTX
    LOAD_CTX --> LOAD_CFG
    LOAD_CFG --> CHECK_SESSION
    CHECK_SESSION -->|Sim| REINIT
    CHECK_SESSION -->|Não| LLM_CLASS
    REINIT --> LLM_CLASS
    LLM_CLASS --> LLM_RESULT
    LLM_RESULT -->|Sim| FETCH_PROMPT
    LLM_RESULT -->|Nao ou erro| DEFAULT
    DEFAULT --> FETCH_PROMPT
    FETCH_PROMPT --> INVOKE_MODEL
    INVOKE_MODEL --> PERSIST
    PERSIST --> UPSERT_SCHED
    UPSERT_SCHED --> SEND
    SEND --> END_OK
```

---

#### Algoritmo de Classificação de Intenção via LLM

```pascal
ALGORITHM classifyIntentWithLLM(messageBody, agentConfigs)
INPUT:  messageBody  : String
        agentConfigs : List<AgentConfig>
OUTPUT: agentId      : String

BEGIN
  enabledAgents ← agentConfigs WHERE agent.enabled = true

  agentDescriptions ← empty List<String>
  FOR each agent IN enabledAgents DO
    agentDescriptions.append(
      "agent_id: " + agent.agent_id + " | " + agent.persona_description
    )
  END FOR

  classifierPrompt ← buildClassifierPrompt(messageBody, agentDescriptions)

  response ← Bedrock.invokeModel(
    modelId : "us.anthropic.claude-haiku-4-5-20251001-v1:0",
    payload : {
      system   : "Você é um roteador de intenções. Retorne apenas o agent_id mais adequado.",
      messages : [{ role: "user", content: classifierPrompt }],
      max_tokens  : 50,
      temperature : 0.0
    }
  )

  agentId ← parseAgentIdFromResponse(response.content)

  IF agentId NOT IN map(enabledAgents, a => a.agent_id) THEN
    RETURN null  // ID inválido → fallback para agente ativo
  END IF

  RETURN agentId
END
```

**Pré-condições:**
- `agentConfigs` contém pelo menos um agente com `enabled = true`
- `messageBody` não é nulo nem vazio
- Bedrock Haiku acessível via IAM

**Pós-condições:**
- Retorna um `agent_id` válido presente em `enabledAgents`, ou `null` em caso de resposta inválida
- `null` aciona o fallback para manter o agente ativo atual

**Invariante de loop:**
- A cada iteração, `agentDescriptions` contém exatamente os agentes já processados

---

#### Algoritmo de Busca de Prompt no Bedrock Prompt Management

```pascal
ALGORITHM fetchAgentPrompt(agentConfig)
INPUT:  agentConfig : AgentConfig
OUTPUT: systemPrompt : String

BEGIN
  response ← BedrockAgent.getPrompt(
    promptIdentifier : agentConfig.prompt_arn
    // versão extraída do ARN: "arn:aws:bedrock:...:prompt/ID:VERSION"
  )

  variants ← response.variants
  IF length(variants) = 0 THEN
    THROW PromptNotFoundError(agentConfig.prompt_arn)
  END IF

  // Obtém a variante principal (índice 0 ou variante marcada como default)
  templateConfig ← variants[0].templateConfiguration
  systemPrompt   ← templateConfig.text.text

  IF systemPrompt IS NULL OR systemPrompt = "" THEN
    THROW EmptyPromptError(agentConfig.agent_id)
  END IF

  RETURN systemPrompt
END
```

**Pré-condições:**
- `agentConfig.prompt_arn` é um ARN válido no Bedrock Prompt Management
- IAM da Orchestrator Lambda possui permissão `bedrock:GetPrompt`

**Pós-condições:**
- Retorna o conteúdo textual do system prompt versionado
- Exceção propagada se prompt não encontrado ou vazio (força DLQ na tentativa)

---

#### Algoritmo de Construção do Payload para Bedrock

```pascal
ALGORITHM buildBedrockPayload(systemPrompt, conversationId, userMessage, modelParams)
INPUT:  systemPrompt : String
        conversationId : String
        userMessage  : String
        modelParams  : ModelParams
OUTPUT: payload      : BedrockPayload

BEGIN
  MAX_HISTORY_ITEMS ← 10

  // Busca os 10 itens mais recentes e inverte para ordem cronológica
  items    ← DynamoDB.query(
               table            : "conversation_turns",
               pk               : conversationId,
               scanIndexForward : false,
               limit            : MAX_HISTORY_ITEMS
             )
  items    ← reverse(items)
  messages ← empty List<Message>

  FOR each item IN items DO
    messages.append({ role: item.role, content: item.content })
  END FOR

  messages.append({ role: "user", content: userMessage })

  payload ← {
    system      : [
      {
        type  : "text",
        text  : systemPrompt,
        cache_control : { type: "ephemeral" }   // Bedrock Prompt Caching
      }
    ],
    messages    : messages,
    max_tokens  : modelParams.max_tokens  ?? 1024,
    temperature : modelParams.temperature ?? 0.7,
    top_p       : modelParams.top_p       ?? 0.9
  }

  RETURN payload
END
```

**Pré-condições:**
- `systemPrompt` é não-vazio (obtido via Bedrock PM)
- `conversationId` é válido para consulta na tabela `conversation_turns`

**Pós-condições:**
- `payload.messages` sempre termina com role `"user"`
- Número de itens de histórico ≤ `MAX_HISTORY_ITEMS` (10 mensagens)
- `payload.system` contém o prompt completo da persona com `cache_control: ephemeral` (Bedrock Prompt Caching)

**Invariante de loop:**
- A cada iteração, `messages` contém os itens já processados na ordem cronológica correta

---

#### Algoritmo de Envio de Resposta via Twilio API

```pascal
ALGORITHM sendWhatsAppMessage(channelSender, recipientPhone, responseText)
INPUT:  channelSender  : String   // ex: "whatsapp:+14155238886"
        recipientPhone : String   // E.164, ex: "5511999999999"
        responseText   : String
OUTPUT: messageId      : String   // SM retornado pela Twilio

BEGIN
  accountSid ← SecretsManager.getSecretValue("TWILIO_ACCOUNT_SID")
  authToken  ← SecretsManager.getSecretValue("TWILIO_AUTH_TOKEN")
  url        ← "https://api.twilio.com/2010-04-01/Accounts/" + accountSid + "/Messages.json"

  body ← {
    From : channelSender,
    To   : "whatsapp:+" + recipientPhone,
    Body : responseText
  }

  response ← HTTP.post(url, body, headers: {
    "Authorization" : BasicAuth(accountSid, authToken),
    "Content-Type"  : "application/x-www-form-urlencoded"
  })

  IF response.status < 200 OR response.status >= 300 THEN
    THROW TwilioApiError(response.status, response.body)
  END IF

  RETURN response.body.sid
END
```

**Pré-condições:**
- `TWILIO_ACCOUNT_SID` e `TWILIO_AUTH_TOKEN` existem no Secrets Manager e sao validos
- `recipientPhone` está em formato E.164
- `responseText` não é vazio

**Pós-condições:**
- Mensagem entregue à Twilio (confirmação de aceite, não de leitura)
- Retorna `SM` para rastreamento
- Em caso de erro HTTP 4xx/5xx, exceção propagada para retry via SQS

---

### Assinaturas das Funções Lambda e APIs

#### Webhook Lambda

```pascal
FUNCTION handleWebhookGet(event: APIGatewayEvent) : APIGatewayResponse
  // Healthcheck: retorna HTTP 200

FUNCTION handleWebhookPost(event: APIGatewayEvent) : APIGatewayResponse
  // Recebimento de mensagem: valida assinatura X-Twilio-Signature, enfileira no SQS

  PROCEDURE validateTwilioSignature(
    webhookUrl : String,
    formParams : Map<String, String>,
    signature  : String,   // valor do header X-Twilio-Signature
    authToken  : String    // TWILIO_AUTH_TOKEN do Secrets Manager
  ) : Boolean
  // Retorna true se a assinatura HMAC-SHA1/Base64 bater com a assinatura da Twilio

  PROCEDURE normalizeTwilioPayload(
    formParams : Map<String, String>
  ) : IncomingMessage | null
  // Extrai From, To, Body e MessageSid do payload form-urlencoded da Twilio
  // Retorna null para eventos sem mensagem de texto ou com midia
```

#### Orchestrator Lambda

```pascal
FUNCTION orchestrateConversation(event: SQSEvent) : void

  PROCEDURE bufferIncomingMessage(
    incomingMessage : IncomingMessage
  ) : void
  // Grava MSG#... no buffer. Se criar STATE, envia buffer_flush para SQS com DelaySeconds=2.

  PROCEDURE flushBuffer(
    conversationId : String
  ) : IncomingMessage | null
  // Adquire LOCK, consolida fragmentos da janela e limpa STATE + MSG#...

  PROCEDURE loadConversationContext(
    conversationId : String
  ) : ConversationContext

  PROCEDURE loadAgentConfigs(
    configId : String
  ) : List<AgentConfig>

  PROCEDURE classifyIntentWithLLM(
    messageBody  : String,
    agentConfigs : List<AgentConfig>
  ) : String | null
  // Retorna agent_id via Bedrock Haiku, ou null em caso de erro/resposta inválida

  PROCEDURE fetchAgentPrompt(
    agentConfig : AgentConfig
  ) : String
  // Busca system prompt versionado via bedrock-agent:GetPrompt usando prompt_arn

  PROCEDURE buildBedrockPayload(
    systemPrompt   : String,
    conversationId : String,
    userMessage    : String,
    modelParams    : ModelParams
  ) : BedrockPayload

  PROCEDURE invokeBedrockModel(
    modelId  : String,
    payload  : BedrockPayload
  ) : BedrockModelResponse

  PROCEDURE persistTurn(
    conversationId  : String,
    userMessage     : String,
    agentResponse   : AgentResponse,
    updatedContext  : ConversationContext
  ) : void
  // Persiste dois itens em conversation_turns: role=user e role=assistant

  PROCEDURE upsertEventBridgeSchedule(
    conversationId  : String,
    userPhone       : String,
    channelSender   : String,
    delayMinutes    : Number    // 30
  ) : void
  // UPSERT do schedule no EventBridge Scheduler; mesmo nome sobrescreve o anterior

  PROCEDURE sendWhatsAppMessage(
    channelSender  : String,
    recipientPhone : String,
    responseText   : String
  ) : String   // SM
```

#### Session Timeout Lambda

```pascal
FUNCTION handleSessionTimeout(event: EventBridgeSchedulerEvent) : void
  // event.conversationId : String
  // event.userPhone      : String

  PROCEDURE closeSession(
    conversationId : String
    userPhone      : String
  ) : void
  // Atualiza session_status = "closed" no ConversationContext do DynamoDB sem enviar mensagem
```

#### REST API (API Gateway)

```pascal
GET  /webhook
  Response: HTTP 200

POST /webhook
  Headers: X-Twilio-Signature
  Body: application/x-www-form-urlencoded
  Response: HTTP 200 + TwiML vazio
```

---

### Estrutura de Dados

```pascal
STRUCTURE AgentConfig
  agent_id            : String         // identificador único da persona
  agent_version       : Number         // versao monotonicamente crescente
  agent_version_key   : String         // chave versionada do agente
  persona_name        : String         // nome para logs e métricas
  persona_description : String         // texto curto usado pelo classificador LLM
  prompt_arn          : String         // ARN do prompt no Bedrock Prompt Management
  model_id            : String         // ID do modelo Bedrock para geração
  model_params        : ModelParams
  enabled             : Boolean
  created_at          : String         // ISO8601
  updated_at          : String         // ISO8601
END STRUCTURE

STRUCTURE ModelParams
  max_tokens  : Number   // padrão: 1024
  temperature : Number   // padrão: 0.7  (0.0 – 1.0)
  top_p       : Number   // padrão: 0.9  (0.0 – 1.0)
END STRUCTURE

STRUCTURE ConversationContext
  user_phone      : String          // numero E.164 do usuario
  conversation_id : String          // id especifico da conversa/sessao
  active_agent_id : String
  session_status  : String          // "active" | "closed"
  last_activity   : String          // ISO8601
  scheduler_name  : String          // nome do schedule no EventBridge
  ttl             : Number          // epoch Unix para expiração DynamoDB (24h de inatividade)
END STRUCTURE

// conversation_turns: dois itens por turno (role=user + role=assistant)
STRUCTURE ConversationTurnUser
  conversation_id : String    // PK - id da conversa/sessao
  turn_id         : String    // SK — ULID (ordenação cronológica)
  user_phone      : String    // numero E.164 do usuario
  role            : String    // "user"
  content         : String    // texto da mensagem do usuário
  timestamp       : String    // ISO8601
  ttl             : Number    // epoch Unix (30 dias)
END STRUCTURE

STRUCTURE ConversationTurnAssistant
  conversation_id   : String    // PK - id da conversa/sessao
  turn_id           : String    // SK — ULID (posterior ao user do mesmo turno)
  user_phone        : String    // numero E.164 do usuario
  role              : String    // "assistant"
  content           : String    // resposta gerada pelo agente
  agent_id          : String
  model_id          : String
  agent_version_key : String    // referencia a versao usada na tabela agent_config
  token_usage       : TokenUsage
  latency_ms        : Number
  timestamp         : String    // ISO8601
  ttl               : Number    // epoch Unix (30 dias)
END STRUCTURE

STRUCTURE TokenUsage
  input_tokens  : Number
  output_tokens : Number
END STRUCTURE

STRUCTURE IncomingMessage
  conversation_id : String    // vazio no webhook; resolvido pelo Orchestrator
  from            : String    // numero E.164 do remetente
  body            : String    // texto da mensagem
  timestamp       : Number    // epoch Unix (segundos)
  message_id      : String    // SM da Twilio
  channel_sender  : String    // sender Twilio que recebeu a mensagem, ex: whatsapp:+14155238886
END STRUCTURE

STRUCTURE TwilioWebhookForm
  MessageSid : String
  AccountSid : String
  From       : String    // whatsapp:+...
  To         : String    // whatsapp:+...
  Body       : String
  NumMedia   : String
END STRUCTURE

STRUCTURE AgentSelectionResult
  agent_id         : String
  selection_reason : String   // "llm_classification" | "default"
  confidence       : Number   // 0.0 – 1.0
END STRUCTURE

STRUCTURE AgentResponse
  response_text : String
  agent_id      : String
  model_id      : String
  latency_ms    : Number
  token_usage   : TokenUsage
END STRUCTURE

STRUCTURE BedrockPayload
  system      : List<{ type: String, text: String, cache_control: { type: String } }>
  messages    : List<{ role: String, content: String }>
  max_tokens  : Number
  temperature : Number
  top_p       : Number
END STRUCTURE
```

---

### Mecanismo de Troca de Persona dentro de uma Conversa

```mermaid
stateDiagram-v2
    [*] --> AgentDefault : Conversa iniciada
    AgentDefault --> AgentSales : LLM classifica como Sales
    AgentDefault --> AgentSupport : LLM classifica como Support
    AgentSales --> AgentDefault : LLM classifica como Default
    AgentSupport --> AgentDefault : LLM classifica como Default
    AgentSales --> AgentSupport : LLM classifica como Support
    AgentSupport --> AgentSales : LLM classifica como Sales
    AgentDefault --> SessionClosed : 30min inatividade (EventBridge Scheduler)
    AgentSales --> SessionClosed : 30min inatividade (EventBridge Scheduler)
    AgentSupport --> SessionClosed : 30min inatividade (EventBridge Scheduler)
    SessionClosed --> AgentDefault : Nova mensagem do usuário (reinicia conversa)
    AgentDefault --> [*] : TTL 24h expirado (DynamoDB)
    SessionClosed --> [*] : TTL 24h expirado (DynamoDB)
```

---

## Considerações de Custo, Latência e Qualidade

### Estratégia de Modelo por Agente

| Caso de Uso | Modelo Recomendado | Custo Relativo | Latência Estimada |
|---|---|---|---|
| Classificação de intenção (sempre) | Claude 3 Haiku | Baixo | ~400ms |
| Agente de suporte geral | Claude 3 Haiku | Baixo | ~700ms |
| Agente de vendas / persuasão | Claude 3 Sonnet | Médio | ~1.5s |
| Agente técnico / especialista | Claude 3.5 Sonnet | Alto | ~2s |
| **Total estimado por turno** | Classificação + Geração | — | **< 3s** (dentro do timeout de 30s) |

### Otimizações

- **Bedrock Prompt Caching**: marcar o system prompt como `cache_point` (`cache_control: { type: "ephemeral" }`) no payload de invocação. Reduz ~80% dos tokens de entrada cobrados em chamadas subsequentes do mesmo agente. Suportado no Claude 3 Haiku e Sonnet.
- **Lambda execution context (in-memory)**: cachear system prompt por `prompt_arn` e a lista de `AgentConfig` mais recente por `agent_id` em variáveis fora do handler, reutilizando entre invocações quentes (warm pool). Elimina chamadas redundantes ao Bedrock PM e DynamoDB.
- **Sliding window de histórico**: 10 mensagens na tabela `conversation_turns` (aprox. 5 turnos completos), configurável por agente
- **Lambda Provisioned Concurrency**: para Webhook Lambda e Orchestrator, evitar cold starts em horários de pico
- **DynamoDB DAX**: cache in-memory para `agent_config` (dados estáticos, alta frequência de leitura) — recomendado para volumes altos, não obrigatório
- **Secrets Manager caching**: usar `aws-secretsmanager-caching` no Lambda para não buscar o token a cada invocação

### Tratamento de Erros

```pascal
STRUCTURE ErrorResponse
  error_code    : String   // "BEDROCK_TIMEOUT" | "TWILIO_API_ERROR" | "CONFIG_NOT_FOUND" | "CONTEXT_ERROR" | "SIGNATURE_INVALID" | "PROMPT_NOT_FOUND"
  message       : String
  fallback_used : Boolean
  retry_count   : Number
END STRUCTURE
```

- **HMAC inválido no webhook** → HTTP 403, mensagem descartada, métrica incrementada
- **Classificação LLM falha ou retorna ID inválido** → fallback para `active_agent_id` atual; turno prossegue normalmente
- **Prompt não encontrado no Bedrock PM** → exceção propagada, SQS retenta até DLQ (não envia mensagem parcial ao usuário)
- **Timeout do Bedrock (geração)** → fallback para mensagem padrão do agente ("Tive um problema, pode repetir?"), enviada via Twilio API
- **Twilio API 4xx/5xx** → retry com exponential backoff (máx. 3 tentativas), depois alarme CloudWatch
- **Config de agente não encontrado** → usar configuração `"default"`
- **Contexto corrompido** → reinicializar contexto, manter agente default
- **Mensagens que falham 3x no SQS** → DLQ + alarme CloudWatch + notificação SNS

---

## Dependências

- WhatsApp Business API (Twilio) — recebimento via webhook, envio via `api.twilio.com`
- Amazon Bedrock — Claude Haiku (classificação de intenção) + Haiku/Sonnet (geração de resposta)
- Amazon Bedrock Prompt Management — armazenamento e versionamento de system prompts por agente
- Amazon DynamoDB — contexto de conversa, configuração de agentes, histórico de turnos
- Amazon SQS — fila de entrada com DLQ
- AWS Lambda — Webhook, Orchestrator e Session Timeout (totalmente serverless, sem ECS/EC2)
- Amazon API Gateway (REST) — endpoint público HTTPS
- AWS Secrets Manager — `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`
- Amazon EventBridge Scheduler — timers de timeout de sessão por conversa (UPSERT por `conversation_id`)
- Amazon CloudWatch — logs, métricas customizadas, alarmes
- Amazon SNS — notificações de alarme (opcional)
- AWS CDK — definição reprodutível da infraestrutura AWS como código

---

## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system — essentially, a formal statement about what the system should do. Properties serve as the bridge between human-readable specifications and machine-verifiable correctness guarantees.*

### Property 1: Healthcheck sempre retorna HTTP 200

*For any* chamada GET /webhook, a resposta deve ser HTTP 200 sem enfileirar mensagens.

**Validates: Requirements 1.1**

---

### Property 2: Assinatura HMAC válida aceita, inválida rejeita

*For any* payload de webhook, se a assinatura calculada com o `TWILIO_AUTH_TOKEN` correto corresponder ao header `X-Twilio-Signature`, o sistema deve processar a mensagem; se não corresponder, deve retornar HTTP 403 e não enfileirar nada no SQS.

**Validates: Requirements 2.1, 2.2**

---

### Property 3: Normalização de payload preserva dados da mensagem

*For any* payload válido da Twilio contendo uma mensagem de texto, a normalização para `IncomingMessage` deve preservar fielmente `from`, `body`, `timestamp`, `message_id` e `channel_sender` presentes no payload original.

**Validates: Requirements 2.3**

---

### Property 4: Eventos não-texto são ignorados sem enfileirar

*For any* payload da Twilio que não contenha mensagem de tipo `"text"` (ex: status updates, imagens, áudios), o sistema deve retornar HTTP 200 sem enfileirar nenhuma mensagem no SQS.

**Validates: Requirements 2.4**

---

### Property 5: Mensagem válida é sempre enfileirada e bufferizada pelo Orchestrator

*For any* mensagem de texto recebida com HMAC válido, após o processamento pelo Webhook_Lambda deve existir uma mensagem SQS com o `IncomingMessage` normalizado. Quando essa mensagem for consumida pelo Orchestrator_Lambda, a tabela `incoming_message_buffer` deve conter um fragmento `MSG#...`; se a conversa não tiver uma janela aberta, uma mensagem SQS `buffer_flush` deve ser criada com `DelaySeconds = 2` sem ser adiada por fragmentos posteriores.

**Validates: Requirements 3.1**

---

### Property 6: Contexto inexistente ou sessão encerrada inicializa com primeiro agente habilitado

*For any* `conversation_id` sem registro na tabela `conversation_context`, ou com `session_status = "closed"`, o `ConversationContext` inicializado deve ter `active_agent_id` igual ao `agent_id` do primeiro `AgentConfig` com `enabled = true` da lista de configurações carregadas, e `session_status = "active"`.

**Validates: Requirements 4.4, 11.5**

---

### Property 7: Classificação LLM é sempre invocada para selecionar agente

*For any* mensagem de texto recebida, a Orchestrator Lambda deve sempre invocar o Bedrock_Classifier para classificar a intenção e selecionar o agente mais adequado.

**Validates: Requirements 5.1**

---

### Property 8: Classificador LLM usa parâmetros determinísticos

*For any* mensagem recebida que acione o Bedrock_Classifier, o payload enviado deve sempre conter `temperature: 0.0` e `max_tokens: 50`.

**Validates: Requirements 5.1, 5.2**

---

### Property 9: Classificador LLM com agent_id inválido mantém agente ativo

*For any* resposta do Bedrock_Classifier que contenha um `agent_id` não presente na lista de agentes habilitados, ou em caso de falha do classificador, o `active_agent_id` do contexto deve permanecer inalterado.

**Validates: Requirements 5.4**

---

### Property 10: System prompt sempre é extraído do ARN do AgentConfig selecionado

*For any* `AgentConfig` selecionado com `prompt_arn` válido, o system prompt retornado deve corresponder ao conteúdo textual da primeira variante do prompt com aquele ARN no Bedrock_PM.

**Validates: Requirements 6.1, 6.3**

---

### Property 11: Prompt vazio ou não encontrado não gera resposta parcial

*For any* `prompt_arn` inválido ou que retorne prompt vazio do Bedrock_PM, nenhuma mensagem deve ser enviada ao usuário via Twilio_API — a exceção deve ser propagada para o mecanismo de retry do SQS.

**Validates: Requirements 6.2**

---

### Property 12: Sliding window de histórico respeita o limite de 10 mensagens

*For any* `conversation_id`, a consulta ao `conversation_turns` para montar o histórico deve retornar no máximo 10 itens (aprox. 5 itens role=user + 5 itens role=assistant), os mais recentes, em ordem cronológica.

**Validates: Requirements 7.1, 9.2, 9.3**

---

### Property 13: Payload do Bedrock sempre termina com role "user"

*For any* `ConversationContext` com histórico de qualquer tamanho (incluindo vazio), o array `messages` do payload construído para o Bedrock_Generator deve sempre terminar com um objeto de `role: "user"`.

**Validates: Requirements 7.2**

---

### Property 14: Parâmetros do AgentConfig são usados na invocação do Bedrock_Generator

*For any* `AgentConfig`, o Bedrock_Generator deve ser invocado com o `model_id` e os valores de `max_tokens`, `temperature` e `top_p` definidos em `model_params` do agente selecionado, com os padrões (1024, 0.7, 0.9) aplicados quando ausentes.

**Validates: Requirements 7.3**

---

### Property 15: Dois itens persistidos por turno em conversation_turns

*For any* turno completado com sucesso, dois itens devem ser persistidos na tabela `conversation_turns`: um com `role = "user"` (contendo `conversation_id`, `turn_id`, `role`, `content`, `timestamp`) e um com `role = "assistant"` (contendo `conversation_id`, `turn_id`, `role`, `content`, `agent_id`, `model_id`, `agent_version_key`, `token_usage`, `latency_ms`, `timestamp`).

**Validates: Requirements 7.5, 9.1**

---

### Property 16: Payload de envio à Twilio API sempre respeita o formato obrigatório

*For any* resposta a ser enviada, o corpo do POST para a Twilio_API deve sempre usar `application/x-www-form-urlencoded` com `From = channel_sender`, `To = whatsapp:+{recipientPhone}` e `Body = responseText`, autenticado com Basic Auth usando `TWILIO_ACCOUNT_SID` e `TWILIO_AUTH_TOKEN`.

**Validates: Requirements 8.1, 8.2**

---

### Property 17: ConversationContext é atualizado após cada turno

*For any* turno processado com sucesso, o `ConversationContext` persistido deve refletir: `last_activity` atualizado para o timestamp do turno, `active_agent_id` refletindo o agente que respondeu, e `session_status = "active"`.

**Validates: Requirements 10.2**

---

### Property 18: Falha clara quando nenhum AgentConfig habilitado existir

*For any* processamento em que nenhuma versao habilitada de `AgentConfig` exista no DynamoDB, o Orchestrator_Lambda deve falhar sem enviar resposta parcial ao usuario, permitindo retry via SQS/DLQ.

**Validates: Requirements 13.1**

---

### Property 19: Contexto corrompido é reinicializado sem interromper o turno

*For any* `ConversationContext` com estrutura inválida ou corrompida recuperado do DynamoDB, o Orchestrator_Lambda deve reinicializar o contexto (com agente default) e prosseguir com o processamento do turno normalmente.

**Validates: Requirements 13.2**

---

### Property 20: Apenas agentes habilitados são retornados para classificação

*For any* conjunto de configuracoes no DynamoDB, a lista de `AgentConfig` utilizada pelo Orchestrator_Lambda para classificação deve conter apenas a ultima versao de cada agente quando `enabled = true`.

**Validates: Requirements 4.3**

---

### Property 21: Session Timeout encerra sessão sem apagar contexto

*For any* `conversation_id` cujo schedule do EventBridge Scheduler disparar após 30 minutos de inatividade, a Session Timeout Lambda deve atualizar `session_status = "closed"` no DynamoDB sem enviar mensagem ao usuário e sem remover o `ConversationContext` nem o histórico.

**Validates: Requirements 11.2, 11.3, 11.4**

---

### Property 22: UPSERT do schedule é executado após cada mensagem processada

*For any* turno processado com sucesso, a Orchestrator Lambda deve fazer UPSERT de um schedule no EventBridge Scheduler com nome igual ao `conversation_id` e delay de 30 minutos, sobrescrevendo qualquer schedule anterior com o mesmo nome.

**Validates: Requirements 11.1**
