export type MissionStatus = "QUEUED" | "RUNNING" | "EVALUATING" | "CORRECTING" | "WAITING_AUTHORIZATION" | "CANCEL_REQUESTED" | "CANCELLED" | "RECOVERY_REQUIRED" | "COMPLETED" | "FAILED" | string;

export type MissionResult = {
  mission_id: string;
  status: MissionStatus;
  executor: string;
  workspace: string;
  artifacts: string[];
  final_message: string | null;
  events: string;
  stderr: string;
  return_code: number | null;
};

export type Mission = {
  mission_id: string;
  objective: string;
  workspace: string;
  executor: string;
  status: MissionStatus;
  native_session_id: string | null;
  process_pid: number | null;
  started_at: string | null;
  ended_at: string | null;
  return_code: number | null;
  last_event: string | null;
  event_log: string;
  final_message: string | null;
  error: string | null;
  quality_status?: "EVALUATING" | "APPROVED" | "REJECTED" | "UNAVAILABLE" | string | null;
  quality_reason?: string | null;
  quality_correction?: string | null;
  quality_cycles?: number;
  cancellation_status?: "NONE" | "REQUESTED" | "CONFIRMED" | "UNKNOWN" | string;
  cancel_requested_at?: string | null;
  cancel_confirmed_at?: string | null;
  last_proven_state?: string | null;
  last_activity_at?: string | null;
  activity_state?: "QUEUED" | "ACTIVE" | "WAITING" | "STALLED" | "FINISHED" | string | null;
  activity_reason?: string | null;
  native_provider?: string | null;
  native_model?: string | null;
  native_version?: string | null;
  recovery?: { status?: string; kind?: string; native_resume_available?: boolean; process_alive?: boolean; decision?: { strategy?: string } } | null;
  capability_requests?: CapabilityRequest[];
  result?: MissionResult;
};

export type CapabilityRequest = {
  request_id: string;
  mission_id: string;
  resource: string;
  reason: string;
  source: string;
  license: string;
  cost: string;
  permissions: string[];
  effects: string[];
  operation: string;
  planned_commands: string[];
  fingerprint: string;
  status: "PENDING" | "APPROVED" | "REJECTED" | string;
  decision_note: string | null;
  created_at: string;
  decided_at: string | null;
};

export type Artifact = {
  path: string;
  location: string;
  size: number;
  sha256?: string;
  mime: string;
  role?: "primary" | "supporting" | string;
  is_primary?: boolean;
  previewable?: boolean;
  download_name?: string;
  delivery_evidence?: string[];
  metadata?: Record<string, string | number | boolean | null>;
};

export type EventRecord = {
  sequence: number;
  type: string;
  at?: string | null;
  payload: unknown;
};

export type CognitiveMessage = {
  message_id: number;
  conversation_id: string;
  role: "user" | "assistant";
  content: string;
  mission_id: string | null;
  created_at: string;
};

export type CognitiveMemory = {
  memory_id: number;
  category: string;
  fact: string;
  certainty: "confirmed" | "inference";
  source: string;
  created_at: string;
  updated_at: string;
};

export type LearnedKnowledge = {
  knowledge_id: string;
  title: string;
  kind: "knowledge" | "skill" | "tool" | "procedure" | "connector" | "capability" | string;
  summary: string;
  source_mission_id: string;
  source_paths: string[];
  library_path: string;
  approved_at: string;
  created_at: string;
  active: boolean;
};

export type CapabilityRecord = {
  capability_id: string;
  name: string;
  category: string;
  description: string;
  directory: string | null;
  project_state: string;
  capability_state: string;
  executor_state: string;
  purpose: string;
  examples: string[];
  instructions: string[];
  dependencies: string[];
  requirements: string[];
  entrypoints: string[];
  formats_supported: string[];
  validation: string[];
  permissions: string[];
  limitations: string[];
  related_capabilities: string[];
  docs: string[];
  discovery: { directory_exists: boolean; docs_present: string[]; docs_missing: string[]; checked_read_only: boolean };
};

export type CognitiveProfile = {
  id: string;
  name: string;
  adapter: string;
  base_url: string;
  model: string;
  timeout: number;
  retry_limit: number;
  max_output_tokens: number;
  temperature: number;
  context_limit: number | null;
  capabilities: string[];
  policy?: string;
  active: boolean;
  credential_configured: boolean;
  credential_env_ref: string | null;
};

export type CognitiveConfig = {
  active_profile: string | null;
  profiles: CognitiveProfile[];
  identity: { owner_name: string; assistant_name: string; prompt: string; memory_enabled: boolean };
  memories: CognitiveMemory[];
  memory: { enabled: boolean; store: string; conversation_limit: number };
  setup_complete: boolean;
};

export type VoiceInfo = {
  short_name: string;
  name: string;
  gender: "Male" | "Female" | string;
  locale: string;
  friendly_name: string;
};

export type VoiceConfig = {
  provider: string;
  input: string;
  available: boolean;
  error: string | null;
  selected_voice: string;
  rate: number;
  volume: number;
  auto_speak: boolean;
  continuous: boolean;
  voices: VoiceInfo[];
  recognition?: {
    provider: string;
    model: string;
    available: boolean;
    error: string | null;
    device?: string;
    device_name?: string;
    format?: string;
  };
};

export type CognitiveReply = {
  response: string;
  mode: "conversation" | "status" | "history" | "delegated" | "error" | string;
  error?: string;
  mission?: Mission | null;
  provider?: { id: string; model: string; adapter: string };
};

export type CognitiveActivation = {
  config: CognitiveConfig;
  result: Record<string, unknown>;
};

export type ExecutorInfo = {
  id: string;
  name: string;
  available: boolean;
  detected?: boolean;
  description: string;
  model?: string | null;
  version?: string | null;
  configured?: boolean;
  authenticated?: boolean | null;
  operational?: boolean;
  validation_status?: "not_tested" | "running" | "passed" | "failed" | "stale" | "legacy" | string;
  last_validation?: ExecutorValidation | null;
  configuration?: string;
  provider?: string | null;
  auth_method?: string | null;
  command?: string | null;
  enabled?: boolean;
  automatic_allowed?: boolean;
};

export type ExecutorValidation = {
  id: string;
  test_id?: string;
  status: "running" | "passed" | "failed" | string;
  phase?: "preflight" | "executing" | "completed" | "failed" | string;
  started_at?: string | null;
  completed_at?: string | null;
  progress?: string[];
  checks?: Record<string, string>;
  configuration?: Record<string, unknown>;
  configuration_fingerprint?: string;
  warning?: string;
  ok: boolean;
  error?: string | null;
  guidance?: string | null;
  observed_provider?: string | null;
  observed_model?: string | null;
  evidence?: {
    execution_status?: string;
    return_code?: number | null;
    artifact_verified?: boolean;
    response_verified?: boolean;
    event_count?: number | null;
    duration_seconds?: number;
    input_tokens?: number | null;
    output_tokens?: number | null;
    cost_status?: string;
  };
};

export type ExecutorConfig = {
  executors: ExecutorInfo[];
  default: string;
};

type AttachmentPayload = { name: string; data: string };

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, init);
  const body = (await response.json()) as T & { error?: string };
  if (!response.ok) throw new Error(body.error || `Falha local (${response.status})`);
  return body;
}

export const api = {
  listMissions: () => request<{ missions: Mission[] }>("/api/missions"),
  getExecutors: () => request<ExecutorConfig>("/api/executors"),
  setDefaultExecutor: (executor: string) => request<ExecutorConfig>("/api/executors/default", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ executor }),
  }),
  updateExecutorSettings: (executor: string, changes: { path?: string; provider?: string; model?: string; enabled?: boolean; automatic_allowed?: boolean }) => request<ExecutorConfig>("/api/executors/settings", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ executor, ...changes }),
  }),
  testExecutor: (executor: string) => request<{ result: ExecutorValidation; executors: ExecutorInfo[]; default: string }>("/api/executors/test", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ executor, confirm_cost: true }),
  }),
  getMission: (missionId: string) => request<Mission>(`/api/missions/${encodeURIComponent(missionId)}`),
  evaluateQuality: (missionId: string) => request<Mission>(`/api/missions/${encodeURIComponent(missionId)}/quality`, { method: "POST" }),
  cancelMission: (missionId: string) => request<Mission>(`/api/missions/${encodeURIComponent(missionId)}/cancel`, { method: "POST" }),
  recoverMission: (missionId: string, strategy: "native_resume" | "retry", confirmUnknown = false) => request<Mission>(`/api/missions/${encodeURIComponent(missionId)}/recover`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ strategy, confirm_unknown: confirmUnknown }),
  }),
  getArtifacts: (missionId: string) => request<{ artifacts: Artifact[] }>(`/api/missions/${encodeURIComponent(missionId)}/artifacts`),
  getEvents: (missionId: string) => request<{ events: EventRecord[] }>(`/api/missions/${encodeURIComponent(missionId)}/events`),
  getCapabilityRequests: (missionId: string) => request<{ requests: CapabilityRequest[] }>(`/api/missions/${encodeURIComponent(missionId)}/capability-requests`),
  listCapabilityRequests: () => request<{ requests: CapabilityRequest[] }>("/api/capability-requests"),
  decideCapabilityRequest: (requestId: string, decision: "approve" | "reject", note = "") => request<{ request: CapabilityRequest; mission: Mission }>(`/api/capability-requests/${encodeURIComponent(requestId)}/${decision}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ note }),
  }),
  getKnowledge: () => request<{ knowledge: LearnedKnowledge[] }>("/api/knowledge"),
  getCapabilities: () => request<{ capabilities: CapabilityRecord[]; count: number; manifest_sha256: string; read_only: boolean }>("/api/capabilities"),
  editKnowledge: (knowledgeId: string, changes: Pick<LearnedKnowledge, "title" | "kind" | "summary">) => request<{ knowledge: LearnedKnowledge }>(`/api/knowledge/${encodeURIComponent(knowledgeId)}/edit`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(changes),
  }),
  deactivateKnowledge: (knowledgeId: string) => request<{ knowledge: LearnedKnowledge }>(`/api/knowledge/${encodeURIComponent(knowledgeId)}/deactivate`, { method: "POST" }),
  getCognitiveConfig: () => request<CognitiveConfig>("/api/cognitive/config"),
  getLatestConversation: () => request<{ conversation_id: string }>("/api/cognitive/conversations/latest"),
  getConversation: (conversationId: string) => request<{ messages: CognitiveMessage[] }>(`/api/cognitive/conversations/${encodeURIComponent(conversationId)}`),
  getConversationForMission: (missionId: string) => request<{ conversation_id: string | null }>(`/api/cognitive/missions/${encodeURIComponent(missionId)}/conversation`),
  activateConversation: (conversationId: string) => request<{ conversation_id: string }>(`/api/cognitive/conversations/${encodeURIComponent(conversationId)}/activate`, { method: "POST" }),
  getConversationDraft: (conversationId: string) => request<{ text: string }>(`/api/cognitive/drafts/${encodeURIComponent(conversationId)}`),
  saveConversationDraft: (conversationId: string, text: string) => request<{ text: string }>(`/api/cognitive/drafts/${encodeURIComponent(conversationId)}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text }),
  }),
  deleteConversation: (conversationId: string) => request<{ conversation_id: string; deleted: number }>(`/api/cognitive/conversations/${encodeURIComponent(conversationId)}/delete`, { method: "POST" }),
  getVoiceConfig: () => request<VoiceConfig>("/api/voice/config"),
  updateVoiceConfig: (config: Record<string, unknown>) => request<VoiceConfig>("/api/voice/config", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(config),
  }),
  synthesizeVoice: async (text: string, config: Pick<VoiceConfig, "selected_voice" | "rate" | "volume">): Promise<Blob> => {
    const response = await fetch("/api/voice/synthesize", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, ...config }),
    });
    if (!response.ok) {
      const body = (await response.json()) as { error?: string };
      throw new Error(body.error || `Falha local (${response.status})`);
    }
    return response.blob();
  },
  transcribeVoice: async (audio: Blob): Promise<string> => {
    const response = await fetch("/api/voice/transcribe", {
      method: "POST",
      headers: { "Content-Type": audio.type || "audio/webm" },
      body: audio,
    });
    const body = (await response.json()) as { text?: string; error?: string };
    if (!response.ok) throw new Error(body.error || `Falha local (${response.status})`);
    return body.text?.trim() || "";
  },
  sendCognitiveMessage: (conversationId: string, message: string, attachments: AttachmentPayload[]) => request<CognitiveReply>("/api/cognitive/messages", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ conversation_id: conversationId, message, attachments }),
  }),
  editCognitiveProfile: (profileId: string, changes: Record<string, unknown>) => request<CognitiveConfig>(`/api/cognitive/profiles/${encodeURIComponent(profileId)}/edit`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(changes),
  }),
  saveTestActivateCognitiveProfile: (profileId: string, changes: Record<string, unknown>) => request<CognitiveActivation>(`/api/cognitive/profiles/${encodeURIComponent(profileId)}/save-test-activate`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(changes),
  }),
  addCognitiveProfile: (profile: Record<string, unknown>) => request<CognitiveConfig>("/api/cognitive/profiles", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(profile),
  }),
  activateCognitiveProfile: (profileId: string) => request<CognitiveConfig>(`/api/cognitive/profiles/${encodeURIComponent(profileId)}/activate`, { method: "POST" }),
  testCognitiveProfile: (profileId: string) => request<{ result: Record<string, unknown> }>(`/api/cognitive/profiles/${encodeURIComponent(profileId)}/test`, { method: "POST" }),
  updateCognitiveIdentity: (identity: Record<string, unknown>) => request<CognitiveConfig>("/api/cognitive/identity", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(identity),
  }),
  editCognitiveMemory: (memoryId: number, memory: Record<string, unknown>) => request<CognitiveConfig>(`/api/cognitive/memories/${memoryId}/edit`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(memory),
  }),
  deleteCognitiveMemory: (memoryId: number) => request<CognitiveConfig>(`/api/cognitive/memories/${memoryId}/delete`, { method: "POST" }),
  createMission: (objective: string, attachments: AttachmentPayload[]) => request<Mission>("/api/missions", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ objective, attachments }),
  }),
  openFolder: (missionId: string) => request<{ opened: boolean; path: string; error?: string }>(`/api/missions/${encodeURIComponent(missionId)}/open-folder`, { method: "POST" }),
};

export function artifactUrl(missionId: string, path: string): string {
  const encoded = path.split("/").map(encodeURIComponent).join("/");
  return `/api/missions/${encodeURIComponent(missionId)}/artifacts/${encoded}`;
}
