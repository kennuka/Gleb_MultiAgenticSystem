import { useCallback, useEffect, useState } from "react";
import { api, ApiError, getToken, setToken } from "./api";
import { AuthForm } from "./components/AuthForm";
import { Chat } from "./components/Chat";
import { MemoryPanel } from "./components/MemoryPanel";
import { AlertsPanel } from "./components/AlertsPanel";
import type { Session } from "./types";

type Tab = "chat" | "memory" | "alerts";

export function App() {
  const [user, setUser] = useState<{ display_name: string; email: string } | null>(null);
  const [checking, setChecking] = useState(Boolean(getToken()));
  const [sessions, setSessions] = useState<Session[]>([]);
  const [current, setCurrent] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("chat");

  const logout = useCallback(() => {
    setToken(null);
    setUser(null);
    setSessions([]);
    setCurrent(null);
  }, []);

  const loadSessions = useCallback(async () => {
    const list = await api.sessions();
    setSessions(list);
    return list;
  }, []);

  useEffect(() => {
    if (!getToken()) return;
    api
      .me()
      .then(async (me) => {
        setUser(me);
        const list = await loadSessions();
        if (list[0]) setCurrent(list[0].id);
      })
      .catch((error: unknown) => {
        if (error instanceof ApiError && error.status === 401) logout();
      })
      .finally(() => setChecking(false));
  }, [loadSessions, logout]);

  const onAuthenticated = async () => {
    const me = await api.me();
    setUser(me);
    const list = await loadSessions();
    setCurrent(list[0]?.id ?? (await api.createSession()).id);
    await loadSessions();
  };

  const newSession = async () => {
    const created = await api.createSession();
    await loadSessions();
    setCurrent(created.id);
    setTab("chat");
  };

  if (checking) return <div className="center muted">Загрузка…</div>;
  if (!user) return <AuthForm onAuthenticated={onAuthenticated} />;

  return (
    <div className="layout">
      <aside className="sidebar">
        <div className="brand">
          DOGMA <span>Agents</span>
        </div>
        <button className="primary" onClick={newSession}>
          + Новый диалог
        </button>
        <nav className="sessions">
          {sessions.map((s) => (
            <button
              key={s.id}
              className={s.id === current && tab === "chat" ? "session active" : "session"}
              onClick={() => {
                setCurrent(s.id);
                setTab("chat");
              }}
              title={s.title}
            >
              {s.title}
            </button>
          ))}
        </nav>
        <div className="tabs">
          <button className={tab === "memory" ? "active" : ""} onClick={() => setTab("memory")}>
            Память
          </button>
          <button className={tab === "alerts" ? "active" : ""} onClick={() => setTab("alerts")}>
            Алерты
          </button>
        </div>
        <div className="user">
          <div>{user.display_name}</div>
          <div className="muted small">{user.email}</div>
          <button className="link" onClick={logout}>
            Выйти
          </button>
        </div>
      </aside>
      <main className="main">
        {tab === "chat" && current && <Chat key={current} sessionId={current} onActivity={loadSessions} />}
        {tab === "memory" && <MemoryPanel />}
        {tab === "alerts" && <AlertsPanel />}
      </main>
    </div>
  );
}
