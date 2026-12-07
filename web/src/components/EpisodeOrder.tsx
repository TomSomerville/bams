import { useEffect, useState } from "react";
import type { EpisodeOrders, ItemDetail } from "../api";
import { useScope } from "../servers";
import Icon from "./Icon";

/** Admins: which order a show's episode numbers follow. TMDB lists episodes in the order they first aired; some
 *  shows' files are numbered another way (DVD order, a story order), so their episodes got the wrong titles and
 *  pictures. Picking one of TMDB's other orders (episode groups) re-reads every episode by its place in it. */
export default function EpisodeOrder({ item, onClose }: { item: ItemDetail; onClose: (changed: boolean) => void }) {
  const { call } = useScope();
  const [data, setData] = useState<EpisodeOrders | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    call.get<EpisodeOrders>(`/api/items/${item.id}/episode-orders`).then(setData)
      .catch((e) => setErr((e as Error).message));
  }, [call, item.id]);

  const pick = async (id: string | null) => {
    setErr(null);
    setBusy(id ?? "");
    try {
      await call.put(`/api/items/${item.id}/episode-order`, { group_id: id });
      onClose(true);
    } catch (e) {
      setErr((e as Error).message);
      setBusy(null);
    }
  };
  const current = data?.current?.id ?? null;

  return (
    <div className="modal-backdrop" onMouseDown={(e) => e.target === e.currentTarget && onClose(false)}>
      <div className="modal" role="dialog" aria-modal="true" aria-label="Episode order">
        <div className="modal-head">
          <h3>Episode order · {item.title}</h3>
          <button className="icon-btn" onClick={() => onClose(false)} aria-label="Close"><Icon name="close" size={20} /></button>
        </div>
        <p className="muted">BAMS gives episodes their titles, descriptions and pictures by season and episode number,
          in the order TMDB lists them (usually as first aired). If your files are numbered another way, like DVD order,
          pick that order here. Your files aren't changed.</p>
        {err && <p className="key-msg bad">{err}</p>}
        {!data && !err && <p className="muted">Asking TMDB…</p>}
        {data && (
          <ul className="episode-orders">
            <li className={current === null ? "on" : ""}>
              <div>
                <strong>TMDB's seasons</strong>
                <span className="muted">The standard order (as first aired)</span>
              </div>
              {current === null ? <span className="status-pill">in use</span>
                : <button className="btn ghost small" disabled={busy !== null} onClick={() => void pick(null)}>
                  {busy === "" ? "Applying…" : "Use"}</button>}
            </li>
            {data.orders.map((o) => (
              <li key={o.id} className={current === o.id ? "on" : ""}>
                <div>
                  <strong>{o.name || o.type_label || "Unnamed order"}</strong>
                  <span className="muted">
                    {[o.type_label, o.episode_count != null && `${o.episode_count} episodes`,
                      o.group_count != null && `${o.group_count} ${o.group_count === 1 ? "group" : "groups"}`]
                      .filter(Boolean).join(" · ")}
                  </span>
                  {o.description && <span className="muted">{o.description}</span>}
                </div>
                {current === o.id ? <span className="status-pill">in use</span>
                  : <button className="btn ghost small" disabled={busy !== null} onClick={() => void pick(o.id)}>
                    {busy === o.id ? "Applying…" : "Use"}</button>}
              </li>
            ))}
            {data.orders.length === 0 && <li className="muted">TMDB has no other orders for this show.</li>}
          </ul>
        )}
      </div>
    </div>
  );
}
