# MELO ONE — núcleo cognitivo operacional

MELO ONE é um assistente local que compreende a intenção do proprietário, conversa com Agnes, preserva memória e delega trabalho aos executores CLI que já existem no computador. O diferencial não é reimplementar esses agentes: é coordená-los, acompanhar evidências, avaliar a entrega e devolver somente um resultado verificável.

O ciclo operacional é:

`SOLICITAÇÃO → INTERPRETAÇÃO → CONVERSA OU DELEGAÇÃO → EXECUÇÃO NATIVA → AVALIAÇÃO → CORREÇÃO → ENTREGA`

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
O backend Python empacotado e a interface Electron são distribuídos pelo `MELO-ONE-Setup-0.1.1.exe`; a inteligência,
credenciais e executores continuam sendo configurados no primeiro uso.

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

O resultado é `D:\nucleo-worktrees\UI-001\release\MELO-ONE-Setup-0.1.1.exe`, com atalho no Menu
Iniciar e na área de trabalho, opção de diretório de instalação e desinstalador. O banco, as
configurações, a memória, as missões e a chave protegida ficam no diretório de dados do usuário do
Electron, fora da instalação; a desinstalação não apaga esses dados.

PRODUCT-004 e HOTFIX-001 foram validados em instalação limpa: inicialização, onboarding até a configuração de
Agnes, health check, descoberta dos executores instalados, reinício com o banco preservado e
desinstalação com dados do usuário preservados. A build validada foi x64, Electron 45.6.1,
backend PyInstaller 6.20.0. O instalador 0.1.0-alpha e seu hash anterior são preservados; o
hash do 0.1.1-alpha é informado junto do instalador gerado para esta release.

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

Há evidência histórica de uma missão aprovada pelo Cline, mas a revalidação do HOTFIX-001 pela
interface encontrou indisponibilidade externa no hub nativo: `session.create` excede o timeout de
30 segundos. A causa e a orientação ficam visíveis no cartão; nenhuma resposta `--version` conta
como prova operacional.

Somente uma entrega `APPROVED` pode ser incorporada ao aprendizado permanente em `data/learned_knowledge/`. Agnes seleciona os artefatos reutilizáveis e pode marcar conhecimento anterior ativo para substituição, preservando a fonte e as limitações declaradas.

## Executores consolidados

| Executor | Versão | Provedor / modelo observado | Comunicação e recursos | Resultado real | Seleção automática |
|---|---:|---|---|---|---|
| Codex | 0.174.0 | configuração nativa | CLI não interativa, ferramentas e Skills nativas | operacional; padrão histórico do broker | Sim |
| OpenCode | 2.4.3 | configuração nativa | ACP, plugins, Skills e MCP nativos | operacional, prova real anterior aprovada | Sim |
| Claude Code | 2.1.332 | autenticação nativa Claude Code | `--print`, `stream-json`, retomada e recursos nativos | operacional, prova real com revisão aprovada | Sim |
| Cline | 3.0.73 | Agnes / `agnes-3.0-flash` | CLI JSON, autoaprovação nativa, ferramentas/plugins/Skills/MCP | revalidação falhou: timeout do hub nativo | Não enquanto não houver nova prova |
| Goose | 1.61.1 | `custom_agnes` / `agnes-3.0-flash` | CLI `stream-json`, extensões e ferramentas nativas | prova real aprovada após correções | Não |
| Hermes | 0.23.6 | Agnes / `agnes-3.0-flash` | bridge programático e ferramentas nativas | prova moderada aprovada após correção | Não; experimental |

Codex, OpenCode e Claude Code permanecem candidatos automáticos. Cline permanece fora do catálogo
elegível enquanto a prova funcional não for aprovada; quando voltar a responder, a regra existente
continua exigindo configuração, operação, habilitação, autorização e missão concluída/aprovada.
Goose e Hermes permanecem fora da seleção automática. O padrão quando Agnes não pode justificar uma
escolha continua sendo Codex.

Na tela **Configurações → Executores** é possível ver instalação, caminho do executável/runtime, versão, provedor, modelo e autenticação informada pelo adaptador; salvar o caminho local, testar, habilitar/desabilitar e permitir/impedir seleção automática. O caminho é validado como arquivo existente ou comando no `PATH` e é salvo no SQLite; credenciais não são copiadas entre executores.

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
Goose e Hermes. Cline está detectado/configurado, mas a prova atual falhou no hub nativo e por isso
não é declarado operacional. A suíte local e a build da interface são reexecutadas para a release.

Experimental ou limitado: o hub nativo do Cline responde a comandos leves, mas excede 30 segundos ao
criar uma sessão nesta máquina; `cline doctor fix` não encontrou nem encerrou processos/locks stale e
não resolveu o timeout. Hermes funciona em provas curta/moderada, mas não demonstrou administração
confiável de missões longas; Goose só deve ser usado manualmente após a prova Agnes; custos não
informados pelos provedores permanecem desconhecidos. Execuções externas criadas fora do
`MissionBroker` não são importadas retroativamente e não contam como missões registradas.

Aquisição controlada: o mecanismo mínimo foi integrado ao Mission Broker e à mesma SQLite, sem transportar o `GovernanceKernel` antigo. Uma solicitação registra recurso, motivo, origem HTTPS, licença, custo, permissões, efeitos, operação e comandos previstos; a autorização fica vinculada ao fingerprint dessa operação. O estado `WAITING_AUTHORIZATION` bloqueia a missão até decisão explícita. Aprovar retoma o mesmo executor com o escopo autorizado; recusar encerra a tentativa sem instalar. O broker não executa comandos arbitrários nem altera permissões globais.

Ainda pendente: uma prova de aquisição real de recurso ausente. Não há recurso legítimo ausente que precise ser instalado nesta validação sem criar uma missão artificial; a primeira instalação real deverá surgir de uma necessidade profissional, com autorização específica do proprietário. O OpenCode não é empacotado nesta etapa.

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

Nesta cópia de preservação, dados de execução (`data/`, `runs/`), builds, instaladores e dependências locais são ignorados pelo Git. O instalador é anexado somente à pré-release privada. Não inclua chaves, tokens, arquivos de configuração privados ou conteúdo de `D:\Romel`/`D:\Romel-Arquivo` em documentação, commits ou artefatos compartilhados.
