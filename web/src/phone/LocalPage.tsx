import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { Backdrop } from "../components/Art";
import Icon from "../components/Icon";
import { fmtClock, plural, sxe } from "../format";
import { playTracks, useLib } from "./App";
import { episodesOf, here, ik, shelves } from "./lib";
import { continueWatching, halfway, localApi, type FolderKind, type Going, type LocalLibrary } from "./local";
import { Card, playEpisode, playVideos, Shelf } from "./pages";

// Local Files: the shows, movies and music in the folders picked on this phone (local.ts, Local.kt). A title opens
// the same page a download does (/t/local/<id>).

const TABS = { home: "Home", tv: "Shows", movies: "Movies", music: "Music", folders: "Folders" } as const;
type Tab = keyof typeof TABS;
const KINDS: { kind: FolderKind; title: string; hint: string }[] = [
  { kind: "tv", title: "TV Shows", hint: "A folder for each show, like “My Show/Season 1/My Show S01E01.mkv”. Loose files named like that work too." },
  { kind: "movies", title: "Movies", hint: "Movie files, like “My Movie (2010).mp4”, loose or each in its own folder." },
  { kind: "music", title: "Music", hint: "Songs, sorted by the artist and album in their tags." },
];

export default function LocalPage() {
  const { local } = useLib();
  const [params, setParams] = useSearchParams();  // the tab is in the address: Back from a title returns to it
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { localApi.scan(false).catch(() => {}); }, []);
  if (!local) return <div className="page muted">Loading…</div>;
  const tab = (params.get("tab") ?? "home") as Tab;
  const go = (t: Tab) => { setErr(null); setParams(t === "home" ? {} : { tab: t }, { replace: true }); };
  return (
    <div className="page">
      <div className="page-head">
        <h1>Local Files</h1>
        {local.folders.length > 0 && (
          <div className="segmented local-tabs" role="tablist">
            {(Object.keys(TABS) as Tab[]).map((k) => (
              <button key={k} role="tab" aria-selected={tab === k} className={tab === k ? "on" : ""} onClick={() => go(k)}>{TABS[k]}</button>
            ))}
          </div>
        )}
      </div>
      {local.scanning && <p className="muted" role="status">{local.left ? `Reading ${plural(local.left, "new file")}…` : "Looking through your folders…"}</p>}
      {err && <p className="key-msg bad">{err}</p>}
      {!local.folders.length || tab === "folders" ? <Folders lib={local} onError={setErr} onAdd={() => go("folders")} />
        : tab === "home" ? <Home lib={local} onError={setErr} />
        : tab === "music" ? <Music lib={local} onError={setErr} />
        : <Titles lib={local} kind={tab === "tv" ? "tv" : "movies"} />}
    </div>
  );
}

const nothing = (lib: LocalLibrary, kind: FolderKind, what: string) =>
  lib.scanning ? null : <p className="muted">{lib.folders.some((f) => f.kind === kind) ? `No ${what} found in your folders.` : `No folder for ${what} yet: add one under Folders.`}</p>;

function Titles({ lib, kind }: { lib: LocalLibrary; kind: "tv" | "movies" }) {
  const { shows, movies } = shelves(lib);
  if (kind === "movies") {
    return movies.length ? <div className="grid">{movies.map((i) => <Card key={ik(i.sid, i.id)} it={i} />)}</div> : nothing(lib, "movies", "movies");
  }
  if (!shows.length) return nothing(lib, "tv", "TV shows");
  return (
    <div className="grid">
      {shows.map((i) => {
        const eps = episodesOf(lib, i);
        const todo = eps.filter((e) => !e.progress?.watched).length;
        return <Card key={ik(i.sid, i.id)} it={i} sub={todo === eps.length ? plural(eps.length, "episode") : todo ? `${todo} of ${eps.length} left` : "All watched"} />;
      })}
    </div>
  );
}

function GoingCard({ lib, g, onError }: { lib: LocalLibrary; g: Going; onError: (e: string) => void }) {
  const { item: i, show } = g;
  const p = i.progress;
  const frac = p?.duration && halfway(i) ? p.position / p.duration : 0;
  const ok = here(lib, i.sid, i.id);
  const code = show && sxe(i.season_number ?? 0, i.episode_number);
  const play = () => {
    if (!ok) onError("Its storage isn't there (SD card out?)");
    else if (show) playEpisode(lib, episodesOf(lib, show), i, onError);
    else playVideos([i], 0, onError);
  };
  return (
    <div className="continue-card">
      <button className="continue-frame local-frame" onClick={play} aria-label={`Play ${show ? `${show.title} ${code}` : i.title}`}>
        <Backdrop src={i.still ?? i.poster} title={i.title} className="continue-img" />
        <span className="round-btn local-play"><Icon name="play" size={18} /></span>
        {frac > 0 && <span className="progress"><div style={{ width: `${frac * 100}%` }} /></span>}
      </button>
      <Link to={`/t/${i.sid}/${(show ?? i).id}`} className="poster-title">{(show ?? i).title}</Link>
      <span className="poster-sub">{[show ? `${code} ${i.title}` : null, halfway(i) ? `at ${fmtClock(p?.position)}` : "Up next"].filter(Boolean).join(" · ")}</span>
    </div>
  );
}

function Home({ lib, onError }: { lib: LocalLibrary; onError: (e: string) => void }) {
  const going = continueWatching(lib);
  const { shows, movies, albums } = shelves(lib);
  if (!shows.length && !movies.length && !albums.length) return lib.scanning ? null : <p className="muted">Nothing found in your folders yet. BAMS shows video and music files in the folders you picked under Folders.</p>;
  return (
    <>
      {going.length > 0 && (
        <section className="phone-shelf">
          <div className="section-head"><h2 className="section-title">Continue Watching</h2></div>
          <div className="row-track">{going.map((g) => <GoingCard key={g.item.id} lib={lib} g={g} onError={onError} />)}</div>
        </section>
      )}
      {shows.length > 0 && <Shelf title="TV Shows" to="/local?tab=tv">{shows.slice(0, 30).map((i) => <Card key={i.id} it={i} sub={plural(episodesOf(lib, i).length, "episode")} />)}</Shelf>}
      {movies.length > 0 && <Shelf title="Movies" to="/local?tab=movies">{movies.slice(0, 30).map((i) => <Card key={i.id} it={i} />)}</Shelf>}
      {albums.length > 0 && <Shelf title="Albums" to="/local?tab=music">{albums.slice(0, 30).map((i) => <Card key={i.id} it={i} square />)}</Shelf>}
    </>
  );
}

function Music({ lib, onError }: { lib: LocalLibrary; onError: (e: string) => void }) {
  const [by, setBy] = useState<"artist" | "album">("artist");
  const { artists, albums } = shelves(lib);
  const songs = [...lib.tracks.values()].filter((t) => here(lib, t.sid, t.id));
  if (!lib.tracks.size) return nothing(lib, "music", "music");
  return (
    <>
      <div className="actions music-all">
        <button className="btn primary" disabled={!songs.length}
          onClick={() => playTracks(songs, Math.floor(Math.random() * songs.length), true).catch((e) => onError(e.message))}>
          <Icon name="shuffle" /> Shuffle All
        </button>
        <div className="segmented small" role="tablist">
          <button role="tab" aria-selected={by === "artist"} className={by === "artist" ? "on" : ""} onClick={() => setBy("artist")}>Artists</button>
          <button role="tab" aria-selected={by === "album"} className={by === "album" ? "on" : ""} onClick={() => setBy("album")}>Albums</button>
        </div>
        <span className="muted">{plural(lib.tracks.size, "song")}</span>
      </div>
      <div className="grid">
        {by === "artist" ? artists.map((i) => <Card key={i.id} it={i} round />) : albums.map((i) => <Card key={i.id} it={i} square />)}
      </div>
    </>
  );
}

/** `onAdd`: stay on this tab once the first folder is there, for the others. */
function Folders({ lib, onError, onAdd }: { lib: LocalLibrary; onError: (e: string) => void; onAdd: () => void }) {
  const [asking, setAsking] = useState<number | null>(null);
  const run = (p: Promise<void>) => p.catch((e) => onError(e.message));
  return (
    <>
      <p className="muted">Play your own files from this phone or its SD card, with no server. Pick the folders they're in:
        BAMS only reads them, and never changes, moves or deletes anything there.</p>
      <div className="lib-list">
        {KINDS.map(({ kind, title, hint }) => {
          const mine = lib.folders.filter((f) => f.kind === kind);
          return (
            <section key={kind} className="lib-card settings-card">
              <div className="lib-head"><h3>{title}</h3></div>
              <p className="muted">{hint}</p>
              {mine.length > 0 && (
                <ul className="phone-list">
                  {mine.map((f) => (
                    <li key={f.id} className="phone-row">
                      <div className="phone-row-text">
                        <strong>{f.name}</strong>
                        {!f.ok && <span className="bad">Can't be read right now (SD card out, or the folder is gone)</span>}
                      </div>
                      {asking === f.id ? (
                        <span className="confirm">
                          Stop showing it? The files stay.
                          <button className="btn ghost small danger" onClick={() => { setAsking(null); run(localApi.removeFolder(f.id)); }}>Remove</button>
                          <button className="btn ghost small" onClick={() => setAsking(null)}>Cancel</button>
                        </span>
                      ) : <button className="icon-btn subtle" onClick={() => setAsking(f.id)} aria-label={`Remove the folder ${f.name}`}><Icon name="close" size={16} /></button>}
                    </li>
                  ))}
                </ul>
              )}
              <div className="key-row">
                <button className={`btn small ${mine.length ? "ghost" : "primary"}`} onClick={() => { onAdd(); run(localApi.addFolder(kind)); }}>
                  <Icon name="folder" size={16} /> {mine.length ? "Add another folder" : "Choose folder"}
                </button>
              </div>
            </section>
          );
        })}
      </div>
      {lib.folders.length > 0 && (
        <div className="key-row"><button className="btn small ghost" disabled={lib.scanning} onClick={() => run(localApi.scan(true))}>
          <Icon name="refresh" size={16} /> {lib.scanning ? "Scanning…" : "Scan again"}</button></div>
      )}
      <p className="muted fine-print">Android doesn't let apps have the whole storage or the Download folder itself: make a folder inside it and pick that.</p>
    </>
  );
}
