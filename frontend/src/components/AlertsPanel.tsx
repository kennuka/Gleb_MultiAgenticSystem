import { useEffect, useState } from "react";
import { api } from "../api";
import type { AlertEvent } from "../types";

export function AlertsPanel() {
  const [alerts, setAlerts] = useState<AlertEvent[]>([]);
  useEffect(() => {
    void api.alerts().then(setAlerts);
    const timer = setInterval(() => void api.alerts().then(setAlerts), 15000);
    return () => clearInterval(timer);
  }, []);
  return (
    <section className="page">
      <h2>Алерты системы</h2>
      <p className="muted">Журнал уведомлений Alertmanager (Prometheus → Alertmanager → вебхук API).</p>
      {alerts.length === 0 && <p className="muted">Алертов не было.</p>}
      {alerts.map((a) => (
        <div key={a.id} className={`alert ${a.status} ${a.severity}`}>
          <strong>{a.name}</strong> <span className="tag">{a.severity}</span> <span className="tag">{a.status}</span>
          <div>{a.annotations.summary}</div>
          <div className="small muted">{new Date(a.received_at).toLocaleString("ru-RU")}</div>
        </div>
      ))}
    </section>
  );
}
