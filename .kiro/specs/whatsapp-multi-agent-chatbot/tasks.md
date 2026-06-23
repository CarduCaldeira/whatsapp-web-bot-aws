# Implementation Plan: WhatsApp Multi-Agent Chatbot

- [x] 1. Criar scaffold do projeto serverless
  - Definir runtime Python para Lambdas, estrutura `src/` e `tests/`
  - Configurar AWS CDK em Python, empacotamento, lint/test scripts e dependencias AWS
  - Criar modelos compartilhados para `IncomingMessage`, `AgentConfig`, `ConversationContext` e turnos
  - _Requirements: 4, 9, 10, 15, 16_

- [x] 2. Implementar infraestrutura AWS como IaC
  - Definir todos os recursos AWS em AWS CDK, sem configuração manual no console AWS
  - Criar API Gateway REST apenas com rotas `GET /webhook` e `POST /webhook`
  - Criar Lambdas `Webhook`, `Orchestrator` e `SessionTimeout`
  - Criar SQS incoming + DLQ com `VisibilityTimeout=180`, retention 24h e redrive apos 3 tentativas
  - Criar DynamoDB `conversation_context`, `agent_config` versionada por `agent_version_key`, `conversation_turns` e `incoming_message_buffer` com TTLs
  - Criar containers/names de secrets no Secrets Manager sem valores sensiveis no codigo
  - Criar alarmes CloudWatch para DLQ, HMAC invalido, falhas Twilio API, latencia e mensagens em processamento
  - Criar permissoes IAM para Bedrock, Bedrock Prompt Management, Secrets Manager, DynamoDB, SQS e Scheduler
  - Exportar outputs de deploy necessarios para configuracao na Twilio: callback URL e nomes dos secrets; documentar `channel_sender` no guia Twilio
  - Status: concluido; alarme especifico de falhas Twilio API foi adicionado, SNS permanece opcional e `channel_sender` e preservado a partir do payload da Twilio/documentacao de setup
  - _Requirements: 3, 4, 9, 10, 11, 13, 14, 15, 16_

- [x] 3. Implementar Webhook Lambda
  - Implementar `GET /webhook` como healthcheck simples
  - Implementar validacao X-Twilio-Signature do `POST /webhook` com `TWILIO_AUTH_TOKEN`
  - Normalizar payloads de texto da Twilio para `IncomingMessage`
  - Ignorar silenciosamente eventos sem mensagem de texto
  - Enfileirar mensagens validas no SQS e responder HTTP 200 rapidamente
  - Registrar logs e metricas de validacao, mensagem recebida e HMAC invalido
  - _Requirements: 1, 2, 3, 14, 15_

- [x] 4. Testar Webhook Lambda
  - Testar healthcheck no `GET /webhook`
  - Testar assinatura Twilio valida, invalida e header ausente no `POST /webhook`
  - Testar normalizacao preservando `from`, `body`, `timestamp`, `message_id` e `channel_sender`
  - Testar eventos de status, imagem e audio retornando 200 sem enfileirar
  - Testar que mensagem textual valida gera exatamente uma mensagem SQS
  - _Requirements: 1, 2, 3_

- [x] 5. Implementar repositorios DynamoDB e utilitarios compartilhados
  - Implementar leitura, criacao e atualizacao de `ConversationContext`
  - Implementar resolucao da conversa ativa por `user_phone` e novo `conversation_id` por sessao
  - Implementar carregamento da ultima versao de cada `AgentConfig` por `agent_id`
  - Implementar query de historico com limite de 10 itens e ordem cronologica
  - Implementar persistencia de dois itens por turno com TTL de 30 dias
  - Implementar geracao de IDs ordenaveis para turnos
  - _Requirements: 4, 9, 10, 13_

- [x] 6. Testar repositorios e modelos de dados
  - Testar inicializacao de contexto inexistente e sessao encerrada
  - Testar deteccao de contexto corrompido e reinicializacao
  - Testar selecao da ultima versao habilitada de cada agente em `agent_config`
  - Testar janela de historico de no maximo 10 itens em ordem cronologica
  - Testar persistencia de turno com itens `user` e `assistant` e TTL correto
  - _Requirements: 4, 9, 10, 13_

- [x] 7. Implementar clientes externos
  - Implementar cliente Secrets Manager com cache local para tokens e segredos
  - Implementar cliente Bedrock para classificacao com Haiku, temperatura 0.0 e `max_tokens=50`
  - Implementar cliente Bedrock Prompt Management com cache por `prompt_arn`
  - Implementar cliente Bedrock Generator com model id e parametros do agente
  - Implementar cliente Twilio API com payload WhatsApp obrigatorio e retry exponential backoff ate 3 tentativas
  - Implementar cliente EventBridge Scheduler para UPSERT de timeout de 30 minutos por conversa
  - Implementar cliente SQS delayed message para `buffer_flush` curto de 2 segundos
  - _Requirements: 5, 6, 7, 8, 11, 12, 15_

- [x] 8. Testar clientes externos com mocks
  - Testar payload do classificador com lista de agentes habilitados
  - Testar fallback quando classificador falha ou retorna `agent_id` invalido
  - Testar extracao do primeiro prompt textual e erro para prompt vazio
  - Testar payload do gerador terminando sempre com role `user` e usando cache control ephemeral
  - Testar payload da Twilio API e retries para HTTP 4xx/5xx
  - Testar criacao/atualizacao de schedule com delay de 30 minutos
  - Status: concluido; ha testes diretos para payload/retry da Twilio API e update/create do Scheduler
  - _Requirements: 5, 6, 7, 8, 11, 12_

- [x] 9. Implementar Orchestrator Lambda
  - Processar evento SQS com batch size 1
  - Bufferizar mensagens recebidas do SQS em `incoming_message_buffer`
  - Agendar `buffer_flush` de 2 segundos via SQS delayed message apenas quando a primeira mensagem abrir uma nova janela
  - Usar lock por conversa (`sk=LOCK`) para evitar duas respostas concorrentes da mesma sessao
  - Consolidar e limpar o buffer ao receber evento `buffer_flush`
  - Carregar contexto e agentes habilitados, com reinicializacao para contexto inexistente, fechado ou invalido
  - Classificar intencao via LLM e aplicar fallback para agente ativo ou primeiro habilitado
  - Buscar prompt versionado, montar payload com historico e invocar gerador
  - Aplicar fallback padrao em timeout do gerador
  - Persistir turno, atualizar contexto, fazer UPSERT do scheduler e enviar resposta ao WhatsApp
  - Registrar logs com `conversation_id`, `agent_id`, motivo de selecao, latencia, tokens e resultado do envio
  - _Requirements: 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15_

- [x] 10. Testar Orchestrator Lambda ponta a ponta com dependencias mockadas
  - Testar fluxo feliz completo com classificacao, prompt, geracao, persistencia, scheduler e envio
  - Testar fallback de agente em classificacao invalida
  - Testar prompt ausente propagando excecao sem enviar mensagem parcial
  - Testar timeout do gerador enviando resposta fallback
  - Testar sessao `closed` reinicializando contexto com primeiro agente habilitado
  - Testar que contexto final reflete agente ativo, sessao ativa e `last_activity`
  - Status: concluido; fluxo feliz, prompt ausente, timeout do gerador e sessao `closed` estao cobertos
  - _Requirements: 4, 5, 6, 7, 8, 9, 10, 11, 13_

- [x] 11. Implementar Session Timeout Lambda
  - Receber `conversation_id` e `user_phone` do EventBridge Scheduler
  - Atualizar `session_status` para `closed` preservando `active_agent_id`
  - Encerrar a sessao de forma silenciosa, sem enviar mensagem ao usuario
  - Registrar logs e falhas irrecuperaveis com stack trace
  - _Requirements: 11, 14, 15_

- [x] 12. Testar Session Timeout Lambda
  - Testar fechamento da sessao sem remover o contexto
  - Testar fechamento silencioso sem chamada a Twilio
  - Testar preservacao de `active_agent_id`
  - Status: concluido; timeout fecha o contexto em silencio e preserva o agente ativo
  - _Requirements: 11, 14_

- [x] 13. Adicionar testes de contrato e propriedades de corretude
  - Cobrir propriedades documentadas de token, HMAC, normalizacao, fila, contexto, classificacao, prompt, historico e payload Twilio
  - Usar fixtures representativas de payloads reais da Twilio
  - Validar limites de historico, TTLs e campos obrigatorios dos modelos
  - Status: concluido; ha cobertura das propriedades principais, fixtures Twilio representativas, payloads nao-texto, HMAC ausente e cenarios negativos principais
  - _Requirements: 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 13, 14_

- [x] 14. Documentar configuracao da Twilio WhatsApp
  - Criar passo a passo para Twilio Sandbox, sender de producao, webhook e testes
  - Documentar quais valores devem ser salvos no Secrets Manager: `TWILIO_ACCOUNT_SID` e `TWILIO_AUTH_TOKEN`
  - Documentar teste de envio, teste de recebimento e troubleshooting basico
  - Referenciar a callback URL gerada pelo deploy IaC
  - _Requirements: 1, 2, 8, 15, 16_

- [x] 15. Validar projeto completo
  - Rodar suite de testes automatizados
  - Rodar checagens de lint/formato
  - Validar synth/template da infraestrutura CDK
  - Documentar comandos de teste, synth, deploy, destroy e variaveis/segredos necessarios
  - Validar que nenhum recurso AWS requerido depende de configuracao manual no console AWS, exceto configuracao do webhook/sandbox na Twilio e preenchimento seguro dos secrets
  - Status: validacao local concluida; testes, lint, compile e synth passaram. Deploy real em AWS concluido, secrets Twilio preenchidos, `agent_config` populada com agentes/prompt versions do Bedrock e fluxo ponta a ponta validado via Twilio WhatsApp Sandbox.
  - _Requirements: 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16_
