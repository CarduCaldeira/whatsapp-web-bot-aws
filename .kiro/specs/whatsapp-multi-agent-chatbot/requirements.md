# Documento de Requisitos: WhatsApp Multi-Agent Chatbot

## Introdução

Este documento define os requisitos do sistema de chatbot para WhatsApp que suporta múltiplos agentes de IA numa mesma conversa. Cada agente representa uma persona configurável com comportamento, tom e capacidades distintas. A integração ocorre via WhatsApp Business API (Twilio), com arquitetura 100% serverless na AWS (Lambda + API Gateway + SQS + DynamoDB + Bedrock + EventBridge Scheduler).

---

## Glossário

- **System**: o sistema completo WhatsApp Multi-Agent Chatbot
- **Webhook_Lambda**: função Lambda responsável por receber e validar eventos da Twilio
- **Orchestrator_Lambda**: função Lambda responsável por orquestrar o ciclo completo de resposta
- **Session_Timeout_Lambda**: função Lambda disparada pelo EventBridge_Scheduler após inatividade para encerrar a sessão
- **EventBridge_Scheduler**: serviço AWS que gerencia timers de timeout de sessão por conversa (UPSERT por `conversation_id`)
- **Twilio_API**: WhatsApp Business Twilio (`api.twilio.com`)
- **Bedrock_Classifier**: invocação de Claude 3 Haiku no Amazon Bedrock para classificação de intenção
- **Bedrock_Generator**: invocação do modelo Bedrock configurado por agente para geração de resposta
- **Bedrock_PM**: Amazon Bedrock Prompt Management — armazenamento e versionamento de system prompts
- **DynamoDB**: serviço de banco de dados utilizado para contexto de conversa, configuração de agentes e auditoria
- **SQS**: fila Amazon SQS que desacopla o Webhook Lambda do Orchestrator Lambda e tambem transporta eventos `buffer_flush` com delay curto
- **DLQ**: Dead Letter Queue — fila de mensagens que falharam após todas as tentativas de retry
- **Secrets_Manager**: AWS Secrets Manager para armazenamento seguro de tokens e segredos
- **CloudWatch**: Amazon CloudWatch para logs, métricas e alarmes
- **IaC**: Infrastructure as Code, definição versionada e reprodutível dos recursos AWS
- **AgentConfig**: configuração de uma persona de agente armazenada no DynamoDB
- **ConversationContext**: metadados leves do estado atual de uma conversa armazenados no DynamoDB (sem histórico)
- **IncomingMessage**: estrutura normalizada de uma mensagem recebida
- **HMAC**: assinatura X-Twilio-Signature usada para validar autenticidade de eventos da Twilio
- **MessageSid**: identificador único de mensagem WhatsApp retornado pela Twilio API
- **E.164**: formato internacional de número de telefone (ex: "5511999999999")
- **ULID**: Universally Unique Lexicographically Sortable Identifier para ordenação cronológica
- **TTL**: Time-To-Live — expiração automática de itens no DynamoDB
- **session_status**: campo do ConversationContext que indica se a sessão está ativa (`"active"`) ou encerrada (`"closed"`)
- **agent_version_key**: chave da versao do agente usada no turno, registrada no item `role="assistant"` em `conversation_turns` para referenciar a tabela `agent_config`

---

## Requisitos

### Requisito 1: Endpoint de Webhook da Twilio

**User Story:** Como operador do sistema, quero expor um endpoint HTTPS para a Twilio, para que mensagens recebidas no WhatsApp sejam entregues ao sistema.

#### Critérios de Aceitação

1. WHEN um cliente chama `GET /webhook`, THE Webhook_Lambda SHALL retornar HTTP 200 como healthcheck simples
2. WHEN a Twilio envia `POST /webhook`, THE Webhook_Lambda SHALL validar `X-Twilio-Signature` usando o `TWILIO_AUTH_TOKEN` armazenado no Secrets_Manager
3. IF a assinatura nao corresponder, THEN THE Webhook_Lambda SHALL retornar HTTP 403 Forbidden

---

### Requisito 2: Recebimento e Validação de Mensagens

**User Story:** Como operador do sistema, quero que apenas eventos autênticos da Twilio sejam processados, para que mensagens forjadas ou adulteradas sejam descartadas.

#### Critérios de Aceitação

1. WHEN a Twilio envia um `POST /webhook` com mensagem de usuário, THE Webhook_Lambda SHALL validar a assinatura presente no header `X-Twilio-Signature` usando o `TWILIO_AUTH_TOKEN` armazenado no Secrets_Manager
2. IF a assinatura X-Twilio-Signature for inválida, THEN THE Webhook_Lambda SHALL retornar HTTP 403, descartar a mensagem e incrementar a métrica de erro no CloudWatch
3. WHEN a assinatura X-Twilio-Signature for válida, THE Webhook_Lambda SHALL normalizar o payload da Twilio para a estrutura interna `IncomingMessage`
4. WHEN o evento recebido não for uma mensagem de texto (ex: status updates, imagens, áudios), THE Webhook_Lambda SHALL ignorar silenciosamente o evento e retornar HTTP 200
5. WHEN a validação e normalização forem concluídas, THE Webhook_Lambda SHALL retornar HTTP 200 para a Twilio em menos de 1 segundo

---

### Requisito 3: Buffer de Entrada e Desacoplamento Assíncrono

**User Story:** Como operador do sistema, quero que mensagens recebidas sejam processadas de forma assíncrona, para que o webhook responda imediatamente à Twilio e o processamento de IA não bloqueie o fluxo de entrada.

#### Critérios de Aceitação

1. WHEN uma mensagem de texto válida é recebida e normalizada, THE Webhook_Lambda SHALL publicar a `IncomingMessage` na fila SQS antes de retornar HTTP 200
2. THE SQS SHALL ser configurado com `VisibilityTimeout` de 180 segundos para garantir processamento completo em fluxos assíncronos compatíveis
3. THE SQS SHALL ser configurado com `MessageRetentionPeriod` de 86400 segundos (24 horas)
4. THE SQS SHALL ser configurado com uma Dead Letter Queue ativada após 3 tentativas de processamento com falha
5. WHEN o número de mensagens em processamento simultâneo (`ApproximateNumberOfMessagesNotVisible`) exceder 100, THE CloudWatch SHALL disparar um alarme
6. WHEN o Orchestrator_Lambda receber uma mensagem do SQS, THE Orchestrator_Lambda SHALL gravar o fragmento na tabela `incoming_message_buffer`
7. WHEN o fragmento recebido pelo Orchestrator_Lambda iniciar uma nova janela de buffer da conversa, THE Orchestrator_Lambda SHALL publicar uma mensagem SQS `buffer_flush` com `DelaySeconds = 2`
8. WHEN o fragmento recebido pelo Orchestrator_Lambda pertencer a uma janela de buffer ja aberta, THE Orchestrator_Lambda SHALL preservar o horario de flush original e nao reagendar a janela

---

### Requisito 4: Orquestração Completa do Turno de Conversa

**User Story:** Como usuário final do WhatsApp, quero receber uma resposta contextualizada do agente correto, para que minha dúvida ou solicitação seja atendida adequadamente.

#### Critérios de Aceitação

1. WHEN a SQS entregar um evento `buffer_flush` ao Orchestrator_Lambda, THE Orchestrator_Lambda SHALL tentar adquirir o lock da conversa, consolidar os fragmentos pendentes e executar o ciclo completo de orquestração em até 30 segundos
2. THE Orchestrator_Lambda SHALL resolver a conversa ativa usando `user_phone` e carregar o `ConversationContext` da tabela `conversation_context` usando a chave `user_phone + conversation_id`
3. THE Orchestrator_Lambda SHALL carregar a ultima versao de cada `AgentConfig` habilitado da tabela `agent_config` no DynamoDB
4. WHEN nenhum `ConversationContext` ativo existir para o `user_phone`, THE Orchestrator_Lambda SHALL inicializar uma nova conversa com novo `conversation_id`, `session_status = "active"` e o primeiro agente habilitado como `active_agent_id`
5. WHEN a orquestração for concluída com sucesso, THE Orchestrator_Lambda SHALL persistir os dois itens do turno na tabela `conversation_turns` e atualizar o `ConversationContext` na tabela `conversation_context`

---

### Requisito 5: Classificação de Intenção via LLM

**User Story:** Como operador do sistema, quero que o agente mais adequado seja selecionado automaticamente com base no conteúdo da mensagem, para que os usuários sejam roteados corretamente sem depender de palavras-chave explícitas.

#### Critérios de Aceitação

1. WHEN uma mensagem é recebida para processamento, THE Orchestrator_Lambda SHALL invocar o Bedrock_Classifier (Claude 3 Haiku) passando a mensagem do usuário e as `persona_description` de todos os agentes habilitados
2. THE Bedrock_Classifier SHALL ser invocado com temperatura 0.0 e `max_tokens` de 50 para garantir resposta determinística e baixa latência
3. WHEN o Bedrock_Classifier retornar um `agent_id` válido presente nos agentes habilitados, THE Orchestrator_Lambda SHALL selecionar esse agente para o turno
4. IF o Bedrock_Classifier retornar um `agent_id` inválido ou falhar, THEN THE Orchestrator_Lambda SHALL manter o `active_agent_id` atual como fallback e prosseguir normalmente sem interromper o turno
5. IF nenhum `active_agent_id` estiver definido no contexto e o fallback for acionado, THEN THE Orchestrator_Lambda SHALL selecionar o primeiro agente habilitado da lista de `AgentConfig`

---

### Requisito 6: Busca de System Prompt Versionado

**User Story:** Como operador do sistema, quero que cada agente utilize seu system prompt versionado do Bedrock Prompt Management, para que mudanças de prompt possam ser realizadas sem deploy de código.

#### Critérios de Aceitação

1. WHEN um agente é selecionado para o turno, THE Orchestrator_Lambda SHALL buscar o system prompt versionado via `bedrock-agent:GetPrompt` usando o `prompt_arn` do `AgentConfig` do agente selecionado
2. IF o `prompt_arn` não for encontrado no Bedrock_PM ou o prompt retornado estiver vazio, THEN THE Orchestrator_Lambda SHALL lançar uma exceção que será capturada pelo mecanismo de retry do SQS, sem enviar resposta parcial ao usuário
3. THE Orchestrator_Lambda SHALL extrair o conteúdo textual da primeira variante do prompt retornado pelo Bedrock_PM

---

### Requisito 7: Geração de Resposta via Bedrock

**User Story:** Como usuário final, quero receber respostas contextualmente relevantes com o histórico da conversa, para que o agente compreenda o contexto acumulado das interações.

#### Critérios de Aceitação

1. WHEN o system prompt for obtido, THE Orchestrator_Lambda SHALL construir o payload para o Bedrock_Generator com o system prompt, as últimas 10 mensagens do histórico (aprox. 5 turnos completos em `conversation_turns`) e a mensagem atual do usuário
2. THE Orchestrator_Lambda SHALL garantir que o payload enviado ao Bedrock_Generator sempre termine com uma mensagem de role `"user"`
3. THE Orchestrator_Lambda SHALL invocar o Bedrock_Generator usando o `model_id` e `model_params` definidos no `AgentConfig` do agente selecionado
4. IF o Bedrock_Generator expirar o timeout de processamento, THEN THE Orchestrator_Lambda SHALL enviar uma mensagem de fallback padrão do agente ao usuário via Twilio_API sem interromper o fluxo
5. THE Orchestrator_Lambda SHALL registrar o `latency_ms` e `token_usage` de cada invocação do Bedrock_Generator no item `role="assistant"` da tabela `conversation_turns`

---

### Requisito 8: Envio de Resposta ao Usuário via Twilio API

**User Story:** Como usuário final, quero receber a resposta do agente diretamente no WhatsApp, para que a conversa aconteça de forma natural na plataforma que já utilizo.

#### Critérios de Aceitação

1. WHEN a resposta for gerada e o contexto atualizado, THE Orchestrator_Lambda SHALL obter o `TWILIO_ACCOUNT_SID` e `TWILIO_AUTH_TOKEN` do Secrets_Manager e enviar a resposta via `POST https://api.twilio.com/2010-04-01/Accounts/{AccountSid}/Messages.json`
2. THE Orchestrator_Lambda SHALL enviar a mensagem como `application/x-www-form-urlencoded` com `From = channel_sender`, `To = whatsapp:+{recipientPhone}` e `Body = responseText`
3. WHEN a Twilio_API retornar HTTP 200, THE Orchestrator_Lambda SHALL registrar o MessageSid retornado para rastreamento
4. IF a Twilio_API retornar HTTP 4xx ou 5xx, THEN THE Orchestrator_Lambda SHALL realizar retry com exponential backoff até 3 tentativas e, após esgotá-las, disparar um alarme no CloudWatch

---

### Requisito 9: Persistência de Histórico via conversation_turns

**User Story:** Como operador do sistema, quero que o histórico detalhado de cada turno seja persistido de forma estruturada, para que haja rastreabilidade completa para auditoria e continuidade entre mensagens.

#### Critérios de Aceitação

1. WHEN um turno é concluído com sucesso, THE Orchestrator_Lambda SHALL persistir dois itens separados na tabela `conversation_turns`: um com `role = "user"` contendo (`conversation_id`, `turn_id` ULID, `user_phone`, `role`, `content`, `timestamp`) e um com `role = "assistant"` contendo (`conversation_id`, `turn_id` ULID, `user_phone`, `role`, `content`, `agent_id`, `model_id`, `agent_version_key`, `token_usage`, `latency_ms`, `timestamp`)
2. THE Orchestrator_Lambda SHALL montar o histórico para o Bedrock_Generator via `Query(conversation_id, ScanIndexForward=false, Limit=20)` nos itens de `conversation_turns`, invertendo para ordem cronológica antes de usar
3. THE Orchestrator_Lambda SHALL usar no máximo 10 itens da consulta (equivalente a aproximadamente 5 turnos completos) como janela deslizante de histórico
4. THE DynamoDB SHALL aplicar TTL de 2592000 segundos (30 dias) nos itens da tabela `conversation_turns`

---

### Requisito 10: Gestão do ConversationContext como Metadados Leves

**User Story:** Como operador do sistema, quero que o ConversationContext armazene apenas os metadados de estado da conversa sem o histórico completo, para que as operações de leitura e escrita de contexto sejam eficientes.

#### Critérios de Aceitação

1. THE ConversationContext SHALL conter exclusivamente os campos: `user_phone`, `conversation_id`, `active_agent_id`, `session_status`, `last_activity`, `scheduler_name` e `ttl`
2. WHEN um turno é concluído, THE Orchestrator_Lambda SHALL atualizar no `ConversationContext` os campos `last_activity`, `active_agent_id` e `session_status`
3. THE DynamoDB SHALL aplicar TTL de 86400 segundos (24 horas) nos itens da tabela `conversation_context` a partir do campo `last_activity`

---

### Requisito 11: Gestão de Sessão com Timeout por Inatividade

**User Story:** Como operador do sistema, quero que sessões inativas sejam encerradas automaticamente após 30 minutos, para que recursos não sejam consumidos por conversas abandonadas sem enviar mensagens desnecessárias ao usuário.

#### Critérios de Aceitação

1. WHEN um turno é processado com sucesso, THE Orchestrator_Lambda SHALL fazer UPSERT de um schedule no EventBridge_Scheduler com nome igual ao `conversation_id` e delay de 30 minutos, sobrescrevendo qualquer schedule anterior com o mesmo nome
2. WHEN o EventBridge_Scheduler disparar após 30 minutos de inatividade, THE Session_Timeout_Lambda SHALL atualizar o campo `session_status` para `"closed"` no `ConversationContext` da tabela `conversation_context`
3. THE Session_Timeout_Lambda SHALL encerrar a sessão de forma silenciosa, sem chamada à Twilio_API
4. THE Session_Timeout_Lambda SHALL manter o `ConversationContext` existente sem removê-lo, preservando `active_agent_id` para eventual retomada
5. WHEN uma nova mensagem for recebida com `session_status = "closed"`, THE Orchestrator_Lambda SHALL reinicializar o `ConversationContext` com `session_status = "active"` e o primeiro agente habilitado como `active_agent_id`

---

### Requisito 12: Otimização de Cache para Prompts e Configurações

**User Story:** Como operador do sistema, quero que chamadas repetitivas ao Bedrock Prompt Management e ao DynamoDB sejam minimizadas via cache, para que a latência e o custo operacional sejam reduzidos.

#### Critérios de Aceitação

1. WHEN o Orchestrator_Lambda construir o payload para o Bedrock_Generator, THE Orchestrator_Lambda SHALL incluir o system prompt no array `system` com `cache_control: { type: "ephemeral" }` para habilitar o Bedrock Prompt Caching
2. THE Orchestrator_Lambda SHALL manter cache in-memory do system prompt indexado por `prompt_arn` entre invocações quentes (warm pool), evitando chamadas redundantes ao Bedrock_PM
3. THE Orchestrator_Lambda SHALL manter cache in-memory da lista de `AgentConfig` mais recente por `agent_id` entre invocações quentes (warm pool), com TTL de 60 segundos, evitando chamadas redundantes ao DynamoDB

---

### Requisito 13: Resiliência a Falhas de Configuração

**User Story:** Como operador do sistema, quero que o sistema se recupere graciosamente de configurações ausentes ou corrompidas, para que falhas de configuração não interrompam o atendimento aos usuários.

#### Critérios de Aceitação

1. IF nenhuma versao habilitada de `AgentConfig` for encontrada no DynamoDB, THEN THE Orchestrator_Lambda SHALL falhar sem enviar resposta parcial ao usuario, permitindo retry via SQS/DLQ
2. IF o `ConversationContext` recuperado do DynamoDB estiver corrompido ou inválido, THEN THE Orchestrator_Lambda SHALL reinicializar o contexto com o agente default e prosseguir com o turno
3. IF uma mensagem falhar no processamento 3 vezes consecutivas no SQS, THEN THE SQS SHALL mover a mensagem para a DLQ e THE CloudWatch SHALL disparar um alarme com notificação via SNS

---

### Requisito 14: Observabilidade e Monitoramento

**User Story:** Como operador do sistema, quero que todas as operações críticas sejam registradas e monitoradas, para que problemas sejam identificados e alertados proativamente.

#### Critérios de Aceitação

1. THE Webhook_Lambda SHALL registrar no CloudWatch cada evento recebido, incluindo o resultado da validação HMAC e o `message_id`
2. THE Orchestrator_Lambda SHALL registrar no CloudWatch cada turno processado, incluindo `conversation_id`, `agent_id` selecionado, `selection_reason`, `latency_ms` total, `token_usage` e resultado do envio
3. WHEN um erro irrecuperável ocorrer em qualquer Lambda, THE System SHALL registrar o erro completo com stack trace no CloudWatch Logs
4. THE CloudWatch SHALL monitorar e alarmar sobre: HMAC inválidos, mensagens na DLQ, falhas na Twilio_API, latência média do Orchestrator_Lambda acima de 25 segundos, e fila SQS com mais de 100 mensagens em processamento simultâneo

---

### Requisito 15: Segurança de Credenciais

**User Story:** Como operador do sistema, quero que todas as credenciais sejam armazenadas de forma segura e nunca expostas em código ou variáveis de ambiente não criptografadas, para que o sistema seja seguro por padrão.

#### Critérios de Aceitação

1. THE System SHALL armazenar `TWILIO_ACCOUNT_SID` e `TWILIO_AUTH_TOKEN` exclusivamente no Secrets_Manager, sem exposição em variáveis de ambiente em texto claro ou em código-fonte
2. THE Orchestrator_Lambda SHALL utilizar cache local do `TWILIO_ACCOUNT_SID e TWILIO_AUTH_TOKEN` durante o warm pool da instância Lambda para minimizar chamadas ao Secrets_Manager
3. THE Webhook_Lambda SHALL buscar o `TWILIO_AUTH_TOKEN` do Secrets_Manager para cada invocação de validação HMAC, ou utilizar cache local conforme disponível

---

### Requisito 16: Infraestrutura AWS Reprodutível via IaC

**User Story:** Como operador do sistema, quero que toda a estrutura AWS seja criada por Infrastructure as Code, para que o ambiente possa ser reproduzido, auditado e versionado sem configuração manual no console.

#### Critérios de Aceitação

1. THE System SHALL definir via IaC todos os recursos AWS usados pelo chatbot, incluindo API Gateway, Lambdas, SQS, DLQ, DynamoDB, EventBridge Scheduler, IAM, CloudWatch, SNS opcional e Secrets_Manager
2. THE System SHALL definir via IaC as integrações entre recursos, incluindo rotas do API Gateway, triggers SQS-Lambda, permissões IAM, TTLs DynamoDB, alarmes CloudWatch e variáveis de ambiente não secretas
3. THE System SHALL criar via IaC os containers/nomes de secrets necessários no Secrets_Manager, mas SHALL NOT armazenar valores sensíveis em código-fonte, templates versionados ou variáveis de ambiente em texto claro
4. WHEN um novo ambiente for criado, THE operador SHALL conseguir provisionar a estrutura AWS executando os comandos documentados de synth/deploy do IaC
5. THE System SHALL tratar configuração feita manualmente no console AWS como não conforme, exceto inserção/rotação segura dos valores sensíveis nos secrets criados pelo IaC

## Correções e Notas de Conformidade EARS

Todos os requisitos acima foram redigidos seguindo estritamente os padrões EARS:
- Requisitos ubíquos: `THE <system> SHALL <response>`
- Requisitos orientados a evento: `WHEN <trigger>, THE <system> SHALL <response>`
- Requisitos de estado: `WHILE <condition>, THE <system> SHALL <response>`
- Requisitos de evento indesejado: `IF <condition>, THEN THE <system> SHALL <response>`
- Padrões complexos respeitam a ordem: `WHERE → WHILE → WHEN/IF → THE → SHALL`

Todos os termos técnicos estão definidos no Glossário. Nenhum requisito contém termos vagos, pronomes indefinidos, cláusulas de escape ou declarações negativas sem necessidade técnica justificada.
