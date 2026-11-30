import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, type DuplicateGroup } from "../api";
import { fmtSize } from "../format";

const HEAD: Record<DuplicateGroup["type"], string> = {
  names: "Different names, shown as one",
  copies: "Same film twice",
  episode: "Episode with several files",
  libraries: "In several libraries",
  same_title: "Same name",
};

/** Settings → Possible duplicates (admins): titles that may be in the library twice, or hide a second film. */
export default function Duplicates({ reloadKey }: { reloadKey?: unknown }) {
  const [groups, setGroups] = useState<DuplicateGroup[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const load = useCallback(() => {
    api.get<DuplicateGroup[]>("/api/duplicates").then((g) => { setGroups(g); setErr(null); }).catch((e) => setErr(e.message));
  }, []);
  useEffect(load, [load, reloadKey]);

  if (err) return <p className="key-msg bad">{err}</p>;
  if (!groups) return <p className="muted">Loading…</p>;
  if (!groups.length) return <p className="muted">No possible duplicates found.</p>;
  return (
    <div className="unrecognized-list">
      <div className="dup-actions">
        <span className="muted">{groups.length} {groups.length === 1 ? "title" : "titles"} to look at</span>
        <button className="btn ghost small" onClick={load}>Refresh</button>
      </div>
      {groups.map((g, k) => (
        <section key={`${g.type}-${g.item_id}-${k}`} className="lib-card settings-card">
          <div className="lib-head">
            <h3><Link to={`/title/${g.item_id}`}>{g.title}{g.year ? ` (${g.year})` : ""}</Link></h3>
            <span className={`status-pill ${g.type === "names" ? "warn" : ""}`}>{HEAD[g.type]}</span>
            {g.library && <span className="muted">{g.library}</span>}
          </div>
          <p className="muted dup-note">{g.note}</p>
          <ul className="unrecognized-files">
            {g.entries.map((e, i) => (
              <li key={i}>
                <div className="file-line">
                  {e.item_id ? <Link to={`/title/${e.item_id}`}>{e.label}</Link> : <strong>{e.label}</strong>}
                  {e.size != null && <span className="muted">{fmtSize(e.size)}</span>}
                  {e.available === false && <span className="status-pill warn">missing</span>}
                </div>
                {e.path && <code>{e.path}</code>}
              </li>
            ))}
          </ul>
        </section>
      ))}
    </div>
  );
}
