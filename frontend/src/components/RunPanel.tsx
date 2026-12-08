import { duration, NODE_LABELS, STATUS_LABELS } from "../format";
import type { RunDetail } from "../types";

const GRAFANA = import.meta.env.VITE_GRAFANA_URL ?? "http://localhost:3000";
const PHOENIX = import.meta.env.VITE_PHOENIX_URL ?? "http://localhost:6006";

export function RunPanel({
  run,
  onCancel,
  onFeedback,
}: {
  run: RunDetail;
  onCancel: () => void;
  onFeedback: (score: 1 | -1) => void;
}) {
  const verdict = run.result?.verdict;
  const active = run.status === "queued" || run.status === "running";
  const tempoLink = run.trace_id
    ? `${GRAFANA}/explore?schemaVersion=1&panes=${encodeURIComponent(
        JSON.stringify({ t: { datasource: "tempo", queries: [{ refId: "A", queryType: "traceql", query: run.trace_id }] } }),
      )}`
    : null;
  return (
    <section className="run-panel">
      <header>
        <h3>Траектория запуска</h3>
        <span className={`status ${run.status}`}>{STATUS_LABELS[run.status]}</span>
      </header>
      <div className="run-meta small muted">
        <div>Run {run.id.slice(0, 8)} · попытка {run.attempt}</div>
        <div>
          Токены: {run.total_tokens} · стоимость: ${Number(run.cost_usd).toFixed(4)}
        </div>
        {run.result?.intent && <div>Намерение: {run.result.intent}</div>}
      </div>
      <ol className="timeline">
        {run.node_runs.map((n) => (
          <li key={n.id} className={n.status}>
            <div className="node-title">
              <strong>{NODE_LABELS[n.node] ?? n.node}</strong>
              {n.attempt > 1 && <span className="tag">попытка {n.attempt}</span>}
              <span className="muted small">{duration(n.latency_ms)}</span>
            </div>
            {n.model && (
              <div className="small muted">
                {n.model} · {n.prompt_tokens}+{n.completion_tokens} ток.
              </div>
            )}
            {n.error && <div className="small error-text">{n.error}</div>}
          </li>
        ))}
        {active && <li className="running">…</li>}
      </ol>
      {verdict?.verdict && (
        <div className="verdict">
          <div>
            Валидатор: <strong>{verdict.verdict === "approve" ? "одобрено" : "на доработку"}</strong>
            {verdict.score ? ` · ${verdict.score}/5` : ""} <span className="muted small">({verdict.source})</span>
          </div>
          {verdict.grounding && (
            <div className="small muted">
              Проверено чисел: {verdict.grounding.numbers_checked}, ссылок: {verdict.grounding.refs_checked}
            </div>
          )}
          {run.result?.revisions ? <div className="small muted">Исправлений: {run.result.revisions}</div> : null}
          {run.result?.answer_source === "fallback" && <div className="small error-text">Ответ собран шаблоном</div>}
        </div>
      )}
      {run.error_message && <div className="error">{run.error_message}</div>}
      <div className="run-actions">
        {active && (
          <button onClick={onCancel} disabled={run.cancel_requested}>
            {run.cancel_requested ? "Отменяется…" : "Отменить"}
          </button>
        )}
        {(run.status === "succeeded" || run.status === "needs_input") && (
          <>
            <button className={run.feedback_score === 1 ? "active" : ""} onClick={() => onFeedback(1)} title="Полезно">
              👍
            </button>
            <button className={run.feedback_score === -1 ? "active" : ""} onClick={() => onFeedback(-1)} title="Не помогло">
              👎
            </button>
          </>
        )}
      </div>
      <div className="links small">
        {tempoLink && (
          <a href={tempoLink} target="_blank" rel="noreferrer">
            Трейс в Grafana
          </a>
        )}
        <a href={PHOENIX} target="_blank" rel="noreferrer">
          Phoenix
        </a>
      </div>
    </section>
  );
}
