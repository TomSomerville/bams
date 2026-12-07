"""Turn a file's path (relative to its library root) into "what is this?".

No network, no disk access: pure string work, so it's fast and unit-testable.
guessit does the heavy lifting on messy release names. Our own rules handle folder layouts,
explicit id tags, and SxxEyy patterns that guessit misses (e.g. quoted names).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import PurePosixPath

from guessit import guessit

# Bump when parsing rules change: the next scan re-parses files parsed by an older version.
PARSER_VERSION = 11

# {tmdb-603} [tmdbid=603] {imdb-tt0133093} [imdbid-tt0133093] {tvdb-81189}
_ID_RE = re.compile(r"[\[{](tmdb|imdb|tvdb)(?:id)?[-=]((?:tt)?\d+)[\]}]", re.I)
_IMDB_BARE_RE = re.compile(r"\b(tt\d{7,9})\b")
# S01E02, S01E02E03, S01E02-E03, s1e2, S01.E02; also 1x02 / 1x02x03
_SXE_RE = re.compile(r"(?<![a-z0-9])s(\d{1,4})[ ._-]?e(\d{1,4})((?:[ ._-]?-?e\d{1,4})*)(?![0-9])", re.I)
_NXN_RE = re.compile(r"(?<![a-z0-9])(\d{1,2})x(\d{2,3})((?:x\d{2,3})*)(?![0-9])", re.I)
_SEASON_DIR_RE = re.compile(r"^(?:season|series|staffel|saison|temporada|seizoen)[ ._-]*(\d{1,4})\b|^s(\d{1,4})$", re.I)
_SPECIALS_RE = re.compile(r"^(specials?|extras? season)$", re.I)
# quote marks wrapping a chunk ('S00E01-Episode name'), not apostrophes inside words (Bob's)
_WRAPPING_QUOTES_RE = re.compile(r"(?:(?<=^)|(?<=[\s\-_.(\[]))['\"‘’“”]|['\"‘’“”](?=$|[\s\-_.)\]])")
# "(1080p HULU WEB-DL H265 SDR DDP 5.1 English - ABCD)": a bracketed group of release tags.
_RELEASE_GROUP_RE = re.compile(
    r"[(\[](?=[^)\]]*\b(?:\d{3,4}p|2160p|4k|web-?dl|webrip|bluray|blu-ray|bdrip|hdtv|dvdrip|remux|[xh]\.?26[45]|hevc|avc)\b)"
    r"[^)\]]*[)\]]", re.I)
_GENERIC_STEMS = {"movie", "film", "video", "feature", "main", "title", "video_ts", "bdmv", "index"}
# Scene packs abbreviate the Star Trek series ("Star.Trek.DS9"); TMDB knows the full names (TOS is just "Star Trek").
_STAR_TREK_RE = re.compile(r"^(star[ .]?trek)[ .:_-]+(ds9|tng|tos|voy|ent)$", re.I)
_STAR_TREK = {"ds9": "Deep Space Nine", "tng": "The Next Generation", "tos": "", "voy": "Voyager", "ent": "Enterprise"}
# guessit splits names at hyphens: a folder "Catch-22" reads as "Catch" + episode 22, "Ant-Man.2015" as release group
# "Ant" + "Man", "She-Ra and..." as "She" + a ".ra" file. Such a word is read again with its hyphens swapped for this
# look-alike, which guessit doesn't split at, and swapped back in the answer (_read).
_HYPHEN = "‐"
_HYPHENED_RE = re.compile(r"[^\W_]+(?:-[^\W_]+)+")  # "Catch-22", "9-1-1", "Spider-Man"


@dataclass
class Parsed:
    kind: str                          # 'episode' | 'movie'
    title: str | None = None           # show title (episodes) or movie title
    year: int | None = None
    season: int | None = None
    episodes: list[int] = field(default_factory=list)
    episode_title: str | None = None
    unnumbered: bool = False           # in a season folder but no episode number ("Season 00/Making Of.mkv")
    part: int | None = None            # multi-part movies (cd1 / part2)
    edition: str | None = None
    ids: dict[str, str] = field(default_factory=dict)   # tmdb / imdb / tvdb hints from the path
    release: dict[str, str] = field(default_factory=dict)  # resolution, codecs etc. from the name
    guessed: bool = False              # placed by guess() (auto fill), not by the naming rules

    @property
    def recognized(self) -> bool:
        if not self.title:
            return False
        return self.kind == "movie" or (self.season is not None and (bool(self.episodes) or self.unnumbered))

    def to_dict(self) -> dict:
        d = asdict(self)
        d["recognized"] = self.recognized
        d["v"] = PARSER_VERSION
        return d


def title_key(title: str | None) -> str:
    """Normalised title for grouping files of one show/movie: case, accents, punctuation ignored."""
    if not title:
        return ""
    t = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    t = t.casefold().replace("&", " and ")
    return re.sub(r"[^a-z0-9]+", "", t)


# Editions (owner 2026-10-21): another version of a show or film, kept as a title of its own beside the plain one
# ("MASH" and "MASH (No Laugh Track)"); both match the same TMDB title for their information. Only cuts and versions
# that change what you watch count, not release words (Remastered, Criterion, Limited...). Plex's
# "{edition-Name}" tag names one too.
_EDITION_RE = re.compile(
    r"(?<![a-z0-9])(?:"
    r"no[ ._-]*(?:canned[ ._-]*)?laugh(?:ter|s)?(?:[ ._-]*track)?|"
    r"laugh(?:ter)?[ ._-]*track[ ._-]*(?:removed|free)|"
    r"without[ ._-]+(?:the[ ._-]+)?(?:canned[ ._-]+)?laugh(?:ter|s)?(?:[ ._-]*track)?|laughless|"
    r"director'?s[ ._-]*cut|extended(?:[ ._-]+(?:cut|edition))?|unrated|uncut|theatrical(?:[ ._-]+cut)?|"
    r"final[ ._-]+cut|alternat(?:e|ive)[ ._-]+cut|ultimate[ ._-]+(?:cut|edition)|imax|colou?ri[sz]ed"
    r")(?![a-z0-9])", re.I)
_PLEX_EDITION_RE = re.compile(r"\{edition-([^}]+)\}", re.I)


# A country tag after a show's name ("<Show> (US)", "<Show> UK"): the same show made in another country is
# another show, kept apart like an edition and searched on TMDB with a preference for that country.
_COUNTRY_TAG = re.compile(r"(?<![A-Za-z])([A-Z]{2,3})(?![A-Za-z])")
_COUNTRY_SAME = {"UK": "GB", "USA": "US"}   # tag as written -> ISO code (guessit's)
_COUNTRY_LABEL = {"GB": "UK", "USA": "US"}  # tag as written -> how BAMS names it


def country_tag(text: str, g: dict) -> str | None:
    """The country tag guessit found in a show's name ("US", "UK"...), only when it follows the name in capitals:
    "US and Them" or a show called "Us" are names, not countries."""
    c, title = g.get("country"), _str(g.get("title"))
    code = getattr(c, "alpha2", None)
    if not code or not title:
        return None
    for m in _COUNTRY_TAG.finditer(text):
        tag = m.group(1)
        if m.start() > 0 and _COUNTRY_SAME.get(tag, tag) == code and title_key(text[:m.start()]).startswith(title_key(title)):
            return _COUNTRY_LABEL.get(tag, tag)
    return None


def edition_country(edition: str | None) -> str | None:
    """The ISO country code of a country edition ("UK" -> "GB"), for TMDB's `origin_country`; None otherwise."""
    if not edition or not re.fullmatch(r"[A-Z]{2,3}", edition):
        return None
    return _COUNTRY_SAME.get(edition, edition)


def edition_of(name: str | None) -> str | None:
    """The edition a folder or file name says ("MASH (no canned laughter)" -> "No Canned Laughter"), else None."""
    if not name:
        return None
    if m := _PLEX_EDITION_RE.search(name):
        return " ".join(m.group(1).split()) or None
    for m in _EDITION_RE.finditer(name):
        before = name[:m.start()].rstrip(" ._")
        # a cut's words count only set apart from the name ("Aliens (1986) Director's Cut", "[Final Cut]",
        # "Film - Extended"), never as part of it ("Uncut Gems", "The Final Cut"); laugh-track words always do
        if not ("laugh" in m.group(0).lower() or before.endswith(("(", "[", "{", "-"))
                or re.search(r"(?:19|20)\d\d\)?$", before)):
            continue
        words = re.split(r"[ ._-]+", m.group(0).strip(" ._-"))
        label = " ".join(w[:1].upper() + w[1:].lower() for w in words if w)
        return {"Directors Cut": "Director's Cut", "Imax": "IMAX"}.get(label, label)
    return None


def _without_edition(title: str | None) -> str | None:
    """The name without its edition words ("Blade Runner - Final Cut" -> "Blade Runner")."""
    if not title:
        return title
    t = _PLEX_EDITION_RE.sub(" ", title)
    t = _EDITION_RE.sub(lambda m: " " if edition_of(t[:m.end()].strip()) else m.group(0), t)
    t = re.sub(r"\s{2,}", " ", re.sub(r"[\s(\[{-]+$|\(\s*\)|\[\s*\]", " ", t)).strip(" -–:")
    return t or title


def _unquote(s: str) -> str:
    return re.sub(r"\s{2,}", " ", _WRAPPING_QUOTES_RE.sub(" ", s)).strip()


def _str(v) -> str | None:
    if v is None:
        return None
    if isinstance(v, list):
        return ", ".join(str(x) for x in v)
    return str(v)


def _title(g: dict) -> str | None:
    """guessit splits "Star Trek - Lower Decks" into title "Star Trek" + alternative_title "Lower Decks":
    for us the part after the dash is part of the name (two shows, not one)."""
    title = _str(g.get("title"))
    alt = g.get("alternative_title")
    # "Show - Series 5" (British packs): the part after the dash is a season marker, not part of the name
    alts = [str(a) for a in (alt if isinstance(alt, list) else [alt]) if a and not _SEASON_DIR_RE.match(str(a))]
    title = " - ".join([title, *alts]) if title and alts else title
    if title and (m := _STAR_TREK_RE.match(title)):
        title = f"{m.group(1)} {_STAR_TREK[m.group(2).lower()]}".strip()
    return title


def _int(v) -> int | None:
    if isinstance(v, list):
        v = v[0] if v else None
    return v if isinstance(v, int) else None


# what guessit may have made of the other half of a hyphenated title word ("Catch-22": episode 22, "Ant-Man":
# release group "Ant", "She-Ra": a ".ra" file); a year ("Tenet-2020"), "CD1", "1080p"... stay what they are
_GLUED = {"episode", "release_group", "container", "title", "alternative_title", "episode_title"}


def _labels(g, a: int, b: int) -> set[str]:
    """What guessit read text[a:b] as (the names of its matches overlapping that stretch)."""
    return {name for name, ms in (getattr(g, "matches", None) or {}).items()
            for m in ms if m.span[0] < b and m.span[1] > a}


def _protect(text: str, g, kind: str, folder: bool) -> str:
    """`text` with the hyphens of each hyphenated word that guessit's title cuts through swapped for _HYPHEN."""
    spans = (getattr(g, "matches", None) or {}).get("title") or []
    if not spans:
        return text
    start, end = spans[0].span
    while start < end and not text[start].isalnum():  # spans can take in the separators around them
        start += 1
    while end > start and not text[end - 1].isalnum():
        end -= 1
    out = text
    for m in _HYPHENED_RE.finditer(text):
        a, b = m.span()
        if a < start < b:  # glued on in front: "Ant-|Man.2015", "9-|1-1 Lone Star"
            other = (a, start - 1)
            # all-lowercase scene file names lead with their group: "aaf-movie.name.2010.avi", "st-tng.s02e02.avi"
            if not folder and text == text.lower() and "release_group" in _labels(g, *other):
                continue
        elif a < end < b:  # glued on behind: "Catch|-22", "She|-Ra and the Princesses of Power"
            other = (end + 1, b)
            # in a file name "Naruto-01" is episode 1; a folder names the show ("Catch-22/Season 1/...")
            if (kind == "episode" and not folder and text[other[0]:b].isdigit() and g.get("season") is None
                    and not isinstance(g.get("episode"), list)):
                continue
        else:
            continue
        if _labels(g, *other) <= _GLUED:
            out = out[:a] + text[a:b].replace("-", _HYPHEN) + out[b:]
    return out


def _unprotect(v):
    if isinstance(v, str):
        return v.replace(_HYPHEN, "-")
    if isinstance(v, list):
        return [_unprotect(x) for x in v]
    return v


def _read(text: str, kind: str, folder: bool = False) -> dict:
    """guessit's reading of a name (kind "episode" or "movie"), without splitting a hyphenated title ("Catch-22",
    "Ant-Man", "9-1-1"). folder: a folder's name, which names a show or film ("Catch-22", not episode 22)."""
    g = guessit(text, {"type": kind})
    fixed = _protect(text, g, kind, folder)
    if fixed == text:
        return g
    return {k: _unprotect(v) for k, v in guessit(fixed, {"type": kind}).items()}


def _ids(rel: str) -> dict[str, str]:
    ids = {k.lower(): v for k, v in _ID_RE.findall(rel)}
    if "imdb" in ids and not ids["imdb"].startswith("tt"):
        ids["imdb"] = "tt" + ids["imdb"]
    if "imdb" not in ids and (m := _IMDB_BARE_RE.search(rel)):
        ids["imdb"] = m.group(1)
    return ids


def _release(g: dict) -> dict[str, str]:
    keys = {"screen_size": "resolution", "source": "source", "video_codec": "video_codec",
            "audio_codec": "audio_codec", "audio_channels": "audio_channels",
            "streaming_service": "service", "release_group": "group", "other": "other"}
    return {out: s for k, out in keys.items() if (s := _str(g.get(k)))}


def _clean_stem(name: str) -> str:
    stem = PurePosixPath(name).stem if "." in name else name
    stem = _ID_RE.sub(" ", stem)
    return _unquote(stem)


def _clean_dir(name: str) -> str:
    """Folder names have no extension: never strip a 'suffix' from 'Show.S01.1080p'."""
    s = _unquote(_ID_RE.sub(" ", name))
    return _core(s) or s


def _sxe(text: str) -> tuple[int, list[int], str] | None:
    """Season, episodes, and the text after the match (an episode title candidate)."""
    for rx in (_SXE_RE, _NXN_RE):
        m = rx.search(text)
        if m:
            eps = [int(m.group(2))] + [int(x) for x in re.findall(r"\d+", m.group(3) or "")]
            if len(eps) == 2 and eps[1] > eps[0] and "-" in (m.group(3) or ""):
                eps = list(range(eps[0], eps[1] + 1))  # S01E01-E03 is a range
            return int(m.group(1)), sorted(set(eps)), text[m.end():]
    return None


def _season_from_dir(name: str) -> int | None:
    n = _unquote(name)
    if _SPECIALS_RE.match(n):
        return 0
    if m := _SEASON_DIR_RE.match(n):
        return int(m.group(1) or m.group(2))
    return None


def _core(s: str) -> str:
    """The name without bracketed release-tag groups, for reading titles (not quality info)."""
    return re.sub(r"\s{2,}", " ", _RELEASE_GROUP_RE.sub(" ", s)).strip()


_SEASON_MARK_RE = re.compile(r"(?<![a-z0-9])(s\d{1,4}|season|series|staffel|saison|temporada)(?![a-z])", re.I)


def _folder_year(name: str, year: int | None) -> int | None:
    """The show's year from its folder. "Show 1989 S35 ..." names the show's year; in
    "Show - Series 5 (2019)" the year comes after the season marker and is the season's, not the show's."""
    if year is None:
        return None
    y, s = re.search(str(year), name), _SEASON_MARK_RE.search(name)
    return None if (y and s and s.start() < y.start()) else year


def _show_dir(dirs: list[str]) -> tuple[str | None, int | None]:
    """Which folder names the show, and the season of the season folder the file is in (if any)."""
    at, season = _show_dir_at(dirs)
    return (None if at is None else dirs[at]), season


def _show_dir_at(dirs: list[str]) -> tuple[int | None, int | None]:
    """_show_dir, with the folder's place in `dirs` instead of its name.

    With a season folder ("S03", "Season 2", "Specials"), the show is the folder right above it: in a nested pack
    ("Star.Trek.Megapack/Star.Trek.DS9/S03/...") that's the series, not the pack. Folders below the season folder
    are release folders. Without one, the deepest folder that reads as a season pack ("Pack/The Simpsons S28/...")
    names the show, else the top folder does.
    """
    season_at = [i for i, d in enumerate(dirs) if _season_from_dir(d) is not None]
    if season_at:  # "Season 3/Season 3 Extras/x.avi": both are season folders; the show is above them
        above = [i for i in range(season_at[-1]) if _season_from_dir(dirs[i]) is None]
        return (above[-1] if above else None), _season_from_dir(dirs[season_at[-1]])
    chosen: tuple[int, str] | None = None  # (folder, its title)
    for i in reversed(range(len(dirs))):
        gd = _read(_clean_dir(dirs[i]), "episode", folder=True)
        t = _title(gd)
        if not t or gd.get("episode") is not None or (gd.get("season") is None and not gd.get("year")):
            continue
        if chosen is None:
            chosen = (i, t)
        elif " " not in chosen[1] and title_key(t).startswith(title_key(chosen[1])):
            chosen = (i, t)  # "Parks and Recreation S01-07/Parks S07/...": the pack spells out the one-word inner name
    return (chosen[0] if chosen else 0 if dirs else None), None


def title_folder(rel: str, kind: str) -> str:
    """Where a file's show or movie is, relative to its library root: a show's folder as parse_episode picks it
    ("Star.Trek.Megapack/Star.Trek.DS9" for ".../S03/x.avi"), a movie's file itself. For Fix match."""
    parts = rel.replace("\\", "/").split("/")
    if kind != "show" or len(parts) == 1:
        return "/".join(parts)
    at, _ = _show_dir_at(parts[:-1])
    return "/".join(parts[:at + 1]) if at is not None else "/".join(parts[:-1])


def parse_episode(rel: str) -> Parsed:
    parts = rel.replace("\\", "/").split("/")
    dirs, name = parts[:-1], parts[-1]
    stem = _clean_stem(name)
    p = Parsed(kind="episode", ids=_ids(rel), release=_release(_read(stem, "episode")))
    stem = _core(stem) or stem
    g = _read(stem, "episode")

    if hit := _sxe(stem):
        p.season, p.episodes, tail = hit
    else:
        tail = ""
        p.season = _int(g.get("season"))
        ep = g.get("episode")
        p.episodes = sorted(set(ep)) if isinstance(ep, list) else ([ep] if isinstance(ep, int) else [])

    season_dir = False
    if p.season is None:  # "Show/Season 2/Show - 05.mkv": season from the folders, deepest first
        for d in reversed(dirs):
            s = _season_from_dir(d)
            if s is None:
                s = _int(_read(_unquote(d), "episode", folder=True).get("season"))
            if s is not None:
                p.season, season_dir = s, True
                break
    if p.season is None and p.episodes:
        p.season = 1  # "Show/Show - 05.mkv": Plex treats a bare episode number as season 1

    # Show title: the folder that names the show (see _show_dir); else whatever the filename says.
    show_dir, folder_season = _show_dir(dirs)
    if folder_season is not None and not p.episodes:
        p.season, season_dir = folder_season, True  # "S03/.../ds9.s03.extra1.avi": an extra of the folder's season
    if show_dir:
        gd = _read(_clean_dir(show_dir), "episode", folder=True)
        p.title = _title(gd)
        p.year = _folder_year(_clean_dir(show_dir), _int(gd.get("year")))
        # "MASH (No Laugh Track)/Season 1/...": another version of the show, kept apart (the show folder only:
        # a word in one file's name mustn't split a show)
        p.edition = edition_of(show_dir)
        if p.edition:
            p.title = _without_edition(p.title)
        else:
            p.edition = country_tag(_clean_dir(show_dir), gd)
    if not p.title:
        p.title = _title(g)
        p.edition = p.edition or country_tag(stem, g)  # "The.Office.US.S01E01.mkv" with no show folder
    if p.year is None:
        p.year = _int(g.get("year"))

    et = _str(g.get("episode_title"))
    if (not et or _SXE_RE.search(et)) and tail:
        # guessit missed it, or swallowed the SxxEyy into it (quoted names): look at what follows SxxEyy,
        # letting guessit strip release tags. A bare release group ("...x264-TrollHD") is not a title.
        cand = _str(_read(tail.strip(" ._-–:"), "movie").get("title"))
        junk = {(_str(v) or "").casefold() for v in (g.get("release_group"), g.get("streaming_service"),
                                                      p.release.get("group"), p.release.get("service"))}
        et = cand if cand and cand.casefold() not in junk else None
    p.episode_title = et
    if not p.episodes and season_dir and show_dir and p.title:
        # "Show/Season 00/Behind the Scenes.mkv": no episode number, but the folders say whose and which season
        # it is. Shown under that season (sorted after the numbered episodes), named after the file.
        p.unnumbered = True
        p.episode_title = _loose_title(stem, p.title)
    return p


def _loose_title(stem: str, show: str) -> str:
    """A name for an unnumbered episode: the file name without the show's name and release tags."""
    g = _read(stem, "movie")
    alt = g.get("alternative_title")
    if alt:  # "Star.Trek.DS9.S03.Extra10": guessit reads the show as the title and the rest as an alternative
        t = str(alt[-1] if isinstance(alt, list) else alt)
    else:
        t = _str(g.get("title")) or stem
        words, show_words = re.split(r"[\s._]+", t.strip()), re.split(r"[\s._]+", show.strip())
        if len(words) > len(show_words) and title_key(" ".join(words[:len(show_words)])) == title_key(show):
            t = " ".join(words[len(show_words):])
    return t.strip(" -–:._") or stem


def parse_movie(rel: str) -> Parsed:
    parts = rel.replace("\\", "/").split("/")
    dirs, name = parts[:-1], parts[-1]
    stem = _clean_stem(name)
    g = _read(stem, "movie")
    p = Parsed(kind="movie", ids=_ids(rel), release=_release(g))
    p.title = _title(g)
    p.year = _int(g.get("year"))
    p.part = _int(g.get("part")) or _int(g.get("cd"))
    p.edition = edition_of(name) or (edition_of(dirs[-1]) if dirs else None)

    if dirs:  # "Movie (Year)/whatever.mkv": the folder is often the better name
        gd = _read(_clean_dir(dirs[-1]), "movie", folder=True)
        ft, fy = _title(gd), _int(gd.get("year"))
        generic = not p.title or p.title.casefold() in _GENERIC_STEMS
        # "Ant-Man (2015)/ant-man.2015.mkv": the file's name lost its front (read as a release group), the folder's didn't
        fw, pw = re.findall(r"[^\W_]+", ft or ""), re.findall(r"[^\W_]+", p.title or "")
        cut = 0 < len(pw) < len(fw) and title_key(" ".join(fw[-len(pw):])) == title_key(p.title) and fy in (None, p.year)
        if ft and (generic or (p.year is None and fy is not None)):
            p.title, p.year = ft, fy
        elif cut:
            p.title = ft
        elif p.year is None:
            p.year = fy
    if p.edition:
        p.title = _without_edition(p.title)
    return p


def parse(rel: str, library_type: str) -> Parsed:
    return parse_episode(rel) if library_type == "show" else parse_movie(rel)


# ------------------------------------------------------------------ auto fill: a best guess for what parse() can't place

# Words that number an episode in names without SxxEyy: "Part 3", "Lesson 12", "Ep. 4", "#5", "No. 2"
_LOOSE_EP_RE = re.compile(
    r"(?<![a-z0-9])(ep(?:isode)?|e|part|pt|lesson|lecture|class|session|chapter|ch|day|week|unit|module|no|#)"
    r"[ ._#-]*(\d{1,3})(?![0-9])", re.I)
_GENERIC_EP_WORDS = {"ep", "episode", "e", "part", "pt", "no", "#"}  # say nothing about the series ("Lesson" does)
_LEAD_NUM_RE = re.compile(r"^(\d{1,3})(?=[ ._)\]-]|$)")                # "01 - Intro", "3. Hello"
_TAIL_NUM_RE = re.compile(r"(?<=[ ._(\[-])(\d{1,3})$")                  # "Hello - 05"
# Folders that group a series without saying "season": "Volume 2", "Vol.3", "Book 1", "Level 2", "Part 4"
_LOOSE_SEASON_DIR_RE = re.compile(r"^(?:vol(?:ume)?|book|level|part|year|disc|disk|dvd)[ ._-]*(\d{1,3})$", re.I)
_DISC_DIR_RE = re.compile(r"^(?:cd|dvd|dis[ck]|part|pt|vol(?:ume)?)[ ._-]*\d{1,3}$", re.I)  # "CD1": not a movie's name
_TAGS_RE = re.compile(r"(?<![a-z0-9])(?:\d{3,4}[pi]|[xh]\.?26[45]|hevc|avc|xvid|divx|aac|ac3|dts|mp3|\d\.\d|"
                      r"web-?dl|webrip|bluray|bdrip|dvdrip|hdtv|hdrip|remux|10bit|8bit)(?![a-z0-9])", re.I)


def _words(s: str) -> str:
    """"Some.Name_here-" -> "Some Name here": dots and underscores as spaces, separators trimmed."""
    s = re.sub(r"[._]+", " ", s)
    return re.sub(r"\s{2,}", " ", s).strip(" -–:#()[]")


def _bare(stem: str) -> str:
    """The file name without id tags, quote marks, release-tag groups and loose release tags."""
    s = _core(stem) or stem
    if _TAGS_RE.search(s):
        s = re.sub(r"(?<=[a-z0-9])-[a-z0-9]{2,12}$", "", s, flags=re.I)  # "...x264-GRP": the release group
    s = _TAGS_RE.sub(" ", s)
    s = re.sub(r"(?<![a-z0-9])s\d{1,2}(?![a-z0-9])", " ", s, flags=re.I)  # a season with no episode: "Show S01 ..."
    return re.sub(r"[(\[]\s*[)\]]", " ", s)


def _loose_number(stem: str) -> tuple[int, str, str] | None:
    """An episode number in a name with no SxxEyy: (number, text before it, text after it)."""
    s = re.sub(r"[._]+", " ", _bare(stem)).strip()
    for rx in (_LOOSE_EP_RE, _LEAD_NUM_RE, _TAIL_NUM_RE):
        if (m := rx.search(s)) and (n := int(m.group(m.lastindex))) > 0:
            before = s[:m.start()]
            if rx is _LOOSE_EP_RE and m.group(1).casefold() not in _GENERIC_EP_WORDS:
                before = s[:m.start(2)]  # "Korean Lesson 12": the word belongs to the series' name
            return n, _words(before), _words(s[m.end():])
    return None


def _strip_show(text: str, show: str) -> str:
    """"Korean Lessons - Hello" -> "Hello" when the show is "Korean Lessons"."""
    words, show_words = text.split(), show.split()
    if len(words) > len(show_words) and title_key(" ".join(words[:len(show_words)])) == title_key(show):
        return _words(" ".join(words[len(show_words):]))
    return text


def _tidy(s: str) -> str:
    """A title from a file name: no leading tag groups ("(En_Jp) Story" -> "Story"), and " _ " (a ":" or "|" that
    Windows can't have in names) read as " - "."""
    s = re.sub(r"^\s*(?:[(\[][^)\]]*[)\]]\s*)+", "", s)
    s = re.sub(r"\s+_\s*|\s*_\s+", " - ", s)
    return _words(s)


# "Daria Complete Series", "Futurama - The Complete Collection", "Show Box Set": the show is the part before
_COLLECTION_RE = re.compile(r"[\s\-–:,]+(?:the\s+)?(?:complete(?:\s+(?:series|collection|seasons?))?|box\s*set|"
                            r"all\s+seasons)\s*$", re.I)


def _decollect(title: str | None) -> str | None:
    return (_COLLECTION_RE.sub("", title).strip() or title) if title else title


def _folder_show(d: str) -> tuple[str | None, int | None]:
    """The show a folder names (and its year), read as parse() reads show folders."""
    gd = _read(_clean_dir(d), "episode", folder=True)
    t = _title(gd) or _words(_clean_dir(d)) or None
    return _decollect(t), _folder_year(_clean_dir(d), _int(gd.get("year")))


def _names_film(d: str, film: str) -> bool:
    """Is this folder the film's own ("Daria Is It College Yet 2002 DVDRip XviD/...")?"""
    k = title_key(film)
    return k in {title_key(_str(_read(_clean_dir(d), "movie", folder=True).get("title"))), title_key(_words(_clean_dir(d)))}


def guess(rel: str, library_type: str, force: bool = False) -> Parsed | None:
    """Auto fill: a best guess from the folders and the file name, for a file parse() couldn't place.

    Looser than the naming rules: an episode number from "Part 3" / "Lesson 12" / "01 - Name", a season from
    "Volume 2" / "Level 2" folders, a file with no number becomes an extra of the show its folder names, a film
    (title + year) under a show's folder is one of its Specials (season 0) even inside its own folder
    ("Daria Complete Series/Daria Is It College Yet 2002 .../...avi" -> Daria, Specials). A movie is named after its
    folder or its bare file name. None when there's nothing to go on: a loose file at the top of a TV library with no
    number, or a movie in its own folder with no show folder above it (it belongs in a Movies library).

    force=True (the identify form's "Best guess" button) also guesses those, and returns what the rules say for a
    file they can place. The result has guessed=True; the scanner only uses it when auto fill is on.
    """
    p = parse(rel, library_type)
    if p.recognized:
        if not force:
            return None
        p.guessed = True
        return p
    parts = rel.replace("\\", "/").split("/")
    dirs, stem = parts[:-1], _clean_stem(parts[-1])
    p.guessed = True
    if library_type != "show":
        named = [t for d in reversed(dirs) if (t := _words(_bare(_clean_dir(d)))) and not _DISC_DIR_RE.match(t)]
        own = _words(_bare(stem))
        p.title = next((t for t in [*named, own] if re.search(r"[^\W\d_]", t)), None)  # a name with a letter in it
        if p.title is None:
            return None
        if p.year is None and dirs:
            p.year = _int(_read(_clean_dir(dirs[-1]), "movie", folder=True).get("year"))
        return p

    # TV: the show (from the folders, as parse() read them), a season, an episode number or none (an extra)
    show_dirs = [d for d in dirs if _season_from_dir(d) is None and not _LOOSE_SEASON_DIR_RE.match(_unquote(d))]
    loose_season = next((int(m.group(1)) for d in reversed(dirs) if (m := _LOOSE_SEASON_DIR_RE.match(_unquote(d)))), None)
    if p.season is None:
        p.season = loose_season
    hit = None if p.episodes else _loose_number(stem)
    movie = parse_movie(parts[-1])

    if movie.title and movie.year and not hit and not p.episodes:
        # a film of the show: Specials of the show named by the nearest folder that isn't the film's own
        outer = [d for d in show_dirs if not _names_film(d, movie.title)]
        if outer:
            p.title, p.year = _folder_show(outer[-1])
        elif force:
            p.title, p.year = movie.title, None
        else:
            return None  # "Happy Gilmore 2/Happy.Gilmore.2.2025.mkv": a movie in its own folder, not a show
        p.season = 0 if loose_season is None else loose_season
        p.unnumbered, p.episodes, p.episode_title = True, [], movie.title
        return p if p.recognized else None

    show_dir, _ = _show_dir(dirs)
    if not p.title or not show_dir:
        p.title = _folder_show(show_dirs[-1])[0] if show_dirs else p.title
    p.title = _decollect(p.title)
    if hit:
        n, before, after = hit
        p.episodes = [n]
        if not p.title:  # "Korean Lesson 12.mp4" at the top of the library: the name before the number
            p.title = before or None
        if not p.episode_title and p.title:
            p.episode_title = _strip_show(_tidy(after), p.title) or None
    elif not p.episodes:
        if not p.title or (not show_dirs and not force):
            return None  # a loose file with no number and no show folder: nothing to place it by
        p.unnumbered = True
        p.episode_title = _strip_show(_tidy(_bare(stem)), p.title) or stem
    if p.season is None:
        p.season = 1
    if p.year is not None and movie.year == p.year and not any(str(p.year) in d for d in dirs):
        p.year = None  # the film's year, not the show's
    return p if p.recognized else None
