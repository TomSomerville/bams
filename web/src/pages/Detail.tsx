import { useEffect, useRef, useState, type MouseEvent, type ReactNode } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { MUSIC_KINDS, type FileInfo, type ItemDetail, type ItemSummary, type RemoveMissingResult } from "../api";
import { Backdrop, Poster } from "../components/Art";
import { ListToggle, PlayBadge, PosterCard, progressOf } from "../components/Cards";
import { DownloadButton } from "../components/Download";
import EpisodeOrder from "../components/EpisodeOrder";
import FixMatch from "../components/FixMatch";
import HolidayTags from "../components/HolidayTags";
import { useAuth } from "../auth";
import Icon from "../components/Icon";
import Row from "../components/Row";
import { fmtClock, fmtRuntime, fmtSize, seasonsLabel, sxe } from "../format";
import { useScope } from "../servers";
import { useApi } from "../useApi";
import { MusicDetail } from "./Music";
import { PlayRandomButton } from "../random";

/** Admins: a show holding episodes found under other show names (a series folded into its sequel series on
 *  matching), each name with a Split out that makes its episodes a show of their own. */
function ShowNames({ item }: { item: ItemDetail }) {
  const { call, to } = useScope();
  const navigate = useNavigate();
  const [asking, setAsking] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const names = item.show_names ?? [];
  if (names.length < 2) return null;
  const split = (key: string) => {
    setErr(null);
    call.post<{ item_id: number }>(`/api/items/${item.id}/split`, { key })
      .then((r) => navigate(to(`/title/${r.item_id}`))).catch((e) => setErr((e as Error).message));
  };
  return (
    <div className="tech show-names">
      <div className="tech-file">
        <strong>Episodes found under {names.length} show names</strong>
        <span className="muted">They were taken for the same show and shown as one. If one is another show, split it out,
          then pick its title with Fix match.</span>
      </div>
      {names.map((n) => (
        <div key={n.key} className="tech-file">
          <div className="tech-file-line">
            <strong>{n.name}</strong><span className="muted">{n.files} {n.files === 1 ? "file" : "files"}</span>
            <span className="spacer" />
            {n.split_ok && asking !== n.key && (
              <button className="btn ghost small" onClick={() => setAsking(n.key)}>Split out</button>)}
          </div>
          <code>{n.example}</code>
          {asking === n.key && (
            <div className="missing-confirm">
              <span>Make <strong>{n.name}</strong> a show of its own? It won't be merged again; pick its TMDB title
                with Fix match.</span>
              <button className="btn primary small" onClick={() => split(n.key)}>Split out</button>
              <button className="btn ghost small" onClick={() => setAsking(null)}>Cancel</button>
            </div>
          )}
        </div>
      ))}
      {err && <p className="key-msg bad">{err}</p>}
    </div>
  );
}

/** One of a movie's several files: what its name says, where it is, and (admins) "Split out" when it was found
 *  under another name and folded into this movie on matching. */
function FileHead({ f, admin, done }: { f: FileInfo; admin: boolean; done: (newId?: number) => void }) {
  const { call } = useScope();
  const [asking, setAsking] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const split = () => {
    setErr(null);
    call.post<{ item_id: number }>(`/api/files/${f.id}/split`, {})
      .then((r) => done(r.item_id)).catch((e) => setErr((e as Error).message));
  };
  return (
    <div className="tech-file">
      <div className="tech-file-line">
        <strong>{f.name ?? f.path.split("/").pop()}</strong>
        {!f.available && <span className="status-pill warn">missing</span>}
        <span className="spacer" />
        {admin && f.split_ok && !asking && (
          <button className="btn ghost small" onClick={() => setAsking(true)}
            title={`Make it a movie of its own: ${f.split_name ?? f.name}`}>Split out</button>)}
      </div>
      <code>{f.path}</code>
      {f.split_name && f.split_name !== f.name && (
        <span className="muted">Its folder says <strong>{f.split_name}</strong>.</span>)}
      {asking && (
        <div className="missing-confirm">
          <span>Make <strong>{f.split_name ?? f.name}</strong> a movie of its own? It won't be merged again; pick its TMDB title with
            Fix match.</span>
          <button className="btn primary small" onClick={split}>Split out</button>
          <button className="btn ghost small" onClick={() => setAsking(false)}>Cancel</button>
        </div>
      )}
      {err && <p className="key-msg bad">{err}</p>}
    </div>
  );
}

function TechInfo({ f, head }: { f: FileInfo; head?: ReactNode }) {
  const p = f.probe;
  const rel = f.release ?? {};
  const video = p?.video
    ? [p.video.codec, p.video.resolution, p.video.hdr, p.video.bit_depth === 10 ? "10-bit" : null].filter(Boolean).join(" · ")
    : [rel.video_codec, rel.resolution].filter(Boolean).join(" · ") || "unknown";
  const audio = p?.audio.length
    ? p.audio.map((a) => [a.codec, a.channels ? `${a.channels}ch` : null, a.language].filter(Boolean).join(" ")).join(", ")
    : [rel.audio_codec, rel.audio_channels].filter(Boolean).join(" ") || "unknown";
  const subs = f.subtitles?.length ? f.subtitles.map((s) => s.label).join(", ")
    : p?.subtitles.length ? p.subtitles.map((s) => s.language ?? s.codec).join(", ") : null;
  return (
    <>
      <dl className="tech">
        {head}
        <div><dt>Playback</dt><dd><PlayBadge method={f.playback.method} /></dd></div>
        <div><dt>Video</dt><dd>{video}</dd></div>
        <div><dt>Audio</dt><dd>{audio}</dd></div>
        <div><dt>File</dt><dd>{p?.container ?? f.path.split(".").pop()?.toUpperCase()} · {fmtSize(f.size)}</dd></div>
        {subs && <div><dt>Subtitles</dt><dd>{subs}</dd></div>}
      </dl>
      <p className="tech-note">
        {f.playback.source === "filename" && "Codec info from the file name (no ffprobe data yet). "}
        {f.playback.method === "direct_play" && "Plays as-is in the browser."}
        {f.playback.mode === "remux" && `Browsers can't decode ${f.playback.audio_codec} audio, so the server converts the audio to AAC while streaming. The video is passed through untouched.`}
        {f.playback.method === "direct_stream" && f.playback.mode === "file" && "Plays as-is in Chrome and Edge."}
        {f.playback.method === "transcode" && f.playback.mode === "transcode" &&
          `Browsers can't decode ${f.playback.video_codec ?? "this"} video, so the server converts it to H.264 while streaming.`}
        {f.playback.method === "transcode" && f.playback.mode === "file" &&
          `Browsers can't decode ${f.playback.video_codec ?? "this"} video, and the server has no FFmpeg to convert it.`}
        {f.playback.method !== "transcode" && f.playback.transcode_url && ["HEVC", "AV1", "VP9"].includes(f.playback.video_codec ?? "") &&
          ` Browsers that can't decode ${f.playback.video_codec} get a version converted to H.264.`}
      </p>
    </>
  );
}

/** Mark a movie/episode, or all of a season/show, watched or not; `done` reloads what shows it. */
function WatchedButton({ item, watched, done, small }: { item: ItemSummary; watched: boolean; done: () => void; small?: boolean }) {
  const { call } = useScope();
  const label = watched ? "Mark unwatched" : "Mark watched";
  const what = item.kind === "season" ? " (season)" : item.kind === "show" ? " (all episodes)" : "";
  const toggle = (e: MouseEvent) => {
    e.preventDefault();
    e.stopPropagation();
    call.put(`/api/items/${item.id}/watched`, { watched: !watched }).then(done).catch(() => {});
  };
  return small ? (
    <button className={`icon-btn subtle watch-toggle ${watched ? "on" : ""}`} onClick={toggle} title={label} aria-label={label}>
      <Icon name={watched ? "check" : "eye"} size={16} />
    </button>
  ) : (
    <button className="btn ghost" onClick={toggle}><Icon name={watched ? "eyeOff" : "check"} /> {label}{what}</button>
  );
}

/** Admins: this movie's/show's files the last scan didn't find (deleted or moved), and a way to forget them.
 *  Removing a whole movie (or every episode) takes the title out of BAMS. Media folders are never touched. */
function MissingFiles({ item, done }: { item: ItemDetail; done: () => void }) {
  const { call, to } = useScope();
  const nav = useNavigate();
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ text: string; bad?: boolean } | null>(null);
  const n = item.missing_files ?? 0;
  const all = item.kind === "movie" ? n >= item.files.length : n >= (item.episodes ?? 0) && n > 0;
  if (!n && !msg) return null;

  const remove = async () => {
    setBusy(true);
    setMsg(null);
    try {
      const r = await call.post<RemoveMissingResult>(`/api/items/${item.id}/remove-missing`);
      if (r.title_removed) {
        nav(to(`/library/${item.library_id}`), { replace: true });
        return;
      }
      setAsking(false);
      setMsg({ text: r.kept ? `Removed ${r.removed}. ${r.kept} ${r.kept === 1 ? "is" : "are"} back on disk and stayed.`
        : `Removed ${r.removed} missing ${r.removed === 1 ? "file" : "files"}.` });
      done();
    } catch (e) {
      setMsg({ text: (e as Error).message, bad: true });
    } finally {
      setBusy(false);
    }
  };

  const files = `${n} ${n === 1 ? "file" : "files"}`;
  return (
    <div className="missing-files">
      {n > 0 && (
        <p className="key-msg warn">
          {item.kind === "movie" ? (all ? "This movie's file is" : `${files} of this movie are`)
            : `${files} of this show ${n === 1 ? "is" : "are"}`} no longer on disk (deleted, or moved out of the library).
        </p>
      )}
      {n > 0 && !asking && (
        <button className="btn ghost small" onClick={() => setAsking(true)}><Icon name="close" size={14} /> Remove from BAMS</button>)}
      {asking && (
        <div className="missing-confirm">
          <span>{all ? `Remove ${item.title} from BAMS? Its watch progress goes too.`
            : `Forget the missing ${n === 1 ? "file" : "files"}${item.kind === "show" ? " and the episodes left without one" : ""}?`}
            {" "}Nothing in your media folders is touched.</span>
          <button className="btn primary small" disabled={busy} onClick={remove}>{busy ? "Removing…" : "Remove"}</button>
          <button className="btn ghost small" disabled={busy} onClick={() => setAsking(false)}>Cancel</button>
        </div>
      )}
      {msg && <p className={`key-msg ${msg.bad ? "bad" : "ok"}`}>{msg.text}</p>}
    </div>
  );
}

/** A season's episodes. `picked`: an episode to point out (opened from the watch list), scrolled to once. */
function Episodes({ season, picked, onChange, admin }: { season: ItemSummary; picked: number | null; onChange: () => void;
  /** this server's admin: an episode's holidays can be set by hand */
  admin: boolean }) {
  const { to } = useScope();
  const [tagging, setTagging] = useState<{ id: number; title: string } | null>(null);
  const { data, reload } = useApi<ItemDetail>(`/api/items/${season.id}`);
  const pickedRef = useRef<HTMLLIElement>(null);
  const loaded = !!data;
  useEffect(() => {
    if (loaded) pickedRef.current?.scrollIntoView({ block: "center" });
  }, [loaded]);
  if (!data) return <p className="muted">Loading episodes…</p>;
  const changed = () => { reload(); onChange(); };
  return (
    <>
      <div className="season-bar">
        {data.overview && <p className="muted season-overview">{data.overview}</p>}
        {!!data.episodes && <WatchedButton item={data} watched={data.unwatched === 0} done={changed} />}
        <ListToggle big item={data} what=" season" />
        {!!data.episodes && <DownloadButton id={data.id} title={`${season.title}`} what=" season" />}
      </div>
      <ol className="episodes">
        {data.children.map((e) => (
          <li key={e.id} ref={e.id === picked ? pickedRef : undefined}>
            <Link to={to(`/play/${e.id}`)} className={`episode ${e.progress?.watched ? "seen" : ""} ${e.id === picked ? "picked" : ""}`}>
              <span className="ep-num">{e.episode_number ?? "·"}</span>
              <div className="ep-thumb">
                {e.still ? <img className="ep-img" src={e.still} alt="" loading="lazy" />
                  : <Backdrop src={null} poster={data.poster} title={e.title} className="ep-img" />}
                <span className="round-btn"><Icon name="play" size={16} /></span>
                {progressOf(e) !== null && <div className="progress"><div style={{ width: `${progressOf(e)! * 100}%` }} /></div>}
              </div>
              <div className="ep-text">
                <div className="ep-title">{e.title} <span className="muted ep-sxe">· {sxe(e.season_number!, e.episode_number)}</span></div>
                {/* phones: number, year and length on a line of their own under the title */}
                <div className="ep-meta">{[sxe(e.season_number!, e.episode_number), e.air_date?.slice(0, 4),
                  e.runtime ? `${e.runtime}m` : null].filter(Boolean).join(" · ")}</div>
                {e.overview && <p>{e.overview}</p>}
                {e.file_paths?.map((f) => (
                  <div key={f.path} className="ep-file" title={f.path}>
                    <code>{f.path}</code>{!f.available && <span className="status-pill warn">missing</span>}
                  </div>
                ))}
              </div>
              <span className="ep-time">{[e.air_date?.slice(0, 4), e.runtime ? `${e.runtime}m` : null].filter(Boolean).join(" · ")}</span>
              <ListToggle small item={e} />
              <WatchedButton small item={e} watched={!!e.progress?.watched} done={reload} />
              <DownloadButton small id={e.id} title={`${sxe(e.season_number!, e.episode_number)} ${e.title}`} />
              {admin && (
                <button className="icon-btn small" title="Holidays (Upcoming / Recent Holiday rows)" aria-label={`Holidays of ${e.title}`}
                  onClick={(ev) => { ev.preventDefault(); ev.stopPropagation(); setTagging({ id: e.id, title: e.title }); }}>
                  <Icon name="calendar" size={16} />
                </button>
              )}
            </Link>
          </li>
        ))}
      </ol>
      {tagging && <HolidayTags itemId={tagging.id} title={tagging.title} onClose={() => setTagging(null)} />}
    </>
  );
}

export default function Detail() {
  const { id } = useParams();
  const { to, remote } = useScope();
  const navigate = useNavigate();
  const [search] = useSearchParams();
  const wantSeason = Number(search.get("season")) || null;  // ?season=<season id> (Continue Watching's episode line)
  const pickedEpisode = Number(search.get("episode")) || null;  // &episode=<id>: pointed out (from the watch list)
  const { data: item, error, reload } = useApi<ItemDetail>(`/api/items/${id}`);
  const [seasonIdx, setSeasonIdx] = useState<number | null>(null);
  const [fixing, setFixing] = useState(false);
  const [tagging, setTagging] = useState(false);
  const [ordering, setOrdering] = useState(false);
  const [orderRev, setOrderRev] = useState(0);  // remounts the season's episodes after a new order
  const { user } = useAuth();
  const admin = remote ? remote.is_admin : user.is_admin;  // that server's admin
  const isMusic = !!item && MUSIC_KINDS.includes(item.kind);
  const genre = isMusic ? undefined : item?.genres[0];
  const { data: similar } = useApi<ItemSummary[]>(genre ? `/api/items?genre=${encodeURIComponent(genre)}&limit=20` : null);

  // the season asked for, else the first real season (not Specials), once the item loads
  useEffect(() => {
    if (!item) return;
    const asked = wantSeason ? item.children.findIndex((s) => s.id === wantSeason) : -1;
    const first = item.children.findIndex((s) => (s.season_number ?? 0) > 0);
    setSeasonIdx(asked >= 0 ? asked : first >= 0 ? first : 0);
  }, [item?.id, wantSeason]); // eslint-disable-line react-hooks/exhaustive-deps -- not on reloads (marking watched)

  if (error) return <div className="page"><p className="key-msg bad">{error}</p></div>;
  if (!item) return <div className="page muted">Loading…</div>;
  if (isMusic) return <MusicDetail key={item.id} item={item} reload={reload} />;

  const season = item.kind === "show" && seasonIdx !== null ? item.children[seasonIdx] : null;
  const file = item.files.find((f) => f.available) ?? item.files[0];
  const more = (similar ?? []).filter((i) => i.id !== item.id);
  const resumeAt = item.kind === "movie" && item.progress && !item.progress.watched ? item.progress.position : 0;

  return (
    <div className="detail">
      <div className="detail-bg">
        <Backdrop src={item.backdrop} poster={item.poster} title={item.title} className="detail-img" />
        <div className="detail-shade" />
      </div>

      <div className="detail-body">
        <div className="detail-poster"><Poster src={item.poster} title={item.title} /></div>
        <div className="detail-info">
          <h1>{item.title}</h1>
          <div className="meta">
            {item.rating ? <span className="score">★ {item.rating.toFixed(1)}</span> : null}
            {item.year && <span>{item.year}</span>}
            <span>{item.kind === "show" ? seasonsLabel(item) : fmtRuntime(item.runtime)}</span>
            {item.genres.map((g) => <span key={g} className="tag">{g}</span>)}
          </div>
          {item.tagline && <p className="tagline">{item.tagline}</p>}
          {item.overview ? <p className="overview">{item.overview}</p>
            : item.match_status !== "matched" && item.match_status !== "manual" && (
              <p className="key-msg warn">
                {item.match_status === "pending" ? "Not looked up on TMDB yet (it happens after the next scan)."
                  : "BAMS couldn't confidently identify this on TMDB. Use Fix match to pick the right title."}
              </p>
            )}
          <div className="actions">
            {item.kind === "movie" && file && (
              <Link to={to(`/play/${item.id}`)} className="btn primary">
                <Icon name="play" /> {resumeAt ? `Resume from ${fmtClock(resumeAt)}` : "Play"}
              </Link>
            )}
            {resumeAt > 0 && <Link to={to(`/play/${item.id}?start=0`)} className="btn ghost"><Icon name="refresh" /> Start over</Link>}
            {item.kind === "movie" && <WatchedButton item={item} watched={!!item.progress?.watched} done={reload} />}
            {item.kind === "show" && !!item.episodes && <WatchedButton item={item} watched={item.unwatched === 0} done={reload} />}
            <ListToggle big item={item} />
            {item.kind === "movie" && file && (
              <DownloadButton id={item.id} title={item.title} audio={file.probe?.audio.map((a) => a.codec)} />)}
            {item.kind === "show" && !!item.episodes && <DownloadButton id={item.id} title={item.title} what=" show" />}
            {(!remote || remote.is_admin) && (  // another server's titles: only its admins can fix them
              <button className="btn ghost" onClick={() => setFixing(true)}><Icon name="edit" /> Fix match</button>)}
            {item.kind === "show" && admin && !!item.ids.tmdb && (
              <button className="btn ghost" onClick={() => setOrdering(true)} title="If episodes have the wrong titles">
                <Icon name="list" /> Episode order</button>)}
            {item.kind === "movie" && admin && (
              <button className="btn ghost" onClick={() => setTagging(true)} title="Upcoming / Recent Holiday rows">
                <Icon name="calendar" /> Holidays</button>)}
            {item.kind === "show" && !!item.episodes && <PlayRandomButton path={`/api/items/${item.id}/random`} />}
            {item.ids.imdb && (
              <a className="btn ghost" href={`https://www.imdb.com/title/${item.ids.imdb}/`} target="_blank" rel="noreferrer">IMDb</a>
            )}
          </div>
          {admin && <MissingFiles item={item} done={reload} />}
          {admin && item.kind === "show" && <ShowNames item={item} />}
          {item.kind === "movie" && item.files.length === 1 && <TechInfo f={item.files[0]}
            head={<FileHead f={item.files[0]} admin={admin} done={() => reload()} />} />}
          {item.kind === "movie" && item.files.length > 1 && (
            <div className="tech-files">
              <p className="tech-note">This movie has {item.files.length} files.</p>
              {item.files.map((f) => (
                <TechInfo key={f.id} f={f} head={<FileHead f={f} admin={admin}
                  done={(id) => (id ? navigate(to(`/title/${id}`)) : reload())} />} />
              ))}
            </div>
          )}
        </div>
      </div>

      {item.kind === "show" && item.children.length > 0 && (
        <section className="seasons">
          <div className="season-tabs">
            {item.children.map((s, k) => (
              <button key={s.id} className={`chip ${seasonIdx === k ? "on" : ""}`} onClick={() => setSeasonIdx(k)}>
                {s.title} <span className="chip-count">{s.unwatched === 0 && s.episodes ? "✓" : s.child_count}</span>
              </button>
            ))}
          </div>
          {season && <Episodes key={`${season.id}.${orderRev}`} season={season} onChange={reload} admin={admin}
            picked={season.id === wantSeason ? pickedEpisode : null} />}
        </section>
      )}

      {more.length > 0 && (
        <div className="rows">
          <Row title="More like this">{more.map((i) => <PosterCard key={i.id} item={i} />)}</Row>
        </div>
      )}
      {fixing && <FixMatch item={item} onClose={() => { setFixing(false); reload(); }} />}
      {tagging && <HolidayTags itemId={item.id} title={item.title} onClose={() => setTagging(false)} />}
      {ordering && <EpisodeOrder item={item} onClose={(changed) => {
        setOrdering(false);
        if (changed) { setOrderRev((n) => n + 1); reload(); }
      }} />}
    </div>
  );
}
