import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { api, streamRun } from "../api";
import { TERMINAL, type ChatMessage, type RunDetail } from "../types";
import { ApartmentCard } from "./ApartmentCard";
import { RunPanel } from "./RunPanel";

const EXAMPLES = [
  "Найди студию в ЖК Самолёт до 7 млн, от 30 квадратов",
  "Подбери двушку до 12 млн и посчитай ипотеку с первым взносом 20% на 20 лет",
  "Сколько в среднем стоит квадратный метр в Краснодаре?",
];

export function Chat({ sessionId, onActivity }: { sessionId: string; onActivity: () => Promise<unknown> }) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [run, setRun] = useState<RunDetail | null>(null);
  const [text, setText] = useState("");
  const [error, setError] = useState<string | null>(null);
  const abort = useRef<AbortController | null>(null);
  const bottom = useRef<HTMLDivElement | null>(null);

  const refreshRun = useCallback(async (runId: string) => setRun(await api.run(runId)), []);

  const follow = useCallback(
    async (runId: string) => {
      abort.current?.abort();
      const controller = new AbortController();
      abort.current = controller;
      await refreshRun(runId);
      try {
        await streamRun(
          runId,
          (event) => {
            if (event.type === "node.started" || event.type === "node.finished" || event.type === "run.finished") {
              void refreshRun(runId);
            }
            if (event.type === "run.finished") {
              void api.messages(sessionId).then(setMessages);
              void onActivity();
            }
          },
          controller.signal,
        );
      } catch (err) {
        if (!controller.signal.aborted) setError(err instanceof Error ? err.message : "Поток событий прервался");
      }
      if (!controller.signal.aborted) {
        const final = await api.run(runId);
        setRun(final);
        if (TERMINAL.includes(final.status)) setMessages(await api.messages(sessionId));
      }
    },
    [onActivity, refreshRun, sessionId],
  );

  useEffect(() => {
    api.messages(sessionId).then((list) => {
      setMessages(list);
      const lastRun = [...list].reverse().find((m) => m.run_id)?.run_id;
      if (lastRun) void follow(lastRun);
    });
    return () => abort.current?.abort();
  }, [sessionId, follow]);

  useEffect(() => {
    // Block body on purpose: newer browsers return a Promise from scrollIntoView, and an
    // effect must not return anything but a cleanup function.
    void bottom.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, run?.status]);

  const send = async (event?: FormEvent, preset?: string) => {
    event?.preventDefault();
    const message = (preset ?? text).trim();
    if (!message) return;
    setError(null);
    try {
      const created = await api.startRun(sessionId, message);
      setText("");
      setMessages(await api.messages(sessionId));
      void follow(created.id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка");
    }
  };

  const busy = run !== null && !TERMINAL.includes(run.status);

  return (
    <div className="chat-layout">
      <section className="chat">
        <div className="messages">
          {messages.length === 0 && (
            <div className="empty">
              <h2>Чем помочь?</h2>
              <p className="muted">Опишите квартиру своими словами — команда агентов найдёт, посчитает и проверит.</p>
              {EXAMPLES.map((example) => (
                <button key={example} className="example" onClick={() => void send(undefined, example)}>
                  {example}
                </button>
              ))}
            </div>
          )}
          {messages.map((m) => (
            <div
              key={m.id}
              className={`message ${m.role} ${m.run_id === run?.id ? "selected" : ""}`}
              onClick={() => m.run_id && void follow(m.run_id)}
            >
              <div className="bubble">{m.content}</div>
              {m.payload?.items && m.payload.items.length > 0 && (
                <div className="apartments">
                  {m.payload.items.map((item) => (
                    <ApartmentCard key={item.id} item={item} />
                  ))}
                </div>
              )}
              {m.payload?.candidates && m.payload.candidates.length > 0 && (
                <div className="chips">
                  {m.payload.candidates.map((c) => (
                    <button key={c} onClick={() => setText(c)}>
                      {c}
                    </button>
                  ))}
                </div>
              )}
            </div>
          ))}
          {busy && <div className="message assistant typing">Агенты работают…</div>}
          <div ref={bottom} />
        </div>
        {error && <div className="error">{error}</div>}
        <form className="composer" onSubmit={send}>
          <textarea
            value={text}
            maxLength={1000}
            placeholder="Например: двушка в Самолёте до 9 млн, не выше 10 этажа"
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                void send();
              }
            }}
          />
          <button className="primary" disabled={busy || !text.trim()}>
            Отправить
          </button>
        </form>
      </section>
      {run && (
        <RunPanel
          run={run}
          onCancel={() => void api.cancel(run.id).then(() => refreshRun(run.id))}
          onFeedback={(score) => void api.feedback(run.id, score).then(() => refreshRun(run.id))}
        />
      )}
    </div>
  );
}
