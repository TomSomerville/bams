// What a file in Local Files is, read from its path alone (relative to the folder that was picked). The server's
// parser (server/bams/parse.py) does this with guessit and TMDB; on the phone there's neither, so this knows the usual
// layouts and falls back to the file's own name. Pure functions: `npm test` in web/ runs test/localNames.test.mjs.

export type EpisodeName = { show: string; year: number | null; season: number; episode: number | null; title: string };
export type MovieName = { title: string; year: number | null };

// No regular expression here may look behind ("(?<!"): the iPad app loads this bundle too, and iPadOS 15's WebKit
// refuses the whole script for one. A pattern's first group is what comes before the match instead; find() leaves it out.
type Match = { index: number; end: number; g: string[] };
function find(re: RegExp, s: string): Match | null {
  const m = re.exec(s);
  return m && { index: m.index + m[1].length, end: m.index + m[0].length, g: m.slice(2) };
}

// where a release name stops being a title ("Show.S01E01.Pilot.720p.HDTV…")
const TAGS = /(^|[^a-z0-9])(?:\d{3,4}[pi]|4k|uhd|[xh][ .]?26[45]|hevc|avc|av1|xvid|divx|web|web[ -]?dl|web[ -]?rip|blu[ -]?ray|b[dr]rip|hdtv|hdrip|dvd(?:rip)?|remux|remastered|proper|repack|10bit|hdr(?:10)?|aac|e?ac3|dts|ddp?\d|dual[ -]audio)(?![a-z0-9])/i;
const SXE = /(^|[^a-z0-9])s(\d{1,4})[ ._-]*e(\d{1,4})(?:[ ._-]?-?e\d{1,4})*(?![0-9])/i;
const NXN = /(^|[^a-z0-9])(\d{1,2})x(\d{2,3})(?![0-9])/i;
const DATE = /(^|\D)((?:19|20)\d\d)[ ._-](\d\d)[ ._-](\d\d)(?!\d)/;
const SEASON_WORD = /(^|[^a-z0-9])(?:(?:season|series|staffel|saison|temporada|seizoen)[ ._-]*(\d{1,4})|s(\d{1,2}))(?![a-z0-9])/i;
const SPECIALS = /^(?:specials?|extras?|bonus|featurettes?)$/i;
const DISC = /^(?:cd|dvd|dis[ck]|vol(?:ume)?)[ ._-]*\d{1,3}$/i;
const YEAR = /(^|\D)((?:19|20)\d\d)(?!\d)/g;

/** `s` up to the first release tag (all of it when that comes first). */
const untagged = (s: string) => { const t = find(TAGS, s); return t && t.index > 0 ? s.slice(0, t.index) : s; };

const spaces = (s: string) => s.replace(/[._]+/g, " ").replace(/\s+/g, " ").trim();
const trim = (s: string) => s.replace(/^[\s\-–:,([]+|[\s\-–:,([]+$/g, "").trim();

export const stemOf = (path: string) => path.slice(path.lastIndexOf("/") + 1).replace(/\.[^.]{1,5}$/, "");

/** A title and its year out of a folder's or file's name, release tags cut off. */
export function nameOf(raw: string): MovieName {
  let s = spaces(raw).replace(/\{[^}]*\}|\[[^\]]*\]/g, " ");  // {tmdb-603}, [Group]
  s = untagged(s);
  // the last year is the release's ("2012 (2009)", "Blade Runner 2049 2017"); one that starts the name is the title
  const years = [...s.matchAll(YEAR)].filter((m) => trim(s.slice(0, m.index)) !== "");
  const y = years.at(-1);
  if (y) s = s.slice(0, y.index);
  return { title: trim(spaces(s)) || trim(spaces(raw)), year: y ? Number(y[2]) : null };
}

/** The season a folder is ("Season 02", "S2", "Show.S02.1080p", "Specials"), and the show named before it, if any. */
function seasonDir(dir: string): { season: number; show: string } | null {
  if (SPECIALS.test(dir.trim())) return { season: 0, show: "" };
  const m = find(SEASON_WORD, dir);
  return m ? { season: Number(m.g[0] ?? m.g[1]), show: trim(spaces(dir.slice(0, m.index))) } : null;
}

export function episodeName(path: string, folder: string): EpisodeName {
  const parts = path.split("/");
  const stem = stemOf(path);
  let dirs = parts.slice(0, -1).filter((d) => !DISC.test(d));

  // what the file says itself
  let season: number | null = null, episode: number | null = null, before = "", after = "", dated = "";
  const sx = find(SXE, stem) ?? find(NXN, stem);
  const date = sx ? null : find(DATE, stem);
  if (sx) {
    season = Number(sx.g[0]); episode = Number(sx.g[1]);
    before = stem.slice(0, sx.index); after = stem.slice(sx.end);
  } else if (date) {
    season = Number(date.g[0]); episode = Number(date.g[1] + date.g[2]);
    before = stem.slice(0, date.index); after = stem.slice(date.end);
    dated = date.g.join("-");
  }

  // the folders: seasons off the end, then the one above is the show
  let show = "";
  while (dirs.length && !show) {
    const d = dirs[dirs.length - 1];
    const own = find(SXE, d);  // a release folder for one episode: "Show.S01E02.720p-GRP/"
    if (own) { show = trim(spaces(d.slice(0, own.index))); dirs = dirs.slice(0, -1); continue; }
    const s = seasonDir(d);
    if (!s) { show = d; break; }
    season ??= s.season;
    show = s.show;
    dirs = dirs.slice(0, -1);
  }

  if (episode === null) {
    // "05 - Title", "Episode 5", "Show - 05"; the release tags cut off first, so "720p" is never an episode
    const s = spaces(stem).replace(/\[[^\]]*\]|\([^)]*\)/g, " ").trim();
    const name = trim(untagged(s));
    const m = find(/(^|[^a-z])(?:episode|ep|e|part)[ -]*(\d{1,4})(?!\d)/i, name) ?? find(/^()(\d{1,3})(?=[ )-]|$)/, name) ?? find(/( )(\d{1,3})$/, name);
    if (m) {
      episode = Number(m.g[0]);
      before = name.slice(0, m.index); after = name.slice(m.end);
    } else after = name;
  }

  const named = nameOf(show || (before && trim(spaces(before))) || (sx || date || episode !== null ? folder : folder || stem));
  const clean = (() => {
    const s = spaces(after).replace(/\[[^\]]*\]/g, " ");
    const t = find(TAGS, s);
    return trim((t ? s.slice(0, t.index) : s).replace(/[([]\s*$/, ""));
  })();
  return {
    show: named.title, year: named.year, season: season ?? 1, episode,
    title: clean || dated || (episode !== null ? `Episode ${episode}` : spaces(stem)),
  };
}

const GENERIC = /^(?:movie|film|video|feature|main|title|index|\d{1,2})$/i;

/** `alone`: the only video in its folder, so the folder's name is the movie's too. */
export function movieName(path: string, alone: boolean): MovieName {
  const parts = path.split("/");
  const own = nameOf(stemOf(path));
  const dir = alone && parts.length > 1 ? nameOf(parts[parts.length - 2]) : null;
  if (dir && (GENERIC.test(own.title) || (own.year === null && dir.year !== null))) return dir;
  return own;
}

/** Trailers and samples that come with a movie: not movies of their own. */
export const isExtra = (path: string) =>
  /(?:^|[/ ._-])(?:sample|trailer)$/i.test(stemOf(path)) || /(?:^|\/)(?:samples?|trailers?|extras?|featurettes?)\//i.test(path);

/** An artist's own name out of a credit: "A feat. B" and "A; B" are A's (server: music.main_artist). */
export const mainArtist = (s: string) => trim(s.split(/;|\0| \/ |[ (]+(?:feat|ft|featuring)\b\.?/i)[0]) || s;
