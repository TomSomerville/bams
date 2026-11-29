"""Removing a movie's or show's files that are gone from disk, from the title's own page (admins)."""

import pytest

from bams import jobs, readonly
from bams.app import create_app
from bams.config import Paths
from conftest import make_tree, signed_in


@pytest.fixture
def server(tmp_path):
    media = tmp_path / "media"
    paths = Paths(tmp_path / "data")
    app = create_app(paths, start_scheduler=False)
    c = signed_in(app, "Tom")
    yield app, c, media, paths, tmp_path
    readonly.set_protected_roots([])


def _library(c, paths, media, kind, files):
    make_tree(media, files)
    lib = c.post("/api/libraries", json={"name": kind, "type": kind, "paths": [str(media)]}).json()
    jobs.run_scan(paths, lib["id"], do_match=False)
    return lib["id"]


def _title(c, lib_id, name):
    return next(i for i in c.get(f"/api/libraries/{lib_id}/items").json() if i["title"] == name)


def test_deleted_movie_is_removed_from_its_page(server, unguarded):
    app, c, media, paths, _ = server
    lib = _library(c, paths, media, "movie", ["Test Film (2020)/Test Film (2020).mkv", "Other (2019)/Other (2019).mkv"])
    film = _title(c, lib, "Test Film")
    assert c.get(f"/api/items/{film['id']}").json()["missing_files"] == 0
    c.put(f"/api/items/{film['id']}/watched", json={"watched": True})
    with unguarded:
        (media / "Test Film (2020)/Test Film (2020).mkv").unlink()
    jobs.run_scan(paths, lib, do_match=False)
    assert c.get(f"/api/items/{film['id']}").json()["missing_files"] == 1  # still listed: scans never drop it

    r = c.post(f"/api/items/{film['id']}/remove-missing")
    assert r.json() == {"removed": 1, "kept": 0, "title_removed": True}
    assert c.get(f"/api/items/{film['id']}").status_code == 404
    assert [i["title"] for i in c.get(f"/api/libraries/{lib}/items").json()] == ["Other"]
    assert c.get(f"/api/libraries/{lib}").json()["files"]["total"] == 1
    jobs.run_scan(paths, lib, do_match=False)  # and it doesn't come back
    assert [i["title"] for i in c.get(f"/api/libraries/{lib}/items").json()] == ["Other"]


def test_one_missing_version_keeps_the_movie(server, unguarded):
    app, c, media, paths, _ = server
    lib = _library(c, paths, media, "movie", ["Film (2020)/Film (2020) 1080p.mkv", "Film (2020)/Film (2020) 720p.mkv"])
    film = _title(c, lib, "Film")
    with unguarded:
        (media / "Film (2020)/Film (2020) 720p.mkv").unlink()
    jobs.run_scan(paths, lib, do_match=False)
    assert c.post(f"/api/items/{film['id']}/remove-missing").json() == {"removed": 1, "kept": 0, "title_removed": False}
    d = c.get(f"/api/items/{film['id']}").json()
    assert [f["path"].rsplit("/", 1)[-1] for f in d["files"]] == ["Film (2020) 1080p.mkv"] and d["missing_files"] == 0


def test_show_loses_only_its_missing_episodes(server, unguarded):
    app, c, media, paths, _ = server
    lib = _library(c, paths, media, "show", ["Show/Season 01/Show - S01E01.mkv", "Show/Season 01/Show - S01E02.mkv",
                                             "Show/Season 02/Show - S02E01.mkv"])
    show = _title(c, lib, "Show")
    with unguarded:
        (media / "Show/Season 01/Show - S01E02.mkv").unlink()
        (media / "Show/Season 02/Show - S02E01.mkv").unlink()
    jobs.run_scan(paths, lib, do_match=False)
    assert c.get(f"/api/items/{show['id']}").json()["missing_files"] == 2
    assert c.post(f"/api/items/{show['id']}/remove-missing").json() == {"removed": 2, "kept": 0, "title_removed": False}
    d = c.get(f"/api/items/{show['id']}").json()
    assert [s["season_number"] for s in d["children"]] == [1] and d["children"][0]["child_count"] == 1


def test_a_file_that_came_back_is_kept(server, unguarded):
    app, c, media, paths, _ = server
    lib = _library(c, paths, media, "movie", ["Film (2020)/Film (2020).mkv"])
    film = _title(c, lib, "Film")
    f = media / "Film (2020)/Film (2020).mkv"
    with unguarded:
        f.rename(f.with_suffix(".bak"))
    jobs.run_scan(paths, lib, do_match=False)
    with unguarded:  # back before anyone pressed Remove (no rescan yet)
        f.with_suffix(".bak").rename(f)
    assert c.post(f"/api/items/{film['id']}/remove-missing").json() == {"removed": 0, "kept": 1, "title_removed": False}
    assert c.get(f"/api/items/{film['id']}").status_code == 200


def test_unreachable_library_folder_removes_nothing(server, unguarded):
    app, c, media, paths, tmp_path = server
    lib = _library(c, paths, media, "movie", ["Film (2020)/Film (2020).mkv"])
    film = _title(c, lib, "Film")
    with unguarded:
        (media / "Film (2020)/Film (2020).mkv").unlink()
    jobs.run_scan(paths, lib, do_match=False)
    with unguarded:  # the share drops
        media.rename(tmp_path / "unplugged")
    r = c.post(f"/api/items/{film['id']}/remove-missing")
    assert r.status_code == 409 and "can't be reached" in r.json()["detail"]
    assert c.get(f"/api/items/{film['id']}").json()["missing_files"] == 1


def test_admins_only_and_titles_only(server, unguarded):
    app, c, media, paths, _ = server
    lib = _library(c, paths, media, "show", ["Show/Season 01/Show - S01E01.mkv"])
    show = _title(c, lib, "Show")
    viewer = signed_in(app, "Viewer", admin=False)
    assert viewer.post(f"/api/items/{show['id']}/remove-missing").status_code == 403
    season = c.get(f"/api/items/{show['id']}").json()["children"][0]
    assert c.post(f"/api/items/{season['id']}/remove-missing").status_code == 404
    assert c.post(f"/api/items/{show['id']}/remove-missing").json() == {"removed": 0, "kept": 0, "title_removed": False}
