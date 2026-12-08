import { SseParser } from "./sse";
import type { AlertEvent, ChatMessage, Fact, RunDetail, RunEvent, Session } from "./types";

const TOKEN_KEY = "dogma-agents-token";

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
  ) {
    super(message);
  }
}

export function getToken(): string | null {
  try {
    return localStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

export function setToken(token: string | null): void {
  try {
    if (token) localStorage.setItem(TOKEN_KEY, token);
    else localStorage.removeItem(TOKEN_KEY);
  } catch {
    /* storage unavailable: the token lives for this page only */
  }
}

export async function parseError(response: Response): Promise<ApiError> {
  try {
    const body = (await response.json()) as { error?: { code?: string; message?: string; details?: unknown } };
    const details = Array.isArray(body.error?.details)
      ? (body.error.details as { field?: string; message?: string }[])
          .map((d) => `${d.field ?? ""}: ${d.message ?? ""}`)
          .join("; ")
      : "";
    const message = [body.error?.message, details].filter(Boolean).join(" — ");
    return new ApiError(response.status, body.error?.code ?? "error", message || response.statusText);
  } catch {
    return new ApiError(response.status, "error", response.statusText || "Ошибка сети");
  }
}

export async function request<T>(path: string, init: RequestInit = {}, fetchImpl: typeof fetch = fetch): Promise<T> {
  const headers = new Headers(init.headers);
  const token = getToken();
  if (token) headers.set("Authorization", `Bearer ${token}`);
  if (init.body) headers.set("Content-Type", "application/json");
  const response = await fetchImpl(path, { ...init, headers });
  if (!response.ok) throw await parseError(response);
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

export const api = {
  register: (email: string, password: string, display_name: string) =>
    request<{ access_token: string }>("/api/v1/auth/register", {
      method: "POST",
      body: JSON.stringify({ email, password, display_name }),
    }),
  login: (email: string, password: string) =>
    request<{ access_token: string }>("/api/v1/auth/login", { method: "POST", body: JSON.stringify({ email, password }) }),
  me: () => request<{ id: string; email: string; display_name: string }>("/api/v1/auth/me"),
  sessions: () => request<Session[]>("/api/v1/sessions"),
  createSession: () => request<Session>("/api/v1/sessions", { method: "POST", body: "{}" }),
  messages: (sessionId: string) => request<ChatMessage[]>(`/api/v1/sessions/${sessionId}/messages`),
  startRun: (sessionId: string, message: string) =>
    request<RunDetail>(`/api/v1/sessions/${sessionId}/runs`, { method: "POST", body: JSON.stringify({ message }) }),
  run: (runId: string) => request<RunDetail>(`/api/v1/runs/${runId}`),
  cancel: (runId: string) => request<RunDetail>(`/api/v1/runs/${runId}/cancel`, { method: "POST" }),
  feedback: (runId: string, score: 1 | -1) =>
    request<undefined>(`/api/v1/runs/${runId}/feedback`, { method: "POST", body: JSON.stringify({ score }) }),
  facts: (history: boolean) => request<Fact[]>(`/api/v1/memory/facts?include_history=${history}`),
  deleteFact: (id: string) => request<undefined>(`/api/v1/memory/facts/${id}`, { method: "DELETE" }),
  alerts: () => request<AlertEvent[]>("/api/v1/alerts"),
};

/** Stream run events; resolves when the run finishes or the signal aborts. */
export async function streamRun(
  runId: string,
  onEvent: (event: RunEvent) => void,
  signal: AbortSignal,
): Promise<void> {
  const headers = new Headers({ Accept: "text/event-stream" });
  const token = getToken();
  if (token) headers.set("Authorization", `Bearer ${token}`);
  const response = await fetch(`/api/v1/runs/${runId}/events`, { headers, signal });
  if (!response.ok || !response.body) throw await parseError(response);
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  const parser = new SseParser();
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    for (const message of parser.push(value)) {
      onEvent({ ...(JSON.parse(message.data) as RunEvent), type: message.event });
    }
  }
}
