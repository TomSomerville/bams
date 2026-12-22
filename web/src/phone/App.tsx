import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { Link, NavLink, Route, Routes } from "react-router-dom";
import { app, appDownloads, DOWNLOADS_CHANGED } from "../android";
import { Poster } from "../components/Art";
import FullPlayer, { useAppPlayerRequest, useFullPlayer, useNarrow } from "../components/FullPlayer";
import Icon from "../components/Icon";
import { fmtClock } from "../format";
import { qualityLine } from "../quality";
import { build, ik, type Library, type Manifest, type Raw, type Track } from "./lib";
import { buildLocal, LOCAL, LOCAL_CHANGED, localApi, type LocalLibrary } from "./local";
import LocalPage from "./LocalPage";
import { DownloadsPage, MoviesPage, MusicPage, PlaylistPage, ServersPage, ShowsPage, StartPage, TitlePage } from "./pages";

// The Android app's own pages: what's on the phone (playable with no connection), and the app's server list.
// Styled with the web UI's own stylesheet and parts, so they look like the rest of BAMS.

/** `lib`: the downloads · `local`: Local Files, the person's own folders (local.ts) */
const LibCtx = createContext<{ lib: Library | null; local: LocalLibrary | null; reload: () => void }>({ lib: null, local: null, reload: () => {} });
export const useLib = () => useContext(LibCtx);
/** The library a page's or a song's server id is from. */
export function useSource(sid: string): Library | null {
  const { lib, local } = useLib();
  return sid === LOCAL ? local : lib;
}

export type MusicState = {
  ready: boolean; playing?: boolean; index?: number; position?: number; duration?: number | null;
  shuffle?: boolean; queue?: string[];
  /** the queue's places in the order they play (shuffled when shuffle is on); apps before 0.2.6 don't send it */
  order?: number[];
};
const MusicCtx = createContext<MusicState>({ ready: false });
export const useMusicState = () => useContext(MusicCtx);

/** Play downloaded tracks with the app's music player (it plays on with the screen off). */
export function playTracks(tracks: Track[], index = 0, shuffle = false) {
  const original = (u: string | null) => u?.replace(/^\/dl\/[^/]+\/images\//, "/api/images/") ?? null;
  return app("musicPlay", {
    tracks: tracks.map((t) => ({ sid: t.sid, id: t.id, file: t.file_id, title: t.title, artist: t.artist, album: t.album,
      poster: original(t.poster), start: t.start, end: t.end })),
    index, shuffle,
  });
}

export const musicCmd = (cmd: string, value?: number) => app("musicCmd", value === undefined ? { cmd } : { cmd, value });

type ServerRow = { id: string; name: string; addresses: string[]; online: string | null };

/** Offline: which server stopped answering; online again: a way back to it. */
function Banner() {
  const [lost, setLost] = useState<string | null>(null);
  const [online, setOnline] = useState<ServerRow[]>([]);
  const [busy, setBusy] = useState(false);
  const look = useCallback((check: boolean) => {
    app<{ servers: ServerRow[] }>("servers", { check }).then((r) => setOnline(r.servers.filter((s) => s.online))).catch(() => {});
  }, []);
  useEffect(() => {
    app<{ lost: string } | null>("current").then((c) => setLost(c?.lost ?? null)).catch(() => {});
    look(true);
    const again = () => look(true);
    const t = window.setInterval(again, 30_000);
    window.addEventListener("bams:network", again);
    return () => { window.clearInterval(t); window.removeEventListener("bams:network", again); };
  }, [look]);
  const open = (s: ServerRow) => {
    setBusy(true);
    app("openServer", { id: s.id }).catch(() => { setBusy(false); look(true); });
  };
  if (online.length) {
    const s = online[0];
    return (
      <button className="config-banner phone-banner online" onClick={() => open(s)} disabled={busy}>
        <Icon name="server" size={18} />
        <span><strong>{s.name}</strong> can be reached.</span>
        <span className="config-banner-cta">{busy ? "Opening…" : "Go online"} <Icon name="chevronRight" size={16} /></span>
      </button>
    );
  }
  return (
    <div className="config-banner phone-banner" role="status">
      <Icon name="alert" size={18} />
      <span>{lost ? <>Can't reach <strong>{lost}</strong>. </> : "No server in reach. "}{appDownloads ? "Your downloads play from this phone." : "BAMS opens it as soon as it answers."}</span>
    </div>
  );
}

/** The play queue in the order it plays, from the app's player: tap a song to play it, × takes it out. */
function OfflineQueue() {
  const m = useMusicState();
  const { lib, local } = useLib();
  if (!m.queue) return null;
  const order = m.order?.length === m.queue.length ? m.order : m.queue.map((_, i) => i);
  return (
    <div className="np-queue-rows">
      <ol>
        {order.map((i) => {
          const [sid, id] = (m.queue![i] ?? "").split("|");
          const t = (sid === LOCAL ? local : lib)?.tracks.get(ik(sid, Number(id)));
          return (
            <li key={i}>
              <button className={`np-q-row ${i === m.index ? "on" : ""}`} onClick={() => musicCmd("jump", i)}>
                <span className="np-q-title">{t?.title ?? "Unknown song"}</span>
                <span className="muted">{t?.artist}</span>
                <span className="muted np-q-time">{fmtClock(t?.duration ?? null)}</span>
              </button>
              {i !== m.index && (
                <button type="button" className="icon-btn subtle np-q-remove" onClick={() => musicCmd("remove", i)}
                  aria-label={`Remove ${t?.title ?? "song"}`} title="Remove from the queue"><Icon name="close" size={14} /></button>
              )}
            </li>
          );
        })}
      </ol>
    </div>
  );
}

function NowPlaying() {
  const m = useMusicState();
  const full = useFullPlayer();
  const narrow = useNarrow();
  const [sid, id] = (m.queue?.[m.index ?? -1] ?? "").split("|");
  const lib = useSource(sid);
  const t = m.ready && lib ? lib.tracks.get(ik(sid, Number(id))) : undefined;
  useAppPlayerRequest(!!t, full.show);
  if (!t || !m.queue || m.index === undefined) return null;
  const dur = m.duration ?? t.duration ?? 0;
  const pos = m.position ?? 0;
  const pct = dur ? Math.min(100, (pos / dur) * 100) : 0;
  // downloaded files play as they are: the file's own quality
  const quality = qualityLine({ ...t.playback, mode: "file" });
  const canNext = m.index + 1 < m.queue.length || !!m.shuffle;

  if (full.open) {
    return (
      <FullPlayer
        poster={t.poster} title={t.title} artist={t.artist} album={t.album}
        albumTo={`/t/${sid}/${t.album_id}`} artistTo={`/t/${sid}/${t.artist_id}`} quality={quality}
        playing={!!m.playing} time={pos} duration={dur} canNext={canNext}
        onToggle={() => musicCmd("toggle")} onPrev={() => musicCmd("prev")} onNext={() => musicCmd("next")}
        onSeek={(v) => musicCmd("seek", v)} onClose={full.hide}
        shuffle={{ on: !!m.shuffle, toggle: () => musicCmd("shuffle") }}
        queue={<OfflineQueue />}
      />
    );
  }
  return (
    // phones: the bar (but its buttons) opens the full-screen player
    <div className={`now-playing ${narrow ? "np-tap" : ""}`} role="region" aria-label="Now playing"
      onClick={narrow ? (e) => { if (!(e.target as HTMLElement).closest("button, a, input")) full.show(); } : undefined}>
      <div className="np-track">
        {narrow ? (
          <>
            <span className="np-cover"><Poster src={t.poster} title={t.album} /></span>
            <div className="np-text">
              <span className="np-title">{t.title}</span>
              <span className="np-artist muted">{t.artist}</span>
              {quality && <span className="np-quality">{quality}</span>}
            </div>
          </>
        ) : (
          <>
            <Link to={`/t/${sid}/${t.album_id}`} className="np-cover"><Poster src={t.poster} title={t.album} /></Link>
            <div className="np-text">
              <Link to={`/t/${sid}/${t.album_id}`} className="np-title">{t.title}</Link>
              <Link to={`/t/${sid}/${t.artist_id}`} className="np-artist muted">{t.artist}</Link>
              {quality && <span className="np-quality">{quality}</span>}
            </div>
          </>
        )}
      </div>
      <div className="np-center">
        <div className="np-buttons">
          <button className="icon-btn" onClick={() => musicCmd("prev")} aria-label="Previous"><Icon name="skipBack" size={20} /></button>
          <button className="icon-btn np-play" onClick={() => musicCmd("toggle")} aria-label={m.playing ? "Pause" : "Play"}>
            <Icon name={m.playing ? "pause" : "play"} size={22} />
          </button>
          <button className="icon-btn" onClick={() => musicCmd("next")} disabled={!canNext} aria-label="Next">
            <Icon name="skipForward" size={20} />
          </button>
        </div>
        <div className="np-seek">
          <span className="time">{fmtClock(pos)}</span>
          <input type="range" className="timeline" min={0} max={dur || 1} step={0.5} value={Math.min(pos, dur || 1)}
            style={{ ["--pct" as string]: `${pct}%` }} onChange={(e) => musicCmd("seek", Number(e.target.value))} aria-label="Seek" />
          <span className="time">{fmtClock(dur)}</span>
        </div>
      </div>
      <div className="np-right">
        <button className={`icon-btn ${m.shuffle ? "active" : ""}`} onClick={() => musicCmd("shuffle")} aria-label="Shuffle">
          <Icon name="shuffle" size={18} />
        </button>
        <button className="icon-btn" onClick={() => musicCmd("stop")} aria-label="Stop and clear the queue"><Icon name="close" size={18} /></button>
      </div>
    </div>
  );
}

function Shell({ children }: { children: ReactNode }) {
  const m = useMusicState();
  const base = import.meta.env.BASE_URL;
  return (
    <div className={`shell ${m.ready && m.queue?.length ? "has-np" : ""}`}>
      <nav className="sidebar">
        <NavLink to="/downloads" className="brand" aria-label="Downloads">
          <img src={`${base}brand/bams-wordmark.png`} alt="BAMS — Bad Ass Media Server" />
        </NavLink>
        <NavLink to="/downloads" className="brand-icon" aria-label="Downloads"><img src={`${base}brand/bams-icon.png`} alt="" /></NavLink>
        <div className="nav-group">
          <NavLink to="/downloads" className="nav-item"><Icon name="download" /> <span>Downloads</span></NavLink>
          <div className="nav-label nav-server"><span>On this phone</span></div>
          <NavLink to="/movies" className="nav-item"><Icon name="film" /> <span>Movies</span></NavLink>
          <NavLink to="/shows" className="nav-item"><Icon name="tv" /> <span>TV Shows</span></NavLink>
          <NavLink to="/music" className="nav-item"><Icon name="music" /> <span>Music</span></NavLink>
          <NavLink to="/local" className="nav-item" aria-label="Local Files"><Icon name="folder" /> <span>Local Files</span></NavLink>
        </div>
        <div className="nav-group bottom">
          <NavLink to="/servers" className="nav-item"><Icon name="server" /> <span>Servers</span></NavLink>
        </div>
      </nav>
      <div className="main">
        <Banner />
        {children}
      </div>
      <NowPlaying />
    </div>
  );
}

/** The iPad app's pages: no downloads, so only the start page and the server list (with the banner when no server
 *  answers). The app opens #/start, #/servers or #/offline. */
function IpadApp() {
  const base = import.meta.env.BASE_URL;
  return (
    <Routes>
      <Route path="/start" element={<StartPage />} />
      <Route path="*" element={
        <div className="shell">
          <nav className="sidebar">
            <NavLink to="/servers" className="brand" aria-label="Servers">
              <img src={`${base}brand/bams-wordmark.png`} alt="BAMS — Bad Ass Media Server" />
            </NavLink>
            <NavLink to="/servers" className="brand-icon" aria-label="Servers"><img src={`${base}brand/bams-icon.png`} alt="" /></NavLink>
            <div className="nav-group">
              <NavLink to="/servers" className="nav-item"><Icon name="server" /> <span>Servers</span></NavLink>
            </div>
          </nav>
          <div className="main">
            <Banner />
            <ServersPage />
          </div>
        </div>
      } />
    </Routes>
  );
}

// Each download's manifest, kept here until the app says it changed (`stamp`): asked again on every download's
// progress otherwise. The app sends it in pieces (Bridge "manifest"): one string of everything ran it out of memory.
const manifests = new Map<string, { stamp: string; m: Manifest | null }>();

async function fetchManifest(key: string): Promise<Manifest | null> {
  const parts: Uint8Array[] = [];
  let at = 0;
  for (;;) {
    const r = await app<{ size: number; data: string } | null>("manifest", { key, at });
    if (!r) return null;
    const bytes = Uint8Array.from(atob(r.data), (c) => c.charCodeAt(0));
    parts.push(bytes);
    at += bytes.length;
    if (at >= r.size || !bytes.length) break;
  }
  const all = new Uint8Array(at);
  let o = 0;
  for (const p of parts) { all.set(p, o); o += p.length; }
  try { return JSON.parse(new TextDecoder().decode(all)) as Manifest; } catch { return null; }
}

async function loadLibrary(): Promise<Library> {
  const raw = await app<Raw>("library");
  for (const r of raw.roots) {
    const stamp = r.stamp ?? "";
    let kept = manifests.get(r.key);
    if (!kept || kept.stamp !== stamp) {
      kept = { stamp, m: await fetchManifest(r.key) };
      manifests.set(r.key, kept);
    }
    r.manifest = kept.m;
  }
  const keys = new Set(raw.roots.map((r) => r.key));
  for (const k of [...manifests.keys()]) if (!keys.has(k)) manifests.delete(k);
  return build(raw);
}

export default function App() {
  if (!appDownloads) return <IpadApp />;
  return <AndroidApp />;
}

function AndroidApp() {
  const [lib, setLib] = useState<Library | null>(null);
  const [local, setLocal] = useState<LocalLibrary | null>(null);
  const [music, setMusic] = useState<MusicState>({ ready: false });
  const loading = useRef<Promise<void> | null>(null);
  const again = useRef(false);
  // one load at a time; a change meanwhile loads once more after it
  const reload = useCallback(() => {
    if (loading.current) { again.current = true; return; }
    loading.current = loadLibrary().then(setLib).catch(() => {}).finally(() => {
      loading.current = null;
      if (again.current) { again.current = false; reload(); }
    });
  }, []);
  useEffect(() => {
    reload();
    app<MusicState>("musicState").then(setMusic).catch(() => {});
    const onMusic = (e: Event) => setMusic((e as CustomEvent<MusicState>).detail);
    // read again on every change; only the newest answer counts
    let asked = 0;
    const readLocal = () => {
      const n = ++asked;
      localApi.library().then((r) => { if (n === asked) setLocal(buildLocal(r)); }).catch((e) => console.warn("local files:", e));
    };
    readLocal();
    window.addEventListener(LOCAL_CHANGED, readLocal);
    window.addEventListener("bams:progress", readLocal);
    window.addEventListener(DOWNLOADS_CHANGED, reload);
    window.addEventListener("bams:progress", reload);
    window.addEventListener("bams:music", onMusic);
    return () => {
      asked = -1;
      window.removeEventListener(LOCAL_CHANGED, readLocal);
      window.removeEventListener("bams:progress", readLocal);
      window.removeEventListener(DOWNLOADS_CHANGED, reload);
      window.removeEventListener("bams:progress", reload);
      window.removeEventListener("bams:music", onMusic);
    };
  }, [reload]);

  return (
    <LibCtx.Provider value={{ lib, local, reload }}>
      <MusicCtx.Provider value={music}>
        <Routes>
          <Route path="/start" element={<StartPage />} />
          <Route path="*" element={
            <Shell>
              <Routes>
                <Route path="/movies" element={<MoviesPage />} />
                <Route path="/shows" element={<ShowsPage />} />
                <Route path="/music" element={<MusicPage />} />
                <Route path="/t/:sid/:id" element={<TitlePage />} />
                <Route path="/p/:sid/:ref" element={<PlaylistPage />} />
                <Route path="/local" element={<LocalPage />} />
                <Route path="/servers" element={<ServersPage />} />
                <Route path="*" element={<DownloadsPage />} />
              </Routes>
            </Shell>
          } />
        </Routes>
      </MusicCtx.Provider>
    </LibCtx.Provider>
  );
}
