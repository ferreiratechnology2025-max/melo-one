# Arquitetura atual do MELO ONE

## Fluxo

```text
Electron / interface web local
        ↓
Backend Python local (127.0.0.1)
        ↓
Camada cognitiva configurável (Agnes ou provedor compatível)
        ↓
Mission Broker
        ↓
Executores nativos: Codex · OpenCode · Claude Code · Cline · Goose · Hermes
        ↓
eventos, artefatos, avaliação e entrega
```

O MELO ONE compreende a intenção, conversa diretamente quando não há missão,
prepara o contexto, seleciona um executor elegível, acompanha a execução,
avalia a entrega e apresenta o resultado. Cada executor mantém sua própria
LLM, autenticação, ferramentas, Skills, plugins, MCP, memória e permissões.

## Estado e privacidade

O backend usa SQLite para missões, conversas, memória, configurações,
telemetria e aprendizado aprovado. No Electron, esses dados ficam no diretório
de dados do usuário, fora da instalação, e não são versionados neste projeto.

Credenciais são gravadas pelo backend protegido e não são incluídas em logs,
histórico, navegador, commits ou instaladores. `data/`, `runs/`, builds,
instaladores e dependências locais são excluídos pelo `.gitignore`.

## Fronteiras de execução

- Agnes propõe interpretação, seleção, avaliação e recuperação; o broker
  registra e controla o ciclo da missão.
- O executor relata eventos e artefatos; a declaração de sucesso não aprova a
  entrega por si só.
- O botão de teste separa detecção, configuração, autenticação e validação
  operacional. A validação executa uma prova curta pelo adaptador e Mission
  Broker, exige artefato e resposta verificáveis, persiste o fingerprint da
  configuração testada e não incorpora a prova ao aprendizado.
- Correções permanecem limitadas a ciclos controlados e não há fallback
  silencioso entre provedores.
- Ferramentas, plugins e Skills são os mecanismos nativos do executor; o
  MELO ONE não duplica seus runtimes.
- Aquisições que exigem instalação, credenciais, download ou custo aguardam
  autorização explícita.
- `D:\Romel` e `D:\Romel-Arquivo` ficam fora do escopo autorizado.

## Interface e distribuição

O Electron aplica `contextIsolation`, sandbox, `nodeIntegration: false`,
bloqueio de janelas externas e permissões de áudio apenas para a origem local.
O instalador Windows x64 inclui o backend empacotado e a interface, mas não
inclui credenciais, histórico, executores externos ou modelos de IA. OpenCode
e os demais CLIs são descobertos quando instalados pelo proprietário.

Faster-Whisper e Microsoft Edge TTS permanecem recursos opcionais da voz;
conversa textual continua disponível quando voz ou rede não estiverem
disponíveis.

O processo instalado não depende de Python, Node.js, `D:\especialidades`, `D:`
ou do Ferreira Remote MCP. Esses recursos só podem ser usados no desenvolvimento
ou como integrações opcionais; o backend e a interface são distribuídos no
instalador, e os dados do usuário ficam fora dele.

O Ferreira Remote MCP é uma integração opcional da instalação do proprietário.
O produto não depende de túnel público nem expõe a porta local diretamente à
internet.
