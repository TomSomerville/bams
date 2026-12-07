"""A show's episode order (TMDB episode groups): files numbered in DVD order get the titles of that order."""

import httpx

from bams import app as app_mod, library, matcher
from bams.app import create_app
from bams.scanner import scan_library
from bams.tmdb import Tmdb
from conftest import make_tree, signed_in

TOKEN = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ0ZXN0In0.c2lnbmF0dXJl"  # fake, JWT-shaped (privacy-check: ok)
SHOW = {"id": 77, "name": "Space Show", "original_name": "Space Show", "first_air_date": "2002-09-20",
        "overview": "...", "genres": [], "external_ids": {}}
OTHER = {"id": 78, "name": "Space Show Again", "original_name": "Space Show Again", "first_air_date": "2010-01-01",
         "overview": "...", "genres": [], "external_ids": {}}


def _ep(n: int, name: str, order: int | None = None) -> dict:
    e = {"id": 7700 + n, "name": name, "overview": f"About {name}.", "air_date": "2002-09-20",
         "still_path": f"/{name}.jpg", "season_number": 1, "episode_number": n}
    if order is not None:
        e["order"] = order
    return e


# As aired, the pilot came third and the fourth episode never aired in the season; on DVD all four are in story order.
AIRED = [_ep(1, "Two"), _ep(2, "Three"), _ep(3, "One")]
DVD = {"id": "g-dvd", "name": "DVD Order", "type": 3, "groups": [
    {"name": "Specials", "order": 0, "episodes": [_ep(9, "Extra", 0)]},
    {"name": "Disc Season 1", "order": 1, "episodes": [  # listed out of order: `order` decides
        _ep(3, "Four", 3), _ep(3, "One", 0), _ep(1, "Two", 1), _ep(2, "Three", 2)]},
]}
GROUPS = [{"id": "g-dvd", "name": "DVD Order", "type": 3, "episode_count": 5, "group_count": 2},
          {"id": "g-arc", "name": "Story arcs", "type": 5, "episode_count": 3, "group_count": 1}]


def fake_tmdb() -> httpx.MockTransport:
    def handler(req: httpx.Request) -> httpx.Response:
        p = req.url.path
        if req.url.host == "image.tmdb.org":
            return httpx.Response(200, content=b"\xff\xd8jpeg")
        if p == "/3/search/tv":
            hit = "space show" in req.url.params["query"].lower()
            return httpx.Response(200, json={"results": [SHOW] if hit else []})
        if p == "/3/tv/77":
            return httpx.Response(200, json=SHOW)
        if p == "/3/tv/78":
            return httpx.Response(200, json=OTHER)
        if p == "/3/tv/77/season/1":
            return httpx.Response(200, json={"id": 771, "name": "Season 1", "episodes": AIRED})
        if p == "/3/tv/77/episode_groups":
            return httpx.Response(200, json={"results": GROUPS, "id": 77})
        if p == "/3/tv/episode_group/g-dvd":
            return httpx.Response(200, json=DVD)
        return httpx.Response(404, json={})
    return httpx.MockTransport(handler)


def _client() -> Tmdb:
    return Tmdb(TOKEN, transport=fake_tmdb())


def _titles(con) -> dict[int, tuple]:
    return {r["episode_number"]: (r["title"], r["match_status"], r["still"] is not None) for r in con.execute(
        "SELECT episode_number, title, match_status, still FROM items WHERE kind='episode'")}


def _setup(env):
    paths, media, con = env
    make_tree(media, [f"Space Show/Season 1/Space Show - S01E0{n}.mkv" for n in (1, 2, 3, 4)])
    lib_id = library.create(con, paths.root, "TV", "show", [str(media)])
    scan_library(con, lib_id, do_probe=False)
    t = _client()
    try:
        matcher.match_library(con, t, paths.images, lib_id)
    finally:
        t.close()
    show = con.execute("SELECT id FROM items WHERE kind='show'").fetchone()["id"]
    return paths, con, show


def test_group_seasons_reads_order_and_specials():
    s = matcher.group_seasons(DVD)
    assert [e["name"] for e in s[1]["episodes"].values()] == ["One", "Two", "Three", "Four"]
    assert list(s[1]["episodes"]) == [1, 2, 3, 4]
    assert [e["name"] for e in s[0]["episodes"].values()] == ["Extra"]


def test_picking_an_order_retitles_the_episodes(env):
    paths, con, show = _setup(env)
    before = _titles(con)
    assert [before[n][0] for n in (1, 2, 3)] == ["Two", "Three", "One"]  # TMDB's aired order: wrong for these files
    assert before[4][1] == "unmatched"

    t = _client()
    try:
        matcher.set_episode_group(con, t, paths.images, show, {"id": "g-dvd", "name": "DVD Order", "type": 3})
        after = _titles(con)
        assert {n: after[n][0] for n in after} == {1: "One", 2: "Two", 3: "Three", 4: "Four"}
        assert all(m == "matched" and still for _, m, still in after.values())
        assert matcher.episode_group(con, show)["id"] == "g-dvd"

        # a rescan's refresh keeps the order picked
        matcher.match_title(con, t, paths.images, show, tmdb_id=77, manual=True)
        assert _titles(con)[1][0] == "One"

        # back to TMDB's seasons: the episode TMDB's season lacks goes back to what its file says
        matcher.set_episode_group(con, t, paths.images, show, None)
        back = _titles(con)
        assert [back[n][0] for n in (1, 2, 3)] == ["Two", "Three", "One"]
        assert back[4][0] != "Four" and back[4][1] == "unmatched" and not back[4][2]
        assert matcher.episode_group(con, show) is None

        # Fix match to another show forgets the order picked for the old one
        matcher.set_episode_group(con, t, paths.images, show, {"id": "g-dvd", "name": "DVD Order", "type": 3})
        matcher.match_title(con, t, paths.images, show, tmdb_id=78, manual=True)
        assert matcher.episode_group(con, show) is None
    finally:
        t.close()


def test_episode_order_api(env, monkeypatch):
    paths, con, show = _setup(env)
    monkeypatch.setattr(app_mod, "tmdb_client", lambda con: _client())
    app = create_app(paths, start_scheduler=False)
    c = signed_in(app)

    d = c.get(f"/api/items/{show}/episode-orders").json()
    assert d["current"] is None
    assert [(o["id"], o["type_label"]) for o in d["orders"]] == [("g-dvd", "DVD"), ("g-arc", "Story arc")]

    assert c.put(f"/api/items/{show}/episode-order", json={"group_id": "nope"}).status_code == 404
    r = c.put(f"/api/items/{show}/episode-order", json={"group_id": "g-dvd"})
    assert r.status_code == 200 and r.json()["extra"]["episode_group"]["id"] == "g-dvd"
    assert _titles(con)[1][0] == "One"
    assert c.get(f"/api/items/{show}/episode-orders").json()["current"]["id"] == "g-dvd"

    assert c.put(f"/api/items/{show}/episode-order", json={"group_id": None}).status_code == 200
    assert _titles(con)[1][0] == "Two"

    kid = signed_in(app, "Kid", admin=False)
    assert kid.get(f"/api/items/{show}/episode-orders").status_code == 403
    assert kid.put(f"/api/items/{show}/episode-order", json={"group_id": "g-dvd"}).status_code == 403
    season = con.execute("SELECT id FROM items WHERE kind='season'").fetchone()["id"]
    assert c.get(f"/api/items/{season}/episode-orders").status_code == 404
