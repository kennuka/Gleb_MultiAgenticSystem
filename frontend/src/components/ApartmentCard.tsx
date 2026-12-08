import { area, rub } from "../format";
import type { ApartmentItem } from "../types";

export function ApartmentCard({ item }: { item: ApartmentItem }) {
  return (
    <a className="apartment" href={item.url} target="_blank" rel="noreferrer">
      <div className="apartment-head">
        <span className="tag">#{item.id}</span>
        <strong>{item.complex}</strong>
        <span className="muted">{item.city}</span>
      </div>
      <div className="apartment-body">
        <span>{item.type}</span>
        <span>{area(item.area_m2)}</span>
        <span>этаж {item.floor}</span>
        {item.completion && <span>сдача {item.completion.slice(0, 7)}</span>}
      </div>
      <div className="apartment-price">
        <strong>{rub(item.price_rub)}</strong>
        <span className="muted small">{rub(item.price_per_sqm_rub)}/м²</span>
      </div>
      {item.explanation && <div className="muted small">{item.explanation}</div>}
    </a>
  );
}
