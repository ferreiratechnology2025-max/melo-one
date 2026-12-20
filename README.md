# MELO ONE 0.1.3-alpha.3 — Parceiro Inteligente de Produção

MELO ONE é um parceiro inteligente de produção. Ele compreende a intenção do proprietário, conversa com Agnes, preserva memória e transforma necessidades em resultados concretos usando os executores que já existem no computador. Não é uma ferramenta de prompts, um chatbot convencional nem um monitor de processos: a conversa com Jarvis é o centro da experiência.

Esta release consolida as melhorias validadas nas missões UI-002, UI-003, UI-004, COGNICAO-001 e EV-04, sem substituir Agnes, duplicar memória, reconstruir o núcleo ou criar um novo orquestrador.

O ciclo operacional é:

`SOLICITAÇÃO → INTERPRETAÇÃO → CONVERSA OU DELEGAÇÃO → EXECUÇÃO NATIVA → AVALIAÇÃO → CORREÇÃO → ENTREGA`

## Os cinco pilares

| Pilar | Capacidade demonstrada nesta release | Limite ainda não plenamente homologado |
|---|---|---|
| **Inteligência** | Agnes distingue conversa, orientação e trabalho; fez descoberta de necessidades e evitou criar missão antes da autorização. | A compreensão geral ainda deve ser observada em uso operacional diversificado. |
| **Interação** | Conversa natural, perguntas objetivas, correção de direção, anexos, acompanhamento e continuidade após uma entrega. | A experiência de voz e os diferentes formatos de interação dependem dos recursos instalados no ambiente. |
| **Conhecimento** | Consulta aos catálogos existentes, seleção automática do executor e separação entre memória confirmada e inferência. | A cobertura de capacidades de todos os executores não é uniforme; Hermes permanece fora da homologação operacional. |
| **Execução** | MissionBroker, Codex nativo, artefatos, avaliação original, reprodução, exportação e recuperação baseada em evidências. | A prova de aquisição de recurso ausente continua pendente; o fingerprint atual do Claude Code também requer validação específica. |
| **Evolução** | Preferências corrigidas pelo usuário foram reutilizadas; somente conhecimento aprovado pode entrar no aprendizado permanente. | A evolução de longo prazo em múltiplos trabalhos reais ainda depende de uso assistido e validação progressiva. |

**Demonstrado** não significa homologação irrestrita: as limitações acima permanecem visíveis para que o produto evolua a partir do uso real, sem prometer capacidades não comprovadas.

## Arquitetura atual

```text
Electron / interface web local
        ↓
Camada cognitiva (Agnes, memória e personalidade)
        ↓
Mission Broker existente
        ↓
Codex · OpenCode · Claude Code · Cline · Goose · Hermes
        ↓
eventos, sessões, artefatos e avaliação no workspace da missão
```

O broker é um adaptador fino. Cada executor continua responsável por sua própria LLM, autenticação, ferramentas, Skills, plugins, MCP, memória e permissões nativas. Não há um segundo runtime de agentes, sistema paralelo de Skills ou fallback silencioso para outro modelo.

## Requisitos e inicialização

Para desenvolvimento a partir do código-fonte:

- Windows 10/11, Python 3.11 e Node.js/npm.
- Os CLIs desejados devem estar instalados e autenticados por seus mecanismos oficiais.

Para o instalador Windows x64, o usuário final não precisa instalar Python ou Node.js. O backend
Python empacotado e a interface Electron são distribuídos pelo `MELO-ONE-Setup-0.1.3-alpha.3.exe`;
a inteligência, credenciais e executores continuam sendo configurados no primeiro uso.

- SQLite é usado para missões, memória conversacional, configurações e aprendizado aprovado.
- Faster-Whisper usa a RTX/CUDA quando disponível e cai para CPU quando necessário; Edge TTS requer acesso à internet.
- Nenhuma API paga adicional é iniciada automaticamente.

Interface web local:

```powershell
cd D:\nucleo-worktrees\UI-001
.\Iniciar-Jarvis.bat
```

O script compila `ui/dist` quando necessário, inicia somente em `127.0.0.1:4318` e abre o navegador. Para o aplicativo Electron independente:

```powershell
cd D:\nucleo-worktrees\UI-001\ui
npm install
npm run desktop
```

O Electron mantém `contextIsolation`, `sandbox`, `nodeIntegration: false`, bloqueio de janelas externas e permissão de áudio somente para a origem local. O backend iniciado pelo Electron usa uma porta local efêmera.

### Instalador Windows

Gerar a distribuição a partir do código-fonte:

```powershell
cd D:\nucleo-worktrees\UI-001\ui
npm install
npm run dist
```

O resultado é `D:\nucleo-worktrees\UI-001\release\MELO-ONE-Setup-0.1.3-alpha.3.exe`, com atalho no Menu
Iniciar e na área de trabalho, opção de diretório de instalação e desinstalador. O banco, as
configurações, a memória, as missões e a chave protegida ficam no diretório de dados do usuário do
Electron, fora da instalação; a desinstalação não apaga esses dados.

PRODUCT-004, HOTFIX-001 e EV-04 foram validados em instalação limpa: inicialização, onboarding até a configuração de
Agnes, health check, descoberta dos executores instalados, reinício com o banco preservado e
desinstalação com dados do usuário preservados. A build validada foi x64, Electron 45.6.1,
backend PyInstaller 6.20.0. Os instaladores 0.1.0 e 0.1.1 permanecem preservados; o hash do
0.1.2 permanece preservado como instalador e backup de rollback; o hash do 0.1.3-alpha.3 é informado junto do instalador gerado para esta release.

O instalador não copia credenciais, histórico, projetos, tokens ou `data` do ambiente de
desenvolvimento. OpenCode não é copiado: se já estiver instalado, o MELO ONE o descobre pelo
`PATH`; em um computador limpo, é necessário instalar e autenticar um executor por seu mecanismo
oficial. Faster-Whisper e Edge TTS permanecem no backend; o primeiro modelo de reconhecimento pode
ser baixado sob demanda, e a conversa textual continua disponível quando voz ou rede estiverem
indisponíveis. A build não possui certificado de assinatura digital nesta máquina.

Os avisos dos componentes distribuídos estão em [`packaging/THIRD-PARTY-NOTICES.txt`](packaging/THIRD-PARTY-NOTICES.txt).

## Inteligência, memória e voz

- Perfil cognitivo ativo verificado: **Agnes / `agnes-3.0-flash`**, compatível com a API OpenAI; a configuração fica em `data/provider_profiles.json`.
- Ollama e `qwen3:8b` permanecem preservados como perfil disponível, mas não são usados silenciosamente como fallback.
- Chaves são protegidas no backend e não aparecem no histórico, logs, navegador ou resposta pública.
- Personalidade, memória conversacional e fatos pessoais revisáveis ficam no SQLite local.
- Reconhecimento: Faster-Whisper local, idioma `pt`, modelo `large-v3-turbo`/`turbo`, VAD e validação de áudio; CUDA é detectada automaticamente.
- Síntese: Microsoft Edge TTS, com vozes PT-BR incluindo `pt-BR-AntonioNeural` quando disponível.
- A interface separa Inteligência, Personalidade, Memória, Voz e Executores; cada área é exibida isoladamente.

## Mission Broker, avaliação e aprendizado

Cada missão recebe um workspace em `runs/<mission_id>/workspace` e registra executor, versão, provedor, modelo, sessão nativa, eventos, duração, retorno, artefatos e intervenção humana. O resultado também contém telemetria normalizada: tokens quando o recurso os informa, ferramentas/recursos utilizados, tentativas, correções, qualidade e custo informado, estimado ou desconhecido. O custo desconhecido nunca é tratado como zero; não há tarifa inventada. As chamadas cognitivas do provedor são persistidas na mesma SQLite e associadas à missão quando a conversa delega trabalho.

Antes de delegar, Agnes registra uma pré-análise proporcional à complexidade: finalidade, critérios verificáveis, recursos, conhecimento, riscos e justificativa da seleção. O executor recebe essa pré-análise junto do pedido.

Após uma falha de execução ou reprovação, Agnes diagnostica a causa provável — executor, modelo, conhecimento, ferramenta, acesso, dependência, permissão, comunicação ou limitação técnica — e orienta uma correção, alternativa autorizada, uso de recurso existente, troca entre Codex/OpenCode/Claude Code ou comunicação explícita do impedimento. A mesma estratégia não é repetida indefinidamente; o limite permanece em três ciclos. Recursos novos que exigem instalação, download, credenciais ou custo ficam bloqueados até autorização do proprietário.

Agnes recebe o histórico de duração, qualidade, tentativas, correções, consumo e custo conhecido dos executores. Esses indicadores orientam a adequação da seleção, sem transformar o broker em um ranking rígido de menor preço.

Há evidência histórica de uma missão aprovada pelo Cline. A validação atual da ARQUITETURA-003
foi executada explicitamente com Agnes / `agnes-3.0-flash` e percorreu execução, artefato,
resposta e avaliação persistida; o timeout histórico de `session.create` permanece registrado,
mas não representa o estado atual após a correção declarada pelo proprietário.

Somente uma entrega `APPROVED` pode ser incorporada ao aprendizado permanente em `data/learned_knowledge/`. Agnes seleciona os artefatos reutilizáveis e pode marcar conhecimento anterior ativo para substituição, preservando a fonte e as limitações declaradas.

## Executores consolidados

| Executor | Versão | Provedor / modelo observado | Comunicação e recursos | Resultado real | Seleção automática |
|---|---:|---|---|---|---|
| Codex | 0.175.0 | configuração nativa | CLI não interativa, ferramentas e Skills nativas | operacional; prova pós-correção aprovada | Sim |
| OpenCode | 2.4.3 | configuração nativa | ACP, plugins, Skills e MCP nativos | operacional, prova real anterior aprovada | Sim |
| Claude Code | 2.1.341 | autenticação nativa Claude Code | `--print`, `stream-json`, retomada e recursos nativos | operacional; prova anterior aprovada, fingerprint atual pendente | Sim |
| Cline | 3.0.76 | Agnes / `agnes-3.0-flash` | CLI JSON, autoaprovação nativa, ferramentas/plugins/Skills/MCP | operacional; prova ARQUITETURA-003 aprovada | Sim |
| Goose | 1.61.1 | `custom_agnes` / `agnes-3.0-flash` | CLI `stream-json`, extensões e ferramentas nativas | prova real aprovada após correções | Não |
| Hermes | 0.23.6 | Agnes / `agnes-3.0-flash` | bridge programático e ferramentas nativas | preservado, fora do conjunto homologado | Não; excluído |

Codex, OpenCode, Claude Code e Cline permanecem candidatos automáticos, sujeitos às regras
existentes de configuração, operação, habilitação, autorização e missão aprovada. Goose permanece
operacional manual em `custom_agnes`; Hermes fica fora do conjunto operacional homologado. O padrão
quando Agnes não pode justificar uma escolha continua sendo Codex.

Na tela **Configurações → Executores** é possível ver instalação, caminho do executável/runtime, versão, provedor, modelo e autenticação informada pelo adaptador; salvar o caminho local, testar, habilitar/desabilitar e permitir/impedir seleção automática. O caminho é validado como arquivo existente ou comando no `PATH` e é salvo no SQLite; credenciais não são copiadas entre executores.

As provas da ARQUITETURA-003 estão persistidas em `data/e2e_missions.db`: Cline e Goose foram
executados com Agnes real, e Codex foi executado após a correção de terminal, todos com artefato,
resposta e avaliação Agnes aprovados no fluxo final. O timeout do hub do Cline em 09/12/2026 é
mantido como histórico, não como estado atual. O identificador histórico `EXECUTORS-001` não foi
localizado nos registros disponíveis: seu estado é **NOT_TRACKED**, sem resultados, evidências ou
missão retrospectiva inventados.

## Cancelamento, recuperação e rastreabilidade

O caminho produtivo canônico permanece **Electron/React → Web API → CognitiveAssistant/Agnes → MissionBroker → native CLI executors**. `MissionStore`, `ExecutorCoordinator` e `GovernanceKernel` continuam preservados como caminho experimental/legado e não são promovidos automaticamente.

O cancelamento usa os mecanismos nativos do executor registrado. `CANCEL_REQUESTED` significa que o pedido foi persistido e encaminhado; `CANCELLED` só é gravado após confirmação de que o runtime próprio terminou. Cancelamentos repetidos são idempotentes, impedem novo despacho, correção, aprovação, autorização ou aprendizado e preservam eventos, artefatos e identidade da missão. Se o broker reiniciar com uma execução ativa sem estado nativo confirmado, a missão passa a `RECOVERY_REQUIRED`; não há retry silencioso. A recuperação exige estratégia explícita: retomada de sessão nativa para OpenCode, Claude Code, Cline ou Goose quando a sessão existir, ou nova tentativa confirmada quando não houver retomada comprovada.

O Codex mantém um teto finito de 7.200 segundos, mas não é interrompido por esse teto enquanto a execução permanece ativa dentro do prazo. Cada evento nativo atualiza `last_activity_at`; após 600 segundos sem evento a missão é sinalizada como `WAITING`, e após 1.800 segundos sem atividade é encerrada como `STALLED`. O estado `activity_state`, a última atividade, timestamps individuais dos eventos e provider/model/version observados são expostos pela API e pelo stream existente. O encerramento do Codex usa somente a árvore do PID registrado pela missão.

O inventário de artefatos continua sendo o mecanismo único de acesso ao workspace autorizado. Metadados existentes de publicação, revisão e renderização (`publish_log`, `final_review` e `render_report`) identificam a entrega principal; a interface apresenta somente essa entrega no painel de saída, usa o player nativo para vídeo/áudio/imagem/documento compatível e oferece exportação com nome e destino escolhidos pelo sistema do navegador. Intermediários e evidências permanecem no painel de detalhes técnicos. Sem declaração explícita, nenhum arquivo é promovido por extensão ou tamanho.

Esses estados, a classificação atual dos executores, o caminho canônico, as limitações reais e a ausência rastreável de `EXECUTORS-001` ficam registrados no mecanismo de estado existente e expostos pela API local de saúde/rastreabilidade.

## MCP e integração remota

O endpoint local é `POST http://127.0.0.1:4318/mcp`. Ele expõe as ferramentas `jarvis_chat`, `jarvis_list_missions`, `jarvis_get_mission`, `jarvis_get_mission_events`, `jarvis_list_artifacts` e `jarvis_read_artifact`. A consulta de eventos também está disponível pela API local em `/api/missions/<id>/events` e foi validada junto com o inventário de artefatos.

O Ferreira Remote MCP é uma integração opcional da instalação do proprietário. Quando configurado, ele pode transportar essas ferramentas por seu mecanismo autenticado existente; a porta 4318 não é exposta diretamente à internet, não há túnel adicional e o produto MELO ONE não depende desse conector.

## Escopo autorizado e proteção

O trabalho normal fica no projeto `D:\nucleo-worktrees\UI-001` e no catálogo profissional `D:\especialidades`. Os executores recebem o workspace da missão e instruções para não acessar credenciais, efeitos externos não autorizados, `D:\Romel` ou `D:\Romel-Arquivo`. Plugins e extensões nativos continuam sendo código confiável do ambiente do proprietário; a integração não promete sandbox contra um plugin malicioso.

## Identidade do produto

**MELO ONE** é o nome do produto e da arquitetura comercial. **Jarvis** continua sendo a identidade conversacional e o nome histórico dos endpoints/compatibilidade da UI-001; essa distinção evita quebrar memória, MCP e integrações existentes sem apresentar “Jarvis” como um executor. O cabeçalho separa o modelo cognitivo efetivamente usado do executor responsável pela missão.

## Estado real e próximos limites

Comprovado: conversação Agnes, memória, voz local/Edge TTS, avaliação, correção, aprendizado aprovado,
telemetria, autorizações, persistência e provas reais pela interface de Codex, OpenCode, Claude Code,
Cline e Goose. Codex agora exige `turn.completed`, distingue atividade de inatividade dentro de um teto
finito e preserva a causa de falhas de comunicação; a suíte local e a build da interface foram reexecutadas
para a release.

Experimental ou limitado: Hermes permanece fora do conjunto operacional homologado; Goose deve ser
usado manualmente após a prova Agnes; custos não informados pelos provedores permanecem desconhecidos.
O fingerprint atual do Claude Code mudou desde sua última validação, portanto a validação específica
da versão atual permanece pendente sem evidência de regressão. Execuções externas criadas fora do
`MissionBroker` não são importadas retroativamente e não contam como missões registradas.

Aquisição controlada: o mecanismo mínimo foi integrado ao Mission Broker e à mesma SQLite, sem transportar o `GovernanceKernel` antigo. Uma solicitação registra recurso, motivo, origem HTTPS, licença, custo, permissões, efeitos, operação e comandos previstos; a autorização fica vinculada ao fingerprint dessa operação. O estado `WAITING_AUTHORIZATION` bloqueia a missão até decisão explícita. Aprovar retoma o mesmo executor com o escopo autorizado; recusar encerra a tentativa sem instalar. O broker não executa comandos arbitrários nem altera permissões globais.

Ainda pendente: uma prova de aquisição real de recurso ausente. Não há recurso legítimo ausente que precise ser instalado nesta validação sem criar uma missão artificial; a primeira instalação real deverá surgir de uma necessidade profissional, com autorização específica do proprietário. O OpenCode não é empacotado nesta etapa.

## EV-04 — Acompanhamento Operacional Integrado

EV-04 adiciona acompanhamento persistente de missão pela conversa e pela interface Electron:

- executor, missão, atividade, eventos, progresso e estado atual;
- intervenção conversacional durante a execução;
- anexos, artefatos, referências e SHA-256;
- recuperação da conversa, rascunhos e entregas após reiniciar;
- consulta de executores separada da camada cognitiva.

A homologação controlada no Electron foi aprovada com condicionantes. A evidência detalhada está em [`RELATORIO_EV04.md`](RELATORIO_EV04.md). A missão operacional curta usada na validação ficou restrita ao workspace da missão; nenhum motor audiovisual ou projeto original foi executado.

## Verificação local

```powershell
cd D:\nucleo-worktrees\UI-001
python -m compileall control_os tests
python -m unittest discover -s tests -v
cd ui
npm run build
npm run package:backend
npm run dist
```

Nesta cópia de preservação, dados de execução (`data/`, `runs/`), builds, instaladores e dependências locais são ignorados pelo Git. O instalador é distribuído como ativo da Release, não como arquivo rastreado no repositório. Não inclua chaves, tokens, arquivos de configuração privados ou conteúdo de `D:\Romel`/`D:\Romel-Arquivo` em documentação, commits ou artefatos compartilhados.
