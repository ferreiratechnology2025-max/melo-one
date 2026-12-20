import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type KeyboardEvent as ReactKeyboardEvent,
  type PointerEvent as ReactPointerEvent,
  type ReactNode,
} from "react";
import {
  AssistantRuntimeProvider,
  ComposerPrimitive,
  MessagePrimitive,
  ThreadPrimitive,
  useAui,
  useAuiState,
  useExternalStoreRuntime,
  type AppendMessage,
  type AttachmentAdapter,
  type ThreadMessageLike,
} from "@assistant-ui/react";
import {
  Archive,
  BookOpen,
  Check,
  ChevronRight,
  CircleHelp,
  Copy,
  Clock3,
  Code2,
  Download,
  FileBox,
  FolderOpen,
  History,
  Inbox,
  LayoutGrid,
  ListChecks,
  Mic,
  MicOff,
  Moon,
  Paperclip,
  PanelRight,
  PanelLeftClose,
  PanelLeftOpen,
  Plus,
  Radio,
  RefreshCw,
  Send,
  Settings2,
  ShieldCheck,
  Square,
  Sparkles,
  Sun,
  Type,
  Trash2,
  Volume2,
  VolumeX,
  Zap,
  MoreHorizontal,
} from "lucide-react";
import { api, artifactUrl, type Artifact, type CapabilityRecord, type CapabilityRequest, type CognitiveConfig, type CognitiveMemory, type CognitiveMessage, type CognitiveReply, type EventRecord, type ExecutorConfig, type ExecutorInfo, type ExecutorValidation, type LearnedKnowledge, type Mission, type VoiceConfig } from "./api";
import packageJson from "../package.json";

type View = "mission" | "specialties" | "decisions" | "knowledge" | "settings";
type SettingsArea = "appearance" | "intelligence" | "personality" | "memory" | "voice" | "executors";
type Theme = "dark" | "light";

const APP_VERSION = packageJson.version;

const INITIAL_GREETING: ThreadMessageLike[] = [
  {
    id: "jarvis-welcome",
    role: "assistant",
    content: "Estou pronto para conversar, entender o que você quer alcançar e transformar pedidos concretos em resultados. Quando fizer sentido, aciono o especialista adequado e acompanho a entrega.",
    createdAt: new Date(),
  },
];

const statusLabels: Record<string, string> = {
  QUEUED: "Na fila",
  RUNNING: "Em execução",
  EVALUATING: "Avaliando",
  CORRECTING: "Aperfeiçoando",
  WAITING_AUTHORIZATION: "Aguardando autorização",
  CANCEL_REQUESTED: "Cancelamento solicitado",
  CANCELLED: "Cancelada",
  RECOVERY_REQUIRED: "Recuperação necessária",
  COMPLETED: "Entregue",
  FAILED: "Falhou",
  NOT_APPROVED: "Não aprovado",
};

function statusLabel(status: string): string {
  return statusLabels[status] ?? status;
}

type JarvisTone = "idle" | "active" | "waiting" | "complete" | "blocked";

function jarvisTone(mission: Mission | null): JarvisTone {
  if (!mission) return "idle";
  if (producedDelivery(mission)) return "complete";
  if (["FAILED", "RECOVERY_REQUIRED", "CANCELLED"].includes(mission.status)) return "blocked";
  if (mission.status === "WAITING_AUTHORIZATION") return "waiting";
  if (["QUEUED", "RUNNING", "EVALUATING", "CORRECTING", "CANCEL_REQUESTED"].includes(mission.status)) return "active";
  return "idle";
}

function jarvisToneLabel(tone: JarvisTone): string {
  return tone === "active" ? "em execução" : tone === "waiting" ? "aguardando decisão" : tone === "complete" ? "entrega concluída" : tone === "blocked" ? "impedimento identificado" : "pronto";
}

function JarvisPresence({ mission, compact = false }: { mission: Mission | null; compact?: boolean }) {
  const tone = jarvisTone(mission);
  return <span className={`jarvis-presence jarvis-${tone} ${compact ? "jarvis-presence-compact" : ""}`} role="img" aria-label={`Jarvis: ${jarvisToneLabel(tone)}`}><span className="jarvis-core">J</span><span className="jarvis-aura" aria-hidden="true" /></span>;
}

function formatTime(value: string | null): string {
  if (!value) return "—";
  return new Intl.DateTimeFormat("pt-BR", { hour: "2-digit", minute: "2-digit" }).format(new Date(value));
}

function formatEventTime(value: string | null | undefined): string {
  if (!value) return "—";
  return new Intl.DateTimeFormat("pt-BR", { hour: "2-digit", minute: "2-digit", second: "2-digit" }).format(new Date(value));
}

function formatDuration(mission: Mission | null): string {
  if (!mission?.started_at) return "Aguardando início";
  const end = mission.ended_at ? new Date(mission.ended_at).getTime() : Date.now();
  const seconds = Math.max(0, Math.round((end - new Date(mission.started_at).getTime()) / 1000));
  if (seconds < 60) return `${seconds}s decorridos`;
  return `${Math.floor(seconds / 60)}min ${seconds % 60}s decorridos`;
}

function executorLabel(executor: string | null | undefined): string {
  return executor === "opencode" ? "OpenCode" : executor === "claude_code" ? "Claude Code" : executor === "goose" ? "Goose" : executor === "hermes" ? "Hermes" : executor === "codex" ? "Codex" : executor ?? "—";
}

function activityLabel(mission: Mission | null): string {
  if (!mission) return "—";
  if (!mission.activity_state) return executionCompleted(mission) ? "Finalizada" : "—";
  return mission.activity_state === "ACTIVE" ? "Ativa" : mission.activity_state === "WAITING" ? "Aguardando evento" : mission.activity_state === "STALLED" ? "Impedida" : mission.activity_state === "FINISHED" ? "Finalizada" : mission.activity_state === "QUEUED" ? "Aguardando despacho" : mission.activity_state;
}

function executionCompleted(mission: Mission | null): boolean {
  if (!mission) return false;
  return mission.result?.status === "COMPLETED" || (
    mission.activity_state === "FINISHED" &&
    mission.return_code === 0 &&
    Boolean(mission.final_message)
  );
}

function rejectedAfterExecution(mission: Mission | null): boolean {
  return Boolean(mission && mission.quality_status === "REJECTED" && executionCompleted(mission));
}

function producedDelivery(mission: Mission | null): boolean {
  return Boolean(mission && (mission.status === "COMPLETED" || executionCompleted(mission)));
}

function nativeIdentity(mission: Mission | null): string {
  if (!mission) return "—";
  const values = [mission.native_provider, mission.native_model, mission.native_version].filter(Boolean);
  return values.length ? values.join(" · ") : "não informada";
}

function formatBytes(size: number): string {
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${Math.max(1, Math.round(size / 1024))} KB`;
  return `${(size / (1024 * 1024)).toFixed(size >= 10 * 1024 * 1024 ? 0 : 1)} MB`;
}

function formatArtifactDuration(value: unknown): string | null {
  if (typeof value !== "number" || !Number.isFinite(value)) return null;
  return `${value.toFixed(value % 1 === 0 ? 0 : 1)} s`;
}

function artifactFacts(artifact: Artifact): string[] {
  const metadata = artifact.metadata ?? {};
  const facts = [artifact.mime, formatBytes(artifact.size)];
  if (artifact.sha256) facts.push(`SHA-256 ${artifact.sha256}`);
  if (metadata.resolution) facts.push(String(metadata.resolution));
  const duration = formatArtifactDuration(metadata.duration_seconds);
  if (duration) facts.push(duration);
  if (metadata.codec) facts.push(`vídeo ${metadata.codec}`);
  if (metadata.audio_codec) facts.push(`áudio ${metadata.audio_codec}`);
  if (metadata.fps) facts.push(`${metadata.fps} fps`);
  return facts;
}

function CopyArtifactPath({ path }: { path: string }) {
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(path);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1600);
    } catch {
      setCopied(false);
    }
  };
  return <button className="details-button artifact-copy-path" onClick={() => void copy()} title="Copiar caminho do arquivo" aria-label="Copiar caminho do arquivo"><Copy size={14} aria-hidden="true" />{copied ? "Copiado" : "Copiar caminho"}</button>;
}

function artifactName(artifact: Artifact): string {
  return artifact.download_name ?? artifact.path.split("/").pop() ?? "artefato";
}

async function exportArtifact(missionId: string, artifact: Artifact): Promise<void> {
  const response = await fetch(artifactUrl(missionId, artifact.path));
  if (!response.ok) throw new Error("não foi possível ler o artefato no workspace autorizado");
  const blob = await response.blob();
  const suggestedName = artifactName(artifact);
  if (window.meloDesktop) {
    const result = await window.meloDesktop.saveFile({
      suggestedName,
      mime: artifact.mime,
      bytes: new Uint8Array(await blob.arrayBuffer()),
    });
    if (result.canceled) throw new DOMException("exportação cancelada", "AbortError");
    return;
  }
  const savePicker = (window as Window & {
    showSaveFilePicker?: (options?: {
      suggestedName?: string;
      types?: Array<{ description: string; accept: Record<string, string[]> }>;
    }) => Promise<{ createWritable: () => Promise<{ write: (value: Blob) => Promise<void>; close: () => Promise<void> }> }>;
  }).showSaveFilePicker;
  if (savePicker) {
    const handle = await savePicker({
      suggestedName,
      types: [{ description: artifact.mime, accept: { [artifact.mime]: [`.${suggestedName.split(".").pop() ?? "bin"}`] } }],
    });
    const writable = await handle.createWritable();
    await writable.write(blob);
    await writable.close();
    return;
  }
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = suggestedName;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

function missionSummary(mission: Mission): string {
  if (rejectedAfterExecution(mission)) return `O ${executorLabel(mission.executor)} concluiu a execução e os arquivos foram preservados. A avaliação de qualidade não aprovou a entrega${mission.quality_reason ? `: ${mission.quality_reason}` : ". Ela pode ser reavaliada sem repetir a produção."}`;
  if (mission.quality_status === "REJECTED") return `Entrega não aprovada${mission.quality_reason ? `: ${mission.quality_reason}` : ". Correção necessária antes da entrega."}`;
  if (mission.status === "COMPLETED") return "Entrega concluída. Os artefatos produzidos estão disponíveis ao lado.";
  if (mission.status === "EVALUATING") return "A entrega está sendo avaliada com evidências reais.";
  if (mission.status === "CORRECTING") return "A entrega está sendo aperfeiçoada com base na avaliação.";
  if (mission.status === "WAITING_AUTHORIZATION") return "Identifiquei um recurso necessário. A missão aguarda sua autorização explícita antes de qualquer aquisição.";
  if (mission.status === "CANCEL_REQUESTED") return "O cancelamento foi solicitado e o broker aguarda a confirmação do executor nativo.";
  if (mission.status === "CANCELLED") return "Missão cancelada. Artefatos e eventos já registrados foram preservados.";
  if (mission.status === "RECOVERY_REQUIRED") return "A execução foi interrompida sem estado nativo confirmado. Escolha uma retomada ou nova tentativa explícita.";
  if (mission.status === "FAILED") return `A execução terminou com falha${mission.error ? `: ${mission.error}` : ". Consulte os detalhes técnicos."}`;
  if (mission.status === "RUNNING") {
    const lastActivity = mission.last_activity_at ? ` Última atividade registrada às ${formatEventTime(mission.last_activity_at)}.` : "";
    if (mission.activity_state === "WAITING") return `O ${executorLabel(mission.executor)} não emitiu evento nativo recentemente; a execução continua dentro do limite de inatividade.${lastActivity}`;
    if (mission.activity_state === "STALLED") return `A execução do ${executorLabel(mission.executor)} está impedida por ausência prolongada de atividade.${lastActivity}`;
    return `O ${executorLabel(mission.executor)} está ativo. O estado real será atualizado nesta conversa.${lastActivity}`;
  }
  return "Pedido recebido. O executor local será iniciado em seguida.";
}

function missionTitle(mission: Mission | null): string {
  if (!mission) return "Como posso ajudar?";
  if (rejectedAfterExecution(mission)) return "Entrega produzida · revisão necessária";
  if (mission.status === "COMPLETED") return "Entrega concluída";
  if (mission.quality_status === "REJECTED") return "Entrega em aperfeiçoamento";
  if (mission.status === "WAITING_AUTHORIZATION") return "Aguardando autorização";
  if (mission.status === "CANCEL_REQUESTED") return "Cancelamento em confirmação";
  if (mission.status === "CANCELLED") return "Missão cancelada";
  if (mission.status === "RECOVERY_REQUIRED") return "Recuperação necessária";
  if (mission.status === "FAILED") return "Impedimento identificado";
  return "Pedido em andamento";
}

function conversationLabel(mission: Mission | null): string {
  if (!mission) return "Conversa pronta";
  if (rejectedAfterExecution(mission)) return "Revisão de qualidade necessária";
  if (mission.status === "COMPLETED") return "Entrega concluída";
  if (mission.quality_status === "REJECTED") return "Correção necessária";
  if (mission.status === "WAITING_AUTHORIZATION") return "Aguardando autorização";
  if (mission.status === "CANCEL_REQUESTED") return "Cancelamento solicitado";
  if (mission.status === "CANCELLED") return "Missão cancelada";
  if (mission.status === "RECOVERY_REQUIRED") return "Recuperação necessária";
  return "Acompanhamento ao vivo";
}

function messagesForConversation(messages: CognitiveMessage[]): ThreadMessageLike[] {
  return messages.map((message) => ({
    id: `conversation-${message.message_id}`,
    role: message.role,
    content: message.content,
    createdAt: new Date(message.created_at),
  }));
}

function cognitiveMessageSignature(messages: CognitiveMessage[]): string {
  return messages.map((message) => `${message.message_id}:${message.role}:${message.content}`).join("\u001f");
}

function conversationMissionId(messages: CognitiveMessage[]): string | null {
  return [...messages].reverse().find((message) => message.mission_id)?.mission_id ?? null;
}

function makeId(prefix: string): string {
  return `${prefix}-${crypto.randomUUID?.() ?? Date.now()}`;
}

function readFileAsDataUrl(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(reader.error ?? new Error("não foi possível ler o anexo"));
    reader.readAsDataURL(file);
  });
}

type VoiceStatus = "idle" | "listening" | "processing" | "speaking" | "error";
type CaptureSession = {
  recorder: MediaRecorder;
  stream: MediaStream;
  chunks: Blob[];
  timeout: number;
};

type VoiceController = {
  status: VoiceStatus;
  error: string | null;
  pendingTranscript: string | null;
  voiceMode: boolean;
  available: boolean;
  supported: boolean;
  continuous: boolean;
  setVoiceMode: (enabled: boolean) => void;
  startListening: (onTranscript: (text: string) => void) => void;
  stopListening: () => void;
  updateTranscript: (text: string) => void;
  confirmTranscript: () => void;
  discardTranscript: () => void;
  stopSpeaking: () => void;
  speak: (text: string, settings?: Pick<VoiceConfig, "selected_voice" | "rate" | "volume">, resumeContinuous?: boolean) => Promise<boolean>;
  speakReply: (text: string) => void;
  reset: () => void;
};

function useJarvisVoice(config: VoiceConfig | null): VoiceController {
  const [status, setStatus] = useState<VoiceStatus>("idle");
  const [error, setError] = useState<string | null>(null);
  const [pendingTranscript, setPendingTranscript] = useState<string | null>(null);
  const [voiceMode, setVoiceModeState] = useState(config?.auto_speak ?? false);
  const configRef = useRef(config);
  const voiceModeRef = useRef(voiceMode);
  const speakNextRef = useRef(false);
  const sessionRef = useRef<CaptureSession | null>(null);
  const captureIdRef = useRef(0);
  const transcriptHandlerRef = useRef<((text: string) => void) | null>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const objectUrlRef = useRef<string | null>(null);
  const generationRef = useRef(0);
  const supported = Boolean(config?.recognition?.available && typeof navigator !== "undefined" && navigator.mediaDevices && typeof MediaRecorder !== "undefined");

  useEffect(() => {
    configRef.current = config;
    if (config) {
      voiceModeRef.current = config.auto_speak;
      setVoiceModeState(config.auto_speak);
    }
  }, [config]);

  const stopSpeaking = useCallback(() => {
    generationRef.current += 1;
    if (audioRef.current) {
      audioRef.current.pause();
      audioRef.current.currentTime = 0;
      audioRef.current.onended = null;
      audioRef.current.onerror = null;
      audioRef.current = null;
    }
    if (objectUrlRef.current) {
      URL.revokeObjectURL(objectUrlRef.current);
      objectUrlRef.current = null;
    }
    setStatus((current) => current === "speaking" ? "idle" : current);
  }, []);

  const stopListening = useCallback(() => {
    captureIdRef.current += 1;
    const session = sessionRef.current;
    if (!session) {
      setStatus((current) => current === "listening" ? "idle" : current);
      return;
    }
    window.clearTimeout(session.timeout);
    if (session.recorder.state !== "inactive") session.recorder.stop();
  }, []);

  const startListening = useCallback((onTranscript: (text: string) => void) => {
    if (!supported) {
      setError(config?.recognition?.error || "O reconhecimento local de fala não está disponível neste aplicativo.");
      setStatus("error");
      return;
    }
    transcriptHandlerRef.current = onTranscript;
    setPendingTranscript(null);
    speakNextRef.current = true;
    stopSpeaking();
    stopListening();
    const captureId = ++captureIdRef.current;
    const capture = { recorder: null as unknown as MediaRecorder, stream: null as unknown as MediaStream, chunks: [] as Blob[], timeout: 0 };
    const finish = async () => {
      if (sessionRef.current !== capture) return;
      sessionRef.current = null;
      window.clearTimeout(capture.timeout);
      capture.stream.getTracks().forEach((track) => track.stop());
      const audio = new Blob(capture.chunks, { type: capture.recorder.mimeType || "audio/webm" });
      if (!audio.size) {
        setError("Nenhum áudio foi capturado pelo microfone.");
        setStatus("error");
        return;
      }
      setStatus("processing");
      try {
        const text = await api.transcribeVoice(audio);
        if (!text) throw new Error("Nenhuma fala foi detectada no áudio.");
        if (configRef.current?.continuous) {
          onTranscript(text);
        } else {
          setPendingTranscript(text);
          setStatus("idle");
        }
      } catch (cause) {
        setError(cause instanceof Error ? cause.message : "Não foi possível reconhecer a fala.");
        setStatus("error");
      }
    };
    setError(null);
    setStatus("listening");
    void navigator.mediaDevices.getUserMedia({ audio: true }).then((stream) => {
      if (captureId !== captureIdRef.current) {
        stream.getTracks().forEach((track) => track.stop());
        return;
      }
      const mimeType = ["audio/webm;codecs=opus", "audio/webm", "audio/ogg;codecs=opus"].find((type) => MediaRecorder.isTypeSupported(type));
      const recorder = new MediaRecorder(stream, mimeType ? { mimeType } : undefined);
      capture.recorder = recorder;
      capture.stream = stream;
      sessionRef.current = capture;
      recorder.ondataavailable = (event) => {
        if (event.data.size) capture.chunks.push(event.data);
      };
      recorder.onerror = () => {
        setError("O gravador do microfone falhou.");
        setStatus("error");
      };
      recorder.onstop = () => { void finish(); };
      recorder.start(250);
      capture.timeout = window.setTimeout(() => {
        if (sessionRef.current === capture && recorder.state !== "inactive") recorder.stop();
      }, 15_000);
    }).catch((cause) => {
      if (captureId !== captureIdRef.current) return;
      sessionRef.current = null;
      setError(cause instanceof Error && cause.name === "NotAllowedError" ? "Permissão do microfone não concedida." : "Não foi possível acessar o microfone.");
      setStatus("error");
    });
  }, [config, supported, stopListening, stopSpeaking]);

  const updateTranscript = useCallback((text: string) => setPendingTranscript(text), []);
  const confirmTranscript = useCallback(() => {
    const text = pendingTranscript?.trim();
    if (!text) return;
    setPendingTranscript(null);
    transcriptHandlerRef.current?.(text);
  }, [pendingTranscript]);
  const discardTranscript = useCallback(() => {
    speakNextRef.current = false;
    setPendingTranscript(null);
    setStatus("idle");
  }, []);

  const speak = useCallback(async (text: string, settings?: Pick<VoiceConfig, "selected_voice" | "rate" | "volume">, resumeContinuous = true) => {
    const active = configRef.current;
    if (!active?.available) {
      setError(active?.error || "Microsoft Edge TTS está indisponível; a resposta escrita permanece disponível.");
      setStatus("error");
      return false;
    }
    stopListening();
    stopSpeaking();
    const generation = generationRef.current;
    setError(null);
    setStatus("speaking");
    try {
      const blob = await api.synthesizeVoice(text, settings ?? active);
      if (generation !== generationRef.current) return false;
      const objectUrl = URL.createObjectURL(blob);
      objectUrlRef.current = objectUrl;
      const audio = new Audio(objectUrl);
      audio.volume = (settings?.volume ?? active.volume) / 100;
      audioRef.current = audio;
      const finish = () => {
        if (generation !== generationRef.current) return;
        audioRef.current = null;
        if (objectUrlRef.current === objectUrl) {
          URL.revokeObjectURL(objectUrl);
          objectUrlRef.current = null;
        }
        setStatus("idle");
        if (resumeContinuous && voiceModeRef.current && configRef.current?.continuous && transcriptHandlerRef.current) {
          startListening(transcriptHandlerRef.current);
        }
      };
      audio.onended = finish;
      audio.onerror = () => {
        setError("O áudio foi gerado, mas não pôde ser reproduzido neste navegador.");
        setStatus("error");
      };
      await audio.play();
      return true;
    } catch (cause) {
      if (generation !== generationRef.current) return false;
      setError(cause instanceof Error ? cause.message : "Não foi possível reproduzir a resposta.");
      setStatus("error");
      return false;
    }
  }, [startListening, stopListening, stopSpeaking]);

  const speakReply = useCallback((text: string) => {
    const shouldSpeak = voiceModeRef.current || speakNextRef.current;
    speakNextRef.current = false;
    if (shouldSpeak) void speak(text);
    else setStatus("idle");
  }, [speak]);

  const setVoiceMode = useCallback((enabled: boolean) => {
    voiceModeRef.current = enabled;
    setVoiceModeState(enabled);
    if (!enabled) {
      speakNextRef.current = false;
      stopListening();
      stopSpeaking();
    }
  }, [stopListening, stopSpeaking]);

  const reset = useCallback(() => {
    speakNextRef.current = false;
    transcriptHandlerRef.current = null;
    setPendingTranscript(null);
    stopListening();
    stopSpeaking();
    setError(null);
    setStatus("idle");
  }, [stopListening, stopSpeaking]);

  useEffect(() => () => {
    captureIdRef.current += 1;
    const session = sessionRef.current;
    if (session?.recorder.state !== "inactive") session?.recorder.stop();
    session?.stream.getTracks().forEach((track) => track.stop());
    audioRef.current?.pause();
    if (objectUrlRef.current) URL.revokeObjectURL(objectUrlRef.current);
  }, []);

  return { status, error, pendingTranscript, voiceMode, available: config?.available ?? false, supported, continuous: config?.continuous ?? false, setVoiceMode, startListening, stopListening, updateTranscript, confirmTranscript, discardTranscript, stopSpeaking, speak, speakReply, reset };
}

function useMissionAttachments(): AttachmentAdapter {
  return useMemo<AttachmentAdapter>(() => ({
    accept: "*/*",
    async add({ file }) {
      return {
        id: makeId("attachment"),
        type: "file",
        name: file.name,
        contentType: file.type || "application/octet-stream",
        file,
        status: { type: "requires-action", reason: "composer-send" },
      };
    },
    async send(attachment) {
      const data = await readFileAsDataUrl(attachment.file);
      return {
        ...attachment,
        status: { type: "complete" },
        content: [{ type: "file", filename: attachment.name, data, mimeType: attachment.contentType || "application/octet-stream" }],
      };
    },
    async remove() {
      return undefined;
    },
  }), []);
}

function appendMessageText(message: AppendMessage): string {
  return message.content.filter((part) => part.type === "text").map((part) => part.text).join("\n").trim();
}

function attachmentsFromMessage(message: AppendMessage): Array<{ name: string; data: string }> {
  return (message.attachments ?? []).map((attachment) => {
    const part = attachment.content.find((item) => item.type === "file");
    return part && part.type === "file" ? { name: attachment.name, data: part.data } : null;
  }).filter((attachment): attachment is { name: string; data: string } => attachment !== null);
}

function JarvisMessage({ assistantName, mission, onSpeak }: { assistantName: string; mission: Mission | null; onSpeak: (text: string) => void }) {
  const aui = useAui();
  useAuiState((state) => state.message.id);
  const messageText = aui.message.getCopyText();
  return (
    <MessagePrimitive.Root className="message-row">
      <MessagePrimitive.If user>
        <div className="message message-user">
          <div className="message-meta"><span>Você</span><span className="message-role">pedido</span></div>
          <MessagePrimitive.Parts />
        </div>
      </MessagePrimitive.If>
      <MessagePrimitive.If assistant>
        <div className="message message-assistant">
          <div className="assistant-mark"><JarvisPresence mission={mission} compact /></div>
          <div className="message-body">
            <div className="message-meta"><span>{assistantName}</span><span className="message-role">assistente</span></div>
            <MessagePrimitive.Parts />
            <button className="message-speak" aria-label={`Ouvir resposta de ${assistantName}`} onClick={() => onSpeak(messageText)} disabled={!messageText.trim()}><Volume2 size={13} aria-hidden="true" />Ouvir</button>
          </div>
        </div>
      </MessagePrimitive.If>
    </MessagePrimitive.Root>
  );
}

function VoiceControls({ assistantName, voice }: { assistantName: string; voice: VoiceController }) {
  const aui = useAui();
  const submitTranscript = useCallback((text: string) => {
    aui.composer.setText(text);
    queueMicrotask(() => aui.composer.send());
  }, [aui]);
  const listening = voice.status === "listening";
  const voiceStatus = voice.status === "idle" ? "Pronto" : voice.status === "listening" ? "Ouvindo" : voice.status === "processing" ? "Processando" : voice.status === "speaking" ? "Falando" : "Voz indisponível";
  const toggleVoice = () => {
    const enabled = !voice.voiceMode;
    voice.setVoiceMode(enabled);
    if (enabled && voice.continuous) voice.startListening(submitTranscript);
  };
  return <div className="voice-area">
    <div className="voice-controls" aria-live="polite">
      <button className={`icon-button voice-button ${listening ? "active" : ""}`} aria-label={listening ? "Parar escuta" : `Falar com ${assistantName}`} title={voice.supported ? "Reconhecimento local Faster-Whisper em português brasileiro" : "Reconhecimento local indisponível"} onClick={() => listening ? voice.stopListening() : voice.startListening(submitTranscript)} disabled={!voice.supported}>
        {listening ? <MicOff size={17} aria-hidden="true" /> : <Mic size={17} aria-hidden="true" />}
      </button>
      <button className={`icon-button voice-toggle ${voice.voiceMode ? "active" : ""}`} aria-label={voice.voiceMode ? "Desativar modo de voz" : "Ativar modo de voz"} title={voice.available ? "Respostas automáticas por Edge TTS" : "Microsoft Edge TTS indisponível"} onClick={toggleVoice} disabled={!voice.available}>
        {voice.voiceMode ? <Volume2 size={17} aria-hidden="true" /> : <VolumeX size={17} aria-hidden="true" />}
      </button>
      <button className="icon-button voice-stop" aria-label="Interromper fala" title="Interromper fala atual" onClick={voice.stopSpeaking} disabled={voice.status !== "speaking"}><Square size={15} aria-hidden="true" /></button>
      <span className={`voice-state voice-${voice.status}`}><span />{voiceStatus}</span>
    </div>
    {voice.pendingTranscript !== null && <div className="voice-review" aria-label="Revisão da transcrição">
      <label>Revise a transcrição antes de enviar<textarea rows={2} value={voice.pendingTranscript} onChange={(event) => voice.updateTranscript(event.target.value)} /></label>
      <div className="voice-review-actions"><button className="details-button" onClick={voice.discardTranscript}>Descartar</button><button className="new-mission" onClick={voice.confirmTranscript} disabled={!voice.pendingTranscript.trim()}>Enviar transcrição</button></div>
    </div>}
  </div>;
}

function Composer({ assistantName, voice, conversationId }: { assistantName: string; voice: VoiceController; conversationId: string }) {
  const aui = useAui();
  const composerText = useAuiState((state) => state.composer.text);
  const draftKey = `melo-one-draft-${conversationId}`;
  const restoredDraft = useRef(false);
  useEffect(() => {
    void api.getConversationDraft(conversationId).then(({ text }) => {
      if (text) aui.composer.setText(text);
    }).finally(() => { restoredDraft.current = true; });
  }, [aui, draftKey]);
  useEffect(() => {
    if (!restoredDraft.current) return;
    void api.saveConversationDraft(conversationId, composerText).catch(() => undefined);
  }, [composerText, draftKey]);
  return (
    <div className="composer-wrap">
      <ComposerPrimitive.Root className="composer">
        <ComposerPrimitive.Attachments>
          {({ attachment }) => (
            <div className="attachment-chip">
              <Paperclip size={14} aria-hidden="true" />
              <span>{attachment.name}</span>
              <span className="attachment-state">{attachment.status.type === "complete" ? "pronto" : "lendo"}</span>
            </div>
          )}
        </ComposerPrimitive.Attachments>
        <div className="composer-row">
          <ComposerPrimitive.AddAttachment className="icon-button" aria-label="Anexar arquivo">
            <Paperclip size={18} aria-hidden="true" />
          </ComposerPrimitive.AddAttachment>
          <ComposerPrimitive.Input className="composer-input" placeholder="Converse com seu assistente ou descreva o resultado que deseja…" aria-label="Mensagem para o assistente" submitMode="enter" />
          <VoiceControls assistantName={assistantName} voice={voice} />
          <ComposerPrimitive.Send className="send-button" aria-label="Enviar mensagem">
            <Send size={17} aria-hidden="true" />
          </ComposerPrimitive.Send>
        </div>
      </ComposerPrimitive.Root>
      <p className="composer-hint">Enter envia · Shift+Enter quebra a linha · anexos ficam no workspace do pedido</p>
    </div>
  );
}

function ConversationDelivery({ mission, artifacts }: { mission: Mission; artifacts: Artifact[] }) {
  if (!artifacts.length) return null;
  return (
    <section className="conversation-delivery" aria-label="Entrega na conversa">
      <div className="conversation-delivery-head">
        <div><span className="section-kicker">Entrega na conversa</span><h2>Resultado disponível</h2></div>
        <span className="delivery-count">{artifacts.length} arquivo{artifacts.length === 1 ? "" : "s"}</span>
      </div>
      <PrimaryArtifactDelivery mission={mission} artifacts={artifacts} />
    </section>
  );
}

function ThreadSurface({ assistantName, voice, mission, artifacts, conversationId }: { assistantName: string; voice: VoiceController; mission: Mission | null; artifacts: Artifact[]; conversationId: string }) {
  return (
    <ThreadPrimitive.Root className="thread-root">
      <ThreadPrimitive.Viewport className="thread-viewport" turnAnchor="bottom">
        <div className="thread-content">
          <ThreadPrimitive.Messages components={{ Message: () => <JarvisMessage assistantName={assistantName} mission={mission} onSpeak={voice.speak} /> }} />
          {mission && <ConversationDelivery mission={mission} artifacts={artifacts} />}
        </div>
        <ThreadPrimitive.ViewportFooter className="thread-footer">
            <Composer assistantName={assistantName} voice={voice} conversationId={conversationId} />
        </ThreadPrimitive.ViewportFooter>
      </ThreadPrimitive.Viewport>
    </ThreadPrimitive.Root>
  );
}

function MissionRuntime({ conversationId, conversationMessages, hasSelectedMission, assistantName, voice, mission, artifacts, onMissionCreated, onCognitiveReply, onConversationUpdated }: { conversationId: string; conversationMessages: CognitiveMessage[]; hasSelectedMission: boolean; assistantName: string; voice: VoiceController; mission: Mission | null; artifacts: Artifact[]; onMissionCreated: (mission: Mission) => void; onCognitiveReply: (conversationId: string, response: string, provider?: CognitiveReply["provider"]) => void; onConversationUpdated: (conversationId: string, messages: CognitiveMessage[]) => void }) {
  const attachmentAdapter = useMissionAttachments();
  const initialMessages = useMemo(() => conversationMessages.length ? messagesForConversation(conversationMessages) : hasSelectedMission ? [] : INITIAL_GREETING, [conversationMessages, hasSelectedMission]);
  const conversationSignature = useMemo(() => cognitiveMessageSignature(conversationMessages), [conversationMessages]);
  const [messages, setMessages] = useState<ThreadMessageLike[]>(initialMessages);
  const [isSending, setIsSending] = useState(false);
  const syncedSignature = useRef(conversationSignature);

  useEffect(() => {
    if (syncedSignature.current === conversationSignature) return;
    syncedSignature.current = conversationSignature;
    setMessages(initialMessages);
  }, [conversationSignature, initialMessages]);

  const onNew = useCallback(async (message: AppendMessage) => {
    const objective = appendMessageText(message) || "Analise os arquivos anexados e entregue um resultado verificável.";
    const attachments = attachmentsFromMessage(message);
    setIsSending(true);
    try {
      const reply = await api.sendCognitiveMessage(conversationId, objective, attachments);
      if (reply.mission) onMissionCreated(reply.mission);
      onCognitiveReply(conversationId, reply.response, reply.provider);
      try {
        const history = await api.getConversation(conversationId);
        const nextSignature = cognitiveMessageSignature(history.messages);
        syncedSignature.current = nextSignature;
        onConversationUpdated(conversationId, history.messages);
        setMessages(messagesForConversation(history.messages));
      } catch {
        setMessages((current) => [...current, { id: makeId("user"), role: "user", content: objective, createdAt: new Date() }, { id: makeId("assistant"), role: "assistant", content: reply.response, createdAt: new Date() }]);
      }
    } finally {
      setIsSending(false);
    }
  }, [conversationId, onConversationUpdated, onCognitiveReply, onMissionCreated]);

  const runtime = useExternalStoreRuntime<ThreadMessageLike>({
    messages,
    convertMessage: (message) => message,
    setMessages: (nextMessages) => setMessages([...nextMessages]),
    onNew,
    isRunning: isSending,
    isSendDisabled: isSending,
    adapters: { attachments: attachmentAdapter },
  });
  return (
    <AssistantRuntimeProvider runtime={runtime}>
      <ThreadSurface assistantName={assistantName} voice={voice} mission={mission} artifacts={artifacts} conversationId={conversationId} />
    </AssistantRuntimeProvider>
  );
}

function StatusPill({ status, qualityStatus }: { status: string; qualityStatus?: string | null }) {
  const displayStatus = qualityStatus === "REJECTED" ? "NOT_APPROVED" : status;
  const title = qualityStatus === "REJECTED" ? "A avaliação de qualidade não aprovou a entrega" : undefined;
  return <span className={`status-pill status-${displayStatus.toLowerCase()}`} title={title}><span className="status-dot" />{statusLabel(displayStatus)}</span>;
}

function Sidebar({ missions, selectedId, view, collapsed, onNew, onSelect, onView, onToggle, onResizeStart, onResizeKeyDown }: { missions: Mission[]; selectedId: string | null; view: View; collapsed: boolean; onNew: () => void; onSelect: (id: string) => void; onView: (view: View) => void; onToggle: () => void; onResizeStart: (event: ReactPointerEvent<HTMLDivElement>) => void; onResizeKeyDown: (event: ReactKeyboardEvent<HTMLDivElement>) => void }) {
  const running = missions.filter((mission) => ["RUNNING", "QUEUED", "EVALUATING", "CORRECTING", "CANCEL_REQUESTED"].includes(mission.status));
  const completed = missions.filter((mission) => producedDelivery(mission));
  return (
    <aside className="sidebar" aria-label="Navegação principal">
      <div className="sidebar-topbar">
        <div className="brand-lockup"><div className="brand-mark">M</div><div><strong>MELO ONE</strong><span>inteligência operacional · v{APP_VERSION}</span></div></div>
        <button className="sidebar-icon-button" onClick={onToggle} aria-label={collapsed ? "Expandir navegação" : "Recolher navegação"} title={collapsed ? "Expandir navegação" : "Recolher navegação"}>{collapsed ? <PanelLeftOpen size={16} aria-hidden="true" /> : <PanelLeftClose size={16} aria-hidden="true" />}</button>
      </div>
      <button className="new-mission" onClick={onNew} aria-label="Nova conversa"><Plus size={17} aria-hidden="true" /><span>Nova conversa</span></button>
      <nav className="primary-nav" aria-label="Navegação principal">
        <button className={view === "mission" && !selectedId ? "nav-item active" : "nav-item"} onClick={onNew} aria-label="Operação"><Inbox size={16} aria-hidden="true" /><span className="nav-item-label">Operação</span></button>
        <button className="nav-item" onClick={() => onSelect(missions[0]?.mission_id ?? "")} aria-label="Histórico"><History size={16} aria-hidden="true" /><span className="nav-item-label">Histórico</span><span className="nav-count">{missions.length || "—"}</span></button>
        <button className="nav-item" onClick={() => onSelect(running[0]?.mission_id ?? "")} aria-label="Em execução"><Radio size={16} aria-hidden="true" /><span className="nav-item-label">Em execução</span><span className="nav-count">{running.length || "—"}</span></button>
        <button className="nav-item" onClick={() => onSelect(completed[0]?.mission_id ?? "")} aria-label="Entregas"><Archive size={16} aria-hidden="true" /><span className="nav-item-label">Entregas</span><span className="nav-count">{completed.length || "—"}</span></button>
      </nav>
      <div className="history-list">
        <div className="sidebar-section-label">Histórico de conversas</div>
        {missions.length === 0 ? <p className="sidebar-empty">As conversas e entregas aparecerão aqui.</p> : missions.slice(0, 7).map((mission) => (
          <button key={mission.mission_id} className={selectedId === mission.mission_id ? "history-row selected" : "history-row"} onClick={() => onSelect(mission.mission_id)}>
            <span className={`history-status history-${mission.status.toLowerCase()}`} />
            <span className="history-copy"><strong>{mission.objective}</strong><small>{formatTime(mission.started_at ?? mission.ended_at)}</small></span>
          </button>
        ))}
      </div>
      <div className="sidebar-section-label">Sistema</div>
      <nav className="secondary-nav" aria-label="Configuração">
        <button className={view === "specialties" ? "nav-item active" : "nav-item"} onClick={() => onView("specialties")} aria-label="Catálogo de Capacidades"><LayoutGrid size={16} aria-hidden="true" /><span className="nav-item-label">Catálogo</span></button>
        <button className={view === "decisions" ? "nav-item active" : "nav-item"} onClick={() => onView("decisions")} aria-label="Decisões"><ListChecks size={16} aria-hidden="true" /><span className="nav-item-label">Decisões</span></button>
        <button className={view === "knowledge" ? "nav-item active" : "nav-item"} onClick={() => onView("knowledge")} aria-label="Conhecimento"><BookOpen size={16} aria-hidden="true" /><span className="nav-item-label">Conhecimento</span></button>
        <button className={view === "settings" ? "nav-item active" : "nav-item"} onClick={() => onView("settings")} aria-label="Configurações"><Settings2 size={16} aria-hidden="true" /><span className="nav-item-label">Configurações</span></button>
      </nav>
      <div className="sidebar-foot"><ShieldCheck size={15} aria-hidden="true" /><span>Local · workspace protegido</span></div>
      <div className="sidebar-resizer" role="separator" tabIndex={0} aria-orientation="vertical" aria-label="Redimensionar navegação" onPointerDown={onResizeStart} onKeyDown={onResizeKeyDown} />
    </aside>
  );
}

function MissionHeader({ mission, cognitive, theme, missionRailOpen, detailsOpen, onDetails, onMissionRailToggle, onThemeToggle }: { mission: Mission | null; cognitive: CognitiveConfig | null; theme: Theme; missionRailOpen: boolean; detailsOpen: boolean; onDetails: () => void; onMissionRailToggle: () => void; onThemeToggle: () => void }) {
  const assistantName = cognitive?.identity.assistant_name ?? "Jarvis";
  const needsAttention = mission?.status === "WAITING_AUTHORIZATION" || mission?.status === "FAILED" || mission?.status === "RECOVERY_REQUIRED";
  return (
    <header className="workspace-header">
      <div className="title-block"><span className="breadcrumb">MELO ONE <ChevronRight size={13} aria-hidden="true" /> {mission ? "Operação" : "Conversa"}</span><h1>{mission ? missionTitle(mission) : "Conversa com Jarvis"}</h1></div>
      <div className="header-actions"><span className="assistant-chip"><JarvisPresence mission={mission} compact />{assistantName}</span><button className={`details-button rail-toggle ${needsAttention ? "needs-attention" : ""}`} onClick={onMissionRailToggle} aria-expanded={missionRailOpen} aria-label={missionRailOpen ? "Fechar acompanhamento da missão" : needsAttention ? "Abrir acompanhamento: intervenção necessária" : "Abrir acompanhamento da missão"}><span className="rail-indicator" aria-hidden="true" />{missionRailOpen ? "Fechar acompanhamento" : needsAttention ? "Intervenção necessária" : "Acompanhar missão"}</button><button className="details-button technical-toggle" onClick={onDetails} aria-expanded={detailsOpen} aria-label={detailsOpen ? "Ocultar detalhes técnicos" : "Mostrar detalhes técnicos"}><Code2 size={15} aria-hidden="true" />Detalhes</button><button className="theme-toggle" onClick={onThemeToggle} aria-label={theme === "dark" ? "Ativar tema claro" : "Ativar tema escuro"} title={theme === "dark" ? "Tema claro" : "Tema escuro"}>{theme === "dark" ? <Sun size={15} aria-hidden="true" /> : <Moon size={15} aria-hidden="true" />}</button></div>
    </header>
  );
}

function MissionTrack({ mission, artifacts, onOpenFolder, onCancel, onRecover, onResizeStart, onResizeKeyDown }: { mission: Mission | null; artifacts: Artifact[]; onOpenFolder: () => void; onCancel: () => void; onRecover: () => void; onResizeStart: (event: ReactPointerEvent<HTMLDivElement>) => void; onResizeKeyDown: (event: ReactKeyboardEvent<HTMLDivElement>) => void }) {
  const current = mission?.status;
  const qualityRejectedAfterExecution = rejectedAfterExecution(mission);
  const steps = [
    { key: "request", label: "Pedido", meta: mission ? "recebido" : "aguardando" },
    { key: "executor", label: executorLabel(mission?.executor) === "—" ? "Executor" : executorLabel(mission?.executor), meta: qualityRejectedAfterExecution ? "concluído" : current === "RUNNING" ? "trabalhando" : current === "CORRECTING" ? "aperfeiçoando" : current === "WAITING_AUTHORIZATION" ? "aguardando autorização" : current === "CANCEL_REQUESTED" ? "confirmando cancelamento" : current === "CANCELLED" ? "cancelado" : current === "RECOVERY_REQUIRED" ? "interrompido" : current === "FAILED" ? "interrompido" : mission ? "acionado" : "aguardando" },
    { key: "verify", label: "Verificação", meta: current === "EVALUATING" ? "avaliando" : qualityRejectedAfterExecution ? "não aprovada" : current === "COMPLETED" ? "confirmada" : "aguardando resultado" },
    { key: "delivery", label: "Entrega", meta: artifacts.length ? `${artifacts.length} arquivo${artifacts.length === 1 ? "" : "s"}` : "aguardando" },
  ];
  const activeIndex = qualityRejectedAfterExecution ? 2 : current === "RUNNING" || current === "CORRECTING" || current === "WAITING_AUTHORIZATION" || current === "CANCEL_REQUESTED" ? 1 : current === "EVALUATING" ? 2 : current === "COMPLETED" ? 3 : current === "FAILED" || current === "CANCELLED" || current === "RECOVERY_REQUIRED" ? 1 : mission ? 0 : -1;
  return (
    <aside className="mission-rail" aria-label="Acompanhamento da missão">
      <div className="rail-resizer" role="separator" tabIndex={0} aria-orientation="vertical" aria-label="Redimensionar acompanhamento" onPointerDown={onResizeStart} onKeyDown={onResizeKeyDown} />
      <div className="rail-heading"><div><span className="section-kicker">Rastro operacional</span><h2>Traçado da missão</h2></div><Zap size={16} aria-hidden="true" /></div>
      <div className="route" aria-label="Estado da missão">
        {steps.map((step, index) => {
          const done = current === "COMPLETED" || (qualityRejectedAfterExecution && (index < 2 || index === 3)) || (current !== "FAILED" && current !== "CANCELLED" && current !== "RECOVERY_REQUIRED" && index < activeIndex);
          const failed = qualityRejectedAfterExecution ? index === 2 : ["FAILED", "CANCELLED", "RECOVERY_REQUIRED"].includes(current ?? "") && index === 1;
          return <div className="route-step" key={step.key}><div className={`route-node ${done ? "done" : ""} ${index === activeIndex ? "active" : ""} ${failed ? "failed" : ""}`}>{done ? <Check size={13} aria-hidden="true" /> : <span>{index + 1}</span>}</div><div><strong>{step.label}</strong><small>{step.meta}</small></div></div>;
        })}
      </div>
      <div className="rail-divider" />
      <dl className="mission-facts">
        <div><dt>Executor</dt><dd>{executorLabel(mission?.executor)}</dd></div>
        <div><dt>Estado</dt><dd>{mission ? <StatusPill status={mission.status} qualityStatus={mission.quality_status} /> : "—"}</dd></div>
        <div><dt>Atividade</dt><dd>{activityLabel(mission)}</dd></div>
        <div><dt>Tempo</dt><dd>{formatDuration(mission)}</dd></div>
      </dl>
      {mission && <div className="rail-update"><span className="section-kicker">Acompanhamento</span><p>{missionSummary(mission)}</p></div>}
      {mission && ["QUEUED", "RUNNING", "EVALUATING", "CORRECTING", "WAITING_AUTHORIZATION", "CANCEL_REQUESTED"].includes(mission.status) && mission.status !== "CANCEL_REQUESTED" && <button className="details-button mission-action" onClick={onCancel}><Square size={14} aria-hidden="true" />Cancelar missão</button>}
      {mission?.status === "CANCEL_REQUESTED" && <p className="rail-note">Aguardando confirmação do executor nativo…</p>}
      {qualityRejectedAfterExecution && <p className="rail-note">Execução concluída; os artefatos permanecem preservados para revisão.</p>}
      {mission?.status === "RECOVERY_REQUIRED" && <button className="details-button mission-action" onClick={onRecover}><RefreshCw size={14} aria-hidden="true" />Recuperar missão</button>}
      {producedDelivery(mission) && <div className="delivery-card"><div className="delivery-card-head"><FileBox size={16} aria-hidden="true" /><strong>{qualityRejectedAfterExecution ? "Arquivos preservados" : "Entrega disponível"}</strong></div><p>{artifacts.length} artefato{artifacts.length === 1 ? "" : "s"} no workspace autorizado.</p><button onClick={onOpenFolder}><FolderOpen size={14} aria-hidden="true" />Abrir pasta</button></div>}
      {!mission && <div className="rail-empty"><Clock3 size={17} aria-hidden="true" /><p>Envie um pedido para iniciar o primeiro traçado.</p></div>}
    </aside>
  );
}

function ExportArtifactButton({ mission, artifact }: { mission: Mission; artifact: Artifact }) {
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState("");
  const exportFile = async () => {
    setBusy(true);
    setFeedback("");
    try {
      await exportArtifact(mission.mission_id, artifact);
    } catch (cause) {
      if (cause instanceof DOMException && cause.name === "AbortError") {
        setFeedback("Exportação cancelada.");
      } else {
        setFeedback(cause instanceof Error ? cause.message : "Não foi possível exportar o artefato.");
      }
    } finally {
      setBusy(false);
    }
  };
  return <span className="artifact-export-wrap"><button className="details-button artifact-export" onClick={() => void exportFile()} disabled={busy}><Download size={14} aria-hidden="true" />{busy ? "Exportando…" : "Exportar"}</button>{feedback && <small className="artifact-export-feedback">{feedback}</small>}</span>;
}

function ArtifactPreview({ mission, artifact }: { mission: Mission; artifact: Artifact }) {
  const source = artifactUrl(mission.mission_id, artifact.path);
  const [fallbackSource, setFallbackSource] = useState<string | null>(null);
  const [previewError, setPreviewError] = useState(false);
  const objectUrlRef = useRef<string | null>(null);
  useEffect(() => {
    if (objectUrlRef.current) URL.revokeObjectURL(objectUrlRef.current);
    objectUrlRef.current = null;
    setFallbackSource(null);
    setPreviewError(false);
    return () => {
      if (objectUrlRef.current) URL.revokeObjectURL(objectUrlRef.current);
      objectUrlRef.current = null;
    };
  }, [source]);
  const recoverMedia = async () => {
    if (fallbackSource) {
      setPreviewError(true);
      return;
    }
    try {
      const response = await fetch(source, { cache: "no-store" });
      if (!response.ok) throw new Error("mídia indisponível");
      const objectUrl = URL.createObjectURL(await response.blob());
      objectUrlRef.current = objectUrl;
      setFallbackSource(objectUrl);
    } catch {
      setPreviewError(true);
    }
  };
  if (artifact.previewable === false) return null;
  if (previewError) return <p className="artifact-export-feedback">Não foi possível abrir a mídia.</p>;
  const mediaSource = fallbackSource ?? source;
  if (artifact.mime.startsWith("video/")) return <video className="artifact-preview-media" controls preload="metadata" src={mediaSource} onError={() => void recoverMedia()}>Seu navegador não consegue reproduzir este vídeo.</video>;
  if (artifact.mime.startsWith("audio/")) return <audio className="artifact-preview-audio" controls preload="metadata" src={mediaSource} onError={() => void recoverMedia()}>Seu navegador não consegue reproduzir este áudio.</audio>;
  if (artifact.mime.startsWith("image/")) return <img className="artifact-preview-image" src={source} alt={artifactName(artifact)} />;
  if (artifact.mime === "application/pdf") return <iframe className="artifact-preview-document" src={source} title={artifactName(artifact)} />;
  return null;
}

function PrimaryArtifactDelivery({ mission, artifacts }: { mission: Mission; artifacts: Artifact[] }) {
  const declared = artifacts.filter((artifact) => artifact.is_primary);
  const fallbackPdf = artifacts
    .filter((artifact) => artifact.mime === "application/pdf")
    .sort((left, right) => Number(right.path.toLowerCase().startsWith("output/pdf/")) - Number(left.path.toLowerCase().startsWith("output/pdf/")))[0];
  const fallbackMedia = artifacts
    .filter((artifact) => artifact.mime.startsWith("video/") || artifact.mime.startsWith("audio/") || artifact.mime.startsWith("image/"))
    .sort((left, right) => {
      const rank = (artifact: Artifact) => artifact.mime.startsWith("video/") ? 0 : artifact.mime.startsWith("audio/") ? 1 : 2;
      return rank(left) - rank(right);
    })[0];
  const inferredArtifact = fallbackPdf ?? fallbackMedia;
  const primary = declared.length ? declared : inferredArtifact ? [inferredArtifact] : [];
  const inferred = declared.length === 0 && Boolean(inferredArtifact);
  const inferredLabel = fallbackPdf ? "PDF final preservado" : fallbackMedia?.mime.startsWith("video/") ? "Vídeo preservado" : fallbackMedia?.mime.startsWith("audio/") ? "Áudio preservado" : "Imagem preservada";
  const supportingCount = artifacts.length - primary.length;
  if (!primary.length) return <div className="empty-delivery primary-empty"><FileBox size={22} aria-hidden="true" /><p>Os arquivos permanecem disponíveis nos detalhes técnicos.</p></div>;
  return <div className="primary-artifacts">{primary.map((artifact) => <article className="primary-artifact" key={artifact.path}><div className="primary-artifact-head"><div className="primary-artifact-title"><span className="artifact-icon"><FileBox size={16} aria-hidden="true" /></span><div><strong>{artifactName(artifact)}</strong><small>{inferred ? `${inferredLabel} · ` : "Entrega principal · "}{artifact.path}</small></div></div><div className="artifact-actions"><CopyArtifactPath path={artifact.location} /><ExportArtifactButton mission={mission} artifact={artifact} /></div></div><ArtifactPreview mission={mission} artifact={artifact} /><dl className="artifact-facts">{artifactFacts(artifact).map((fact) => <div key={fact}><dt>{fact}</dt></div>)}</dl>{inferred ? <small className="artifact-evidence">Localizado no workspace autorizado; a declaração formal de entrega não foi registrada.</small> : artifact.delivery_evidence && artifact.delivery_evidence.length > 0 && <small className="artifact-evidence">Declarado por metadados de entrega existentes.</small>}</article>)}{supportingCount > 0 && <p className="delivery-support-note">{supportingCount} artefato{supportingCount === 1 ? " técnico permanece" : "s técnicos permanecem"} nos detalhes técnicos.</p>}</div>;
}

function ArtifactList({ mission, artifacts }: { mission: Mission; artifacts: Artifact[] }) {
  if (!artifacts.length) return <div className="empty-delivery"><FileBox size={22} aria-hidden="true" /><p>Ainda não há artefatos registrados nesta missão.</p></div>;
  return <div className="artifact-list">{artifacts.map((artifact) => <a className="artifact-row" key={artifact.path} href={artifactUrl(mission.mission_id, artifact.path)} target="_blank" rel="noreferrer"><span className="artifact-icon"><FileBox size={16} aria-hidden="true" /></span><span className="artifact-copy"><strong>{artifact.path}</strong><small>{artifact.is_primary ? "Entrega principal · " : ""}{artifact.mime} · {formatBytes(artifact.size)}</small></span><ChevronRight size={16} aria-hidden="true" /></a>)}</div>;
}

function CapabilityRequestCard({ request, busy, onDecide }: { request: CapabilityRequest; busy: boolean; onDecide: (decision: "approve" | "reject") => void }) {
  return <article className="authorization-card"><div className="authorization-head"><div><span className="section-kicker">Autorização necessária</span><h2>{request.resource}</h2></div><span className="settings-badge settings-badge-muted">aguardando</span></div><p>{request.reason}</p><dl className="authorization-facts"><div><dt>Origem</dt><dd><a href={request.source} target="_blank" rel="noreferrer">{request.source}</a></dd></div><div><dt>Licença</dt><dd>{request.license}</dd></div><div><dt>Custo</dt><dd>{request.cost}</dd></div><div><dt>Operação</dt><dd>{request.operation}</dd></div></dl>{request.permissions.length > 0 && <p><strong>Permissões:</strong> {request.permissions.join(" · ")}</p>}{request.effects.length > 0 && <p><strong>Efeitos:</strong> {request.effects.join(" · ")}</p>}{request.planned_commands.length > 0 && <details className="authorization-details"><summary>Detalhes técnicos e comandos previstos</summary><ul>{request.planned_commands.map((command) => <li className="mono" key={command}>{command}</li>)}</ul></details>}<div className="authorization-actions"><button className="new-mission" onClick={() => onDecide("approve")} disabled={busy}><Check size={14} aria-hidden="true" />Autorizar aquisição</button><button className="details-button" onClick={() => onDecide("reject")} disabled={busy}>Recusar</button></div><p className="authorization-note">A autorização vale somente para esta operação. Uma mudança material exigirá nova autorização.</p></article>;
}

function TechnicalDetails({ events, mission, artifacts }: { events: EventRecord[]; mission: Mission | null; artifacts: Artifact[] }) {
  return <section className="details-panel" aria-label="Detalhes técnicos"><div className="details-head"><div><span className="section-kicker">Evidência opcional</span><h2>Detalhes técnicos</h2></div><span className="event-count">{events.length} eventos</span></div>{mission && <dl className="technical-facts"><div><dt>Executor</dt><dd>{executorLabel(mission.executor)}</dd></div><div><dt>PID</dt><dd className="mono">{mission.process_pid ?? "—"}</dd></div><div><dt>Identidade nativa</dt><dd>{nativeIdentity(mission)}</dd></div><div><dt>Workspace</dt><dd className="mono">{mission.workspace}</dd></div></dl>}{mission?.error && <div className="error-callout"><CircleHelp size={16} aria-hidden="true" /><span>{mission.error}</span></div>}<div className="event-list">{events.length === 0 ? <p className="empty-note">Os eventos aparecerão enquanto o executor trabalhar.</p> : events.slice(-16).map((event) => <div className="event-row" key={`${event.sequence}-${event.type}`}><span className="event-sequence">{String(event.sequence).padStart(3, "0")}</span><span className="event-type">{event.at ? `${formatEventTime(event.at)} · ` : ""}{event.type}</span><span className="event-payload">{typeof event.payload === "object" ? JSON.stringify(event.payload) : String(event.payload)}</span></div>)}</div>{mission && <div className="technical-artifacts"><div className="details-head"><div><span className="section-kicker">Workspace autorizado</span><h3>Artefatos e evidências</h3></div><span className="event-count">{artifacts.length} arquivos</span></div><ArtifactList mission={mission} artifacts={artifacts} /></div>}</section>;
}

function MemoryEditor({ memory, onSaved }: { memory: CognitiveMemory; onSaved: (config: CognitiveConfig) => void }) {
  const [draft, setDraft] = useState({ category: memory.category, fact: memory.fact, certainty: memory.certainty });
  const [feedback, setFeedback] = useState("");

  useEffect(() => setDraft({ category: memory.category, fact: memory.fact, certainty: memory.certainty }), [memory]);

  const save = async () => {
    try {
      onSaved(await api.editCognitiveMemory(memory.memory_id, draft));
      setFeedback("Memória atualizada.");
    } catch (cause) {
      setFeedback(cause instanceof Error ? cause.message : "Não foi possível atualizar a memória.");
    }
  };

  const remove = async () => {
    try {
      onSaved(await api.deleteCognitiveMemory(memory.memory_id));
    } catch (cause) {
      setFeedback(cause instanceof Error ? cause.message : "Não foi possível excluir a memória.");
    }
  };

  return <article className="memory-row"><div className="memory-row-head"><div><span className="section-kicker">Memória pessoal</span><small>{memory.certainty === "confirmed" ? "confirmada pelo proprietário" : "inferência revisável"}</small></div><button className="icon-button" aria-label="Excluir memória" onClick={() => void remove()}><Trash2 size={15} aria-hidden="true" /></button></div><textarea aria-label="Fato memorizado" rows={2} value={draft.fact} onChange={(event) => setDraft((current) => ({ ...current, fact: event.target.value }))} /><div className="memory-row-fields"><label>Categoria<select value={draft.category} onChange={(event) => setDraft((current) => ({ ...current, category: event.target.value }))}><option value="profile">Perfil</option><option value="communication">Comunicação</option><option value="preference">Preferência</option><option value="goal">Objetivo</option><option value="project">Projeto</option><option value="decision">Decisão</option><option value="constraint">Restrição</option><option value="other">Outro</option></select></label><label>Certeza<select value={draft.certainty} onChange={(event) => setDraft((current) => ({ ...current, certainty: event.target.value as CognitiveMemory["certainty"] }))}><option value="confirmed">Confirmado</option><option value="inference">Inferência</option></select></label></div><div className="settings-actions"><button className="details-button" onClick={() => void save()}><Check size={14} aria-hidden="true" />Salvar memória</button>{feedback && <small className="settings-feedback">{feedback}</small>}</div></article>;
}

function VoiceSettings({ config, controller, onSaved }: { config: VoiceConfig | null; controller: VoiceController; onSaved: (config: VoiceConfig) => void }) {
  const [draft, setDraft] = useState({ selected_voice: config?.selected_voice ?? "", rate: config?.rate ?? 0, volume: config?.volume ?? 100, auto_speak: config?.auto_speak ?? false, continuous: config?.continuous ?? false });
  const [feedback, setFeedback] = useState("");

  useEffect(() => {
    if (config) setDraft({ selected_voice: config.selected_voice, rate: config.rate, volume: config.volume, auto_speak: config.auto_speak, continuous: config.continuous });
  }, [config]);

  if (!config) return <section className="voice-settings"><div className="settings-subhead"><div><span className="section-kicker">Comunicação</span><h3>Voz e comunicação</h3></div></div><p className="empty-note">Carregando as vozes disponíveis…</p></section>;
  const preview = async () => {
    const played = await controller.speak("Olá. Esta é uma amostra da voz do seu assistente.", draft, false);
    setFeedback(played ? "Amostra reproduzida." : "Não foi possível reproduzir a amostra.");
  };
  const save = async () => {
    try { onSaved(await api.updateVoiceConfig(draft)); setFeedback("Preferências de voz salvas no SQLite local."); }
    catch (cause) { setFeedback(cause instanceof Error ? cause.message : "Não foi possível salvar a voz."); }
  };
  return <section className="voice-settings"><div className="settings-subhead"><div><span className="section-kicker">Comunicação</span><h3>Voz e comunicação</h3></div><span className={`settings-badge ${config.available ? "" : "settings-badge-error"}`}>{config.available ? "Edge TTS disponível" : "indisponível"}</span></div><p className="voice-description">Síntese: {config.provider}. Entrada: {config.input} · {config.recognition?.model ?? "modelo local"}{config.recognition?.device === "cuda" ? ` · ${config.recognition.device_name ?? "CUDA"}` : ""}. A síntese usa a internet; o reconhecimento é local e não grava o microfone.</p>{config.error && <p className="settings-feedback">{config.error}</p>}<div className="cognitive-form"><label>Voz PT-BR<select value={draft.selected_voice} onChange={(event) => setDraft((current) => ({ ...current, selected_voice: event.target.value }))} disabled={!config.voices.length}>{config.voices.map((voice) => <option key={voice.short_name} value={voice.short_name}>{voice.gender === "Male" ? "Masculina" : "Feminina"} · {voice.friendly_name}</option>)}</select></label><label>Respostas automáticas<select value={draft.auto_speak ? "on" : "off"} onChange={(event) => setDraft((current) => ({ ...current, auto_speak: event.target.value === "on" }))} disabled={!config.available}><option value="off">Desativadas</option><option value="on">Ativadas</option></select></label><label>Velocidade <output>{draft.rate > 0 ? "+" : ""}{draft.rate}%</output><input type="range" min="-50" max="50" step="5" value={draft.rate} onChange={(event) => setDraft((current) => ({ ...current, rate: Number(event.target.value) }))} disabled={!config.available} /></label><label>Volume <output>{draft.volume}%</output><input type="range" min="0" max="100" step="5" value={draft.volume} onChange={(event) => setDraft((current) => ({ ...current, volume: Number(event.target.value) }))} disabled={!config.available} /></label><label>Conversação contínua<select value={draft.continuous ? "on" : "off"} onChange={(event) => setDraft((current) => ({ ...current, continuous: event.target.value === "on" }))} disabled={!config.available}><option value="off">Desativada</option><option value="on">Ativada</option></select></label></div><div className="settings-actions"><button className="details-button" onClick={() => void preview()} disabled={!config.available}><Volume2 size={14} aria-hidden="true" />Ouvir amostra</button><button className="new-mission" onClick={() => void save()} disabled={!config.available}><Check size={14} aria-hidden="true" />Salvar voz</button></div>{feedback && <p className="settings-feedback">{feedback}</p>}</section>;
}

function MemoryList({ memories, onSaved }: { memories: CognitiveMemory[]; onSaved: (config: CognitiveConfig) => void }) {
  const [editingId, setEditingId] = useState<number | null>(null);
  if (!memories.length) return <p className="empty-note">Nenhuma memória pessoal registrada. O assistente aprenderá somente fatos úteis, sem credenciais ou segredos.</p>;
  return <div className="memory-list">{memories.map((memory) => editingId === memory.memory_id ? <MemoryEditor key={memory.memory_id} memory={memory} onSaved={(next) => { onSaved(next); setEditingId(null); }} /> : <article className="memory-compact" key={memory.memory_id}><div><span className="section-kicker">{memory.category}</span><p>{memory.fact}</p><small>{memory.certainty === "confirmed" ? "confirmada pelo proprietário" : "inferência revisável"}</small></div><button className="details-button" onClick={() => setEditingId(memory.memory_id)}>Editar</button></article>)}</div>;
}

function DecisionCenter({ missions, requests, authorizationBusy, onDecide, onSelectMission }: { missions: Mission[]; requests: CapabilityRequest[]; authorizationBusy: boolean; onDecide: (request: CapabilityRequest, decision: "approve" | "reject") => void; onSelectMission: (missionId: string) => void }) {
  const missionById = new Map(missions.map((mission) => [mission.mission_id, mission]));
  const pending = requests.filter((request) => request.status === "PENDING");
  const running = missions.filter((mission) => ["RUNNING", "QUEUED", "EVALUATING", "CORRECTING", "WAITING_AUTHORIZATION", "CANCEL_REQUESTED"].includes(mission.status));
  const impediments = missions.filter((mission) => !producedDelivery(mission) && (mission.status === "FAILED" || mission.status === "RECOVERY_REQUIRED" || mission.quality_status === "REJECTED"));
  const deliveries = missions.filter((mission) => producedDelivery(mission));
  return <section className="support-panel decision-center"><div className="support-intro"><span className="section-kicker">Acompanhamento</span><h2>Central de decisões</h2><p>Autorizações, impedimentos, trabalhos em andamento e entregas são reunidos a partir dos estados reais do broker.</p></div><div className="decision-summary"><div><strong>{pending.length}</strong><span>autorizações pendentes</span></div><div><strong>{impediments.length}</strong><span>impedimentos</span></div><div><strong>{running.length}</strong><span>em execução</span></div><div><strong>{deliveries.length}</strong><span>entregas</span></div></div><section className="decision-section"><div className="settings-subhead"><div><span className="section-kicker">Aguardando decisão</span><h3>Autorizações do proprietário</h3></div><span className="event-count">{pending.length} pendentes</span></div>{pending.length === 0 ? <p className="empty-note">Nenhuma autorização pendente.</p> : <div className="decision-list">{pending.map((request) => { const mission = missionById.get(request.mission_id); return <article className="decision-row" key={request.request_id}><div><strong>{request.resource}</strong><p>{request.reason}</p><small>{mission?.objective ?? request.mission_id}</small><details><summary>Ver escopo</summary><span>Operação: {request.operation} · Origem: {request.source} · Custo: {request.cost}</span></details></div><div className="decision-actions"><button className="details-button" onClick={() => onSelectMission(request.mission_id)}>Abrir trabalho</button><button className="new-mission" disabled={authorizationBusy} onClick={() => onDecide(request, "approve")}>Aprovar</button><button className="details-button" disabled={authorizationBusy} onClick={() => onDecide(request, "reject")}>Recusar</button></div></article>; })}</div>}</section><section className="decision-section"><div className="settings-subhead"><div><span className="section-kicker">Estado operacional</span><h3>Trabalhos e impedimentos</h3></div></div><div className="decision-list">{[...running.slice(0, 5), ...impediments.slice(0, 5)].length === 0 ? <p className="empty-note">Nenhum trabalho em andamento ou impedimento registrado.</p> : [...running.slice(0, 5), ...impediments.slice(0, 5)].map((mission) => <article className="decision-row" key={`state-${mission.mission_id}`}><div><strong>{mission.objective}</strong><small>{mission.quality_status === "REJECTED" ? mission.quality_reason ?? "Entrega não aprovada" : mission.error ?? statusLabel(mission.status)}</small></div><div className="decision-actions"><StatusPill status={mission.status} qualityStatus={mission.quality_status} /><button className="details-button" onClick={() => onSelectMission(mission.mission_id)}>Abrir</button></div></article>)}</div></section><section className="decision-section"><div className="settings-subhead"><div><span className="section-kicker">Resultado</span><h3>Entregas disponíveis</h3></div></div><div className="decision-list">{deliveries.slice(0, 5).length === 0 ? <p className="empty-note">Nenhuma entrega concluída ainda.</p> : deliveries.slice(0, 5).map((mission) => <article className="decision-row" key={`delivery-${mission.mission_id}`}><div><strong>{mission.objective}</strong><small>{formatTime(mission.ended_at)} · {mission.executor}</small></div><div className="decision-actions"><StatusPill status={mission.status} qualityStatus={mission.quality_status} /><button className="details-button" onClick={() => onSelectMission(mission.mission_id)}>Abrir entrega</button></div></article>)}</div></section></section>;
}

const knowledgeKinds: Array<{ value: LearnedKnowledge["kind"], label: string }> = [
  { value: "knowledge", label: "Conhecimento" },
  { value: "skill", label: "Skill" },
  { value: "procedure", label: "Procedimento" },
  { value: "tool", label: "Ferramenta" },
  { value: "connector", label: "Conector" },
  { value: "capability", label: "Capacidade" },
];

function KnowledgeCard({ item, onSaved, onDeactivated }: { item: LearnedKnowledge; onSaved: (item: LearnedKnowledge) => void; onDeactivated: (knowledgeId: string) => void }) {
  const [draft, setDraft] = useState({ title: item.title, kind: item.kind, summary: item.summary });
  const [saving, setSaving] = useState(false);
  const [feedback, setFeedback] = useState("");
  const save = async () => {
    setSaving(true);
    setFeedback("");
    try { const result = await api.editKnowledge(item.knowledge_id, draft); onSaved(result.knowledge); setFeedback("Conhecimento corrigido."); }
    catch (cause) { setFeedback(cause instanceof Error ? cause.message : "Não foi possível corrigir o conhecimento."); }
    finally { setSaving(false); }
  };
  const deactivate = async () => {
    if (!window.confirm(`Desativar “${item.title}”? O arquivo original será preservado.`)) return;
    setSaving(true);
    try { await api.deactivateKnowledge(item.knowledge_id); onDeactivated(item.knowledge_id); }
    catch (cause) { setFeedback(cause instanceof Error ? cause.message : "Não foi possível desativar o conhecimento."); }
    finally { setSaving(false); }
  };
  return <article className="knowledge-card"><div className="settings-subhead"><div><span className="section-kicker">Conhecimento ativo</span><input className="knowledge-title" aria-label="Título do conhecimento" value={draft.title} onChange={(event) => setDraft((current) => ({ ...current, title: event.target.value }))} /><small>Missão de origem: <span className="mono">{item.source_mission_id}</span></small></div><button className="details-button" disabled={saving} onClick={() => void deactivate()}>Desativar</button></div><div className="knowledge-fields"><label>Tipo<select value={draft.kind} onChange={(event) => setDraft((current) => ({ ...current, kind: event.target.value }))}>{knowledgeKinds.map((kind) => <option key={kind.value} value={kind.value}>{kind.label}</option>)}</select></label><label className="field-wide">Resumo<textarea rows={4} value={draft.summary} onChange={(event) => setDraft((current) => ({ ...current, summary: event.target.value }))} /></label></div><small className="knowledge-source">Fontes preservadas: {item.source_paths.join(" · ")}</small><div className="settings-actions"><button className="details-button" disabled={saving} onClick={() => void save()}><Check size={14} aria-hidden="true" />{saving ? "Salvando…" : "Salvar correção"}</button>{feedback && <span className="settings-feedback">{feedback}</span>}</div></article>;
}

function KnowledgeCenter() {
  const [knowledge, setKnowledge] = useState<LearnedKnowledge[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  useEffect(() => { let cancelled = false; void api.getKnowledge().then((result) => { if (!cancelled) setKnowledge(result.knowledge); }).catch((cause) => { if (!cancelled) setError(cause instanceof Error ? cause.message : "Não foi possível carregar o conhecimento."); }).finally(() => { if (!cancelled) setLoading(false); }); return () => { cancelled = true; }; }, []);
  return <section className="support-panel knowledge-center"><div className="support-intro"><span className="section-kicker">Aprendizado validado</span><h2>Conhecimento adquirido</h2><p>Consulte e corrija o conhecimento aprovado. Desativar remove-o do contexto futuro sem apagar os arquivos originais.</p></div>{loading ? <p className="empty-note">Carregando conhecimento ativo…</p> : error ? <p className="error-callout">{error}</p> : knowledge.length === 0 ? <p className="empty-note">Nenhum conhecimento ativo foi incorporado ainda.</p> : <div className="knowledge-list">{knowledge.map((item) => <KnowledgeCard key={item.knowledge_id} item={item} onSaved={(updated) => setKnowledge((current) => current.map((entry) => entry.knowledge_id === updated.knowledge_id ? updated : entry))} onDeactivated={(id) => setKnowledge((current) => current.filter((entry) => entry.knowledge_id !== id))} />)}</div>}</section>;
}

function executorValidationLabel(status: string): string {
  return status === "passed" ? "operacional · prova aprovada" : status === "running" ? "teste em andamento" : status === "failed" ? "falha na prova" : status === "stale" ? "configuração alterada · reteste" : status === "legacy" ? "evidência anterior" : "não validado";
}

function executorValidationClass(status: string): string {
  return status === "passed" ? "" : status === "failed" || status === "stale" ? "settings-badge-error" : "settings-badge-muted";
}

function executorValidationPhase(validation: ExecutorValidation | null | undefined): string {
  if (!validation || validation.status !== "running") return "";
  return validation.phase === "preflight" ? "Verificando detecção, configuração e autenticação…" : "Executando a prova funcional no adaptador nativo…";
}

function executorAuthLabel(value: boolean | null | undefined, method: string | null | undefined): string {
  if (value === true) return "confirmada";
  if (value === false) return "ausente";
  return method ? `${method} · não observada` : "nativa · não observada";
}

function ExecutorsSettings({ config, onSaved }: { config: ExecutorConfig | null; onSaved: (config: ExecutorConfig) => void }) {
  const [selected, setSelected] = useState(config?.default ?? "codex");
  const [feedback, setFeedback] = useState("");
  const [testing, setTesting] = useState<string | null>(null);
  const [paths, setPaths] = useState<Record<string, string>>({});
  const [providerModels, setProviderModels] = useState<Record<string, { provider: string; model: string }>>({});
  useEffect(() => {
    if (config) {
      setSelected(config.default);
      setPaths(Object.fromEntries(config.executors.map((executor) => [executor.id, executor.command ?? ""])));
      setProviderModels(Object.fromEntries(config.executors.map((executor) => [executor.id, { provider: executor.provider ?? "", model: executor.model ?? "" }])));
    }
  }, [config]);
  if (!config) return <section className="settings-area-section"><p className="empty-note">Carregando executores…</p></section>;
  const save = async () => {
    try { onSaved(await api.setDefaultExecutor(selected)); setFeedback("Executor padrão salvo no SQLite local."); }
    catch (cause) { setFeedback(cause instanceof Error ? cause.message : "Não foi possível selecionar o executor."); }
  };
  const available = config.executors.filter((executor) => executor.available && executor.enabled !== false);
  const updateSettings = async (executor: ExecutorInfo, changes: { enabled?: boolean; automatic_allowed?: boolean }) => {
    try { onSaved(await api.updateExecutorSettings(executor.id, changes)); setFeedback(`${executor.name}: configuração atualizada.`); }
    catch (cause) { setFeedback(cause instanceof Error ? cause.message : "Não foi possível atualizar o executor."); }
  };
  const savePath = async (executor: ExecutorInfo) => {
    const path = (paths[executor.id] ?? "").trim();
    if (!path) { setFeedback(`${executor.name}: informe o caminho do executável.`); return; }
    try { onSaved(await api.updateExecutorSettings(executor.id, { path })); setFeedback(`${executor.name}: caminho salvo.`); }
    catch (cause) { setFeedback(cause instanceof Error ? cause.message : "Não foi possível salvar o caminho."); }
  };
  const saveProviderModel = async (executor: ExecutorInfo) => {
    const values = providerModels[executor.id] ?? { provider: "", model: "" };
    if (!values.provider.trim() || !values.model.trim()) { setFeedback(`${executor.name}: informe provedor e modelo.`); return; }
    try { onSaved(await api.updateExecutorSettings(executor.id, { provider: values.provider.trim(), model: values.model.trim() })); setFeedback(`${executor.name}: provedor e modelo salvos.`); }
    catch (cause) { setFeedback(cause instanceof Error ? cause.message : "Não foi possível salvar provedor e modelo."); }
  };
  const test = async (executor: ExecutorInfo) => {
    if (!window.confirm(`${executor.name}: o teste executará uma chamada real e poderá consumir tokens do provedor. Continuar?`)) return;
    setTesting(executor.id);
    setFeedback("");
    try {
      const started = await api.testExecutor(executor.id);
      onSaved({ executors: started.executors, default: started.default });
      let validation = started.result;
      for (let attempt = 0; validation.status === "running" && attempt < 300; attempt += 1) {
        await new Promise((resolve) => window.setTimeout(resolve, 1_000));
        const latest = await api.getExecutors();
        onSaved(latest);
        validation = latest.executors.find((item) => item.id === executor.id)?.last_validation ?? validation;
      }
      if (validation.status === "running") {
        setFeedback(`${executor.name}: a prova ainda está em execução; o cartão continuará mostrando o estado real.`);
      } else if (validation.ok) {
        setFeedback(`${executor.name}: prova funcional aprovada; resposta e arquivo de verificação confirmados.`);
      } else {
        setFeedback(`${executor.name}: ${validation.error ?? "prova funcional não confirmada."}${validation.guidance ? ` Orientação: ${validation.guidance}` : ""}`);
      }
    } catch (cause) { setFeedback(cause instanceof Error ? cause.message : "Não foi possível testar o executor."); }
    finally { setTesting(null); }
  };
  return <section className="settings-area-section"><div className="settings-subhead"><div><span className="section-kicker">Operação</span><h3>Executores disponíveis</h3></div><span className="settings-badge">{available.length} habilitados</span></div><p className="settings-feedback">Testar executa uma chamada real, curta e controlada; confirme no botão porque o provedor poderá consumir tokens.</p><div className="cognitive-form"><label>Executor padrão<select value={selected} onChange={(event) => setSelected(event.target.value)} disabled={!available.length}>{available.map((executor) => <option key={executor.id} value={executor.id}>{executor.name}</option>)}</select></label></div><div className="executor-list">{config.executors.map((executor) => { const validation = executor.last_validation; const validationStatus = validation?.status === "running" ? "running" : executor.validation_status ?? (executor.operational ? "legacy" : "not_tested"); const evidence = validation?.evidence; return <article className="executor-card" key={executor.id}><div><strong>{executor.name}</strong><small>{executor.description}</small><div className="executor-checks"><span>Detecção: {executor.detected ? "detectado" : "ausente"}</span><span>Configuração: {executor.configured ? "configurada" : "incompleta"}</span><span>Autenticação: {executorAuthLabel(executor.authenticated, executor.auth_method)}</span></div>{executor.provider && <small className="mono">Provedor: {executor.provider}</small>}{executor.model && <small className="mono">Modelo: {executor.model}</small>}{executor.version && <small className="mono">Versão detectada: {executor.version}</small>}<label className="executor-path">Caminho do executável/runtime<input value={paths[executor.id] ?? executor.command ?? ""} onChange={(event) => setPaths((current) => ({ ...current, [executor.id]: event.target.value }))} /></label>{(executor.id === "cline" || executor.id === "goose") && <div className="executor-provider-fields"><label>Provedor<input value={providerModels[executor.id]?.provider ?? ""} onChange={(event) => setProviderModels((current) => ({ ...current, [executor.id]: { ...(current[executor.id] ?? { provider: "", model: "" }), provider: event.target.value } }))} /></label><label>Modelo<input value={providerModels[executor.id]?.model ?? ""} onChange={(event) => setProviderModels((current) => ({ ...current, [executor.id]: { ...(current[executor.id] ?? { provider: "", model: "" }), model: event.target.value } }))} /></label></div>}<div className="executor-options"><label><input type="checkbox" checked={executor.enabled !== false} onChange={(event) => void updateSettings(executor, { enabled: event.target.checked })} /> Habilitado</label><label><input type="checkbox" checked={executor.automatic_allowed === true} onChange={(event) => void updateSettings(executor, { automatic_allowed: event.target.checked })} /> Seleção automática</label></div>{validation && <div className={`executor-validation ${validationStatus}`} role="status" aria-live="polite"><strong>{executorValidationLabel(validationStatus)}</strong>{validationStatus === "running" && <small>{executorValidationPhase(validation)}</small>}{validation.completed_at && <small>Última validação: {formatTime(validation.completed_at)}</small>}{validation.status === "passed" && evidence && <small>Execução verificada · arquivo e resposta confirmados{typeof evidence.duration_seconds === "number" ? ` · ${evidence.duration_seconds}s` : ""}</small>}{validation.error && <small className="executor-error">{validation.error}</small>}{validation.guidance && <small className="executor-guidance">Orientação: {validation.guidance}</small>}</div>}</div><div className="executor-card-actions"><span className={`settings-badge ${executorValidationClass(validationStatus)}`}>{executorValidationLabel(validationStatus)}</span><span className={`settings-badge ${executor.available ? "" : "settings-badge-error"}`}>{executor.configuration ?? (executor.available ? "disponível" : "indisponível")}</span><button className="details-button" onClick={() => void savePath(executor)}>Salvar caminho</button>{(executor.id === "cline" || executor.id === "goose") && <button className="details-button" onClick={() => void saveProviderModel(executor)}>Salvar provedor/modelo</button>}<button className="details-button" onClick={() => void test(executor)} disabled={testing !== null}><Check size={14} aria-hidden="true" />{testing === executor.id ? "Testando…" : "Testar"}</button></div></article>; })}</div><div className="settings-actions"><button className="new-mission" onClick={() => void save()} disabled={!available.length}><Check size={14} aria-hidden="true" />Salvar executor padrão</button></div>{feedback && <p className="settings-feedback">{feedback}</p>}<p className="settings-feedback">A execução continua separada do modelo cognitivo. Cada executor conserva seus próprios Skills, plugins, MCP e autenticação; provedor/modelo editáveis usam a configuração do adaptador sem copiar credenciais.</p></section>;
}

function CognitiveSettings({ config, voice, executors, voiceController, theme, fontScale, onThemeToggle, onFontScaleToggle, onSaved, onExecutorsSaved, onVoiceSaved }: { config: CognitiveConfig | null; voice: VoiceConfig | null; executors: ExecutorConfig | null; voiceController: VoiceController; theme: Theme; fontScale: "normal" | "large"; onThemeToggle: () => void; onFontScaleToggle: () => void; onSaved: (config: CognitiveConfig) => void; onExecutorsSaved: (config: ExecutorConfig) => void; onVoiceSaved: (config: VoiceConfig) => void }) {
  const [area, setArea] = useState<SettingsArea>("intelligence");
  const [selectedId, setSelectedId] = useState(config?.active_profile ?? "");
  const [draft, setDraft] = useState({ id: "", name: "", adapter: "openai_chat", base_url: "", model: "", api_key: "", credential_env: "", temperature: 0.7, timeout: 180, max_output_tokens: 2048 });
  const [identityDraft, setIdentityDraft] = useState({ owner_name: config?.identity.owner_name ?? "Romel", assistant_name: config?.identity.assistant_name ?? "Jarvis", prompt: config?.identity.prompt ?? "", memory_enabled: config?.identity.memory_enabled ?? true });
  const [feedback, setFeedback] = useState("");
  const [saving, setSaving] = useState(false);
  const selected = config?.profiles.find((profile) => profile.id === selectedId);
  const isNew = selectedId === "__new__";
  const areas: Array<{ id: SettingsArea; label: string }> = [
    { id: "appearance", label: "Aparência" },
    { id: "intelligence", label: "Inteligência" },
    { id: "personality", label: "Personalidade" },
    { id: "memory", label: "Memória" },
    { id: "voice", label: "Voz" },
    { id: "executors", label: "Executores" },
  ];

  useEffect(() => {
    if (!config) return;
    const nextId = selectedId || config.active_profile || config.profiles[0]?.id || "__new__";
    const profile = config.profiles.find((item) => item.id === nextId);
    setSelectedId(nextId);
    setDraft(profile ? { id: profile.id, name: profile.name, adapter: profile.adapter, base_url: profile.base_url, model: profile.model, api_key: "", credential_env: profile.credential_env_ref && profile.credential_env_ref !== "None" ? profile.credential_env_ref : "", temperature: profile.temperature, timeout: profile.timeout, max_output_tokens: profile.max_output_tokens } : { id: "", name: "", adapter: "openai_chat", base_url: "", model: "", api_key: "", credential_env: "", temperature: 0.7, timeout: 180, max_output_tokens: 2048 });
    setIdentityDraft({ owner_name: config.identity.owner_name, assistant_name: config.identity.assistant_name ?? "Jarvis", prompt: config.identity.prompt, memory_enabled: config.identity.memory_enabled });
  }, [config, selectedId]);

  if (!config) return <section className="support-panel"><div className="loading-state"><span>Carregando configuração cognitiva…</span></div></section>;
  const update = (key: string, value: string | number) => setDraft((current) => ({ ...current, [key]: value }));
  const saveTestActivate = async () => {
    setSaving(true);
    setFeedback("");
    try {
      const values = { ...draft, temperature: Number(draft.temperature), timeout: Number(draft.timeout), max_output_tokens: Number(draft.max_output_tokens), api_key: draft.api_key || undefined, credential_env: draft.credential_env || null };
      let profileId = draft.id;
      if (isNew) {
        const created = await api.addCognitiveProfile(values);
        const createdProfile = created.profiles.find((profile) => profile.name === draft.name);
        if (!createdProfile) throw new Error("O novo perfil não foi localizado após o salvamento.");
        profileId = createdProfile.id;
        setSelectedId(profileId);
        onSaved(created);
      }
      const activation = await api.saveTestActivateCognitiveProfile(profileId, isNew ? {} : values);
      onSaved(activation.config);
      const modelCount = activation.result.model_count;
      setFeedback(typeof modelCount === "number" ? `Conexão aprovada: ${modelCount} modelos encontrados. Perfil ativado.` : "Conexão aprovada. Perfil ativado.");
    } catch (cause) {
      const message = cause instanceof Error ? cause.message : "Não foi possível salvar, testar e ativar o perfil.";
      setFeedback(`${message} O perfil anterior permanece ativo.`);
    } finally {
      setSaving(false);
    }
  };
  const saveIdentity = async () => {
    try {
      onSaved(await api.updateCognitiveIdentity(identityDraft));
      setFeedback("Personalidade salva no SQLite local.");
    } catch (cause) {
      setFeedback(cause instanceof Error ? cause.message : "Não foi possível salvar a personalidade.");
    }
  };
  return (
    <section className="support-panel cognitive-settings">
      <div className="support-intro"><span className="section-kicker">Configuração do assistente</span><h2>Inteligência do MELO ONE</h2><p>Escolha uma área por vez. A tecnologia permanece administrada pelo assistente, enquanto credenciais e memória continuam protegidas no backend.</p></div>
      <nav className="settings-area-nav" aria-label="Áreas de configuração">
        {areas.map((item) => <button key={item.id} className={area === item.id ? "settings-area active" : "settings-area"} aria-current={area === item.id ? "page" : undefined} onClick={() => { setArea(item.id); setFeedback(""); }}>{item.label}</button>)}
      </nav>
       {area === "appearance" && <section className="settings-area-section appearance-settings"><div className="settings-subhead"><div><span className="section-kicker">Preferências visuais</span><h3>Uma superfície confortável para acompanhar o trabalho</h3></div><span className="settings-badge">persistente</span></div><div className="cognitive-form"><label>Tema<select value={theme} onChange={(event) => { if (event.target.value !== theme) onThemeToggle(); }}><option value="dark">Escuro</option><option value="light">Claro</option></select></label><label>Tamanho do texto<select value={fontScale} onChange={(event) => { if (event.target.value !== fontScale) onFontScaleToggle(); }}><option value="normal">Padrão</option><option value="large">Maior</option></select></label></div><p className="settings-feedback">Tema e tamanho do texto ficam salvos neste computador. As cores dos estados continuam acompanhadas por texto para não depender apenas de contraste ou movimento.</p></section>}
       {area === "intelligence" && <section className="settings-area-section provider-settings"><div className="settings-subhead"><div><span className="section-kicker">Modelo cognitivo</span><h3>Perfil selecionado</h3></div>{selected && <span className={`settings-badge ${config.active_profile === selected.id ? "" : "settings-badge-muted"}`}>{config.active_profile === selected.id ? "ativo" : "disponível"}</span>}</div><div className="settings-toolbar"><label>Perfil selecionado<select aria-label="Perfil cognitivo" value={selectedId} onChange={(event) => setSelectedId(event.target.value)}>{config.profiles.map((profile) => <option key={profile.id} value={profile.id}>{profile.name} · {profile.model}</option>)}<option value="__new__">Novo perfil</option></select></label></div><div className="cognitive-form"><label>Provedor<input value={draft.name} onChange={(event) => update("name", event.target.value)} placeholder="Agnes" /></label><label>Modelo<input value={draft.model} onChange={(event) => update("model", event.target.value)} placeholder="agnes-3.0-flash" /></label><label className="field-wide">URL da API<input value={draft.base_url} onChange={(event) => update("base_url", event.target.value)} placeholder="https://endpoint-real/v1" /></label><label>Chave API<input type="password" autoComplete="new-password" value={draft.api_key} onChange={(event) => update("api_key", event.target.value)} placeholder={selected?.credential_configured ? "Chave protegida · deixe vazio para manter" : "cpk… ou outra chave do provedor"} /><small>A chave nunca é devolvida à interface.</small></label></div><details className="advanced-settings"><summary>Configurações avançadas</summary><div className="cognitive-form"><label>Adaptador<select value={draft.adapter} onChange={(event) => update("adapter", event.target.value)}><option value="openai_chat">OpenAI Compatible</option><option value="ollama">Ollama local</option></select></label><label>Variável de ambiente<input value={draft.credential_env} onChange={(event) => update("credential_env", event.target.value)} placeholder="opcional" /></label><label>Temperatura<input type="number" min="0" max="2" step="0.1" value={draft.temperature} onChange={(event) => update("temperature", event.target.value)} /></label><label>Limite de saída<input type="number" min="256" step="256" value={draft.max_output_tokens} onChange={(event) => update("max_output_tokens", event.target.value)} /></label><label>Timeout (s)<input type="number" min="1" step="1" value={draft.timeout} onChange={(event) => update("timeout", event.target.value)} /></label></div></details><div className="settings-actions"><button className="new-mission" onClick={() => void saveTestActivate()} disabled={saving}><Check size={15} aria-hidden="true" />{saving ? "Verificando…" : "Salvar, testar e ativar"}</button></div>{feedback && <p className="settings-feedback">{feedback}</p>}</section>}
      {area === "personality" && <section className="settings-area-section identity-settings"><div className="settings-subhead"><div><span className="section-kicker">Personalidade</span><h3>Como o assistente deve acompanhar você</h3></div><span className="settings-badge">persistente</span></div><div className="cognitive-form"><label>Nome do proprietário<input value={identityDraft.owner_name} onChange={(event) => setIdentityDraft((current) => ({ ...current, owner_name: event.target.value }))} placeholder="Seu nome" /></label><label>Nome do assistente<input value={identityDraft.assistant_name} onChange={(event) => setIdentityDraft((current) => ({ ...current, assistant_name: event.target.value }))} placeholder="Nome do assistente" /></label><label>Memória pessoal<select value={identityDraft.memory_enabled ? "on" : "off"} onChange={(event) => setIdentityDraft((current) => ({ ...current, memory_enabled: event.target.value === "on" }))}><option value="on">Ativada · SQLite</option><option value="off">Desativada</option></select></label><label className="field-wide">Prompt de identidade<textarea rows={10} value={identityDraft.prompt} onChange={(event) => setIdentityDraft((current) => ({ ...current, prompt: event.target.value }))} /></label></div><div className="settings-actions"><button className="new-mission" onClick={() => void saveIdentity()}><Check size={15} aria-hidden="true" />Salvar personalidade</button></div>{feedback && <p className="settings-feedback">{feedback}</p>}</section>}
      {area === "memory" && <section className="settings-area-section memory-settings"><div className="settings-subhead"><div><span className="section-kicker">Conhecimento pessoal</span><h3>Memórias registradas</h3></div><span className="event-count">{config.memories.length} itens</span></div><MemoryList memories={config.memories} onSaved={onSaved} /></section>}
      {area === "voice" && <VoiceSettings config={voice} controller={voiceController} onSaved={onVoiceSaved} />}
      {area === "executors" && <ExecutorsSettings config={executors} onSaved={onExecutorsSaved} />}
    </section>
  );
}

function BottomDock({ view, fontScale, detailsOpen, onView, onHistory, onDeliveries, onDetails, onDelete, onFontScaleToggle }: { view: View; fontScale: "normal" | "large"; detailsOpen: boolean; onView: (view: View) => void; onHistory: () => void; onDeliveries: () => void; onDetails: () => void; onDelete: () => void; onFontScaleToggle: () => void }) {
  const [expanded, setExpanded] = useState(false);
  const itemClass = (active: boolean) => `dock-item${active ? " active" : ""}`;
  return (
    <nav className="bottom-dock" aria-label="Acessos rápidos">
      <div className="dock-inner">
        <button className={itemClass(view === "mission")} onClick={() => onView("mission")} aria-label="Operação"><Inbox size={15} aria-hidden="true" /><span>Operação</span></button>
        <button className="dock-item" onClick={onHistory} aria-label="Histórico"><History size={15} aria-hidden="true" /><span>Histórico</span></button>
        <button className="dock-item" onClick={onDeliveries} aria-label="Entregas"><Archive size={15} aria-hidden="true" /><span>Entregas</span></button>
        <button className={itemClass(view === "specialties")} onClick={() => onView("specialties")} aria-label="Ferramentas profissionais"><LayoutGrid size={15} aria-hidden="true" /><span>Ferramentas</span></button>
        <button className={itemClass(view === "settings")} onClick={() => onView("settings")} aria-label="Configurações"><Settings2 size={15} aria-hidden="true" /><span>Configurações</span></button>
        <button className="dock-item dock-more" onClick={() => setExpanded((current) => !current)} aria-expanded={expanded} aria-label={expanded ? "Ocultar mais acessos" : "Mostrar mais acessos"}><MoreHorizontal size={16} aria-hidden="true" /><span>Mais</span></button>
      </div>
      {expanded && <div className="dock-secondary" role="group" aria-label="Acessos adicionais">
        <button className={itemClass(view === "decisions")} onClick={() => onView("decisions")}><ListChecks size={14} aria-hidden="true" />Decisões</button>
        <button className={itemClass(view === "knowledge")} onClick={() => onView("knowledge")}><BookOpen size={14} aria-hidden="true" />Conhecimento</button>
        <button className="dock-item" onClick={onDetails} aria-pressed={detailsOpen}><Code2 size={14} aria-hidden="true" />Detalhes técnicos</button>
        <button className="dock-item" onClick={onFontScaleToggle} aria-pressed={fontScale === "large"}><Type size={14} aria-hidden="true" />Texto {fontScale === "large" ? "maior" : "padrão"}</button>
        <button className="dock-item dock-danger" onClick={onDelete}><Trash2 size={14} aria-hidden="true" />Excluir conversa</button>
      </div>}
    </nav>
  );
}

function SetupPanel({ config, onSaved }: { config: CognitiveConfig; onSaved: (config: CognitiveConfig) => void }) {
  const existing = config.profiles.find((profile) => profile.id === config.active_profile) ?? config.profiles[0];
  const [step, setStep] = useState(1);
  const [ownerName, setOwnerName] = useState("");
  const [assistantName, setAssistantName] = useState(config.identity.assistant_name ?? "Jarvis");
  const [draft, setDraft] = useState({
    id: existing?.id ?? "",
    name: existing?.name ?? "Agnes",
    adapter: existing?.adapter ?? "openai_chat",
    base_url: existing?.base_url ?? "",
    model: existing?.model ?? "agnes-3.0-flash",
    credential_env: existing?.credential_env_ref ?? "",
  });
  const [apiKey, setApiKey] = useState("");
  const [feedback, setFeedback] = useState("");
  const [saving, setSaving] = useState(false);
  const [completed, setCompleted] = useState<CognitiveConfig | null>(null);
  const update = (key: string, value: string) => setDraft((current) => ({ ...current, [key]: value }));

  const continueTo = (next: number) => {
    setFeedback("");
    if (step === 1 && !ownerName.trim()) { setFeedback("Informe como devemos chamar você."); return; }
    if (step === 2 && !assistantName.trim()) { setFeedback("Informe um nome para o assistente."); return; }
    setStep(next);
  };

  const configure = async () => {
    if (!draft.name.trim() || !draft.model.trim() || !draft.base_url.trim()) { setFeedback("Informe provedor, URL da API e modelo."); return; }
    if (draft.adapter !== "ollama" && !apiKey.trim() && !existing?.credential_configured && !draft.credential_env) { setFeedback("Informe a chave API para testar a conexão."); return; }
    setSaving(true);
    setFeedback("");
    try {
      await api.updateCognitiveIdentity({ owner_name: ownerName.trim(), assistant_name: assistantName.trim(), memory_enabled: true });
      const values = { name: draft.name.trim(), adapter: draft.adapter, base_url: draft.base_url.trim(), model: draft.model.trim(), credential_env: draft.credential_env || null, api_key: apiKey.trim() || undefined, temperature: 0.7, timeout: 180, max_output_tokens: 2048 };
      let profileId = draft.id;
      if (!profileId) {
        const created = await api.addCognitiveProfile(values);
        const createdProfile = created.profiles.find((profile) => profile.name === values.name);
        if (!createdProfile) throw new Error("O perfil não foi localizado após o salvamento.");
        profileId = createdProfile.id;
      }
      const activation = await api.saveTestActivateCognitiveProfile(profileId, values);
      const finalConfig = await api.updateCognitiveIdentity({ owner_name: ownerName.trim(), assistant_name: assistantName.trim(), memory_enabled: true, setup_complete: true });
      setCompleted(finalConfig ?? activation.config);
      setStep(4);
    } catch (cause) {
      setFeedback(cause instanceof Error ? `${cause.message} O perfil anterior permanece ativo.` : "Não foi possível preparar o ambiente.");
    } finally {
      setSaving(false);
    }
  };

  if (completed) return <section className="setup-panel"><div className="setup-mark">M</div><span className="section-kicker">Ambiente preparado</span><h2>Bem-vindo ao MELO ONE</h2><p>Seu assistente está configurado e a conexão com a inteligência foi verificada.</p><button className="new-mission" onClick={() => onSaved(completed)}><Check size={15} aria-hidden="true" />Tudo pronto. Vamos conversar.</button></section>;
  return <section className="setup-panel"><div className="setup-mark">M</div><span className="section-kicker">Primeira configuração</span><h2>Bem-vindo ao MELO ONE</h2><p className="setup-lead">Sua inteligência pessoal de trabalho. Vamos preparar o ambiente em poucos passos.</p><div className="setup-progress" aria-label={`Etapa ${Math.min(step, 3)} de 3`}>{[1, 2, 3].map((item) => <span key={item} className={item <= step ? "active" : ""} />)}</div>{step === 1 && <div className="setup-step"><h3>Como devemos chamar você?</h3><label>Seu nome<input autoFocus value={ownerName} onChange={(event) => setOwnerName(event.target.value)} placeholder="Seu nome" /></label><button className="new-mission" onClick={() => continueTo(2)}>Continuar<ChevronRight size={15} aria-hidden="true" /></button></div>}{step === 2 && <div className="setup-step"><h3>Qual nome deseja dar ao seu assistente?</h3><label>Nome do assistente<input autoFocus value={assistantName} onChange={(event) => setAssistantName(event.target.value)} placeholder="Jarvis" /></label><button className="new-mission" onClick={() => continueTo(3)}>Continuar<ChevronRight size={15} aria-hidden="true" /></button></div>}{step === 3 && <div className="setup-step"><h3>Configure sua inteligência artificial</h3><div className="cognitive-form"><label>Provedor<input value={draft.name} onChange={(event) => update("name", event.target.value)} placeholder="Agnes" /></label><label>Modelo<input value={draft.model} onChange={(event) => update("model", event.target.value)} placeholder="agnes-3.0-flash" /></label><label className="field-wide">URL da API<input value={draft.base_url} onChange={(event) => update("base_url", event.target.value)} placeholder="https://endpoint-real/v1" /></label><label className="field-wide">Chave API<input type="password" autoComplete="new-password" value={apiKey} onChange={(event) => setApiKey(event.target.value)} placeholder={existing?.credential_configured ? "Chave protegida · deixe vazio para manter" : "Informe a chave do provedor"} /><small>A chave será protegida no computador e nunca aparece no histórico.</small></label></div><button className="new-mission" onClick={() => void configure()} disabled={saving}><Check size={15} aria-hidden="true" />{saving ? "Preparando ambiente…" : "Salvar, testar e preparar"}</button></div>}{feedback && <p className="settings-feedback setup-feedback">{feedback}</p>}<p className="setup-note">Você não precisa conhecer Python, Node.js, SQLite ou comandos de terminal para começar.</p></section>;
}

function categoryLabel(category: string): string {
  return { audiovisual: "Audiovisual", audio: "Áudio", engineering_development: "Engenharia e desenvolvimento", digital_experiences: "Experiências digitais", documents_automation: "Documentos e automações", research_intelligence: "Pesquisa e inteligência" }[category] ?? category;
}

function normalizeCatalogSearch(value: string): string {
  return value.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLocaleLowerCase();
}

function CapabilityCatalogPanel() {
  const [capabilities, setCapabilities] = useState<CapabilityRecord[]>([]);
  const [query, setQuery] = useState("");
  const [category, setCategory] = useState("");
  const [state, setState] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let cancelled = false;
    void api.getCapabilities().then((result) => { if (!cancelled) setCapabilities(result.capabilities); }).catch((cause) => { if (!cancelled) setError(cause instanceof Error ? cause.message : "Não foi possível carregar o catálogo."); }).finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, []);
  const visible = useMemo(() => capabilities.filter((item) => {
    const searchable = normalizeCatalogSearch(`${item.name} ${item.description} ${item.purpose} ${item.examples.join(" ")}`);
    const terms = normalizeCatalogSearch(query).split(/\s+/).filter(Boolean);
    return (!terms.length || terms.every((term) => searchable.includes(term))) && (!category || item.category === category) && (!state || item.project_state === state);
  }), [capabilities, category, query, state]);
  return <section className="support-panel capability-catalog"><div className="support-intro"><span className="section-kicker">Ferramentas profissionais</span><h2>Catálogo de Capacidades</h2><p>Jarvis consulta este índice antes de concluir que um trabalho não pode ser realizado. O catálogo informa capacidade, executor e limites; a execução continua pela conversa.</p></div><div className="catalog-toolbar"><label>Pesquisar<input aria-label="Pesquisar capacidades" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Ex.: vídeo vertical, voz, PDF" /></label><label>Categoria<select aria-label="Filtrar por categoria" value={category} onChange={(event) => setCategory(event.target.value)}><option value="">Todas</option>{["audiovisual", "audio", "engineering_development", "digital_experiences", "documents_automation", "research_intelligence"].map((item) => <option key={item} value={item}>{categoryLabel(item)}</option>)}</select></label><label>Estado<select aria-label="Filtrar por estado" value={state} onChange={(event) => setState(event.target.value)}><option value="">Todos</option>{["Ativo", "Em avaliação", "Em desenvolvimento", "Referência", "Indisponível"].map((item) => <option key={item} value={item}>{item}</option>)}</select></label></div>{loading ? <p className="empty-note">Consultando catálogo read-only…</p> : error ? <p className="error-callout">{error}</p> : <div className="capability-grid">{visible.map((item) => <article className="capability-card" key={item.capability_id}><div className="capability-card-head"><div><span className="section-kicker">{categoryLabel(item.category)}</span><h3>{item.name}</h3></div><span className={`capability-state capability-state-${item.project_state.toLocaleLowerCase().replaceAll(" ", "-")}`}>{item.project_state}</span></div><p>{item.description}</p><small>Capacidade: {item.capability_state.replaceAll("_", " ")} · Executor: {item.executor_state.replaceAll("_", " ")}</small><details><summary>Detalhes técnicos</summary><dl className="capability-facts"><dt>Finalidade</dt><dd>{item.purpose}</dd><dt>Exemplos</dt><dd>{item.examples.length ? item.examples.join(" · ") : "—"}</dd><dt>Requisitos</dt><dd>{item.requirements.length ? item.requirements.join(" · ") : "—"}</dd><dt>Entradas/saídas</dt><dd>{item.formats_supported.length ? item.formats_supported.join(" · ") : "—"}</dd><dt>Limitações</dt><dd>{item.limitations.length ? item.limitations.join(" · ") : "—"}</dd><dt>Diretório</dt><dd>{item.directory ?? "não localizado"}</dd></dl></details></article>)}</div>}{!loading && !error && visible.length === 0 && <p className="empty-note">Nenhuma capacidade corresponde aos filtros.</p>}</section>;
}

function SupportPanel({ kind, cognitive, voice, executors, voiceController, theme, fontScale, missions, requests, authorizationBusy, onThemeToggle, onFontScaleToggle, onCognitiveSaved, onExecutorsSaved, onVoiceSaved, onDecide, onSelectMission }: { kind: Exclude<View, "mission">; cognitive: CognitiveConfig | null; voice: VoiceConfig | null; executors: ExecutorConfig | null; voiceController: VoiceController; theme: Theme; fontScale: "normal" | "large"; missions: Mission[]; requests: CapabilityRequest[]; authorizationBusy: boolean; onThemeToggle: () => void; onFontScaleToggle: () => void; onCognitiveSaved: (config: CognitiveConfig) => void; onExecutorsSaved: (config: ExecutorConfig) => void; onVoiceSaved: (config: VoiceConfig) => void; onDecide: (request: CapabilityRequest, decision: "approve" | "reject") => void; onSelectMission: (missionId: string) => void }) {
  if (kind === "specialties") return <CapabilityCatalogPanel />;
  if (kind === "decisions") return <DecisionCenter missions={missions} requests={requests} authorizationBusy={authorizationBusy} onDecide={onDecide} onSelectMission={onSelectMission} />;
  if (kind === "knowledge") return <KnowledgeCenter />;
  return <CognitiveSettings config={cognitive} voice={voice} executors={executors} voiceController={voiceController} theme={theme} fontScale={fontScale} onThemeToggle={onThemeToggle} onFontScaleToggle={onFontScaleToggle} onSaved={onCognitiveSaved} onExecutorsSaved={onExecutorsSaved} onVoiceSaved={onVoiceSaved} />;
}

function App() {
  const [missions, setMissions] = useState<Mission[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [view, setView] = useState<View>("mission");
  const [theme, setTheme] = useState<Theme>(() => window.localStorage.getItem("melo-one-theme") === "light" ? "light" : "dark");
  const [fontScale, setFontScale] = useState<"normal" | "large">(() => window.localStorage.getItem("melo-one-font-scale") === "large" ? "large" : "normal");
  const [sidebarCollapsed, setSidebarCollapsed] = useState(() => window.localStorage.getItem("melo-one-sidebar-collapsed") === "true");
  const [sidebarWidth, setSidebarWidth] = useState(() => {
    const stored = Number(window.localStorage.getItem("melo-one-sidebar-width"));
    return Number.isFinite(stored) ? Math.min(360, Math.max(184, stored)) : 224;
  });
  const [railWidth, setRailWidth] = useState(() => {
    const stored = Number(window.localStorage.getItem("melo-one-rail-width"));
    return Number.isFinite(stored) ? Math.min(420, Math.max(270, stored)) : 304;
  });
  const [artifacts, setArtifacts] = useState<Artifact[]>([]);
  const [events, setEvents] = useState<EventRecord[]>([]);
  const [capabilityRequests, setCapabilityRequests] = useState<CapabilityRequest[]>([]);
  const [decisionRequests, setDecisionRequests] = useState<CapabilityRequest[]>([]);
  const [authorizationBusy, setAuthorizationBusy] = useState(false);
  const [qualityBusy, setQualityBusy] = useState(false);
  const [cognitive, setCognitive] = useState<CognitiveConfig | null>(null);
  const [executors, setExecutors] = useState<ExecutorConfig | null>(null);
  const [lastProvider, setLastProvider] = useState<CognitiveReply["provider"] | null>(null);
  const [voiceConfig, setVoiceConfig] = useState<VoiceConfig | null>(null);
  const [conversationMessages, setConversationMessages] = useState<CognitiveMessage[]>([]);
  const [conversationReady, setConversationReady] = useState(false);
  const [conversationId, setConversationId] = useState("");
  const [conversationRevision, setConversationRevision] = useState(0);
  const [showDetails, setShowDetails] = useState(false);
  const [missionRailOpen, setMissionRailOpen] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const selectedMission = missions.find((mission) => mission.mission_id === selectedId) ?? null;
  const pendingCapabilityRequest = capabilityRequests.find((request) => request.status === "PENDING") ?? null;
  const needsSetup = cognitive !== null && !cognitive.setup_complete;
  const assistantName = cognitive?.identity.assistant_name ?? "Jarvis";
  const voice = useJarvisVoice(voiceConfig);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    window.localStorage.setItem("melo-one-theme", theme);
  }, [theme]);

  useEffect(() => {
    document.documentElement.dataset.fontScale = fontScale;
    window.localStorage.setItem("melo-one-font-scale", fontScale);
  }, [fontScale]);

  useEffect(() => {
    window.localStorage.setItem("melo-one-sidebar-collapsed", String(sidebarCollapsed));
  }, [sidebarCollapsed]);

  useEffect(() => {
    window.localStorage.setItem("melo-one-sidebar-width", String(sidebarWidth));
  }, [sidebarWidth]);

  useEffect(() => {
    window.localStorage.setItem("melo-one-rail-width", String(railWidth));
  }, [railWidth]);

  const refreshMissions = useCallback(async () => {
    try {
      const response = await api.listMissions();
      setMissions(response.missions);
      setError(null);
      setSelectedId((current) => current && response.missions.some((mission) => mission.mission_id === current) ? current : null);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Não foi possível conectar ao MELO ONE local.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void refreshMissions(); }, [refreshMissions]);
  useEffect(() => {
    const timer = window.setInterval(() => void refreshMissions(), 5000);
    return () => window.clearInterval(timer);
  }, [refreshMissions]);

  useEffect(() => {
    let cancelled = false;
    void api.getLatestConversation().then(({ conversation_id }) => {
      if (cancelled) return;
      const next = conversation_id || window.localStorage.getItem("jarvis-conversation-id") || makeId("jarvis");
      window.localStorage.setItem("jarvis-conversation-id", next);
      setConversationId(next);
    }).catch(() => {
      if (cancelled) return;
      const next = window.localStorage.getItem("jarvis-conversation-id") || makeId("jarvis");
      window.localStorage.setItem("jarvis-conversation-id", next);
      setConversationId(next);
    });
    return () => { cancelled = true; };
  }, []);

  useEffect(() => {
    let cancelled = false;
    void api.getVoiceConfig().then((config) => { if (!cancelled) setVoiceConfig(config); }).catch(() => {
      if (!cancelled) setVoiceConfig({ provider: "Microsoft Edge TTS", input: "Faster-Whisper local · Electron", available: false, error: "Reconhecimento local indisponível; o texto continua funcionando.", selected_voice: "pt-BR-AntonioNeural", rate: 0, volume: 100, auto_speak: false, continuous: false, voices: [], recognition: { provider: "Faster-Whisper local · Electron", model: "large-v3-turbo", available: false, error: "Reconhecimento local indisponível" } });
    });
    return () => { cancelled = true; };
  }, []);

  useEffect(() => {
    if (!conversationId) return;
    let cancelled = false;
    void api.getExecutors().then((config) => { if (!cancelled) setExecutors(config); }).catch(() => undefined);
    return () => { cancelled = true; };
  }, [conversationId]);

  useEffect(() => {
    if (view !== "decisions") return;
    let cancelled = false;
    const refresh = () => void api.listCapabilityRequests().then((response) => { if (!cancelled) setDecisionRequests(response.requests); }).catch(() => undefined);
    refresh();
    const timer = window.setInterval(refresh, 5000);
    return () => { cancelled = true; window.clearInterval(timer); };
  }, [view]);

  useEffect(() => {
    if (!conversationId) return;
    let cancelled = false;
    setConversationReady(false);
    void Promise.all([api.getCognitiveConfig(), api.getConversation(conversationId)]).then(([config, history]) => {
      if (cancelled) return;
      setCognitive(config);
      setConversationMessages(history.messages);
      setSelectedId(conversationMissionId(history.messages));
      setConversationReady(true);
    }).catch((cause) => {
      if (cancelled) return;
      setError(cause instanceof Error ? cause.message : "Não foi possível carregar a inteligência do MELO ONE.");
      setConversationReady(true);
    });
    return () => { cancelled = true; };
  }, [conversationId]);

  const previousView = useRef<View>("mission");
  useEffect(() => {
    const returnedToConversation = view === "mission" && previousView.current !== "mission";
    previousView.current = view;
    if (!returnedToConversation) return;
    let cancelled = false;
    void api.getConversation(conversationId).then((history) => {
      if (cancelled) return;
      setConversationMessages(history.messages);
      setSelectedId(conversationMissionId(history.messages));
      setConversationRevision((current) => current + 1);
    }).catch(() => undefined);
    return () => { cancelled = true; };
  }, [view, conversationId]);

  useEffect(() => {
    if (!selectedId) {
      setArtifacts([]);
      setEvents([]);
      setCapabilityRequests([]);
      return;
    }
    let cancelled = false;
    const refreshMissionEvidence = () => void Promise.all([api.getArtifacts(selectedId), api.getEvents(selectedId), api.getCapabilityRequests(selectedId)]).then(([artifactResponse, eventResponse, requestResponse]) => {
      if (cancelled) return;
      setArtifacts(artifactResponse.artifacts);
      setEvents(eventResponse.events);
      setCapabilityRequests(requestResponse.requests);
    }).catch(() => undefined);
    refreshMissionEvidence();
    const requestTimer = window.setInterval(refreshMissionEvidence, 5000);
    const source = new EventSource(`/api/missions/${encodeURIComponent(selectedId)}/events/stream`);
    const handleStatus = (event: MessageEvent<string>) => {
      const payload = JSON.parse(event.data) as { mission: Mission };
      setMissions((current) => current.map((mission) => mission.mission_id === payload.mission.mission_id ? payload.mission : mission));
    };
    const handleEvent = (event: MessageEvent<string>) => {
      const payload = JSON.parse(event.data) as EventRecord;
      setEvents((current) => {
        const merged = new Map(current.map((item) => [item.sequence, item]));
        merged.set(payload.sequence, payload);
        return [...merged.values()].sort((left, right) => left.sequence - right.sequence);
      });
    };
    const handleDone = (event: MessageEvent<string>) => {
      const payload = JSON.parse(event.data) as { mission: Mission; artifacts: Artifact[] };
      setMissions((current) => current.map((mission) => mission.mission_id === payload.mission.mission_id ? payload.mission : mission));
      setArtifacts(payload.artifacts);
      source.close();
    };
    source.addEventListener("status", handleStatus);
    source.addEventListener("event", handleEvent);
    source.addEventListener("done", handleDone);
    return () => { cancelled = true; window.clearInterval(requestTimer); source.close(); };
  }, [selectedId]);

  const startNewConversation = useCallback(() => {
    const next = makeId("jarvis");
    window.localStorage.setItem("jarvis-conversation-id", next);
    void api.activateConversation(next).catch(() => undefined);
    setConversationMessages([]);
    setConversationReady(false);
    setLastProvider(null);
    setCapabilityRequests([]);
    setConversationId(next);
  }, []);
  const onNew = useCallback(() => {
    voice.reset();
    startNewConversation();
    setSelectedId(null);
    setView("mission");
    setShowDetails(false);
    setMissionRailOpen(false);
  }, [startNewConversation, voice.reset]);
  const onDeleteConversation = useCallback(async () => {
    if (!window.confirm("Excluir esta conversa? As missões e memórias pessoais serão preservadas.")) return;
    try {
      await api.deleteConversation(conversationId);
      voice.reset();
      startNewConversation();
      setSelectedId(null);
      setView("mission");
      setShowDetails(false);
      setMissionRailOpen(false);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Não foi possível excluir a conversa.");
    }
  }, [conversationId, startNewConversation, voice.reset]);
  const onSelect = useCallback((id: string) => {
    if (!id) return;
    setSelectedId(id);
    setView("mission");
    setMissionRailOpen(false);
    void api.getConversationForMission(id).then(({ conversation_id }) => {
      if (!conversation_id || conversation_id === conversationId) return;
      window.localStorage.setItem("jarvis-conversation-id", conversation_id);
      void api.activateConversation(conversation_id).catch(() => undefined);
      setConversationId(conversation_id);
    }).catch(() => undefined);
  }, [conversationId]);
  const onMissionCreated = useCallback((mission: Mission) => {
    setMissions((current) => [mission, ...current.filter((item) => item.mission_id !== mission.mission_id)]);
    setSelectedId(mission.mission_id);
    setView("mission");
    setMissionRailOpen(false);
  }, []);
  const onCognitiveSaved = useCallback((config: CognitiveConfig) => {
    setCognitive(config);
    const active = config.profiles.find((profile) => profile.id === config.active_profile);
    setLastProvider(active ? { id: active.id, model: active.model, adapter: active.adapter } : null);
    void api.getExecutors().then(setExecutors).catch(() => undefined);
  }, []);
  const onCognitiveReply = useCallback((replyConversationId: string, response: string, provider?: CognitiveReply["provider"]) => {
    if (provider) setLastProvider(provider);
    if (replyConversationId === conversationId) voice.speakReply(response);
  }, [conversationId, voice.speakReply]);
  const onConversationUpdated = useCallback((updatedConversationId: string, messages: CognitiveMessage[]) => {
    if (updatedConversationId === conversationId) setConversationMessages(messages);
  }, [conversationId]);
  const onCapabilityDecision = useCallback(async (request: CapabilityRequest, decision: "approve" | "reject") => {
    setAuthorizationBusy(true);
    try {
      const result = await api.decideCapabilityRequest(request.request_id, decision);
      setMissions((current) => [result.mission, ...current.filter((item) => item.mission_id !== result.mission.mission_id)]);
      setCapabilityRequests((current) => current.map((item) => item.request_id === result.request.request_id ? result.request : item));
      setDecisionRequests((current) => current.map((item) => item.request_id === result.request.request_id ? result.request : item));
      setError(null);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Não foi possível registrar a autorização.");
    } finally {
      setAuthorizationBusy(false);
    }
  }, []);
  const onReevaluateMission = useCallback(async () => {
    if (!selectedMission || selectedMission.quality_status !== "REJECTED" || !window.confirm("Reavaliar os artefatos existentes com Agnes, sem repetir a produção?")) return;
    setQualityBusy(true);
    try {
      const mission = await api.evaluateQuality(selectedMission.mission_id);
      setMissions((current) => [mission, ...current.filter((item) => item.mission_id !== mission.mission_id)]);
      const [artifactResponse, eventResponse] = await Promise.all([api.getArtifacts(mission.mission_id), api.getEvents(mission.mission_id)]);
      setArtifacts(artifactResponse.artifacts);
      setEvents(eventResponse.events);
      setError(null);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Não foi possível reavaliar a entrega preservada.");
    } finally {
      setQualityBusy(false);
    }
  }, [selectedMission]);
  const onOpenFolder = useCallback(() => { if (selectedMission) void api.openFolder(selectedMission.mission_id); }, [selectedMission]);
  const onCancelMission = useCallback(async () => {
    if (!selectedMission || !window.confirm("Solicitar o cancelamento desta missão? O broker preservará os eventos e artefatos já registrados.")) return;
    try {
      const mission = await api.cancelMission(selectedMission.mission_id);
      setMissions((current) => [mission, ...current.filter((item) => item.mission_id !== mission.mission_id)]);
      setError(null);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Não foi possível solicitar o cancelamento.");
    }
  }, [selectedMission]);
  const onRecoverMission = useCallback(async () => {
    if (!selectedMission) return;
    const nativeResume = selectedMission.recovery?.native_resume_available === true;
    const strategy = nativeResume && window.confirm("Retomar a sessão nativa comprovada desta missão? Escolha Cancelar para iniciar uma nova tentativa explícita.") ? "native_resume" : "retry";
    if (!window.confirm("O resultado anterior é desconhecido. Confirmar esta recuperação pode executar o trabalho novamente?")) return;
    try {
      const mission = await api.recoverMission(selectedMission.mission_id, strategy, true);
      setMissions((current) => [mission, ...current.filter((item) => item.mission_id !== mission.mission_id)]);
      setError(null);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Não foi possível recuperar a missão.");
    }
  }, [selectedMission]);

  const onSidebarResizeStart = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    if (sidebarCollapsed) return;
    event.preventDefault();
    const startX = event.clientX;
    const startWidth = sidebarWidth;
    const move = (moveEvent: PointerEvent) => setSidebarWidth(Math.min(360, Math.max(184, startWidth + moveEvent.clientX - startX)));
    const stop = () => {
      document.body.classList.remove("is-resizing");
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", stop);
    };
    document.body.classList.add("is-resizing");
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", stop, { once: true });
  }, [sidebarCollapsed, sidebarWidth]);
  const onSidebarResizeKeyDown = useCallback((event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    setSidebarWidth((current) => Math.min(360, Math.max(184, current + (event.key === "ArrowRight" ? 16 : -16))));
  }, []);
  const onRailResizeStart = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    event.preventDefault();
    const startX = event.clientX;
    const startWidth = railWidth;
    const move = (moveEvent: PointerEvent) => setRailWidth(Math.min(420, Math.max(270, startWidth - (moveEvent.clientX - startX))));
    const stop = () => {
      document.body.classList.remove("is-resizing");
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", stop);
    };
    document.body.classList.add("is-resizing");
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", stop, { once: true });
  }, [railWidth]);
  const onRailResizeKeyDown = useCallback((event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    setRailWidth((current) => Math.min(420, Math.max(270, current + (event.key === "ArrowLeft" ? 16 : -16))));
  }, []);
  const onHistory = useCallback(() => {
    if (missions[0]) onSelect(missions[0].mission_id);
  }, [missions, onSelect]);
  const onDeliveries = useCallback(() => {
    const latestDelivery = missions.find((mission) => producedDelivery(mission));
    if (latestDelivery) onSelect(latestDelivery.mission_id);
  }, [missions, onSelect]);
  const onView = useCallback((nextView: View) => {
    setView(nextView);
    if (nextView !== "mission") setMissionRailOpen(false);
  }, []);
  const shellStyle = {
    "--sidebar-width": sidebarCollapsed ? "72px" : `${sidebarWidth}px`,
    "--rail-width": `${railWidth}px`,
  } as CSSProperties;

  return (
    <div className={`app-shell ${missionRailOpen ? "rail-open" : "rail-collapsed"} ${sidebarCollapsed ? "sidebar-collapsed" : ""}`} style={shellStyle}>
      <Sidebar missions={missions} selectedId={selectedId} view={view} collapsed={sidebarCollapsed} onNew={onNew} onSelect={onSelect} onView={onView} onToggle={() => setSidebarCollapsed((current) => !current)} onResizeStart={onSidebarResizeStart} onResizeKeyDown={onSidebarResizeKeyDown} />
      <main className="workspace">
        <MissionHeader mission={selectedMission} cognitive={cognitive} theme={theme} missionRailOpen={missionRailOpen} detailsOpen={showDetails} onDetails={() => setShowDetails((current) => !current)} onMissionRailToggle={() => setMissionRailOpen((current) => !current)} onThemeToggle={() => setTheme((current) => current === "dark" ? "light" : "dark")} />
        {error && <div className="connection-banner"><CircleHelp size={16} aria-hidden="true" /><span>{error}</span><button onClick={() => void refreshMissions()}><Zap size={14} aria-hidden="true" />Tentar novamente</button></div>}
        {loading || !conversationReady ? <div className="loading-state"><div className="splash-mark">M</div><strong>MELO ONE</strong><span>Compreende. Aprende. Executa. Evolui.</span><small>Conectando ao workspace local…</small><div className="loading-orbit" /></div> : needsSetup ? <SetupPanel config={cognitive!} onSaved={onCognitiveSaved} /> : <>
          {view !== "mission" && <SupportPanel kind={view} cognitive={cognitive} voice={voiceConfig} executors={executors} voiceController={voice} theme={theme} fontScale={fontScale} missions={missions} requests={decisionRequests} authorizationBusy={authorizationBusy} onThemeToggle={() => setTheme((current) => current === "dark" ? "light" : "dark")} onFontScaleToggle={() => setFontScale((current) => current === "normal" ? "large" : "normal")} onCognitiveSaved={onCognitiveSaved} onExecutorsSaved={setExecutors} onVoiceSaved={setVoiceConfig} onDecide={onCapabilityDecision} onSelectMission={onSelect} />}
          <section hidden={view !== "mission"} className={`conversation-panel ${selectedMission && producedDelivery(selectedMission) ? "conversation-panel-completed" : ""}`}>
            <div className="conversation-context" aria-live={selectedMission ? "polite" : undefined}><div className="conversation-context-main"><JarvisPresence mission={selectedMission} /><div><strong>{assistantName}</strong>{selectedMission && <p>{missionSummary(selectedMission)}</p>}</div></div><div className="conversation-actions">{selectedMission && <StatusPill status={selectedMission.status} qualityStatus={selectedMission.quality_status} />}{selectedMission?.quality_status === "REJECTED" && <button className="details-button" onClick={() => void onReevaluateMission()} disabled={qualityBusy} title="Reavalia os arquivos já produzidos sem iniciar nova produção">{qualityBusy ? "Reavaliando…" : "Reavaliar entrega"}</button>}</div></div>
            {pendingCapabilityRequest && <CapabilityRequestCard request={pendingCapabilityRequest} busy={authorizationBusy} onDecide={(decision) => void onCapabilityDecision(pendingCapabilityRequest, decision)} />}
              <MissionRuntime key={`${conversationId}:${conversationRevision}`} conversationId={conversationId} conversationMessages={conversationMessages} hasSelectedMission={Boolean(selectedMission)} assistantName={assistantName} voice={voice} mission={selectedMission} artifacts={artifacts} onMissionCreated={onMissionCreated} onCognitiveReply={onCognitiveReply} onConversationUpdated={onConversationUpdated} />
          </section>
          {view === "mission" && showDetails && <TechnicalDetails events={events} mission={selectedMission} artifacts={artifacts} />}
        </>}
        <BottomDock view={view} fontScale={fontScale} detailsOpen={showDetails} onView={onView} onHistory={onHistory} onDeliveries={onDeliveries} onDetails={() => setShowDetails((current) => !current)} onDelete={() => void onDeleteConversation()} onFontScaleToggle={() => setFontScale((current) => current === "normal" ? "large" : "normal")} />
      </main>
      {missionRailOpen && <button className="rail-backdrop" aria-label="Fechar acompanhamento da missão" onClick={() => setMissionRailOpen(false)} />}
      <MissionTrack mission={selectedMission} artifacts={artifacts} onOpenFolder={onOpenFolder} onCancel={() => void onCancelMission()} onRecover={() => void onRecoverMission()} onResizeStart={onRailResizeStart} onResizeKeyDown={onRailResizeKeyDown} />
    </div>
  );
}

export default App;
