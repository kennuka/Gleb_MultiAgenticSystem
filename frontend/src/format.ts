const nf = new Intl.NumberFormat("ru-RU");

export function rub(value: number): string {
  return `${nf.format(Math.round(value))} ₽`;
}

export function area(value: number): string {
  return `${nf.format(value)} м²`;
}

export function millions(value: number): string {
  return `${(value / 1_000_000).toLocaleString("ru-RU", { maximumFractionDigits: 2 })} млн ₽`;
}

export function duration(ms: number | null): string {
  if (ms === null) return "…";
  return ms < 1000 ? `${ms} мс` : `${(ms / 1000).toFixed(1)} с`;
}

export const NODE_LABELS: Record<string, string> = {
  load_context: "Контекст и память",
  planner: "Планировщик",
  search_agent: "Поиск",
  analyst: "Аналитик",
  writer: "Автор ответа",
  validator: "Валидатор",
  fallback: "Шаблонный ответ",
  memory: "Память",
};

export const STATUS_LABELS: Record<string, string> = {
  queued: "в очереди",
  running: "выполняется",
  succeeded: "готово",
  needs_input: "нужно уточнение",
  failed: "ошибка",
  cancelled: "отменён",
};
