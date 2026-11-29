"""Possible duplicates (GET /api/duplicates) and splitting a merged movie file back out (POST /api/files/:id/split)."""

import httpx
import pytest

from bams import library, matcher
from bams.app import create_app
from bams.scanner import scan_library
from bams.tmdb import Tmdb
from conftest import make_tree, signed_in

TOKEN = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ0ZXN0In0.c2lnbmF0dXJl"  # fake, JWT-shaped (privacy-check: ok)
FILM = {"id": 10, "title": "Film A", "original_title": "Film A", "release_date": "2008-07-24", "overview": "...",
        "genres": [], "keywords": {"keywords": []}}


def fake_tmdb() -> httpx.MockTransport:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "image.tmdb.org":
            return httpx.Response(200, content=b"\xff\xd8jpeg")
        if req.url.path == "/3/search/movie":
            hit = "film a" in req.url.params["query"].lower()
            return httpx.Response(200, json={"results": [FILM] if hit else []})
        if req.url.path == "/3/movie/10":
            return httpx.Response(200, json=FILM)
        return httpx.Response(404, json={})
    return httpx.MockTransport(handler)


def _match(con, paths, lib_id, **kw):
    t = Tmdb(TOKEN, transport=fake_tmdb())
    try:
        return matcher.match_library(con, t, paths.images, lib_id, **kw)
    finally:
        t.close()


def _movies(con):
    return con.execute("SELECT id, title, year, tmdb_id, match_status FROM items WHERE kind='movie' ORDER BY id").fetchall()


@pytest.fixture
def merged(env):
    """Two films with different names folded into one on matching: the second one's name carries the first's TMDB
    id (as a wrong hint, or a wrong match, would)."""
    paths, media, con = env
    make_tree(media, [
        "Film A (2008)/Film A (2008).mkv",
        "Film A - Other Film (2026) {tmdb-10}/Film A - Other Film (2026) {tmdb-10}.mkv",
    ])
    lib_id = library.create(con, paths.root, "Movies", "movie", [str(media)])
    scan_library(con, lib_id, do_probe=False)
    assert len(_movies(con)) == 2
    _match(con, paths, lib_id)
    assert len(_movies(con)) == 1  # merged: the second film "doesn't show up"
    return paths, media, con, lib_id


def test_report_shows_a_merge_and_the_page_lists_both_files(merged):
    paths, media, con, lib_id = merged
    c = signed_in(create_app(paths, start_scheduler=False))
    [g] = [g for g in c.get("/api/duplicates").json() if g["type"] == "names"]
    assert g["kind"] == "movie" and g["title"] == "Film A" and g["library"] == "Movies"
    assert sorted(e["label"] for e in g["entries"]) == ["Film A (2008)", "Film A - Other Film (2026)"]

    d = c.get(f"/api/items/{g['item_id']}").json()
    assert len(d["files"]) == 2
    by_name = {f["name"]: f for f in d["files"]}
    assert by_name["Film A - Other Film (2026)"]["split_ok"] is True
    assert by_name["Film A (2008)"]["split_ok"] is False  # the movie's own file stays

    # the own file can't be split out; non-admins can't split or see the report
    assert c.post(f"/api/files/{by_name['Film A (2008)']['id']}/split").status_code == 409
    viewer = signed_in(c.app, "viewer", admin=False)
    assert viewer.get("/api/duplicates").status_code == 403
    assert viewer.post(f"/api/files/{by_name['Film A - Other Film (2026)']['id']}/split").status_code == 403


def test_split_out_file_stays_apart(merged):
    paths, media, con, lib_id = merged
    c = signed_in(create_app(paths, start_scheduler=False))
    [movie] = _movies(con)
    other = next(f for f in c.get(f"/api/items/{movie['id']}").json()["files"] if f["split_ok"])
    r = c.post(f"/api/files/{other['id']}/split")
    assert r.status_code == 200
    new_id = r.json()["item_id"]
    movies = {m["id"]: m for m in _movies(con)}
    assert set(movies) == {movie["id"], new_id}
    assert movies[new_id]["title"] == "Film A - Other Film" and movies[new_id]["year"] == 2026
    assert movies[new_id]["match_status"] == "unmatched" and movies[new_id]["tmdb_id"] is None
    assert [f["id"] for f in c.get(f"/api/items/{new_id}").json()["files"]] == [other["id"]]
    assert not [g for g in c.get("/api/duplicates").json() if g["type"] == "names"]
    # not in the Unrecognized list (it's identified)
    assert other["id"] not in [u["id"] for u in c.get("/api/unrecognized").json()]

    # rescans and matching (also retrying unmatched titles) leave it apart
    scan_library(con, lib_id, do_probe=False)
    _match(con, paths, lib_id, retry_unmatched=True)
    assert {m["id"] for m in _movies(con)} == {movie["id"], new_id}

    # Fix match to the same TMDB title: it gets that information but stays its own title, both ways
    t = Tmdb(TOKEN, transport=fake_tmdb())
    assert matcher.match_title(con, t, paths.images, new_id, tmdb_id=10, manual=True)
    assert matcher.match_title(con, t, paths.images, movie["id"], tmdb_id=10, manual=True)
    t.close()
    assert {m["id"] for m in _movies(con)} == {movie["id"], new_id}
    # ... and now shows as the same title in the library twice
    assert [g["type"] for g in c.get("/api/duplicates").json()] == ["same_title"]


def test_copies_and_parts(env):
    paths, media, con = env
    make_tree(media, [
        "Film B (2001)/Film B (2001).mkv",
        "Old/Film B (2001)/Film B (2001).mkv",        # the same film twice
        "Film C (1999)/Film C (1999) CD1.avi",        # one film in two pieces: not a duplicate
        "Film C (1999)/Film C (1999) CD2.avi",
    ])
    lib_id = library.create(con, paths.root, "Movies", "movie", [str(media)])
    scan_library(con, lib_id, do_probe=False)
    c = signed_in(create_app(paths, start_scheduler=False))
    groups = c.get("/api/duplicates").json()
    assert [(g["type"], g["title"]) for g in groups] == [("copies", "Film B")]
    f = groups[0]["entries"][0]["file_id"]
    assert c.post(f"/api/files/{f}/split").status_code == 409
    assert not any(x["split_ok"] for x in c.get(f"/api/items/{groups[0]['item_id']}").json()["files"])


def test_episode_with_two_files(env):
    paths, media, con = env
    make_tree(media, [
        "Show X/Season 1/Show X - S01E01.mkv",
        "Show X/Season 1/Show X - S01E01 (other copy).mkv",
    ])
    lib_id = library.create(con, paths.root, "TV", "show", [str(media)])
    scan_library(con, lib_id, do_probe=False)
    c = signed_in(create_app(paths, start_scheduler=False))
    [g] = c.get("/api/duplicates").json()
    assert g["type"] == "episode" and g["title"] == "Show X · S01E01" and len(g["entries"]) == 2


def test_file_named_like_the_movie_in_another_films_folder(env):
    """"Other Film (2026)/Film D (2008) WEBDL-1080p.mkv": the file's name says it's the movie, its folder says it's
    another film. Split out uses the folder's name; the movie's own file and a true copy stay."""
    paths, media, con = env
    make_tree(media, [
        "Film D (2008)/Film D (2008) 1080p.mkv",
        "Film D - Other Film (2026)/Film D (2008) WEBDL-1080p.mkv",
        "Old/Film D (2008)/Film D (2008).mkv",
    ])
    lib_id = library.create(con, paths.root, "Movies", "movie", [str(media)])
    scan_library(con, lib_id, do_probe=False)
    [movie] = _movies(con)
    c = signed_in(create_app(paths, start_scheduler=False))
    [g] = c.get("/api/duplicates").json()
    assert g["type"] == "names"
    assert "its folder says Film D - Other Film (2026)" in " ".join(e["label"] for e in g["entries"])
    files = {f["path"]: f for f in c.get(f"/api/items/{movie['id']}").json()["files"]}
    other = files["Film D - Other Film (2026)/Film D (2008) WEBDL-1080p.mkv"]
    assert other["split_ok"] and other["split_name"] == "Film D - Other Film (2026)"
    for p in ("Film D (2008)/Film D (2008) 1080p.mkv", "Old/Film D (2008)/Film D (2008).mkv"):
        assert not files[p]["split_ok"]
        assert c.post(f"/api/files/{files[p]['id']}/split").status_code == 409

    new_id = c.post(f"/api/files/{other['id']}/split").json()["item_id"]
    scan_library(con, lib_id, do_probe=False)
    titles = {m["id"]: (m["title"], m["year"]) for m in _movies(con)}
    assert titles == {movie["id"]: ("Film D", 2008), new_id: ("Film D - Other Film", 2026)}
    assert len(c.get(f"/api/items/{movie['id']}").json()["files"]) == 2


def test_library_duplicates_filter(merged, unguarded):
    paths, media, con, lib_id = merged
    with unguarded:
        make_tree(media, ["Film E (2010)/Film E (2010).mkv"])  # not a duplicate
    scan_library(con, lib_id, do_probe=False)
    c = signed_in(create_app(paths, start_scheduler=False))
    [movie] = [m for m in _movies(con) if m["title"] == "Film A"]
    assert [i["id"] for i in c.get(f"/api/libraries/{lib_id}/items?duplicates=true").json()] == [movie["id"]]
    assert len(c.get(f"/api/libraries/{lib_id}/items").json()) == 2
    viewer = signed_in(c.app, "viewer", admin=False)
    assert viewer.get(f"/api/libraries/{lib_id}/items?duplicates=true").status_code == 403
    assert viewer.get(f"/api/libraries/{lib_id}/items").status_code == 200


def test_season_lists_each_episodes_file(env):
    paths, media, con = env
    make_tree(media, ["Show Y/Season 1/Show Y - S01E01.mkv", "Show Y/Season 1/Show Y - S01E02.mkv"])
    lib_id = library.create(con, paths.root, "TV", "show", [str(media)])
    scan_library(con, lib_id, do_probe=False)
    season = con.execute("SELECT id FROM items WHERE kind='season'").fetchone()["id"]
    c = signed_in(create_app(paths, start_scheduler=False), "viewer", admin=False)
    eps = c.get(f"/api/items/{season}").json()["children"]
    assert [e["file_paths"] for e in eps] == [
        [{"path": "Show Y/Season 1/Show Y - S01E01.mkv", "available": True}],
        [{"path": "Show Y/Season 1/Show Y - S01E02.mkv", "available": True}]]


SHOW_Z = {"id": 20, "name": "Show Z", "original_name": "Show Z", "first_air_date": "1989-04-26", "genres": [],
          "external_ids": {}}


def fake_tv() -> httpx.MockTransport:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "image.tmdb.org":
            return httpx.Response(200, content=b"\xff\xd8jpeg")
        if req.url.path == "/3/search/tv":
            return httpx.Response(200, json={"results": [SHOW_Z]})
        if req.url.path == "/3/tv/20":
            return httpx.Response(200, json=SHOW_Z)
        if req.url.path.startswith("/3/tv/20/season/"):
            return httpx.Response(200, json={"id": 200, "name": "Season 1", "episodes": [
                {"id": 2000 + e, "episode_number": e, "name": f"Z {e}"} for e in (1, 2)]})
        return httpx.Response(404, json={})
    return httpx.MockTransport(handler)


def test_split_a_show_name_out(env):
    """"Show Z" folded into "Show" (both matched to Show Z on TMDB, so the kept one is titled Show Z): split the
    "Show Z" episodes out as a show of their own; the rest keeps its TMDB match until Fix match."""
    paths, media, con = env
    make_tree(media, [
        "Show/Season 1/Show - S01E01.mkv", "Show/Season 1/Show - S01E02.mkv",
        "Show Z/Season 1/Show Z - S01E01.mkv", "Show Z/Season 1/Show Z - S01E02.mkv",
    ])
    lib_id = library.create(con, paths.root, "TV", "show", [str(media)])
    scan_library(con, lib_id, do_probe=False)
    t = Tmdb(TOKEN, transport=fake_tv())
    matcher.match_library(con, t, paths.images, lib_id)
    [show] = con.execute("SELECT id, title FROM items WHERE kind='show'").fetchall()
    assert show["title"] == "Show Z"  # merged

    c = signed_in(create_app(paths, start_scheduler=False))
    names = {n["name"]: n for n in c.get(f"/api/items/{show['id']}").json()["show_names"]}
    assert set(names) == {"Show", "Show Z"} and names["Show"]["files"] == 2
    assert names["Show"]["split_ok"] and names["Show Z"]["split_ok"]  # either can go (matching kept the first)
    assert c.post(f"/api/items/{show['id']}/split", json={"key": "nosuchshow"}).status_code == 409
    viewer = signed_in(c.app, "viewer", admin=False)
    assert viewer.post(f"/api/items/{show['id']}/split", json={"key": names["Show"]["key"]}).status_code == 403

    new_id = c.post(f"/api/items/{show['id']}/split", json={"key": names["Show Z"]["key"]}).json()["item_id"]

    def shows():
        out = {}
        for s in con.execute("SELECT id, title, match_status FROM items WHERE kind='show'"):
            eps = con.execute("""SELECT f.rel_path FROM items se JOIN items ep ON ep.parent_id=se.id
                                 JOIN file_items fi ON fi.item_id=ep.id JOIN files f ON f.id=fi.file_id
                                 WHERE se.parent_id=? ORDER BY f.rel_path""", (s["id"],)).fetchall()
            out[s["id"]] = (s["title"], [e[0].split("/")[0] for e in eps])
        return out
    assert shows() == {show["id"]: ("Show Z", ["Show", "Show"]), new_id: ("Show Z", ["Show Z", "Show Z"])}
    assert con.execute("SELECT match_status FROM items WHERE id=?", (new_id,)).fetchone()[0] == "unmatched"
    assert c.get(f"/api/items/{show['id']}").json()["show_names"] == []

    # rescans, matching with retries, and Fix match to the same TMDB show keep it apart
    scan_library(con, lib_id, do_probe=False)
    matcher.match_library(con, t, paths.images, lib_id, retry_unmatched=True)
    assert set(shows()) == {show["id"], new_id}
    assert matcher.match_title(con, t, paths.images, new_id, tmdb_id=20, manual=True)
    assert matcher.match_title(con, t, paths.images, show["id"], tmdb_id=20, manual=True)
    t.close()
    assert set(shows()) == {show["id"], new_id}
    assert not [u for u in c.get("/api/unrecognized").json() if u["library_id"] == lib_id]
