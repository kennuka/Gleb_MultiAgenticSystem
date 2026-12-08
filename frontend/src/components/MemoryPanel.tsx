import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import type { Fact } from "../types";

export function MemoryPanel() {
  const [facts, setFacts] = useState<Fact[]>([]);
  const [history, setHistory] = useState(false);

  const load = useCallback(() => api.facts(history).then(setFacts), [history]);
  useEffect(() => void load(), [load]);

  return (
    <section className="page">
      <h2>Что агенты помнят о вас</h2>
      <p className="muted">
        Долгосрочная память (L2): устойчивые факты, извлечённые из ваших сообщений. Новый факт с тем же ключом
        заменяет старый, старый остаётся в истории. Удаление стирает ключ вместе с историей.
      </p>
      <label className="small">
        <input type="checkbox" checked={history} onChange={(e) => setHistory(e.target.checked)} /> показать историю
      </label>
      {facts.length === 0 && <p className="muted">Пока ничего не запомнено.</p>}
      <table className="facts">
        <tbody>
          {facts.map((f) => (
            <tr key={f.id} className={f.invalid_at ? "outdated" : ""}>
              <td className="muted small">{f.key}</td>
              <td>{f.statement}</td>
              <td className="small muted">
                {new Date(f.valid_from).toLocaleDateString("ru-RU")}
                {f.invalid_at ? ` → ${new Date(f.invalid_at).toLocaleDateString("ru-RU")}` : ""}
              </td>
              <td className="small muted">{Math.round(f.confidence * 100)}%</td>
              <td>
                {!f.invalid_at && (
                  <button className="link" onClick={() => void api.deleteFact(f.id).then(load)}>
                    забыть
                  </button>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}
