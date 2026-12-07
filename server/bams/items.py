"""The item graph: show > season > episode, and movie. Creating, linking files, merging, cleanup."""

from __future__ import annotations

import sqlite3

from .db import now
from .parse import Parsed, title_key


def _insert_item(con: sqlite3.Connection, lib_id: int, kind: str, title: str, **cols) -> int:
    t = now()
    fields = {"library_id": lib_id, "kind": kind, "title": title, "added_at": t, "updated_at": t, **cols}
    keys = ", ".join(fields)
    marks = ", ".join("?" for _ in fields)
    return con.execute(f"INSERT INTO items ({keys}) VALUES ({marks})", tuple(fields.values())).lastrowid


def edition_name(title: str, edition: str | None) -> str:
    """How an edition's title is shown: "M*A*S*H (No Laugh Track)" (not twice: TMDB's "Queer as Folk (US)")."""
    if not edition or (title or "").casefold().endswith(f"({edition})".casefold()):
        return title
    return f"{title} ({edition})"


def get_or_create_title(con: sqlite3.Connection, lib_id: int, kind: str, title: str, year: int | None,
                        edition: str | None = None) -> int:
    """Find the show/movie these files belong to, by normalised title + year, or create it.

    A file without a year joins an existing title with the same name. A file with a year
    adopts a yearless title of the same name, but stays apart from one with a different year
    (remakes and reboots: "Doctor Who (1963)" vs "Doctor Who (2005)"). An edition ("No Laugh Track") is a title of
    its own: its key carries the edition.
    """
    key = title_key(title) + (f"~{title_key(edition)}" if edition and title_key(edition) else "")
    y = year or 0
    rows = con.execute("SELECT item_id, year FROM item_keys WHERE library_id=? AND kind=? AND title_key=?",
                       (lib_id, kind, key)).fetchall()
    exact = [r["item_id"] for r in rows if r["year"] == y]
    if exact:
        return exact[0]
    if y == 0 and rows:
        return rows[0]["item_id"]
    yearless = [r["item_id"] for r in rows if r["year"] == 0]
    if y and yearless:
        item_id = yearless[0]
        con.execute("UPDATE items SET year = COALESCE(year, ?) WHERE id = ?", (year, item_id))
    else:
        item_id = _insert_item(con, lib_id, kind, edition_name(title, edition), parsed_title=title, title_key=key,
                               year=year, edition=edition)
    con.execute("INSERT OR IGNORE INTO item_keys (library_id, kind, title_key, year, item_id) VALUES (?,?,?,?,?)",
                (lib_id, kind, key, y, item_id))
    return item_id


def season_title(n: int) -> str:
    return "Specials" if n == 0 else f"Season {n}"


def get_or_create_season(con: sqlite3.Connection, lib_id: int, show_id: int, n: int) -> int:
    row = con.execute("SELECT id FROM items WHERE parent_id=? AND kind='season' AND season_number=?",
                      (show_id, n)).fetchone()
    if row:
        return row["id"]
    return _insert_item(con, lib_id, "season", season_title(n), parent_id=show_id, season_number=n)


def get_or_create_episode(con: sqlite3.Connection, lib_id: int, season_id: int, season_n: int, n: int | None,
                          title: str | None) -> int:
    if n is None:  # unnumbered ("Season 00/Making Of.mkv"): one item per name within the season
        key = title_key(title)
        row = con.execute("""SELECT id FROM items WHERE parent_id=? AND kind='episode' AND episode_number IS NULL
                             AND title_key=?""", (season_id, key)).fetchone()
        if row:
            return row["id"]
        return _insert_item(con, lib_id, "episode", title or "Extra", parsed_title=title, title_key=key,
                            parent_id=season_id, season_number=season_n)
    row = con.execute("SELECT id, match_status FROM items WHERE parent_id=? AND kind='episode' AND episode_number=?",
                      (season_id, n)).fetchone()
    if row:
        if row["match_status"] == "pending":  # title still from the filename: take the (re)parsed one
            con.execute("UPDATE items SET title=?, parsed_title=? WHERE id=?", (title or f"Episode {n}", title, row["id"]))
        return row["id"]
    return _insert_item(con, lib_id, "episode", title or f"Episode {n}", parsed_title=title,
                        parent_id=season_id, season_number=season_n, episode_number=n)


def link_file(con: sqlite3.Connection, lib_id: int, file_id: int, p: Parsed) -> list[int]:
    """(Re)attach a file to the items it contains. Unrecognised files stay indexed but unlinked. A file re-read into
    another movie/episode (a parser change: "<Show> (US)" became a show of its own) takes its watched state along."""
    was = [r[0] for r in con.execute("SELECT item_id FROM file_items WHERE file_id = ?", (file_id,))]
    con.execute("DELETE FROM file_items WHERE file_id = ?", (file_id,))
    if not p.recognized:
        return []
    if p.kind == "movie":
        targets = [get_or_create_title(con, lib_id, "movie", p.title, p.year, p.edition)]
    else:
        show = get_or_create_title(con, lib_id, "show", p.title, p.year, p.edition)
        season = get_or_create_season(con, lib_id, show, p.season)
        targets = [get_or_create_episode(con, lib_id, season, p.season, e, p.episode_title if len(p.episodes) == 1 else None)
                   for e in p.episodes] if p.episodes else [get_or_create_episode(con, lib_id, season, p.season, None, p.episode_title)]
    con.executemany("INSERT OR IGNORE INTO file_items (file_id, item_id) VALUES (?, ?)", [(file_id, t) for t in targets])
    if len(was) == 1 and len(targets) == 1 and was[0] != targets[0]:
        _copy_watch_state(con, was[0], targets[0])
    return targets


def _copy_watch_state(con: sqlite3.Connection, src: int, dest: int) -> None:
    """Give `dest` what each account had watched of `src`, where it has nothing of its own yet (`src` may keep
    other files: two shows' episodes wrongly read as one held both)."""
    cols = "user_id, position, duration, watched, play_count, last_watched_at, updated_at"
    con.execute(f"INSERT OR IGNORE INTO watch_state (item_id, {cols}) SELECT ?, {cols} FROM watch_state WHERE item_id=?",
                (dest, src))


def cleanup_orphans(con: sqlite3.Connection, lib_id: int) -> int:
    """Delete items no file points at any more (episodes/movies/tracks), then empty seasons/albums,
    then empty shows/artists."""
    n = con.execute("""DELETE FROM items WHERE library_id=? AND kind IN ('episode','movie','track')
                       AND id NOT IN (SELECT item_id FROM file_items)""", (lib_id,)).rowcount
    for kinds in ("'season','album'", "'show','artist'"):
        n += con.execute(f"""DELETE FROM items WHERE library_id=? AND kind IN ({kinds})
                             AND id NOT IN (SELECT parent_id FROM items WHERE parent_id IS NOT NULL)""", (lib_id,)).rowcount
    return n


TITLE_FILES = """WITH RECURSIVE t(id) AS (SELECT ? UNION ALL SELECT i.id FROM items i JOIN t ON i.parent_id=t.id)
                 SELECT DISTINCT f.id, f.rel_path, f.root_id, f.library_id, lr.path root FROM t
                 JOIN file_items fi ON fi.item_id=t.id JOIN files f ON f.id=fi.file_id
                 JOIN library_roots lr ON lr.id=f.root_id"""


def missing_files(con: sqlite3.Connection, title_id: int) -> list[sqlite3.Row]:
    """The files of a movie or show (all its episodes) the last scan didn't find."""
    return con.execute(TITLE_FILES + " WHERE f.available=0 ORDER BY f.rel_path", (title_id,)).fetchall()


def remove_files(con: sqlite3.Connection, lib_id: int, file_ids: list[int]) -> int:
    """Forget files that are gone from disk, then the movies/episodes (seasons, shows) left without a file.
    Only BAMS's records: call it for files checked to be gone. Call inside a transaction. Returns items removed."""
    con.executemany("DELETE FROM files WHERE id=? AND library_id=?", [(f, lib_id) for f in file_ids])
    return cleanup_orphans(con, lib_id)


def merge_titles(con: sqlite3.Connection, keep: int, drop: int) -> None:
    """Fold `drop` into `keep` (same TMDB title found under two folder names)."""
    kind = con.execute("SELECT kind FROM items WHERE id=?", (keep,)).fetchone()["kind"]
    con.execute("UPDATE item_keys SET item_id=? WHERE item_id=?", (keep, drop))
    # taken out of someone's Continue Watching: stays out (where both were, the kept title's time wins)
    con.execute("UPDATE OR IGNORE continue_hidden SET item_id=? WHERE item_id=?", (keep, drop))
    _move_watchlist(con, drop, keep)
    if kind == "movie":
        con.execute("UPDATE OR IGNORE file_items SET item_id=? WHERE item_id=?", (keep, drop))
        _move_watch_state(con, drop, keep)
    else:
        for s in con.execute("SELECT id, season_number FROM items WHERE parent_id=? AND kind='season'", (drop,)).fetchall():
            target = con.execute("SELECT id FROM items WHERE parent_id=? AND kind='season' AND season_number=?",
                                 (keep, s["season_number"])).fetchone()
            if not target:
                con.execute("UPDATE items SET parent_id=? WHERE id=?", (keep, s["id"]))
                continue
            _move_watchlist(con, s["id"], target["id"])
            for e in con.execute("SELECT id, episode_number, title_key FROM items WHERE parent_id=? AND kind='episode'",
                                 (s["id"],)).fetchall():
                te = con.execute("""SELECT id FROM items WHERE parent_id=? AND kind='episode' AND (episode_number=?
                                    OR (episode_number IS NULL AND ? IS NULL AND title_key=?))""",
                                 (target["id"], e["episode_number"], e["episode_number"], e["title_key"])).fetchone()
                if te:
                    con.execute("UPDATE OR IGNORE file_items SET item_id=? WHERE item_id=?", (te["id"], e["id"]))
                    _move_watch_state(con, e["id"], te["id"])
                    _move_watchlist(con, e["id"], te["id"])
                else:
                    con.execute("UPDATE items SET parent_id=? WHERE id=?", (target["id"], e["id"]))
    con.execute("DELETE FROM items WHERE id=?", (drop,))


def _move_watch_state(con: sqlite3.Connection, src: int, dest: int) -> None:
    """A merged-away movie/episode is deleted: its viewers' progress moves to the one that's kept
    (where a viewer has progress on both, the kept item's wins)."""
    con.execute("UPDATE OR IGNORE watch_state SET item_id=? WHERE item_id=?", (dest, src))


def _move_watchlist(con: sqlite3.Connection, src: int, dest: int) -> None:
    """A merged-away title, season or episode stays on its users' watch lists as the one that's kept (where both
    were on a list, the kept one's date wins)."""
    con.execute("UPDATE OR IGNORE watchlist SET item_id=? WHERE item_id=?", (dest, src))
