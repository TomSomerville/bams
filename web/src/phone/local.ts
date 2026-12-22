// Local Files (the Android app only): the videos and music in the folders picked on the phone (Local.kt says which
// files there are and what their tags say), made into the same Library the Downloads pages show, with the server id
// "local". No server and no descriptions: shows, seasons, movies and albums come from file names and tags.

import { app } from "../android";
import type { ItemDetail, ItemKind } from "../api";
import { episodesOf, ik, shelves, type Item, type Library, type Track } from "./lib";
import { episodeName, isExtra, mainArtist, movieName, stemOf } from "./localNames";

export const LOCAL = "local";
/** Fired on window when a scan found something or a folder came or went. */
export const LOCAL_CHANGED = "bams:local";

export type FolderKind = "tv" | "movies" | "music";
export type LocalFolder = { id: number; kind: FolderKind; name: string; ok: boolean };
export type LocalFile = {
  id: number; kind: FolderKind; folder: number; type: "video" | "audio" | "image"; path: string; size: number;
  /** its inside was looked at (length, tags, picture) */
  read?: boolean;
  duration?: number; title?: string; artist?: string; albumArtist?: string; album?: string; genre?: string;
  track?: number; disc?: number; year?: number; mime?: string; bitrate?: number; thumb?: string;
};
export type LocalRaw = {
  folders: LocalFolder[]; files: LocalFile[]; scanning: boolean; left: number;
  progress: Record<string, { position: number; duration?: number | null; at: number }>;
};
export type LocalLibrary = Library & {
  folders: LocalFolder[]; scanning: boolean; left: number;
  /** when each video was last watched: file id -> time */
  watchedAt: Map<number, number>;
};

export const localApi = {
  library: () => app<LocalRaw>("localLibrary"),
  scan: (force: boolean) => app<void>("localScan", { force }),
  addFolder: (kind: FolderKind) => app<void>("localAddFolder", { kind }),
  removeFolder: (id: number) => app<void>("localRemoveFolder", { id }),
  setWatched: (ids: number[], watched: boolean) => app<void>("localWatched", { ids, watched }),
};

/** A made-up id for a show, artist or album, always the same for the same name, far above the files' small ones. */
function idOf(key: string): number {
  let a = 0xdeadbeef, b = 0x41c6ce57;
  for (let i = 0; i < key.length; i++) {
    const c = key.charCodeAt(i);
    a = Math.imul(a ^ c, 2654435761);
    b = Math.imul(b ^ c, 1597334677);
  }
  a = Math.imul(a ^ (a >>> 16), 2246822507) ^ Math.imul(b ^ (b >>> 13), 3266489909);
  b = Math.imul(b ^ (b >>> 16), 2246822507) ^ Math.imul(a ^ (a >>> 13), 3266489909);
  return 2 ** 52 + (b >>> 0) * 2 ** 19 + ((a >>> 0) & 0x7ffff);
}

const fold = (s: string) => s.normalize("NFKD").replace(/[\u0300-\u036f]/g, "").toLowerCase().replace(/&/g, "and").replace(/[^\p{L}\p{N}]+/gu, "") || s;
const dirOf = (path: string) => path.slice(0, Math.max(0, path.lastIndexOf("/")));
const CODECS: Record<string, string> = { "audio/mpeg": "MP3", "audio/flac": "FLAC", "audio/x-flac": "FLAC", "audio/aac": "AAC" };

function item(kind: ItemKind, id: number, title: string, more: Partial<ItemDetail> = {}): Item {
  return {
    sid: LOCAL, id, kind, library_id: 0, title, year: null, poster: null, backdrop: null, overview: null, genres: [],
    rating: null, runtime: null, match_status: "unmatched", added_at: 0, child_count: null, parent_id: null, tagline: null,
    parsed_title: null, ids: { tmdb: null, imdb: null, tvdb: null, musicbrainz: null }, extra: {}, match_score: null,
    ancestors: [], children: [], files: [], ...more,
  };
}

export function buildLocal(raw: LocalRaw): LocalLibrary {
  const items = new Map<string, Item>();
  const tracks = new Map<string, Track>();
  const fileOf: Library["fileOf"] = new Map();
  const watchedAt = new Map<number, number>();
  const put = (i: Item) => { items.set(ik(LOCAL, i.id), i); return i; };
  const folders = new Map(raw.folders.map((f) => [f.id, f]));

  // pictures lying in the folders: "<folder>|<path without ending>", in lower case
  const images = new Map<string, number>();
  for (const f of raw.files) if (f.type === "image") images.set(`${f.folder}|${f.path.replace(/\.[^.]+$/, "").toLowerCase()}`, f.id);
  const image = (f: LocalFile, dir: string, names: string[]): string | null => {
    for (const n of names) {
      const id = images.get(`${f.folder}|${(dir ? `${dir}/${n}` : n).toLowerCase()}`);
      if (id !== undefined) return `/dl/${LOCAL}/images/i/${id}`;
    }
    return null;
  };
  const thumb = (f: LocalFile) => (f.thumb ? `/dl/${LOCAL}/images/t/${f.thumb}` : null);
  const have = (f: LocalFile) => fileOf.set(ik(LOCAL, f.id), {
    state: folders.get(f.folder)?.ok ? "done" : "missing", size: f.size, got: f.size, audio: [], key: ik(LOCAL, f.id),
  });
  const seen = (f: LocalFile): Partial<ItemDetail> => {
    const p = raw.progress[f.id];
    if (!p) return {};
    watchedAt.set(f.id, p.at);
    const duration = p.duration ?? f.duration ?? null;
    return { progress: { position: p.position, duration, watched: !!duration && p.position >= duration * 0.9 } };
  };

  const videos = raw.files.filter((f) => f.type === "video" && !isExtra(f.path));
  const inDir = new Map<string, number>();
  for (const f of videos) inDir.set(`${f.folder}|${dirOf(f.path)}`, (inDir.get(`${f.folder}|${dirOf(f.path)}`) ?? 0) + 1);

  for (const f of videos) {
    const dir = dirOf(f.path), stem = stemOf(f.path);
    const own = image(f, dir, [`${stem}-poster`, stem, `${stem}-thumb`]);
    const runtime = f.duration ? Math.max(1, Math.round(f.duration / 60)) : null;
    have(f);
    if (f.kind === "movies") {
      const alone = inDir.get(`${f.folder}|${dir}`) === 1;
      const m = movieName(f.path, alone);
      put(item("movie", f.id, m.title, {
        year: m.year, runtime, poster: own ?? (alone ? image(f, dir, ["poster", "folder", "cover", "movie"]) : null) ?? thumb(f), ...seen(f),
      }));
      continue;
    }
    const e = episodeName(f.path, folders.get(f.folder)?.name.replace(/ \(SD card\)$/, "").split("/").pop() ?? "");
    const sid = idOf(`show|${fold(e.show)}|${e.year ?? ""}`);
    const show = items.get(ik(LOCAL, sid)) ?? put(item("show", sid, e.show, { year: e.year }));
    // the show's picture: beside the episode or in the folder above (its season's folder may have one too)
    if (!show.poster?.includes("/images/i/")) {
      const up = dir.includes("/") ? dirOf(dir) : null;
      show.poster = (up ? image(f, up, ["poster", "folder", "cover", "show"]) : null)
        ?? (dir ? image(f, dir, ["poster", "folder", "cover", "show"]) : null) ?? show.poster ?? thumb(f);
    }
    put(item("episode", f.id, e.title, {
      season_number: e.season, episode_number: e.episode ?? undefined, runtime, still: own ?? thumb(f), ancestors: [show], ...seen(f),
    }));
  }

  // Songs, once their tags were read (before that they'd sit under a wrong name for a moment). An album is its name and
  // album artist; files that name no album artist make one album per folder, by "Various Artists" when singers differ.
  const songs = raw.files.filter((f) => f.type === "audio" && f.read).map((f) => {
    const dirs = f.path.split("/").slice(0, -1).filter((d) => !/^(?:cd|dis[ck])[ ._-]*\d{1,2}$/i.test(d));
    const name = stemOf(f.path).replace(/_/g, " ");
    const num = /^(?:(\d)-)?(\d{1,3})[ .\-]+(?=\S)/.exec(name);
    return {
      f, dirs,
      title: f.title ?? (num ? name.slice(num[0].length) : name),
      track: f.track ?? (num ? Number(num[2]) : null),
      artist: f.artist ?? f.albumArtist ?? dirs.at(-2) ?? "Unknown artist",
      album: f.album ?? dirs.at(-1) ?? "Unknown album",
    };
  });
  const singers = new Map<string, Set<string>>();
  const loose = (s: (typeof songs)[number]) => `${s.f.folder}|${s.dirs.join("/")}|${fold(s.album)}`;
  for (const s of songs) if (!s.f.albumArtist) {
    if (!singers.has(loose(s))) singers.set(loose(s), new Set());
    singers.get(loose(s))!.add(fold(mainArtist(s.artist)));
  }
  for (const s of songs) {
    const { f } = s;
    const mixed = !f.albumArtist && !!f.album && singers.get(loose(s))!.size > 1;
    // one folder of loose songs that all lack an album isn't a compilation: each stays its singer's
    const by = mixed ? "Various Artists" : mainArtist(f.albumArtist ?? s.artist);
    const arId = idOf(`artist|${fold(by)}`), alId = idOf(`album|${fold(by)}|${fold(s.album)}`);
    const cover = thumb(f) ?? image(f, dirOf(f.path), ["cover", "folder", "front", "poster"]) ?? image(f, s.dirs.join("/"), ["cover", "folder", "front", "poster"]);
    const artist = items.get(ik(LOCAL, arId)) ?? put(item("artist", arId, by));
    const album = items.get(ik(LOCAL, alId)) ?? put(item("album", alId, s.album, { parent_id: arId, parent_title: by, ancestors: [artist] }));
    album.year ??= f.year ?? null;
    album.poster ??= cover;
    artist.poster ??= cover;
    for (const g of (f.genre ?? "").split(/[;,/]/).map((x) => x.trim()).filter(Boolean)) if (!artist.genres.includes(g)) artist.genres.push(g);
    have(f);
    tracks.set(ik(LOCAL, f.id), {
      sid: LOCAL, id: f.id, file_id: f.id, title: s.title, artist: s.artist, album: s.album, album_id: alId, artist_id: arId,
      album_artist: by, poster: cover, track_number: s.track, disc_number: f.disc ?? null, duration: f.duration ?? null,
      start: null, end: null, available: true,
      playback: { audio_codec: CODECS[f.mime ?? ""] ?? null, bitrate: f.bitrate ?? null } as Track["playback"],
    });
  }

  return {
    servers: new Map([[LOCAL, "This phone"]]), items, tracks, playlists: [], roots: [], fileOf, holidays: new Map(),
    albumAdded: new Map(), used: raw.files.reduce((n, f) => n + f.size, 0),
    folders: raw.folders, scanning: raw.scanning, left: raw.left, watchedAt,
  };
}

/** Opened, stopped before the end, and more than half a minute in (the player starts over below that). */
export const halfway = (i: Item) => !!i.progress && !i.progress.watched && i.progress.position >= 30;

/** The episode to go on with: the one last watched while it isn't finished, else the one after it; a show not started
 *  yet begins at its first season (specials aren't the start). `null`: the last episode is done. */
export function upNext(lib: LocalLibrary, show: Item): Item | null {
  const eps = episodesOf(lib, show);
  let last = -1, at = 0;
  eps.forEach((e, i) => {
    const t = lib.watchedAt.get(e.id) ?? 0;
    // a whole season marked as watched has one time: the later episode counts
    if (t && t >= at) { at = t; last = i; }
  });
  if (last < 0) return eps.find((e) => (e.season_number ?? 0) > 0) ?? eps[0] ?? null;
  return eps[last].progress?.watched ? eps[last + 1] ?? null : eps[last];
}

export type Going = { item: Item; show: Item | null; at: number };

/** Continue Watching: movies stopped halfway, and for each show that was started the episode to go on with; what was
 *  watched last comes first. */
export function continueWatching(lib: LocalLibrary): Going[] {
  const { movies, shows } = shelves(lib);
  const out: Going[] = movies.filter(halfway).map((m) => ({ item: m, show: null, at: lib.watchedAt.get(m.id) ?? 0 }));
  for (const s of shows) {
    const at = Math.max(0, ...episodesOf(lib, s).map((e) => lib.watchedAt.get(e.id) ?? 0));
    const e = at ? upNext(lib, s) : null;
    if (e) out.push({ item: e, show: s, at });
  }
  return out.sort((a, b) => b.at - a.at);
}

export const playLabel = (i: Item) => (halfway(i) ? "Resume" : "Play");
