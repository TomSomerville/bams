"""Possible duplicates (Settings → Possible duplicates, admins) and splitting a merged file back out.

A movie or show can end up holding files that were found under different names: matching folds two titles with the
same TMDB id into one (`matcher._merge_duplicate`), so "Film (2008)" and "Film – Something Else (2026)" become one
movie with two files if TMDB took both for the same film. The page then plays one of them and the other seems gone.
This lists such titles, and the other ways one film can be in the library twice, so an admin can look. Nothing here
touches the media folders.

Splitting a movie's file out (or a show's episodes found under another show name) gives it a hand identification (`files.manual`) with its own name and `apart: true`:
the title it gets is never folded into another one, and isn't looked up on TMDB by itself (it got the other film's
id last time); the admin picks the right one with Fix match.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict

from . import identify
from .db import jload
from .parse import Parsed, parse_movie, title_key

# a file's own hand identification keeps a split-out title apart (matcher._merge_duplicate): a movie's file, or a
# file of one of a show's episodes
APART_SQL = """EXISTS (SELECT 1 FROM file_items afi JOIN files af ON af.id=afi.file_id
                       WHERE json_extract(af.manual, '$.apart')
                         AND (afi.item_id={col} OR afi.item_id IN (SELECT ae.id FROM items ae JOIN items asn
                                                                   ON asn.id=ae.parent_id WHERE asn.parent_id={col})))"""


def is_apart(con: sqlite3.Connection, item_id: int) -> bool:
    return bool(con.execute(f"SELECT {APART_SQL.format(col='?')}", (item_id, item_id)).fetchone()[0])


def file_key(parse: dict | None) -> tuple[str, int]:
    """The title key and year a file's name (or hand identification) gives: what `items.get_or_create_title` groups by."""
    p = parse or {}
    ed = title_key(p.get("edition"))
    return title_key(p.get("title")) + (f"~{ed}" if ed else ""), p.get("year") or 0


def name_of(parse: dict | None) -> str:
    """"Title (Edition) (Year)" as a file's name (or hand identification) gives it."""
    p = parse or {}
    t = p.get("title") or "?"
    if p.get("edition"):
        t += f" ({p['edition']})"
    return f"{t} ({p['year']})" if p.get("year") else t


def _parts(files: list[dict]) -> bool:
    """A film in pieces (CD1, CD2): every file a different part. Not a duplicate."""
    parts = [(f["parse"] or {}).get("part") for f in files]
    return all(parts) and len(set(parts)) == len(parts)


def report(con: sqlite3.Connection) -> list[dict]:
    """Groups of possible duplicates, most telling first. Each: {type, kind, library, item_id, title, year, note,
    entries: [{label, path?, file_id?, item_id?, available?, size?}]}.

    types: `names` (one movie/show holding files found under different names: folded together on matching),
    `copies` (one movie with several files of the same name), `episode` (one episode with several files),
    `libraries` (one TMDB title in several libraries), `same_title` (separate titles with the same name and year)."""
    out: list[dict] = []
    libs = {r["id"]: r["name"] for r in con.execute("SELECT id, name FROM libraries")}

    # movies with more than one file
    rows = con.execute("""SELECT i.id item_id, i.title, i.year, i.library_id, f.id file_id, f.rel_path, f.size,
                                 f.available, f.parse
                          FROM items i JOIN file_items fi ON fi.item_id=i.id JOIN files f ON f.id=fi.file_id
                          WHERE i.kind='movie' AND i.id IN (SELECT item_id FROM file_items GROUP BY item_id
                                                            HAVING COUNT(*) > 1)
                          ORDER BY i.title COLLATE NOCASE, f.rel_path""").fetchall()
    movies: dict[int, list[dict]] = defaultdict(list)
    for r in rows:
        movies[r["item_id"]].append({**dict(r), "parse": jload(r["parse"])})
    for item_id, files in movies.items():
        if _parts(files):
            continue
        readings = split_readings(con, item_id)
        names = len({file_key(f["parse"]) for f in files}) > 1 or bool(readings)
        m = files[0]
        for f in files:
            r = readings.get(f["file_id"])
            f["label"] = name_of(f["parse"])
            if r and file_key(r.to_dict()) != file_key(f["parse"]):
                f["label"] += f" · its folder says {name_of(r.to_dict())}"
        out.append({
            "type": "names" if names else "copies", "kind": "movie", "library": libs.get(m["library_id"]),
            "item_id": item_id, "title": m["title"], "year": m["year"],
            "note": ("Files with different names were taken for the same film and shown as one. "
                     "If one is another film, split it out on the movie's page.") if names
                    else "The same film more than once.",
            "entries": [{"label": f["label"], "path": f["rel_path"], "file_id": f["file_id"],
                         "available": bool(f["available"]), "size": f["size"]} for f in files],
        })

    # shows holding episodes found under different show names
    rows = con.execute("""SELECT sh.id item_id, sh.title, sh.year, sh.library_id, f.rel_path, f.parse
                          FROM items sh JOIN items se ON se.parent_id=sh.id JOIN items ep ON ep.parent_id=se.id
                          JOIN file_items fi ON fi.item_id=ep.id JOIN files f ON f.id=fi.file_id
                          WHERE sh.kind='show' ORDER BY f.rel_path""").fetchall()
    shows: dict[int, dict[tuple, list]] = defaultdict(dict)
    meta: dict[int, sqlite3.Row] = {}
    for r in rows:
        p = jload(r["parse"]) or {}
        k = (title_key(p.get("title")), title_key(p.get("edition")))
        shows[r["item_id"]].setdefault(k, []).append((p, r["rel_path"]))
        meta[r["item_id"]] = r
    for item_id, by_name in shows.items():
        if len(by_name) < 2:
            continue
        m = meta[item_id]
        out.append({
            "type": "names", "kind": "show", "library": libs.get(m["library_id"]), "item_id": item_id,
            "title": m["title"], "year": m["year"],
            "note": "Episodes found under different show names were taken for the same show and shown as one.",
            "entries": [{"label": f"{name_of({**fs[0][0], 'year': None})}: {len(fs)} "
                                  f"{'file' if len(fs) == 1 else 'files'}", "path": fs[0][1]}
                        for fs in sorted(by_name.values(), key=len, reverse=True)],
        })

    # episodes with more than one file
    rows = con.execute("""SELECT ep.id ep_id, ep.season_number, ep.episode_number, ep.title ep_title, sh.id item_id,
                                 sh.title, sh.year, sh.library_id, f.id file_id, f.rel_path, f.size, f.available
                          FROM items ep JOIN items se ON se.id=ep.parent_id JOIN items sh ON sh.id=se.parent_id
                          JOIN file_items fi ON fi.item_id=ep.id JOIN files f ON f.id=fi.file_id
                          WHERE ep.kind='episode' AND ep.id IN (SELECT item_id FROM file_items GROUP BY item_id
                                                                HAVING COUNT(*) > 1)
                          ORDER BY sh.title COLLATE NOCASE, ep.season_number, ep.episode_number, f.rel_path""").fetchall()
    eps: dict[int, list] = defaultdict(list)
    for r in rows:
        eps[r["ep_id"]].append(r)
    for files in eps.values():
        m = files[0]
        n = (f"S{m['season_number']:02d}E{m['episode_number']:02d}" if m["episode_number"] is not None
             else m["ep_title"])
        out.append({
            "type": "episode", "kind": "show", "library": libs.get(m["library_id"]), "item_id": m["item_id"],
            "title": f"{m['title']} · {n}", "year": m["year"], "note": "One episode, several files.",
            "entries": [{"label": f["rel_path"].rsplit("/", 1)[-1], "path": f["rel_path"], "file_id": f["file_id"],
                         "available": bool(f["available"]), "size": f["size"]} for f in files],
        })

    # one TMDB title in several libraries (the same edition)
    rows = con.execute("""SELECT id, title, year, kind, library_id, tmdb_id, COALESCE(edition, '') ed FROM items
                          WHERE kind IN ('movie','show') AND tmdb_id IS NOT NULL AND (kind, tmdb_id, COALESCE(edition, ''))
                          IN (SELECT kind, tmdb_id, COALESCE(edition, '') FROM items WHERE kind IN ('movie','show')
                              AND tmdb_id IS NOT NULL GROUP BY kind, tmdb_id, COALESCE(edition, '')
                              HAVING COUNT(DISTINCT library_id) > 1)
                          ORDER BY title COLLATE NOCASE, library_id""").fetchall()
    tm: dict[tuple, list] = defaultdict(list)
    for r in rows:
        tm[(r["kind"], r["tmdb_id"], r["ed"])].append(r)
    for its in tm.values():
        m = its[0]
        out.append({
            "type": "libraries", "kind": m["kind"], "library": None, "item_id": m["id"], "title": m["title"],
            "year": m["year"], "note": "The same title in more than one library.",
            "entries": [{"label": f"{i['title']} in {libs.get(i['library_id'])}", "item_id": i["id"]} for i in its],
        })

    # separate titles with the same name and year in one library (e.g. one kept apart, or never matched)
    rows = con.execute("""SELECT id, title, year, kind, library_id, match_status FROM items
                          WHERE kind IN ('movie','show') AND (library_id, kind, title COLLATE NOCASE, COALESCE(year, 0))
                          IN (SELECT library_id, kind, title COLLATE NOCASE, COALESCE(year, 0) FROM items
                              WHERE kind IN ('movie','show') GROUP BY library_id, kind, title COLLATE NOCASE,
                              COALESCE(year, 0) HAVING COUNT(*) > 1)
                          ORDER BY title COLLATE NOCASE, id""").fetchall()
    st: dict[tuple, list] = defaultdict(list)
    for r in rows:
        st[(r["library_id"], r["kind"], r["title"].casefold(), r["year"] or 0)].append(r)
    for its in st.values():
        m = its[0]
        out.append({
            "type": "same_title", "kind": m["kind"], "library": libs.get(m["library_id"]), "item_id": m["id"],
            "title": m["title"], "year": m["year"], "note": "Separate titles with the same name.",
            "entries": [{"label": f"{name_of({'title': i['title'], 'year': i['year']})} · {i['match_status']}",
                         "item_id": i["id"]} for i in its],
        })
    return out


class SplitError(ValueError):
    pass


def _folder_reading(rel: str) -> Parsed | None:
    """What a file's folder says it is, read like a file name ("Other Film (2026)/Film (2008).mkv" -> Other Film,
    2026). None for a file at the top of its library folder."""
    parts = rel.replace("\\", "/").split("/")
    if len(parts) < 2:
        return None
    return parse_movie(f"{parts[-2]}/{parts[-2]}.mkv")


def split_readings(con: sqlite3.Connection, movie_id: int) -> dict[int, Parsed]:
    """The files of a movie "Split out" can take out, with the title each one would get: its own name when that
    differs from the movie's, else its folder's when that does ("Other Film (2026)/Film (2008) WEBDL.mkv", a file
    filed under another film's folder). Empty for a movie with one file or only copies of one name."""
    m = con.execute("SELECT title_key FROM items WHERE id=? AND kind='movie'", (movie_id,)).fetchone()
    if not m:
        return {}
    files = con.execute("""SELECT f.id, f.rel_path FROM files f JOIN file_items fi ON fi.file_id=f.id
                           WHERE fi.item_id=?""", (movie_id,)).fetchall()
    if len(files) < 2:
        return {}
    own_year = con.execute("SELECT MIN(year) FROM item_keys WHERE item_id=? AND title_key=?",
                           (movie_id, m["title_key"])).fetchone()[0]
    own = (m["title_key"], own_year)
    out: dict[int, Parsed] = {}
    for f in files:
        for p in (identify.parsed_for(con, f["id"], f["rel_path"], "movie"), _folder_reading(f["rel_path"])):
            k = file_key(p.to_dict()) if p else ("", 0)
            if k[0] and k != own and not (k[0] == own[0] and not k[1]):  # a yearless name of the movie is the movie
                out[f["id"]] = p
                break
    if len(out) == len(files):
        return {}  # nothing left that's named like the movie: not a merge BAMS can tell apart
    return out


def split(con: sqlite3.Connection, file_id: int) -> int:
    """Take one file out of the movie it was merged or filed into, as a title of its own (`split_readings` says which
    name). Call inside a transaction. Returns the new movie's id. SplitError: nothing to split (with the reason)."""
    f = con.execute("""SELECT f.id, l.type, fi.item_id FROM files f
                       JOIN libraries l ON l.id=f.library_id JOIN file_items fi ON fi.file_id=f.id WHERE f.id=?""",
                    (file_id,)).fetchone()
    if not f:
        raise SplitError("This file isn't part of any title.")
    if f["type"] != "movie":
        raise SplitError("Only a movie's files can be split out.")
    movie = con.execute("SELECT id, library_id FROM items WHERE id=? AND kind='movie'", (f["item_id"],)).fetchone()
    if con.execute("SELECT COUNT(*) FROM file_items WHERE item_id=?", (movie["id"],)).fetchone()[0] < 2:
        raise SplitError("This is the movie's only file.")
    p = split_readings(con, movie["id"]).get(file_id)
    if not p:
        raise SplitError("This file and its folder are named like the movie itself: it's a copy of this film, "
                         "not another one.")
    key, year = file_key(p.to_dict())
    # a merge pointed this name at the movie: forget that, so the file gets a title of its own
    con.execute("DELETE FROM item_keys WHERE library_id=? AND kind='movie' AND title_key=? AND year=? AND item_id=?",
                (movie["library_id"], key, year, movie["id"]))
    manual = {"title": p.title, "apart": True, "kept": True}
    if p.year:
        manual["year"] = p.year
    if p.edition:
        manual["edition"] = p.edition
    [new_id] = identify.store(con, file_id, manual)
    if new_id == movie["id"]:
        raise SplitError("Another file with this name is still part of the movie.")
    con.execute("UPDATE items SET match_status='unmatched' WHERE id=? AND match_status='pending'", (new_id,))
    return new_id


def title_ids(con: sqlite3.Connection) -> set[int]:
    """Every movie/show the Possible duplicates list points at (a library page's Duplicates filter)."""
    ids: set[int] = set()
    for g in report(con):
        ids.add(g["item_id"])
        ids.update(e["item_id"] for e in g["entries"] if e.get("item_id"))
    return ids


def show_names(con: sqlite3.Connection, show_id: int) -> list[dict]:
    """A show holding episodes found under different show names (folded together on matching): each name with its
    number of files, an example path, and whether Split out can take it out. [] when there's one name."""
    sh = con.execute("SELECT title_key FROM items WHERE id=? AND kind='show'", (show_id,)).fetchone()
    if not sh:
        return []
    rows = con.execute("""SELECT f.id, f.rel_path, f.parse FROM items se JOIN items ep ON ep.parent_id=se.id
                          JOIN file_items fi ON fi.item_id=ep.id JOIN files f ON f.id=fi.file_id
                          WHERE se.parent_id=? ORDER BY f.rel_path""", (show_id,)).fetchall()
    names: dict[str, dict] = {}
    for r in rows:
        p = jload(r["parse"]) or {}
        key = show_key(p)
        n = names.setdefault(key, {"key": key, "name": name_of({**p, "season": None}), "files": 0,
                                   "example": r["rel_path"]})
        n["files"] += 1
    if len(names) < 2:
        return []
    for n in names.values():  # any name can go (matching kept whichever came first); the others stay
        n["split_ok"] = bool(n["key"])
    return sorted(names.values(), key=lambda n: -n["files"])


def show_key(parse: dict | None) -> str:
    """The key a file's show name gives (`items.get_or_create_title`'s, without the year)."""
    return file_key({**(parse or {}), "year": None})[0]


def split_show(con: sqlite3.Connection, show_id: int, key: str) -> int:
    """Take the episodes found under one show name out of the show they were merged into, as a show of their own,
    kept apart like a split movie. Call inside a transaction. Returns the new show's id."""
    if not any(n["key"] == key and n["split_ok"] for n in show_names(con, show_id)):
        raise SplitError("The show holds no episodes under that name, or it's the only name it has.")
    sh = con.execute("SELECT library_id FROM items WHERE id=?", (show_id,)).fetchone()
    files = con.execute("""SELECT DISTINCT f.id, f.rel_path, f.parse FROM items se JOIN items ep ON ep.parent_id=se.id
                           JOIN file_items fi ON fi.item_id=ep.id JOIN files f ON f.id=fi.file_id
                           WHERE se.parent_id=?""", (show_id,)).fetchall()
    files = [f for f in files if show_key(jload(f["parse"])) == key]
    # the merge pointed this name at the show: forget that, so the files get a show of their own
    con.execute("DELETE FROM item_keys WHERE library_id=? AND kind='show' AND title_key=? AND item_id=?",
                (sh["library_id"], key, show_id))
    new_id = None
    for f in files:
        p = identify.parsed_for(con, f["id"], f["rel_path"], "show")
        manual = {"title": p.title, "season": p.season, "episodes": p.episodes, "apart": True, "kept": True}
        if p.year:
            manual["year"] = p.year
        if p.episode_title:
            manual["episode_title"] = p.episode_title
        targets = identify.store(con, f["id"], manual)
        if targets:
            new_id = identify.title_of(con, targets[0])
    if new_id is None or new_id == show_id:
        raise SplitError("BAMS couldn't place these episodes in a show of their own.")
    left = con.execute("SELECT title_key FROM item_keys WHERE item_id=? ORDER BY year LIMIT 1", (show_id,)).fetchone()
    if left:  # the show is now named by what's left in it
        con.execute("UPDATE items SET title_key=? WHERE id=? AND title_key=?", (left[0], show_id, key))
    con.execute("UPDATE items SET match_status='unmatched' WHERE id=? AND match_status='pending'", (new_id,))
    return new_id
