"""Music libraries: audio files -> artist > album > track, and album/artist artwork.

Where the facts come from, best first:
  1. the file's own tags (ID3, Vorbis comments, MP4 atoms, APE...), read by ffprobe during the scan
  2. the folder layout, Plex's music convention:
       Artist/Album (Year)/01 - Title.ext
       Artist/Album/CD1/01 Title.ext          (disc folders: CD1, Disc 2, Disk 3)
       Artist - Album (Year)/01. Title.ext
       Artist_-_01_-_Title.ext                (FMA/archive.org style; artist/album prefixes are dropped)
Every audio file becomes a track (like Plex): nothing is left "unrecognised".

CUE sheets (cue.py): a whole album in one file plus a .cue (or a CUESHEET tag) becomes one track per
sheet entry, each a stretch of the file (file_items.cue_start/cue_end).

Artwork, best first: an image next to the music (cover.jpg, folder.jpg... / artist.jpg one folder up),
then the picture embedded in a track, then (music_match) the Cover Art Archive / Wikimedia Commons. Either
way the bytes are READ from the media folder and the copy goes into the data dir (images/music/); nothing
is ever written next to the media. items.poster_src remembers where a poster came from, so a cover.jpg
added later replaces embedded or downloaded art.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import logging
import os
import re
import sqlite3
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import cue, readonly, stream
from .config import ALBUM_ART_NAMES, ART_EXTS, ARTIST_ART_NAMES
from .db import Tx, jdump, jload, now
from .parse import title_key

log = logging.getLogger(__name__)

PARSER_VERSION = 3  # bump to make the next scan re-read every music file's tags/path (2: CUE sheets, 3: main artist)
VARIOUS = "Various Artists"
UNKNOWN_ARTIST = "Unknown Artist"
UNKNOWN_ALBUM = "Unknown Album"
POPULAR_REFRESH = 30 * 86400  # seconds a ListenBrainz ranking is kept before it's asked for again
POPULAR_KEEP = 1000
_VARIOUS_KEYS = {"variousartists", "various", "va", "compilations", "compilation", "soundtracks"}

_DISC_DIR_RE = re.compile(r"^(?:cd|disc|disk)\s*[-_.]?\s*(\d{1,2})\b", re.IGNORECASE)
_TRAILING_BRACKET_RE = re.compile(r"\s*[\[(]([^\[\]()]*)[\])]\s*$")
_YEAR_RE = re.compile(r"^(1[89]\d\d|2[01]\d\d)$")
# "01 - Title", "01. Title", "01 Title", "1-03 Title" (disc-track), "103 Title" (disc 1, track 3)
_NUM_PREFIX_RE = re.compile(r"^(?:(?P<disc>\d{1,2})[-.](?=\d{2}\D))?(?P<num>\d{1,3})(?:\s*[-._)]\s*|\s+)(?P<rest>\S.*)$")
# Between artists in a tag: only what can't be part of a name. "&", "," and "and" stay ("Simon & Garfunkel",
# "Earth, Wind & Fire"); so does a "/" without spaces ("AC/DC").
_ARTIST_SEP_RE = re.compile(r"[;\x00]|\s+/\s+")
_FEATURING_RE = re.compile(r"[\s(\[]+(?:feat|ft|featuring)\b\.?\s.*$", re.IGNORECASE)


@dataclass
class Track:
    title: str
    album: str
    album_artist: str
    artist: str | None = None          # the performer, when it isn't the album artist (features, compilations)
    year: int | None = None
    track: int | None = None
    disc: int | None = None
    genres: list[str] = field(default_factory=list)
    duration: float | None = None
    compilation: bool = False
    source: str = "path"               # "tags" if artist/album came from the file's tags, "cue" from a cue sheet
    start: float | None = None         # CUE tracks: where in the file this track runs (seconds)
    end: float | None = None

    recognized = True  # every audio file is placed somewhere

    def to_dict(self) -> dict:
        d = asdict(self)
        d.update(kind="track", v=PARSER_VERSION)
        return d


def sort_title(title: str) -> str:
    """"The Beatles" sorts under B, like every music app."""
    return re.sub(r"^(the|a|an)\s+(?=\S)", "", title.strip(), flags=re.IGNORECASE)


def _num(v: str | None) -> int | None:
    """'3', '03', '3/12' -> 3. Zero and junk -> None."""
    if not v:
        return None
    m = re.match(r"\s*(\d+)", str(v))
    n = int(m.group(1)) if m else 0
    return n or None


def _year(v: str | None) -> int | None:
    m = re.match(r"\s*(\d{4})", str(v or ""))
    return int(m.group(1)) if m and _YEAR_RE.match(m.group(1)) else None


def _split_dir(name: str) -> tuple[str, int | None]:
    """'Directionless EP (2011) [FLAC]' -> ('Directionless EP', 2011)."""
    year = None
    while (m := _TRAILING_BRACKET_RE.search(name)) and m.start() > 0:
        inner = m.group(1).strip()
        if _YEAR_RE.match(inner):
            year = year or int(inner)
        name = name[: m.start()]
    return name.strip(), year


def _clean_title(stem: str, artist: str | None, album: str | None) -> tuple[str, int | None, int | None]:
    """File name -> (title, track, disc), dropping artist/album prefixes and the track number."""
    if " " not in stem and "_" in stem:
        stem = stem.replace("_", " ")  # Broke_For_Free_-_01_-_Night_Owl
    stem = re.sub(r"\s{2,}", " ", stem).strip()
    drop = {title_key(x) for x in (artist, album) if x}
    parts = [p.strip() for p in stem.split(" - ")]
    track = disc = None
    kept: list[str] = []
    for p in parts:
        if title_key(p) in drop and len(parts) > 1:
            continue
        if track is None and p.isdigit() and len(p) <= 3:
            track = int(p)
            continue
        if track is None and not kept and (m := _NUM_PREFIX_RE.match(p)):
            n = int(m.group("num"))
            if m.group("disc"):
                disc, track = int(m.group("disc")), n
            elif n >= 100:
                disc, track = n // 100, n % 100
            else:
                track = n
            p = m.group("rest").strip()
        kept.append(p)
    title = " - ".join(kept).strip(" -._") or stem
    return title, track or None, disc


def _artists(v: str) -> list[str]:
    """Every name in an artist tag: 'A;B', 'A / B' -> ['A', 'B']."""
    return [a for a in (x.strip() for x in _ARTIST_SEP_RE.split(v)) if a]


def main_artist(v: str) -> str:
    """Who a release is filed under: the first name in the tag, without its features ('A;B', 'A feat. B' -> 'A')."""
    names = _artists(v)
    return _FEATURING_RE.sub("", names[0]).strip() or names[0] if names else v.strip()


def _performer(v: str | None, album_artist: str) -> str | None:
    """Everyone on a track, for showing beside its title; None when that's just the album artist."""
    credit = ", ".join(_artists(v or "")) or None
    return None if credit and title_key(credit) == title_key(album_artist) else credit


def _genres(v: str | None) -> list[str]:
    out: list[str] = []
    for g in re.split(r"[;\x00]", v or ""):
        g = g.strip()
        if g and g not in out:
            out.append(g)
    return out


def parse_track(rel: str, probe: dict | None = None) -> Track:
    """A music file's relative path (and its ffprobe summary, if it's been probed) -> Track."""
    parts = rel.split("/")
    stem = os.path.splitext(parts[-1])[0]
    dirs = parts[:-1]
    disc_dir = None
    if dirs and (m := _DISC_DIR_RE.match(dirs[-1])):
        disc_dir = int(m.group(1))
        dirs = dirs[:-1]
    album_dir, dir_year = _split_dir(dirs[-1]) if dirs else (None, None)
    artist_dir = dirs[-2] if len(dirs) >= 2 else None
    if album_dir and not artist_dir and " - " in album_dir:
        artist_dir, album_dir = (s.strip() for s in album_dir.split(" - ", 1))

    tags = (probe or {}).get("tags") or {}
    compilation = str(tags.get("compilation", "")).strip() in ("1", "true", "yes")
    if artist_dir and title_key(artist_dir) in _VARIOUS_KEYS:
        compilation = True

    t_artist, t_album = tags.get("artist"), tags.get("album")
    album_artist = main_artist(tags.get("album_artist") or (VARIOUS if compilation else None) or t_artist
                               or artist_dir or UNKNOWN_ARTIST)
    album = (t_album or album_dir or UNKNOWN_ALBUM).strip()
    name_title, name_track, name_disc = _clean_title(stem, t_artist or artist_dir, t_album or album_dir)
    return Track(
        title=(tags.get("title") or "").strip() or name_title,
        album=album, album_artist=album_artist, artist=_performer(t_artist, album_artist),
        year=_year(tags.get("date")) or _year(tags.get("originaldate")) or dir_year,
        track=_num(tags.get("track")) or name_track,
        disc=_num(tags.get("disc")) or disc_dir or name_disc,
        genres=_genres(tags.get("genre")),
        duration=(probe or {}).get("duration"),
        compilation=compilation,
        source="tags" if (t_artist or t_album or tags.get("album_artist")) else "path",
    )


def parse_cue_tracks(rel: str, probe: dict | None, sheet: cue.CueSheet, block: cue.CueFile) -> list[Track]:
    """One Track per entry of a cue sheet's FILE block. The sheet was written for this rip, so its album,
    performer and titles come first; the file's own tags and folders fill what it leaves out."""
    base = parse_track(rel, probe)
    total = (probe or {}).get("duration")
    album_artist = main_artist(sheet.performer or "") or base.album_artist
    out = []
    for ct in block.tracks:
        end = ct.end if ct.end is not None else total
        out.append(Track(
            title=(ct.title or "").strip() or f"Track {ct.number}",
            album=(sheet.title or "").strip() or base.album, album_artist=album_artist, artist=_performer(ct.performer, album_artist),
            year=_year(sheet.date) or base.year, track=ct.number, disc=base.disc,
            genres=_genres(sheet.genre) or base.genres,
            duration=round(end - ct.start, 3) if end is not None else None,
            compilation=base.compilation, source="cue" if ct.title else "path",
            start=round(ct.start, 3), end=round(ct.end, 3) if ct.end is not None else None))
    return out


# ------------------------------------------------------------------ item graph

def _insert(con: sqlite3.Connection, lib_id: int, kind: str, title: str, **cols) -> int:
    t = now()
    fields = {"library_id": lib_id, "kind": kind, "title": title, "added_at": t, "updated_at": t, **cols}
    return con.execute(f"INSERT INTO items ({', '.join(fields)}) VALUES ({', '.join('?' * len(fields))})",
                       tuple(fields.values())).lastrowid


def _artist(con: sqlite3.Connection, lib_id: int, name: str) -> int:
    key = title_key(name) or name.casefold()
    row = con.execute("SELECT item_id FROM item_keys WHERE library_id=? AND kind='artist' AND title_key=?",
                      (lib_id, key)).fetchone()
    if row:
        return row["item_id"]
    item_id = _insert(con, lib_id, "artist", name, parsed_title=name, title_key=key, sort_title=sort_title(name))
    con.execute("INSERT INTO item_keys (library_id, kind, title_key, year, item_id) VALUES (?, 'artist', ?, 0, ?)",
                (lib_id, key, item_id))
    return item_id


def album_alias(artist: str, title: str) -> str:
    """The item_keys key under which an album merged into another one is still found: by names, not ids,
    because the merged-away album's artist may have been deleted (and re-created by a later scan)."""
    return f"{title_key(artist) or artist.casefold()}|{title_key(title) or title.casefold()}"


def _album(con: sqlite3.Connection, lib_id: int, artist: str, title: str, was: int | None = None) -> int:
    """Albums group by album artist + album title (so one album split over two folders stays one). An album
    that was merged into another (same MusicBrainz release, music_match.merge_albums) goes to that one. `was` = the
    album the track is on now: filed under a whole credit ("A;B") by an older parser, it moves to its main artist
    with its art and identification."""
    alias = con.execute("SELECT item_id FROM item_keys WHERE library_id=? AND kind='album' AND title_key=?",
                        (lib_id, album_alias(artist, title))).fetchone()
    if alias:
        return alias["item_id"]
    artist_id = _artist(con, lib_id, artist)
    key = title_key(title) or title.casefold()
    row = con.execute("SELECT id FROM items WHERE parent_id=? AND kind='album' AND title_key=?",
                      (artist_id, key)).fetchone()
    if row:
        return row["id"]
    old = was and con.execute("""SELECT al.title_key, ar.title artist FROM items al JOIN items ar ON ar.id=al.parent_id
                                 WHERE al.id=?""", (was,)).fetchone()
    if old and old["title_key"] == key and title_key(main_artist(old["artist"])) == title_key(artist):
        con.execute("UPDATE items SET parent_id=?, updated_at=? WHERE id=?", (artist_id, now(), was))
        return was
    return _insert(con, lib_id, "album", title, parent_id=artist_id, parsed_title=title, title_key=key,
                   sort_title=sort_title(title))


def link_track(con: sqlite3.Connection, lib_id: int, file_id: int, t: Track) -> list[int]:
    return link_tracks(con, lib_id, file_id, [t])


def link_tracks(con: sqlite3.Connection, lib_id: int, file_id: int, tracks: list[Track]) -> list[int]:
    """(Re)attach a file to its track(s) (several for a CUE image), creating the artist/album as needed. Track
    rows are kept across re-reads (their ids are what playlists and history hang off), matched up by track
    number for CUE files; only their fields and album change."""
    prev = con.execute("""SELECT i.id, i.parent_id, i.match_status, i.track_number FROM file_items fi JOIN items i ON i.id=fi.item_id
                          WHERE fi.file_id=? AND i.kind='track' ORDER BY fi.cue_start, i.id""", (file_id,)).fetchall()
    con.execute("DELETE FROM file_items WHERE file_id=?", (file_id,))
    by_num = {p["track_number"]: p for p in prev}
    ids: list[int] = []
    for t in tracks:
        old = (by_num.pop(t.track, None) if len(tracks) > 1 else None) or (prev[0] if len(tracks) == 1 and prev else None)
        album = _album(con, lib_id, t.album_artist, t.album, old["parent_id"] if old else None)
        cols = {"parent_id": album, "title": t.title, "parsed_title": t.title, "title_key": title_key(t.title),
                "disc_number": t.disc, "track_number": t.track, "artist": t.artist, "year": t.year,
                "duration": t.duration, "genres": jdump(t.genres) if t.genres else None}
        if old and old["match_status"] in ("matched", "manual") and t.source == "path":
            del cols["title"]  # MusicBrainz's title beats one guessed from the file name
        if old and old["id"] not in ids:
            track_id = old["id"]
            con.execute(f"UPDATE items SET {', '.join(f'{k}=?' for k in cols)}, updated_at=? WHERE id=?",
                        (*cols.values(), now(), track_id))
        else:
            track_id = _insert(con, lib_id, "track", t.title, **{k: v for k, v in cols.items() if k != "title"})
        con.execute("INSERT OR IGNORE INTO file_items (file_id, item_id, cue_start, cue_end) VALUES (?, ?, ?, ?)",
                    (file_id, track_id, t.start, t.end))
        ids.append(track_id)
    return ids


def rollup(con: sqlite3.Connection, lib_id: int) -> None:
    """Album year/duration/genres and artist genres, from their tracks. Recomputed after every scan
    (cheaper to get right than to keep in step track by track)."""
    con.execute("""UPDATE items SET
                     year = CASE WHEN match_status IN ('matched', 'manual') THEN year  -- MusicBrainz's original year
                                 ELSE (SELECT MIN(t.year) FROM items t WHERE t.parent_id = items.id) END,
                     duration = (SELECT SUM(t.duration) FROM items t WHERE t.parent_id = items.id)
                   WHERE library_id=? AND kind='album'""", (lib_id,))
    fill_release_dates(con, lib_id)
    for parent_kind, child_kind in (("album", "track"), ("artist", "album")):
        genres: dict[int, list[str]] = {}
        for r in con.execute("""SELECT c.parent_id p, c.genres g FROM items c
                                WHERE c.library_id=? AND c.kind=? AND c.genres IS NOT NULL""", (lib_id, child_kind)):
            acc = genres.setdefault(r["p"], [])
            acc.extend(g for g in jload(r["g"]) if g not in acc)
        con.execute("UPDATE items SET genres=NULL WHERE library_id=? AND kind=?", (lib_id, parent_kind))
        con.executemany("UPDATE items SET genres=? WHERE id=?", [(jdump(g[:5]), p) for p, g in genres.items()])


# ------------------------------------------------------------------ release dates (Music Home "Released This Week")

_DATE_RE = re.compile(r"\s*(\d{4})-(\d{2})-(\d{2})")


def full_date(v: object) -> str | None:
    """'1994-11-21' (also the start of '1994-11-21T00:00:00') -> '1994-11-21'; a year or year-month alone -> None."""
    m = _DATE_RE.match(str(v or ""))
    if not m or not _YEAR_RE.match(m.group(1)):
        return None
    try:
        return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
    except ValueError:
        return None


def release_date(year: int | None, *candidates: object) -> str | None:
    """The first full date among `candidates` in the album's `year` (a date from another year is a reissue's)."""
    for c in candidates:
        d = full_date(c)
        if d and (year is None or int(d[:4]) == year):
            return d
    return None


def fill_release_dates(con: sqlite3.Connection, lib_id: int | None = None) -> None:
    """Albums' release dates (`items.air_date`, 'YYYY-MM-DD'): identified albums keep MusicBrainz's (`match_album`);
    the others, and identified ones MusicBrainz gave no day for, take the commonest full date in their tracks' tags
    (originaldate first), in the album's year. None when no tag has a whole date."""
    where, args = ("AND t.library_id=?", (lib_id,)) if lib_id is not None else ("", ())
    found: dict[int, dict[str, int]] = {}
    keep: set[int] = set()
    for r in con.execute(f"""
            SELECT al.id, al.year, al.match_status, al.air_date,
                   json_extract(f.probe, '$.tags.originaldate') od, json_extract(f.probe, '$.tags.date') d
            FROM items t JOIN items al ON al.id=t.parent_id
            JOIN file_items fi ON fi.item_id=t.id JOIN files f ON f.id=fi.file_id
            WHERE t.kind='track' AND json_valid(f.probe) {where}""", args):
        if r["match_status"] in ("matched", "manual") and r["air_date"]:
            keep.add(r["id"])  # MusicBrainz's date
            continue
        d = release_date(r["year"], r["od"], r["d"])
        if d:
            counts = found.setdefault(r["id"], {})
            counts[d] = counts.get(d, 0) + 1
    if lib_id is not None:
        con.execute("""UPDATE items SET air_date=NULL WHERE library_id=? AND kind='album' AND air_date IS NOT NULL
                       AND match_status NOT IN ('matched', 'manual')""", (lib_id,))
    con.executemany("UPDATE items SET air_date=? WHERE id=?",
                    [(max(c, key=lambda k: (c[k], k)), a) for a, c in found.items() if a not in keep])


# ------------------------------------------------------------------ genres and popularity

def library_genres(con: sqlite3.Connection, lib_id: int) -> list[dict]:
    """A library's genres by name, each with how many artists have a track in it. From the tracks: `rollup` keeps only
    five per artist. "Hip-Hop" and "hip-hop" are one genre."""
    return [dict(r) for r in con.execute("""
        SELECT MIN(g.value) name, COUNT(DISTINCT al.parent_id) count
        FROM items t JOIN items al ON al.id=t.parent_id, json_each(t.genres) g
        WHERE t.library_id=? AND t.kind='track' AND t.genres IS NOT NULL
        GROUP BY g.value COLLATE NOCASE ORDER BY name COLLATE NOCASE""", (lib_id,))]


GENRE_ARTISTS = """id IN (SELECT al.parent_id FROM items t JOIN items al ON al.id=t.parent_id, json_each(t.genres) g
                          WHERE t.library_id=? AND t.kind='track' AND t.genres IS NOT NULL
                            AND g.value = ? COLLATE NOCASE)"""


def popular_stale(con: sqlite3.Connection, artist_id: int) -> bool:
    """No ListenBrainz ranking kept for this artist, or an old one."""
    r = con.execute("SELECT fetched_at FROM artist_popularity WHERE item_id=?", (artist_id,)).fetchone()
    return not r or now() - r["fetched_at"] > POPULAR_REFRESH


def store_popular(con: sqlite3.Connection, artist_id: int, recordings: list[dict]) -> None:
    """Keep ListenBrainz's ranking (musicbrainz.top_recordings): only what matching needs, the answer can be megabytes."""
    ranking = [{"mbid": r.get("recording_mbid"), "title": r.get("recording_name"), "listens": r.get("total_listen_count") or 0}
               for r in recordings[:POPULAR_KEEP]]
    with Tx(con):
        con.execute("""INSERT INTO artist_popularity(item_id, ranking, fetched_at) VALUES (?,?,?)
                       ON CONFLICT(item_id) DO UPDATE SET ranking=excluded.ranking, fetched_at=excluded.fetched_at""",
                    (artist_id, jdump(ranking), now()))


# Singles: an album MusicBrainz calls a "Single" (its release group's primary type); one it doesn't know (not identified,
# or identified before the type was kept) is a single when it has at most this many tracks. EPs stay albums.
SINGLE_MAX_TRACKS = 2


def single_sql(a: str) -> str:
    """SQL that is 1 when the album row aliased `a` is a single, else 0."""
    typ = f"(CASE WHEN json_valid({a}.extra) THEN json_extract({a}.extra, '$.type') END)"
    return (f"COALESCE({typ} = 'Single', (SELECT COUNT(*) FROM items st WHERE st.parent_id = {a}.id) "
            f"BETWEEN 1 AND {SINGLE_MAX_TRACKS})")


def single_ids(con: sqlite3.Connection, artist_id: int) -> list[int]:
    """The artist's singles, oldest first."""
    return [r[0] for r in con.execute(
        f"SELECT a.id FROM items a WHERE a.parent_id=? AND a.kind='album' AND {single_sql('a')} "
        "ORDER BY a.year IS NULL, a.year, a.title COLLATE NOCASE", (artist_id,))]


# A version note after a song's title: "(2011 Remaster)", "[Live]", "- Radio Edit", "(feat. X)". ListenBrainz ranks the
# song under its plain title, the files often carry the note.
_VERSION_NOTE_RE = re.compile(r"\s*(?:[(\[][^()\[\]]*[)\]]|\s-\s.*)\s*$")


def song_key(title: str | None) -> str:
    """A song's title without its version notes, normalised: "Song - 2011 Remaster" and "Song (Live)" are "song".
    A title that is only a note ("(Untitled)") keeps it."""
    t = title or ""
    while (shorter := _VERSION_NOTE_RE.sub("", t)) != t and title_key(shorter):
        t = shorter
    return title_key(t)


def top_tracks(con: sqlite3.Connection, artist_id: int, limit: int) -> tuple[dict[int, int], int]:
    """The artist's songs in this library in ListenBrainz's order: {track id: listens worldwide} (at most `limit`), and
    how many there are in all. A song is found by its MusicBrainz recording, else by title, else by title without
    version notes (`song_key`); several copies of one song (an album and a best-of, a live take) count once."""
    r = con.execute("SELECT ranking FROM artist_popularity WHERE item_id=?", (artist_id,)).fetchone()
    by_mbid: dict[str, int] = {}
    by_title: dict[str, int] = {}
    by_song: dict[str, int] = {}
    for t in con.execute("""SELECT t.id, t.mbid, t.title, t.title_key FROM items t JOIN items al ON al.id=t.parent_id
                            WHERE al.parent_id=? AND t.kind='track' ORDER BY al.year IS NULL, al.year, t.id""", (artist_id,)):
        if t["mbid"]:
            by_mbid.setdefault(t["mbid"], t["id"])
        if t["title_key"]:
            by_title.setdefault(t["title_key"], t["id"])
        if key := song_key(t["title"]):
            by_song.setdefault(key, t["id"])
    found: dict[int, int] = {}
    seen: set[str] = set()
    for rec in (jload(r["ranking"]) if r else None) or []:
        key = song_key(rec["title"])
        if not key or key in seen:  # the same song on several recordings: the best ranked one stands for it
            continue
        track = by_mbid.get(rec["mbid"]) or by_title.get(title_key(rec["title"])) or by_song.get(key)
        if track and track not in found:
            found[track] = rec["listens"]
            seen.add(key)
    return dict(list(found.items())[:limit]), len(found)


# ------------------------------------------------------------------ artwork

@dataclass
class ArtStats:
    albums_checked: int = 0
    album_covers: int = 0
    artist_images: int = 0
    lost: int = 0  # pictures whose file was gone from the data dir (read or downloaded again)
    errors: int = 0

    def as_dict(self) -> dict:
        return asdict(self)


def _image_ext(data: bytes) -> str | None:
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


def _store_image(images: Path, data: bytes) -> str | None:
    """Save image bytes in the data dir under a content hash; returns the path relative to images/."""
    ext = _image_ext(data)
    if not ext:
        return None
    h = hashlib.sha1(data).hexdigest()
    rel = f"music/{h[:2]}/{h}{ext}"
    dest = images / rel
    if not dest.is_file():
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        tmp.write_bytes(data)
        os.replace(tmp, dest)
    return rel


def _folder_image(folder: Path, names: tuple[str, ...],
                  side: dict[Path, list[readonly.FileEntry]] | None = None) -> readonly.FileEntry | None:
    """cover.jpg / Folder.JPG / ... in `folder` (case-insensitive), in the order of `names`. `side` holds the
    images the scan's walk already saw, by folder; without it the folder is listed."""
    if side is not None:
        found = {e.path.name.casefold(): e for e in side.get(folder, ())
                 if os.path.splitext(e.path.name)[1].casefold() in ART_EXTS}
    else:
        try:
            with os.scandir(folder) as it:
                found = {}
                for e in it:
                    if os.path.splitext(e.name)[1].casefold() in ART_EXTS and e.is_file():
                        st = e.stat()
                        found[e.name.casefold()] = readonly.FileEntry(Path(e.path), Path(e.path).as_posix(),
                                                                      st.st_size, st.st_mtime_ns)
        except OSError:
            return None
    for n in names:
        for ext in ART_EXTS:
            if (p := found.get(n + ext)) is not None:
                return p
    return None


def _folder_src(img: readonly.FileEntry) -> dict:
    """poster_src for an image read from a folder: a different file, or the same one changed, gets read again."""
    return {"from": "folder", "file": img.rel, "size": img.size, "mtime_ns": img.mtime_ns}


def _same_src(src: dict | None, new: dict) -> bool:
    return bool(src) and all(src.get(k) == v for k, v in new.items())


def _read_image(path: Path, limit: int = 20_000_000) -> bytes | None:
    try:
        if path.stat().st_size > limit:
            return None
        with readonly.open_ro(path) as f:
            return f.read()
    except OSError as e:
        log.warning("can't read %s: %s", path, e)
        return None


def embedded_picture(path: Path) -> bytes | None:
    """The cover picture stored inside an audio file, copied out by FFmpeg to a pipe."""
    exe = stream.ffmpeg_path()
    if not exe:
        return None
    cmd = [exe, "-hide_banner", "-loglevel", "error", "-nostdin", "-i", str(path),
           "-map", "0:v:0", "-c:v", "copy", "-frames:v", "1", "-f", "image2pipe", "pipe:1"]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=30, stdin=subprocess.DEVNULL,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0)
    except (OSError, subprocess.TimeoutExpired) as e:
        log.warning("can't extract cover from %s: %s", path, e)
        return None
    return r.stdout if r.returncode == 0 and r.stdout else None


def _drop_lost_art(con: sqlite3.Connection, images: Path, lib_id: int) -> int:
    """Covers and artist pictures whose file is gone from the data dir (a data dir moved without its images/
    folder, a cleaned-up disk): forget them, so this scan reads the folder's or the file's own picture again. One
    that was downloaded is marked (`poster_src.lost`) for music_match.match_music_library to fetch again."""
    rows = con.execute("""SELECT id, poster, poster_src FROM items WHERE library_id=? AND kind IN ('album', 'artist')
                          AND poster IS NOT NULL""", (lib_id,)).fetchall()
    lost = [(r["id"], (jload(r["poster_src"]) or {}).get("from")) for r in rows if not (images / r["poster"]).is_file()]
    if lost:
        with Tx(con):
            for item_id, src in lost:
                con.execute("UPDATE items SET poster=NULL, poster_src=? WHERE id=?",
                            (jdump({"lost": src}) if src in ("caa", "commons") else None, item_id))
        log.info("%d music pictures were missing from the data folder; getting them again", len(lost))
    return len(lost)


def fill_artwork(con: sqlite3.Connection, images: Path, lib_id: int,
                 side: dict[Path, list[readonly.FileEntry]] | None = None) -> ArtStats:
    """Album covers and artist images.

    A cover.jpg (or folder.jpg, artist.jpg...) next to the music always wins: a new or changed one replaces
    whatever the album/artist had (an embedded picture, a Cover Art Archive cover, a Commons photo). Without
    one, an album's embedded picture is looked for again only when one of its tracks changed since the last
    look, so albums without any art don't cost an FFmpeg run every scan. `side` = the images the scan's walk
    saw, by folder (no extra folder listings); without it the folders are listed."""
    stats = ArtStats()
    stats.lost = _drop_lost_art(con, images, lib_id)
    roots = {r["id"]: Path(r["path"]) for r in con.execute("SELECT id, path FROM library_roots WHERE library_id=?", (lib_id,))}
    tracks_of: dict[int, list[sqlite3.Row]] = {}
    for t in con.execute("""SELECT t.parent_id album, t.updated_at, f.root_id, f.rel_path, f.probe FROM items t
                            JOIN file_items fi ON fi.item_id=t.id JOIN files f ON f.id=fi.file_id
                            WHERE t.library_id=? AND t.kind='track' AND f.available=1
                            ORDER BY t.disc_number, t.track_number, t.title""", (lib_id,)):
        tracks_of.setdefault(t["album"], []).append(t)
    albums = con.execute("SELECT id, parent_id, poster, poster_src FROM items WHERE library_id=? AND kind='album'",
                         (lib_id,)).fetchall()
    artist_dirs: dict[int, set[Path]] = {}
    for al in albums:
        tracks = tracks_of.get(al["id"], [])
        folders: list[Path] = []
        for t in tracks:
            root = roots.get(t["root_id"])
            if root is None:
                continue
            folder = (root / t["rel_path"]).parent
            if _DISC_DIR_RE.match(folder.name) and folder != root:
                folders += [folder, folder.parent]
            else:
                folders.append(folder)
        folders = list(dict.fromkeys(folders))  # unique, in order
        src = jload(al["poster_src"]) or {}
        poster, new_src = None, None
        img = next((i for f in folders if (i := _folder_image(f, ALBUM_ART_NAMES, side))), None)
        if img is not None:
            if not _same_src(src, _folder_src(img)):
                stats.albums_checked += 1
                if (data := _read_image(img.path)) and (poster := _store_image(images, data)):
                    new_src = _folder_src(img)
        elif al["poster"] is None or src.get("from") == "embedded":
            checked = src.get("checked") or 0
            if not checked or any(t["updated_at"] > checked for t in tracks):
                stats.albums_checked += 1
                for t in tracks:
                    if (jload(t["probe"]) or {}).get("cover") and t["root_id"] in roots:
                        data = embedded_picture(roots[t["root_id"]] / t["rel_path"])
                        if data and (poster := _store_image(images, data)):
                            break
                new_src = {"from": "embedded" if poster else (src.get("from") if al["poster"] else None),
                           "checked": now()}
                if not poster and src.get("lost"):
                    new_src["lost"] = src["lost"]  # still to be downloaded again (_drop_lost_art)
        if new_src is not None:
            with Tx(con):
                con.execute("UPDATE items SET poster=COALESCE(?, poster), poster_src=? WHERE id=?",
                            (poster, jdump(new_src), al["id"]))
            if poster and poster != al["poster"]:
                stats.album_covers += 1
        # the artist's folder is the one holding the album folders (never the library root itself)
        for folder in folders[:1]:
            album_folder = folder.parent if _DISC_DIR_RE.match(folder.name) else folder
            parent = album_folder.parent
            if all(parent != r and parent.is_relative_to(r) for r in roots.values() if album_folder.is_relative_to(r)):
                artist_dirs.setdefault(al["parent_id"], set()).add(parent)

    for artist_id, dirs in artist_dirs.items():
        img = next((i for d in sorted(dirs) if (i := _folder_image(d, ARTIST_ART_NAMES, side))), None)
        if img is None:
            continue
        row = con.execute("SELECT poster, poster_src, extra FROM items WHERE id=?", (artist_id,)).fetchone()
        if _same_src(jload(row["poster_src"]), _folder_src(img)):
            continue
        if (data := _read_image(img.path)) and (rel := _store_image(images, data)):
            extra = jload(row["extra"]) or {}
            extra.pop("image_credit", None)  # a Commons photo's credit doesn't belong to the owner's own picture
            with Tx(con):
                con.execute("UPDATE items SET poster=?, poster_src=?, extra=? WHERE id=?",
                            (rel, jdump(_folder_src(img)), jdump(extra) if extra else None, artist_id))
            stats.artist_images += 1
    return stats
