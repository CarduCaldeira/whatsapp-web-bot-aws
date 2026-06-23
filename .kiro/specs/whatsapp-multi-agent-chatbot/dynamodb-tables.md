# DynamoDB Tables

Esta documentacao descreve as tabelas DynamoDB criadas via CDK para o chatbot
multi-agente, com chaves, campos, exemplos de itens e relacoes entre tabelas.

## Regra de Identidade

O telefone do WhatsApp e a conversa nao sao a mesma coisa.

| Conceito | Campo | Exemplo | Uso |
| --- | --- | --- | --- |
| Usuario/remetente | `user_phone` | `5511999999999` | Identifica quem esta falando. |
| Conversa/sessao | `conversation_id` | `1780852200123-a1b2c3` | Identifica uma sessao especifica daquele usuario. |

Um mesmo `user_phone` pode ter varias conversas ao longo do tempo. A conversa
ativa e a ultima sessao com `session_status = active` para aquele telefone.

## Visao Geral

| Tabela | Responsabilidade |
| --- | --- |
| `conversation_context` | Guarda o estado atual/recente de cada sessao por telefone. |
| `agent_config` | Guarda as configuracoes versionadas dos agentes. |
| `conversation_turns` | Guarda o historico de mensagens usuario/assistente. |
| `incoming_message_buffer` | Agrupa mensagens fracionadas antes da orquestracao. |

Os nomes fisicos das tabelas sao gerados pelo CloudFormation/CDK e exportados nos
outputs do deploy. Os nomes acima representam o papel logico de cada tabela.

## `conversation_context`

Tabela para o estado da conversa/sessao. Ela nao guarda historico completo;
guarda a ficha viva ou recente de cada sessao de um telefone.

### Chaves

| Campo | Tipo | Papel |
| --- | --- | --- |
| `user_phone` | String | Partition key. Telefone do usuario/remetente em formato E.164 sem `+`. |
| `conversation_id` | String | Sort key. ID especifico da sessao/conversa. |

A chave unica do item e:

```text
user_phone + conversation_id
```

### Campos

| Campo | Tipo | Obrigatorio | Descricao |
| --- | --- | --- | --- |
| `user_phone` | String | Sim | Telefone do usuario, ex: `5511999999999`. |
| `conversation_id` | String | Sim | Identificador da conversa/sessao. |
| `active_agent_id` | String | Sim | Agente que esta conduzindo a conversa agora. |
| `session_status` | String | Sim | Estado da sessao: `active` ou `closed`. |
| `last_activity` | String | Sim | Data/hora da ultima atividade em ISO8601. |
| `scheduler_name` | String | Sim | Nome do schedule de timeout da sessao. |
| `ttl` | Number | Sim | Timestamp Unix em segundos para expiracao automatica no DynamoDB. |

### Exemplo

```json
{
  "user_phone": "5511999999999",
  "conversation_id": "1780852200123-a1b2c3",
  "active_agent_id": "support-agent",
  "session_status": "active",
  "last_activity": "2026-06-07T17:10:00+00:00",
  "scheduler_name": "1780852200123-a1b2c3",
  "ttl": 1780852200
}
```

### Observacoes

`conversation_id` nao e o telefone. Ele existe para separar conversas diferentes
do mesmo usuario, principalmente quando uma sessao fecha e outra comeca depois.

`active_agent_id` permite continuidade entre mensagens. Se a classificacao do
LLM falhar, o orquestrador pode continuar com o agente ativo atual.

`ttl` remove contexto antigo automaticamente. O DynamoDB faz essa remocao de
forma assincrona, entao o item pode permanecer por algum tempo apos expirar.

Quando o timeout de 30 minutos dispara, a Session Timeout Lambda apenas muda
`session_status` para `closed`. Ela nao envia mensagem ao usuario. A proxima
mensagem do mesmo telefone inicia uma nova conversa com novo `conversation_id`.

## `agent_config`

Tabela para configuracao versionada dos agentes. Cada alteracao relevante em um
agente, como prompt, modelo ou parametros, deve criar uma nova versao.

### Chaves

| Campo | Tipo | Papel |
| --- | --- | --- |
| `agent_id` | String | Partition key. Identificador estavel do agente. |
| `agent_version_key` | String | Sort key. Identifica uma versao especifica do agente. |

A chave unica do item e:

```text
agent_id + agent_version_key
```

O `agent_id` pode se repetir porque um agente tem varias versoes. O que nao
pode repetir e o par completo `agent_id + agent_version_key`.

### Padrao de `agent_version_key`

Use o formato:

```text
{agent_id}#v{agent_version com zero padding de 10 digitos}
```

Exemplos:

```text
support-agent#v0000000001
support-agent#v0000000002
sales-agent#v0000000001
```

### Campos

| Campo | Tipo | Obrigatorio | Descricao |
| --- | --- | --- | --- |
| `agent_id` | String | Sim | Identificador estavel do agente, ex: `support-agent`. |
| `agent_version_key` | String | Sim | Chave versionada do agente, usada como sort key. |
| `agent_version` | Number | Sim | Versao monotonicamente crescente do agente. |
| `persona_name` | String | Sim | Nome humano da persona/agente. |
| `persona_description` | String | Sim | Descricao curta usada pelo classificador LLM. |
| `prompt_arn` | String | Sim | ARN do prompt no Bedrock Prompt Management. |
| `model_id` | String | Sim | Modelo usado para gerar a resposta. |
| `model_params` | Map | Nao | Parametros como `temperature`, `max_tokens` e `top_p`. |
| `enabled` | Boolean | Sim | Define se a ultima versao do agente pode ser usada. |
| `created_at` | String | Nao | Data/hora de criacao em ISO8601. |
| `updated_at` | String | Nao | Data/hora da ultima alteracao em ISO8601. |

### Exemplo

```json
{
  "agent_id": "support-agent",
  "agent_version_key": "support-agent#v0000000002",
  "agent_version": 2,
  "persona_name": "Suporte",
  "persona_description": "Ajuda clientes com duvidas tecnicas e problemas de uso.",
  "prompt_arn": "arn:aws:bedrock:us-east-1:123456789012:prompt/ABCDE12345:2",
  "model_id": "us.anthropic.claude-haiku-4-5-20251001-v1:0",
  "model_params": {
    "max_tokens": 1024,
    "temperature": 0.7,
    "top_p": 0.9
  },
  "enabled": true,
  "created_at": "2026-06-07T17:00:00+00:00",
  "updated_at": "2026-06-07T17:20:00+00:00"
}
```

### Como a ultima versao e escolhida

O orquestrador carrega as configuracoes de agentes, agrupa por `agent_id`,
seleciona a maior `agent_version` de cada agente e so depois filtra
`enabled = true`.

Exemplo:

| `agent_id` | `agent_version` | `enabled` | Resultado |
| --- | ---: | --- | --- |
| `support-agent` | 1 | `true` | Ignorada, pois existe versao mais nova. |
| `support-agent` | 2 | `false` | Ultima versao, agente fica desabilitado. |
| `sales-agent` | 1 | `true` | Agente disponivel para roteamento. |

## `conversation_turns`

Tabela para o historico da conversa. Cada interacao completa gera dois itens:
um item `role = "user"` e um item `role = "assistant"`.

### Chaves

| Campo | Tipo | Papel |
| --- | --- | --- |
| `conversation_id` | String | Partition key. Agrupa todos os turnos de uma conversa/sessao. |
| `turn_id` | String | Sort key. Identifica e ordena cada item do historico. |

A chave unica do item e:

```text
conversation_id + turn_id
```

### Item `role = "user"`

| Campo | Tipo | Obrigatorio | Descricao |
| --- | --- | --- | --- |
| `conversation_id` | String | Sim | Identificador da conversa/sessao. |
| `turn_id` | String | Sim | ID ordenavel do item de historico. |
| `user_phone` | String | Sim | Telefone do usuario/remetente. |
| `role` | String | Sim | Valor fixo `user`. |
| `content` | String | Sim | Texto enviado pelo usuario. |
| `timestamp` | String | Sim | Data/hora do registro em ISO8601. |
| `ttl` | Number | Sim | Timestamp Unix em segundos para expirar o historico. |

Exemplo:

```json
{
  "conversation_id": "1780852200123-a1b2c3",
  "turn_id": "1780852200456-d4e5f6",
  "user_phone": "5511999999999",
  "role": "user",
  "content": "Oi, preciso de ajuda com meu pedido",
  "timestamp": "2026-06-07T17:10:00+00:00",
  "ttl": 1783444200
}
```

### Item `role = "assistant"`

| Campo | Tipo | Obrigatorio | Descricao |
| --- | --- | --- | --- |
| `conversation_id` | String | Sim | Identificador da conversa/sessao. |
| `turn_id` | String | Sim | ID ordenavel do item de historico. |
| `user_phone` | String | Sim | Telefone do usuario/remetente. |
| `role` | String | Sim | Valor fixo `assistant`. |
| `content` | String | Sim | Resposta gerada pelo agente. |
| `agent_id` | String | Sim | Agente que respondeu. |
| `model_id` | String | Sim | Modelo usado para gerar a resposta. |
| `agent_version_key` | String | Sim | Referencia a versao usada na tabela `agent_config`. |
| `token_usage` | Map | Sim | Uso de tokens, como `input_tokens` e `output_tokens`. |
| `latency_ms` | Number | Sim | Latencia da geracao em milissegundos. |
| `timestamp` | String | Sim | Data/hora do registro em ISO8601. |
| `ttl` | Number | Sim | Timestamp Unix em segundos para expirar o historico. |

Exemplo:

```json
{
  "conversation_id": "1780852200123-a1b2c3",
  "turn_id": "1780852200789-g7h8i9",
  "user_phone": "5511999999999",
  "role": "assistant",
  "content": "Claro, posso ajudar com seu pedido.",
  "agent_id": "support-agent",
  "model_id": "us.anthropic.claude-haiku-4-5-20251001-v1:0",
  "agent_version_key": "support-agent#v0000000002",
  "token_usage": {
    "input_tokens": 120,
    "output_tokens": 80
  },
  "latency_ms": 1400,
  "timestamp": "2026-06-07T17:10:03+00:00",
  "ttl": 1783444200
}
```

### Relacao com `agent_config`

O campo `agent_version_key` do item `assistant` aponta para a versao do agente
usada naquele turno.

Para reconstruir a configuracao usada na resposta, busque em `agent_config`:

```text
agent_id = valor salvo no turno assistant
agent_version_key = valor salvo no turno assistant
```

### Janela de historico

O orquestrador consulta os ultimos 10 itens de `conversation_turns` para montar
o contexto enviado ao Bedrock. Como cada turno completo usa dois itens, isso
equivale a aproximadamente 5 interacoes completas.

## `incoming_message_buffer`

Tabela temporaria para agrupar mensagens fracionadas do WhatsApp. O Webhook
publica a mensagem normalizada no SQS, e o Orchestrator resolve a conversa ativa
pelo `user_phone` antes de gravar os fragmentos nessa tabela.

Ela permite que mensagens enviadas em sequencia, como `Sim` e depois
`quero falar com vendas`, sejam processadas como uma unica entrada quando a
janela fixa de 2 segundos aberta pela primeira mensagem fechar.

### Chaves

| Campo | Tipo | Papel |
| --- | --- | --- |
| `conversation_id` | String | Partition key. Agrupa o buffer de uma conversa/sessao especifica. |
| `sk` | String | Sort key. Separa o item de estado dos fragmentos. |

A chave unica do item e:

```text
conversation_id + sk
```

### Item `sk = "STATE"`

Guarda os metadados necessarios para transformar os fragmentos em uma
`IncomingMessage` consolidada.

| Campo | Tipo | Obrigatorio | Descricao |
| --- | --- | --- | --- |
| `conversation_id` | String | Sim | Identificador da conversa/sessao. |
| `sk` | String | Sim | Valor fixo `STATE`. |
| `user_phone` | String | Sim | Telefone do usuario/remetente. |
| `channel_sender` | String | Sim | Sender WhatsApp que recebeu a mensagem, ex: `whatsapp:+14155238886` no Twilio Sandbox. |
| `recipient_phone` | String | Sim | Telefone usado para responder ao usuario. |
| `window_started_at` | String | Sim | Data/hora em que a primeira mensagem abriu a janela de buffer. |
| `scheduler_name` | String | Sim | Nome logico do flush, preservado por compatibilidade; o flush atual usa SQS delayed message. |
| `ttl` | Number | Sim | Timestamp Unix para expiracao automatica do buffer. |

Exemplo:

```json
{
  "conversation_id": "1780852200123-a1b2c3",
  "sk": "STATE",
  "user_phone": "5511999999999",
  "channel_sender": "whatsapp:+14155238886",
  "recipient_phone": "5511999999999",
  "window_started_at": "2026-06-07T17:30:00Z",
  "scheduler_name": "buffer-1780852200123-a1b2c3",
  "ttl": 1780857000
}
```

### Item `sk = "MSG#..."`

Cada mensagem de texto recebida vira um fragmento separado.

| Campo | Tipo | Obrigatorio | Descricao |
| --- | --- | --- | --- |
| `conversation_id` | String | Sim | Identificador da conversa/sessao. |
| `sk` | String | Sim | Chave ordenavel no formato `MSG#{timestamp}#{message_id}`. |
| `user_phone` | String | Sim | Telefone do usuario/remetente. |
| `message_id` | String | Sim | ID da mensagem da Twilio, usado tambem para rastreabilidade. |
| `body` | String | Sim | Texto do fragmento. |
| `timestamp` | Number | Sim | Timestamp normalizado pelo backend. |
| `received_at` | String | Sim | Data/hora em que o Orchestrator gravou o fragmento. |
| `ttl` | Number | Sim | Timestamp Unix para expiracao automatica do fragmento. |

Exemplo:

```json
{
  "conversation_id": "1780852200123-a1b2c3",
  "sk": "MSG#0001710000000#SM111",
  "user_phone": "5511999999999",
  "message_id": "SM111",
  "body": "Sim",
  "timestamp": 1710000000,
  "received_at": "2026-06-07T17:30:00Z",
  "ttl": 1780857000
}
```

Outro fragmento na mesma conversa:

```json
{
  "conversation_id": "1780852200123-a1b2c3",
  "sk": "MSG#0001710000003#SM222",
  "user_phone": "5511999999999",
  "message_id": "SM222",
  "body": "quero falar com vendas",
  "timestamp": 1710000003,
  "received_at": "2026-06-07T17:30:03Z",
  "ttl": 1780857000
}
```

### Item `sk = "LOCK"`

Item temporario usado para impedir que duas invocacoes da Orchestrator Lambda
processem a mesma conversa ao mesmo tempo. Ele e criado de forma condicional no
inicio do `buffer_flush`; se ja existir, a invocacao atual registra
`message_buffer_locked` e termina sem responder.

| Campo | Tipo | Obrigatorio | Descricao |
| --- | --- | --- | --- |
| `conversation_id` | String | Sim | Identificador da conversa/sessao. |
| `sk` | String | Sim | Valor fixo `LOCK`. |
| `acquired_at` | String | Sim | Data/hora em que o lock foi adquirido. |
| `ttl` | Number | Sim | Timestamp Unix para expiracao automatica do lock, normalmente 5 minutos. |

Exemplo:

```json
{
  "conversation_id": "1780852200123-a1b2c3",
  "sk": "LOCK",
  "acquired_at": "2026-06-07T17:30:02Z",
  "ttl": 1780857302
}
```

### Como o Orchestrator sabe o que agrupar

A primeira mensagem de uma janela cria um evento atrasado na propria fila SQS.
Depois de 2 segundos, a SQS chama o `OrchestratorLambda` com:

```json
{
  "type": "buffer_flush",
  "conversation_id": "1780852200123-a1b2c3"
}
```

Com esse `conversation_id`, o Orchestrator consulta todos os itens do buffer
daquela conversa:

```text
PK = conversation_id
```

Ele encontra:

- o item `STATE`, com telefone e `channel_sender`;
- os itens `MSG#...`, com os fragmentos;
- tenta criar o item `LOCK`, para garantir apenas uma resposta por conversa;
- ordena os fragmentos por `sk`;
- concatena os textos com quebra de linha;
- apaga `STATE` e `MSG#...` depois de consolidar;
- remove o `LOCK` ao final do processamento.

Isso evita misturar mensagens de conversas diferentes e evita reprocessar
fragmentos que ja foram respondidos.

### Comportamento da janela de 2 segundos

A primeira mensagem de uma janela cria o item `STATE`, grava o primeiro `MSG#...`
e envia uma mensagem SQS `buffer_flush` com `DelaySeconds = 2`.

Mensagens recebidas dentro desses 2 segundos apenas adicionam novos `MSG#...`.
Elas nao empurram a janela para frente.

Mensagem recebida depois do flush ja nao encontra o buffer antigo. Ela cria uma
nova janela de 2 segundos para a conversa ativa.

## Relacoes Principais

```text
conversation_context.user_phone
  -> identifica o usuario/remetente

conversation_context.conversation_id
  -> conversation_turns.conversation_id
  -> incoming_message_buffer.conversation_id

conversation_turns.agent_id + conversation_turns.agent_version_key
  -> agent_config.agent_id + agent_config.agent_version_key
```

## Observacoes sobre DynamoDB

DynamoDB nao exige schema fixo para todos os campos. A tabela define apenas a
chave primaria e, quando existir, indices secundarios. Os demais atributos podem
variar por item.

Mesmo assim, a aplicacao deve tratar os campos acima como contrato logico. Eles
sao o schema de aplicacao, ainda que o DynamoDB nao force colunas fixas.
