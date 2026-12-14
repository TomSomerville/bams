"""Identify shows/movies on TMDB and pull their metadata and artwork into the data directory.

Order of preference for each title:
  1. an explicit id in the path ({tmdb-123}, {imdb-tt...}, {tvdb-...})
  2. a TMDB search on the parsed title + year, accepted only above a confidence threshold
Below the threshold the title is marked 'unmatched' (visible in the API) rather than guessed.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from dataclasses import asdict, dataclass
from difflib import SequenceMatcher
from pathlib import Path

from . import duplicates, items
from .db import Tx, jdump, jload, now
from .parse import edition_country, title_key
from .tmdb import InvalidKey, Tmdb, TmdbError

log = logging.getLogger(__name__)

ACCEPT = 0.80
EXACT = 0.95   # a near-exact title is accepted even when the year from the file name is wrong
# Bump when matching rules change: the next scan of each library retries its 'unmatched' titles once.
MATCHER_VERSION = 2
REFRESH_AFTER = 150 * 86400  # TMDB terms: cached data no older than 6 months; refresh at ~5
POSTER, BACKDROP, STILL, SEASON_POSTER = "w500", "w1280", "w300", "w342"


@dataclass
class MatchStats:
    matched: int = 0
    unmatched: int = 0
    refreshed: int = 0
    restored: int = 0  # pictures whose file was gone from the data dir, downloaded again
    merged: int = 0
    errors: int = 0

    def as_dict(self) -> dict:
        return asdict(self)


def _year(date: str | None) -> int | None:
    return int(date[:4]) if date and date[:4].isdigit() else None


def score(query: str, year: int | None, names: list[str], result_year: int | None, rank: int) -> float:
    q = title_key(query)
    keys = [title_key(n) for n in names if n]
    sim = max((SequenceMatcher(None, q, k).ratio() for k in keys), default=0.0)
    if rank == 0 and any(len(k) >= 4 and q.endswith(k) and q != k for k in keys):
        # "Star Wars Andor" → TMDB's top hit "Andor": the name is the tail of ours, the rest is the franchise
        sim = max(sim, ACCEPT + 0.05)
    s = sim
    if year and result_year:
        if year == result_year:
            s += 0.15
        elif abs(year - result_year) > 1:
            s -= 0.25
    return s - 0.01 * rank  # TMDB already orders by relevance/popularity


def best_match(results: list[dict], query: str, year: int | None, kind: str,
               country: str | None = None) -> tuple[dict | None, float]:
    """`country`: a show tagged with one ("<Show> (UK)") prefers TMDB's shows from there."""
    best, best_s = None, 0.0
    for rank, r in enumerate(results[:10]):
        if kind == "show":
            names, ry = [r.get("name"), r.get("original_name")], _year(r.get("first_air_date"))
        else:
            names, ry = [r.get("title"), r.get("original_title")], _year(r.get("release_date"))
        s = score(query, year, names, ry, rank)
        if country and r.get("origin_country"):
            s += 0.1 if country in r["origin_country"] else -0.1
        if s > best_s:
            best, best_s = r, s
    return best, best_s


def choose(results: list[dict], query: str, year: int | None, kind: str,
           country: str | None = None) -> tuple[dict | None, float]:
    """The result to accept, or (best, score) below ACCEPT if none. A wrong year costs 0.25; but the year in a
    scene name is often an episode's air year ("S07E01.2017") or a season's, so a near-exact title still wins."""
    best, s = best_match(results, query, year, kind, country)
    if year and (not best or s < ACCEPT):
        alt, s2 = best_match(results, query, None, kind, country)
        if alt and s2 >= EXACT:
            return alt, s2
    return best, s


def _path_ids(con: sqlite3.Connection, item_id: int, kind: str) -> dict[str, str]:
    """Id hints from the paths of any file under this show/movie."""
    if kind == "movie":
        q = "SELECT f.parse FROM files f JOIN file_items fi ON fi.file_id=f.id WHERE fi.item_id=?"
    else:
        q = """SELECT f.parse FROM files f JOIN file_items fi ON fi.file_id=f.id JOIN items e ON e.id=fi.item_id
               JOIN items s ON s.id=e.parent_id WHERE s.parent_id=?"""
    for (p,) in con.execute(q, (item_id,)):
        ids = (jload(p) or {}).get("ids") or {}
        if ids:
            return ids
    return {}


def _resolve_id(tmdb: Tmdb, ids: dict[str, str], kind: str) -> int | None:
    if "tmdb" in ids:
        return int(ids["tmdb"])
    key = "tv_results" if kind == "show" else "movie_results"
    for src, val in (("imdb", "imdb_id"), ("tvdb", "tvdb_id")):
        if src in ids:
            try:
                hits = tmdb.find(ids[src], val).get(key) or []
            except TmdbError:
                continue
            if hits:
                return hits[0]["id"]
    return None


def _fetch_title_images(tmdb: Tmdb, images: Path, d: dict) -> dict:
    """Network first, outside any DB transaction."""
    d["_poster"] = tmdb.image(d.get("poster_path"), POSTER, images)
    d["_backdrop"] = tmdb.image(d.get("backdrop_path"), BACKDROP, images)
    return d


def _apply_title(con: sqlite3.Connection, item_id: int, kind: str, d: dict, status: str, s: float | None) -> None:
    ext = d.get("external_ids") or {}
    edition = (con.execute("SELECT edition FROM items WHERE id=?", (item_id,)).fetchone() or [None])[0]
    con.execute("""UPDATE items SET title=?, year=?, overview=?, tagline=?, genres=?, rating=?, runtime=?, air_date=?,
                   tmdb_id=?, imdb_id=?, tvdb_id=?, poster=?, backdrop=?, match_status=?, match_score=?,
                   metadata_at=?, updated_at=? WHERE id=?""", (
        items.edition_name(d.get("name") if kind == "show" else d.get("title"), edition),  # "M*A*S*H (No Laugh Track)"
        _year(d.get("first_air_date") if kind == "show" else d.get("release_date")),
        d.get("overview") or None, d.get("tagline") or None,
        jdump([g["name"] for g in d.get("genres", [])]),
        d.get("vote_average") or None,
        d.get("runtime") or (d.get("episode_run_time") or [None])[0],
        d.get("first_air_date") if kind == "show" else d.get("release_date"),
        d["id"], ext.get("imdb_id") or d.get("imdb_id"), ext.get("tvdb_id"),
        d.get("_poster"), d.get("_backdrop"), status, s, now(), now(), item_id))
    if kind == "movie":
        _store_keywords(con, item_id, d)


def _store_keywords(con: sqlite3.Connection, item_id: int, d: dict) -> None:
    """A movie's TMDB keywords (`/movie/{id}?append_to_response=keywords`) into `extra.keywords`: holidays.py
    reads them (a Christmas film whose description never says "Christmas")."""
    kw = (d.get("keywords") or {}).get("keywords")
    if kw is None:
        return  # an answer without them (shouldn't happen): keep what's there
    con.execute("UPDATE items SET extra=json_set(COALESCE(extra, '{}'), '$.keywords', json(?)), updated_at=? WHERE id=?",
                (jdump([k["name"] for k in kw if k.get("name")]), now(), item_id))


KEYWORDS_PER_SCAN = 50  # movies identified before keywords were kept get them a few at a time (holidays.py)


def fill_keywords(con: sqlite3.Connection, tmdb: Tmdb, lib_id: int) -> int:
    """Movies identified before BAMS kept TMDB keywords: fetch them, KEYWORDS_PER_SCAN per scan."""
    todo = con.execute("""SELECT id, tmdb_id FROM items WHERE library_id=? AND kind='movie' AND tmdb_id IS NOT NULL
                            AND match_status IN ('matched','manual') AND json_extract(extra, '$.keywords') IS NULL
                            ORDER BY id LIMIT ?""", (lib_id, KEYWORDS_PER_SCAN)).fetchall()
    done = 0
    for r in todo:
        try:
            d = tmdb.get(f"/movie/{r['tmdb_id']}/keywords")
        except InvalidKey:
            raise
        except TmdbError as e:
            log.info("no TMDB keywords for movie %s: %s", r["tmdb_id"], e)
            continue
        with Tx(con):
            _store_keywords(con, r["id"], {"keywords": d})
        done += 1
    return done


# TMDB's episode group types (`/tv/{id}/episode_groups`), as Settings shows them
GROUP_TYPES = {1: "Original air date", 2: "Absolute", 3: "DVD", 4: "Digital", 5: "Story arc", 6: "Production", 7: "TV"}
_SPECIALS = re.compile(r"\b(specials?|extras?|bonus|unaired)\b", re.I)


def episode_group(con: sqlite3.Connection, show_id: int) -> dict | None:
    """The episode order an admin picked for a show ({id, name}), or None for TMDB's standard seasons."""
    r = con.execute("SELECT json_extract(extra, '$.episode_group') FROM items WHERE id=?", (show_id,)).fetchone()
    return jload(r[0]) if r and r[0] else None


def group_seasons(d: dict) -> dict[int, dict]:
    """An episode group as seasons: {season number: {name, episodes: {episode number: TMDB episode}}}. Its groups in
    order are seasons 1, 2...; one named like specials/extras is season 0. Episodes are numbered by their place in
    the group, as files numbered in that order (DVD order, say) are."""
    out: dict[int, dict] = {}
    n = 0
    for g in sorted(d.get("groups") or [], key=lambda g: g.get("order") or 0):
        if _SPECIALS.search(g.get("name") or ""):
            num = 0
        else:
            n += 1
            num = n
        s = out.setdefault(num, {"name": g.get("name"), "episodes": {}})
        for e in sorted(g.get("episodes") or [], key=lambda e: e.get("order") or 0):
            s["episodes"][len(s["episodes"]) + 1] = e
    return out


def _apply_seasons(con: sqlite3.Connection, tmdb: Tmdb, images: Path, show_id: int, tv_id: int,
                   only_stale: bool) -> None:
    """Per season: fetch from TMDB (and download art) first, then one short transaction. A show with an episode
    order picked (`episode_group`) takes its episodes' details from that order, by their place in it."""
    group = episode_group(con, show_id)
    gseasons = None
    if group:
        try:
            gseasons = group_seasons(tmdb.episode_group(group["id"]))
        except TmdbError as e:
            log.info("TMDB episode order %s for tv %s: %s", group["id"], tv_id, e)
            return  # leave the episodes as they are rather than switch orders behind the admin's back
    for season in con.execute("SELECT id, season_number, metadata_at FROM items WHERE parent_id=? AND kind='season'",
                              (show_id,)).fetchall():
        pending_eps = con.execute("SELECT 1 FROM items WHERE parent_id=? AND kind='episode' AND match_status='pending'",
                                  (season["id"],)).fetchone()
        stale = not season["metadata_at"] or now() - season["metadata_at"] > REFRESH_AFTER
        if only_stale and not (stale or pending_eps):
            continue
        try:
            sd = tmdb.season(tv_id, season["season_number"])
        except TmdbError as e:
            if gseasons is None or season["season_number"] not in gseasons:
                log.info("no TMDB season %s for tv %s: %s", season["season_number"], tv_id, e)
                continue
            sd = {"name": gseasons[season["season_number"]]["name"]}  # the order has it, TMDB's seasons don't
        local = con.execute("SELECT id, episode_number FROM items WHERE parent_id=? AND kind='episode'",
                            (season["id"],)).fetchall()
        if gseasons is not None and season["season_number"] in gseasons:  # seasons the order lacks keep TMDB's
            by_num = gseasons[season["season_number"]]["episodes"]
        else:
            by_num = {e["episode_number"]: e for e in sd.get("episodes", [])}
        season_poster = tmdb.image(sd.get("poster_path"), SEASON_POSTER, images)
        stills = {ep["id"]: tmdb.image(by_num[ep["episode_number"]].get("still_path"), STILL, images)
                  for ep in local if ep["episode_number"] in by_num}
        with Tx(con):
            con.execute("""UPDATE items SET title=?, overview=?, air_date=?, poster=?, tmdb_id=?, match_status='matched',
                           metadata_at=?, updated_at=? WHERE id=?""", (
                sd.get("name") or items.season_title(season["season_number"]), sd.get("overview") or None,
                sd.get("air_date"), season_poster, sd.get("id"), now(), now(), season["id"]))
            for ep in local:
                e = by_num.get(ep["episode_number"])
                if not e:  # not in TMDB's list (or the order picked): back to what the file says
                    con.execute("""UPDATE items SET title=COALESCE(parsed_title, 'Episode ' || episode_number,
                                   'Extra'), overview=NULL, air_date=NULL, runtime=NULL, rating=NULL, still=NULL,
                                   tmdb_id=NULL, match_status='unmatched', updated_at=? WHERE id=?""",
                                (now(), ep["id"]))
                    continue
                con.execute("""UPDATE items SET title=?, overview=?, air_date=?, runtime=?, rating=?, still=?, tmdb_id=?,
                               match_status='matched', metadata_at=?, updated_at=? WHERE id=?""", (
                    e.get("name") or f"Episode {ep['episode_number']}", e.get("overview") or None, e.get("air_date"),
                    e.get("runtime"), e.get("vote_average") or None, stills.get(ep["id"]),
                    e.get("id"), now(), now(), ep["id"]))


def set_episode_group(con: sqlite3.Connection, tmdb: Tmdb, images: Path, show_id: int,
                      group: dict | None) -> None:
    """Pick a show's episode order ({id, name}; None: TMDB's standard seasons) and apply it to its episodes now."""
    r = con.execute("SELECT tmdb_id FROM items WHERE id=? AND kind='show'", (show_id,)).fetchone()
    with Tx(con):
        if group:
            con.execute("UPDATE items SET extra=json_set(COALESCE(extra, '{}'), '$.episode_group', json(?)), "
                        "updated_at=? WHERE id=?", (jdump(group), now(), show_id))
        else:
            con.execute("UPDATE items SET extra=json_remove(extra, '$.episode_group'), updated_at=? WHERE id=?",
                        (now(), show_id))
    _apply_seasons(con, tmdb, images, show_id, r["tmdb_id"], only_stale=False)


def _merge_duplicate(con: sqlite3.Connection, lib_id: int, kind: str, item_id: int, tmdb_id: int) -> int:
    """If another title in the library already has this TMDB id, fold this one into it: the same show or film under
    two folder names. Not another edition of it ("No Laugh Track"): that one keeps its own title, with the same
    TMDB information (episode names, pictures)."""
    if duplicates.is_apart(con, item_id):  # split out of a merge by an admin: stays a title of its own
        return item_id
    other = con.execute(f"""SELECT id FROM items i WHERE library_id=? AND kind=? AND tmdb_id=? AND id<>?
                            AND COALESCE(edition, '') = COALESCE((SELECT edition FROM items WHERE id=?), '')
                            AND NOT {duplicates.APART_SQL.format(col='i.id')}
                            ORDER BY id LIMIT 1""", (lib_id, kind, tmdb_id, item_id, item_id)).fetchone()
    if not other:
        return item_id
    items.merge_titles(con, other["id"], item_id)
    return other["id"]


def match_title(con: sqlite3.Connection, tmdb: Tmdb, images: Path, item_id: int, *, tmdb_id: int | None = None,
                manual: bool = False) -> bool:
    """Match (or re-match) one show/movie. Returns True if matched."""
    it = con.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
    kind, lib_id = it["kind"], it["library_id"]
    query, year = it["parsed_title"] or it["title"], it["year"]
    s: float | None = 1.0
    if tmdb_id is None and not manual and duplicates.is_apart(con, item_id):
        # split out of a title it was wrongly merged into: searching would find that title again (Fix match picks)
        with Tx(con):
            con.execute("UPDATE items SET match_status='unmatched', updated_at=? WHERE id=?", (now(), item_id))
        return False
    if tmdb_id is None:
        tmdb_id = _resolve_id(tmdb, _path_ids(con, item_id, kind), kind)
    if tmdb_id is None:
        search = tmdb.search_tv if kind == "show" else tmdb.search_movie
        results = search(query, year) or (search(query) if year else [])
        country = edition_country(it["edition"]) if kind == "show" else None
        best, s = choose(results, query, year, kind, country)
        if not best or s < ACCEPT:
            with Tx(con):
                con.execute("UPDATE items SET match_status='unmatched', match_score=?, updated_at=? WHERE id=?",
                            (s if best else None, now(), item_id))
            log.info("no confident TMDB match for %s %r (%s), best score %.2f", kind, query, year, s or 0)
            return False
        tmdb_id = best["id"]
    d = _fetch_title_images(tmdb, images, tmdb.tv(tmdb_id) if kind == "show" else tmdb.movie(tmdb_id))
    with Tx(con):
        if kind == "show" and it["tmdb_id"] != tmdb_id:  # another show: the order picked was the old one's
            con.execute("UPDATE items SET extra=json_remove(extra, '$.episode_group') WHERE id=?", (item_id,))
        _apply_title(con, item_id, kind, d, "manual" if manual else "matched", s)
        keep = _merge_duplicate(con, lib_id, kind, item_id, tmdb_id)
    if kind == "show":
        _apply_seasons(con, tmdb, images, keep, tmdb_id, only_stale=False)
    log.info("matched %s %r -> TMDB %s %r", kind, query, tmdb_id, d.get("name") or d.get("title"))
    return True


_GIVE_UP_AFTER = 5  # image downloads failing in a row: the CDN is unreachable, the rest waits for the next scan


def restore_images(con: sqlite3.Connection, tmdb: Tmdb, images: Path, lib_id: int, progress=None) -> int:
    """Download again the pictures this library's titles point at but the data dir no longer has (a data dir
    moved to another machine without its images/ folder, a cleaned-up disk). They come back under the path the
    database already has, so nothing else changes and no API call is spent. A picture TMDB no longer has is
    forgotten and its title marked due for a refresh, so it isn't asked for at every scan. Returns how many came
    back."""
    wanted = {rel for row in con.execute(
        """SELECT poster, backdrop, still FROM items WHERE library_id=?
           AND (poster LIKE 'tmdb/%' OR backdrop LIKE 'tmdb/%' OR still LIKE 'tmdb/%')""", (lib_id,)).fetchall()
        for rel in row if rel and rel.startswith("tmdb/")}
    missing = sorted(rel for rel in wanted if not (images / rel).is_file())  # disk and network: no transaction open
    restored = failures = 0
    for i, rel in enumerate(missing):
        if progress:
            progress("Restoring missing pictures", i, len(missing))
        got = tmdb.restore(rel, images)
        if got:
            restored += 1
            failures = 0
        elif got is False:
            with Tx(con):
                # an episode's picture comes with its season's details
                con.execute("""UPDATE items SET metadata_at=NULL WHERE id IN (
                                   SELECT CASE WHEN kind='episode' THEN parent_id ELSE id END FROM items
                                   WHERE library_id=? AND ? IN (poster, backdrop, still))""", (lib_id, rel))
                for col in ("poster", "backdrop", "still"):
                    con.execute(f"UPDATE items SET {col}=NULL WHERE library_id=? AND {col}=?", (lib_id, rel))
        else:
            failures += 1
            if failures >= _GIVE_UP_AFTER:
                log.warning("TMDB's image server keeps failing; %d missing pictures wait for the next scan",
                            len(missing) - i - 1 + failures)
                break
    if missing:
        log.info("restored %d of %d missing pictures", restored, len(missing))
    return restored


def match_library(con: sqlite3.Connection, tmdb: Tmdb, images: Path, lib_id: int, *, retry_unmatched: bool = False,
                  progress=None) -> MatchStats:
    stats = MatchStats()
    statuses = ("pending", "unmatched") if retry_unmatched else ("pending",)
    todo = con.execute(f"""SELECT id FROM items WHERE library_id=? AND kind IN ('show','movie')
                           AND match_status IN ({','.join('?' * len(statuses))}) ORDER BY id""",
                       (lib_id, *statuses)).fetchall()
    for i, row in enumerate(todo):
        if progress:
            progress("Matching on TMDB", i, len(todo))
        try:
            if match_title(con, tmdb, images, row["id"]):
                stats.matched += 1
            else:
                stats.unmatched += 1
        except InvalidKey:
            raise
        except TmdbError as e:
            stats.errors += 1
            log.warning("TMDB error on item %s: %s", row["id"], e)

    # before the refresh below: a title whose picture TMDB dropped is refreshed there, in this same scan
    stats.restored = restore_images(con, tmdb, images, lib_id, progress)

    # Matched shows: fill in seasons/episodes added since, and refresh anything older than ~5 months.
    stale_before = now() - REFRESH_AFTER
    for show in con.execute("""SELECT id, tmdb_id, metadata_at FROM items WHERE library_id=? AND kind IN ('show','movie')
                               AND match_status IN ('matched','manual') AND tmdb_id IS NOT NULL""", (lib_id,)).fetchall():
        try:
            kind = con.execute("SELECT kind FROM items WHERE id=?", (show["id"],)).fetchone()
            if not kind:
                continue  # merged away above
            if (show["metadata_at"] or 0) < stale_before:
                d = _fetch_title_images(tmdb, images, tmdb.tv(show["tmdb_id"]) if kind["kind"] == "show"
                                        else tmdb.movie(show["tmdb_id"]))
                with Tx(con):
                    status = con.execute("SELECT match_status, match_score FROM items WHERE id=?", (show["id"],)).fetchone()
                    _apply_title(con, show["id"], kind["kind"], d, status[0], status[1])
                stats.refreshed += 1
            if kind["kind"] == "show":
                _apply_seasons(con, tmdb, images, show["id"], show["tmdb_id"], only_stale=True)
        except InvalidKey:
            raise
        except TmdbError as e:
            stats.errors += 1
            log.warning("TMDB refresh error on item %s: %s", show["id"], e)
    try:
        fill_keywords(con, tmdb, lib_id)
    except InvalidKey:
        raise
    except TmdbError as e:
        log.warning("TMDB keywords: %s", e)
    return stats
