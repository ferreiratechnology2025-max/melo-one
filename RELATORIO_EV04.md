# EV-04 — Acompanhamento Operacional Integrado

## Resultado

Implementação homologada no worktree isolado `D:\nucleo-worktrees\UI-001`.

- Suíte Python: **169/169 testes aprovados**.
- Build React/Vite: aprovado.
- Nenhum motor catalogado ou serviço de produção foi iniciado. Um executor Codex foi usado apenas em uma missão curta e isolada, no workspace de homologação.
- Nenhum projeto catalogado foi modificado.
- A instalação produtiva do MELO ONE e EV-04 não foram alterados.

## Contratos reutilizados

O acompanhamento usa os contratos já existentes, sem novo agente, runtime, orquestrador ou banco paralelo:

- `missions` e `cognitive_messages` no SQLite existente;
- eventos persistidos e `/api/missions/{mission_id}/events/stream`;
- Mission Broker para estado, cancelamento, recuperação e executor;
- anexos e artefatos delimitados ao workspace da missão;
- referências de entrega com SHA-256;
- reidratação da conversa e associação missão → conversa.

## Entregas da implementação

- A conversa recupera a missão associada ao histórico, em vez de depender de uma mensagem antiga ou da missão mais recente.
- A seleção operacional de Jarvis consulta o estado do Mission Broker sem sondar CLIs lentas em cada mensagem.
- `/api/health` e `/api/executors` usam caminho rápido; a verificação explícita atual permanece disponível em `/api/executors?probe=true`.
- O servidor aguarda os handlers ativos durante o fechamento, evitando fechar o SQLite enquanto uma resposta ainda está em andamento.
- Artefatos exibem SHA-256, e arquivos vazios ou inacessíveis não são apresentados como entrega válida.
- A entrega primária permite copiar o caminho e exportar o arquivo.

## Homologação visual e conversacional

No Electron isolado foram verificados:

1. Catálogo com 28 capacidades, pesquisa, filtros e detalhes técnicos.
2. Conversa reidratada após reinicialização.
3. Rascunho persistente restaurado no composer.
4. Associação visual entre conversa, missão, eventos, progresso e entrega.
5. Separação entre projeto existente, executor detectado, validação operacional e disponibilidade presente.
6. SHA-256 e referências de anexos em fixture isolada.
7. Ausência de credenciais no conteúdo apresentado.

As capturas foram realizadas na sessão Electron isolada e mostraram o catálogo completo e a conversa restaurada com o rascunho persistido.

## Homologação operacional Electron — `0.1.3-alpha.3`

A instalação de homologação foi gerada e instalada lado a lado, sem desinstalar a versão anterior:

- Instalador: `release/MELO-ONE-Setup-0.1.3-alpha.3.exe`
- SHA-256: `95CD648179DDE528504D239E752F40A69CF5CF0F0E93F046952CD32A3484D745`
- Backend empacotado: iniciado com `--port 0`, endpoint descoberto dinamicamente e `/api/health` respondeu `ok`.
- Correção aplicada: o PyInstaller passou a incluir `data/capabilities_manifest.json`, eliminando o `FileNotFoundError` que encerrava o backend antes de abrir a porta.

No Electron isolado, com dados separados da instalação produtiva, foi executada a missão `mission_ae0c464957cf46c7`:

- Codex criou `EV04_OPERACAO.txt` somente no workspace da missão.
- A intervenção conversacional foi enviada durante a execução e registrada por Jarvis.
- SSE/eventos acompanharam a missão até `COMPLETED` / `FINISHED`.
- A avaliação de qualidade terminou `APPROVED`.
- A entrega contém 24 bytes e SHA-256 `94E7F7E222841B2F96B596B615CE3F8D6304DE019C1A383453A710B57E5F2B26`.
- Após reiniciar o Electron, conversa, intervenção, missão concluída e entrega foram reidratadas.
- A interface exibiu o rastro `Pedido recebido → Codex acionado → Verificação confirmada → Entrega — 1 arquivo`, além do executor, estado, atividade e ação `Abrir pasta`.

O erro de provisionamento do runtime nativo observado em uma tentativa do Codex foi ambiental (`app runtime provisioning service is unavailable`); a missão concluiu com entrega verificável e não houve acesso a projetos externos ou motores catalogados.

## Regressão e diagnóstico

Os dois timeouts encontrados na rodada anterior eram reproduzíveis quando `/api/health` ou o contexto cognitivo acionavam, na mesma requisição, `claude`, `goose`, `codex` e `opencode` com timeouts de subprocesso. O cliente encerrava a requisição e o teardown fechava a conexão SQLite enquanto o handler ainda tentava responder.

A correção separa leitura rápida de sondagem explícita e torna o fechamento do servidor bloqueante para handlers ativos. A suíte completa passou sem timeout nem erro de teardown.

## Limitações restantes

- A disponibilidade presente dos executores continua sendo uma verificação explícita; o caminho rápido não promete autenticação ou execução nativa não comprovada.
- Não foi feita missão real longa; a missão operacional foi curta e controlada.
- A homologação validou a entrega pela interface e pelo workspace. A mensagem final de Jarvis permanece resumida no cartão de entrega, enquanto o caminho completo fica nos detalhes técnicos.
- O banco SQLite produtivo foi apenas verificado em modo somente leitura (`integrity_check = ok`); não foi migrado nem alterado.

## Arquivos principais

- `control_os/mission_broker.py`
- `control_os/web_api.py`
- `ui/src/App.tsx`
- `ui/src/api.ts`
- `ui/src/styles.css`
- `tests/test_mission_broker.py`
- `tests/test_web_api.py`
