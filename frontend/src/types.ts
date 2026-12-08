export type RunStatus = "queued" | "running" | "succeeded" | "needs_input" | "failed" | "cancelled";

export interface Session {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
}

export interface ApartmentItem {
  id: number;
  rank?: number;
  complex: string;
  city: string;
  type: string;
  rooms: number;
  area_m2: number;
  floor: number;
  price_rub: number;
  price_per_sqm_rub: number;
  completion: string | null;
  url: string;
  explanation?: string;
}

export interface MessagePayload {
  status?: RunStatus;
  items?: ApartmentItem[];
  candidates?: string[];
  answer_source?: string;
  verdict?: string;
  error_code?: string;
}

export interface ChatMessage {
  id: number;
  role: "user" | "assistant";
  content: string;
  run_id: string | null;
  payload: MessagePayload | null;
  created_at: string;
}

export interface NodeRun {
  id: string;
  node: string;
  seq: number;
  attempt: number;
  status: "running" | "succeeded" | "failed" | "cancelled";
  input: Record<string, unknown> | null;
  output: Record<string, unknown> | null;
  error: string | null;
  model: string | null;
  prompt_tokens: number;
  completion_tokens: number;
  latency_ms: number | null;
  span_id: string | null;
  started_at: string;
  finished_at: string | null;
}

export interface Verdict {
  verdict?: "approve" | "revise";
  score?: number;
  source?: string;
  issues?: string[];
  grounding?: { numbers_checked: number; refs_checked: number; unsupported_numbers: string[]; unknown_refs: number[] };
}

export interface RunDetail {
  id: string;
  session_id: string;
  status: RunStatus;
  input: string;
  result: {
    answer?: string;
    answer_source?: string;
    intent?: string;
    verdict?: Verdict;
    revisions?: number;
    facts_count?: number;
    memory?: Record<string, unknown>;
  } | null;
  error_code: string | null;
  error_message: string | null;
  attempt: number;
  trace_id: string | null;
  total_tokens: number;
  cost_usd: string;
  cancel_requested: boolean;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  feedback_score: number | null;
  node_runs: NodeRun[];
}

export interface Fact {
  id: string;
  key: string;
  value: string;
  statement: string;
  confidence: number;
  valid_from: string;
  invalid_at: string | null;
}

export interface AlertEvent {
  id: number;
  name: string;
  severity: string;
  status: string;
  annotations: Record<string, string>;
  starts_at: string | null;
  received_at: string;
}

export interface RunEvent {
  type: string;
  node?: string;
  seq?: number;
  status?: string;
  latency_ms?: number;
  model?: string | null;
  tokens?: number;
  error?: string | null;
  [key: string]: unknown;
}

export const TERMINAL: RunStatus[] = ["succeeded", "needs_input", "failed", "cancelled"];
