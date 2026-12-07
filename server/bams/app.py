"""HTTP API (FastAPI). Interactive docs at /docs while the server runs."""

from __future__ import annotations

import datetime as dt
import logging
import mimetypes
import os
import random
import socket
import sqlite3
import subprocess
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import asynccontextmanager
from pathlib import Path

from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, HTTPException, Query, Request
import anyio
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import auth, duplicates, fsbrowse, hls, identify, library, matcher, music_match, probe, readonly, stream, subtitles, watch
from . import devices, holidays, music, netflow, opensubtitles, security, updates, user_playlists
from . import items as item_graph
from .config import VERSION, Paths
from .db import Tx, connect, get_setting, jdump, jload, migrate, set_setting
from .jobs import Scheduler, language, music_lookup_enabled, tmdb_client
from .musicbrainz import ListenBrainzRefused, MusicBrainz, MusicLookupError
from .parse import guess, parse_episode, parse_movie, title_folder
from .tmdb import InvalidKey, Tmdb, TmdbError, key_kind

log = logging.getLogger(__name__)


def bootstrap(paths: Paths) -> None:
    """Data dir, schema, and the read-only guard. Called by the server and the CLI."""
    paths.ensure()
    con = connect(paths.db)
    try:
        migrate(con, backup_dir=paths.root / "backups")
        readonly.install_guard()
        library.refresh_guard(con)
    finally:
        con.close()


# ------------------------------------------------------------------ serialisation

def _img(rel: str | None) -> str | None:
    return f"/api/images/{rel}" if rel else None


# Item rows plus how many children they have (seasons of a show, episodes of a season, albums of an
# artist, tracks of an album), their parent's title (an album's artist), and for an artist without an
# image of their own, the cover of their earliest album. Albums say whether they're singles, artists how many
# singles they have (music.single_sql).
ITEM_SELECT = """SELECT items.*, (SELECT COUNT(*) FROM items c WHERE c.parent_id = items.id) AS child_count,
    (SELECT p.title FROM items p WHERE p.id = items.parent_id) AS parent_title,
    CASE WHEN items.kind = 'album' THEN """ + music.single_sql("items") + """ END AS single,
    CASE WHEN items.kind = 'artist' THEN (SELECT COUNT(*) FROM items sa WHERE sa.parent_id = items.id
        AND sa.kind = 'album' AND """ + music.single_sql("sa") + """) END AS single_count,
    CASE WHEN items.kind = 'artist' AND items.poster IS NULL THEN
        (SELECT a.poster FROM items a WHERE a.parent_id = items.id AND a.poster IS NOT NULL
         ORDER BY a.year IS NULL, a.year LIMIT 1) END AS fallback_poster
    FROM items"""
MUSIC_KINDS = ("artist", "album", "track")


def item_summary(r: sqlite3.Row) -> dict:
    keys = r.keys()
    poster = r["poster"] or (r["fallback_poster"] if "fallback_poster" in keys else None)
    d = {
        "id": r["id"], "kind": r["kind"], "library_id": r["library_id"], "title": r["title"], "year": r["year"],
        "poster": _img(poster), "backdrop": _img(r["backdrop"]), "overview": r["overview"],
        "genres": jload(r["genres"]) or [], "rating": r["rating"], "runtime": r["runtime"],
        "match_status": r["match_status"], "added_at": r["added_at"],
        "child_count": r["child_count"] if "child_count" in keys else None,
    }
    if r["kind"] in ("album", "track"):
        d.update(parent_id=r["parent_id"], parent_title=r["parent_title"] if "parent_title" in keys else None,
                 duration=r["duration"])
    if r["kind"] == "album":
        d["released"] = r["air_date"]  # 'YYYY-MM-DD' when known (music.fill_release_dates)
    if r["kind"] == "album" and "single" in keys:
        d["single"] = bool(r["single"])
    if r["kind"] == "artist" and "single_count" in keys:
        d["single_count"] = r["single_count"] or 0
    if r["kind"] == "track":
        d.update(track_number=r["track_number"], disc_number=r["disc_number"], artist=r["artist"])
    if r["kind"] == "season":
        d["season_number"] = r["season_number"]
    if r["kind"] == "episode":
        d.update(season_number=r["season_number"], episode_number=r["episode_number"],
                 still=_img(r["still"]), air_date=r["air_date"])
    return d


def item_detail(r: sqlite3.Row) -> dict:
    d = item_summary(r)
    d.update(
        parent_id=r["parent_id"], tagline=r["tagline"], air_date=r["air_date"], still=_img(r["still"]),
        parsed_title=r["parsed_title"],
        ids={"tmdb": r["tmdb_id"], "imdb": r["imdb_id"], "tvdb": r["tvdb_id"], "musicbrainz": r["mbid"]},
        extra=jload(r["extra"]) or {},
        match_score=r["match_score"], metadata_at=r["metadata_at"],
    )
    return d


def audio_tracks(pr: dict | None) -> list[dict]:
    """The file's audio tracks as the player's menu lists them ("English · AC3 5.1 · Commentary")."""
    out = []
    for n, a in enumerate((pr or {}).get("audio") or []):
        code, name = subtitles.language(a.get("language"))
        ch = a.get("channels")
        layout = {1: "mono", 2: "stereo", 6: "5.1", 8: "7.1"}.get(ch, f"{ch} ch" if ch else None)
        title = a.get("title")
        label = " · ".join(filter(None, [name or (f"Track {n + 1}" if not title else None),
                                         " ".join(filter(None, [a.get("codec"), layout])) or None,
                                         title if title and title != name else None]))
        out.append({"index": n, "label": label, "language": code, "codec": a.get("codec"), "channels": ch,
                    "default": bool(a.get("default"))})
    return out


def music_output(con: sqlite3.Connection) -> str:
    """What music browsers can't play is converted to (Settings → Music): "aac" (default) or "flac"."""
    v = get_setting(con, "music_output", "aac")
    return v if v in stream.MUSIC_OUTPUTS else "aac"


def file_info(r: sqlite3.Row, with_subtitles: bool = False, music_out: str = "aac") -> dict:
    """A file as the API returns it. `with_subtitles` also lists sidecar subtitle files, which means listing
    the file's folder (fine for one title's files, not for long lists)."""
    pr, pa = jload(r["probe"]), jload(r["parse"])
    if (pa or {}).get("kind") == "track":  # music
        pb = stream.plan_audio(pr, r["rel_path"], music_out)
        pb["url"] = f"/api/files/{r['id']}/{'audio' if pb['mode'] == 'transcode' else 'stream'}"
    else:
        pb = stream.plan(pr, pa)
        # where the player should point <video>: the original bytes, the audio-fixing remux, or a transcode
        pb["url"] = f"/api/files/{r['id']}/{ {'remux': 'remux', 'transcode': 'transcode'}.get(pb['mode'], 'stream')}"
        # for browsers that turn out not to decode the video (HEVC/AV1 in Firefox...) or a lower quality:
        # an HLS session (POST hls_url) where the player can, else the plain fMP4 transcode
        ff = bool(stream.ffmpeg_path())
        pb["transcode_url"] = f"/api/files/{r['id']}/transcode" if ff else None
        pb["hls_url"] = f"/api/files/{r['id']}/hls" if ff else None
    d = {
        "id": r["id"], "path": r["rel_path"], "root": r["root"], "size": r["size"],
        "available": bool(r["available"]), "probe": pr,
        "release": (pa or {}).get("release"), "playback": pb,
        "stream_url": f"/api/files/{r['id']}/stream",
    }
    if (pa or {}).get("kind") != "track":
        d["audio_tracks"] = audio_tracks(pr)
        if with_subtitles:
            video = Path(r["root"]) / r["rel_path"] if r["available"] else None
            d["subtitles"] = subtitles.tracks(pr, video, r["id"])
    return d


def _probe_now(con: sqlite3.Connection, rows: list[sqlite3.Row]) -> bool:
    """Read the details of a movie's/episode's files the scan hasn't probed yet (a scan still running, or
    one that skipped it). Without them the player knows no duration: no HLS, no timeline, and no saved
    position. Probed first, then one short write (never hold a write while touching the disk)."""
    todo = [(f["id"], Path(f["root"]) / f["rel_path"]) for f in rows if f["probe"] is None and f["available"]]
    found = [(fid, info) for fid, path in todo if (info := probe.probe(path, timeout=30))]
    if found:
        with Tx(con):
            for fid, info in found:
                con.execute("UPDATE files SET probe=?, probed_at=? WHERE id=? AND probe IS NULL",
                            (jdump(info), time.time(), fid))
    return bool(found)


def unrecognized_hint(rel: str, lib_type: str) -> str:
    """Why a file wasn't placed. Most often: a movie in a TV library or vice versa."""
    if lib_type == "music":
        return "Couldn't read this file's tags or name."
    if lib_type == "show":
        m = parse_movie(rel.replace("\\", "/").rsplit("/", 1)[-1])  # the file's own name: show folders have years too
        if m.title and m.year:
            return (f"Looks like a movie ({m.title}, {m.year}), but this is a TV library. "
                    "Put movies in their own folder and add it as a Movies library.")
        return ("No season/episode number found in the name. Name episodes like "
                "'Show Name/Season 01/Show Name - S01E01.mkv'.")
    e = parse_episode(rel)
    if e.recognized:
        return (f"Looks like a TV episode ({e.title} S{e.season:02d}E{e.episodes[0]:02d}), but this is a Movies "
                "library. Add its folder to a TV Shows library instead.")
    return "No movie title found in the name. Name movies like 'Movie Title (Year)/Movie Title (Year).mkv'."


# ------------------------------------------------------------------ request models

class LibraryIn(BaseModel):
    name: str
    type: str = Field(pattern="^(movie|show|music)$")
    paths: list[str]
    scan_interval_hours: float = 6


class LibraryPatch(BaseModel):
    name: str | None = None
    scan_interval_hours: float | None = None
    add_paths: list[str] | None = None
    remove_paths: list[str] | None = None


class KeyIn(BaseModel):
    key: str


class MatchIn(BaseModel):
    tmdb_id: int


class OpenSubtitlesAccountIn(BaseModel):
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=200)


class SubtitlePickIn(BaseModel):
    """One of GET /opensubtitles's results (its labels are only shown in the menu)."""
    file_id: int = Field(gt=0)
    language: str | None = Field(None, max_length=16)
    release: str | None = Field(None, max_length=300)
    hearing_impaired: bool = False


class IdentifyIn(BaseModel):
    """What a file is, entered by hand. TV libraries need a season; no episode numbers = an extra."""
    title: str = Field(min_length=1, max_length=200)
    year: int | None = Field(None, ge=1870, le=2100)
    season: int | None = Field(None, ge=0, le=9999)
    episodes: list[int] = Field(default_factory=list, max_length=50)
    episode_title: str | None = Field(None, max_length=300)
    edition: str | None = Field(None, max_length=100)
    tmdb_id: int | None = Field(None, ge=1)


class SplitShowIn(BaseModel):
    """Which of a show's names to split out (`show_names[].key` in its details)."""
    key: str = Field(min_length=1, max_length=300)


class EpisodeOrderIn(BaseModel):
    """A show's episode order: a TMDB episode group id from `/episode-orders`, or null for TMDB's seasons."""
    group_id: str | None = Field(None, min_length=1, max_length=100)


class LinkIn(BaseModel):
    link: str = Field(min_length=1, max_length=500)
    library_id: int


class MusicMatchIn(BaseModel):
    mbid: str = Field(pattern=r"^[0-9a-fA-F-]{36}$")


class ToggleIn(BaseModel):
    enabled: bool


class MusicOutputIn(BaseModel):
    output: str = Field(pattern="^(aac|flac)$")


class TranscodingIn(BaseModel):
    max_transcodes: int = Field(ge=0, le=32)  # 0 = automatic


class OrderIn(BaseModel):
    ids: list[int] = Field(max_length=1000)


class EncoderIn(BaseModel):
    encoder: str | None = None  # an id from stream.ENCODERS that works here; None = automatic


class WatchSettingsIn(BaseModel):
    watched_percent: int = Field(ge=50, le=100)   # a title counts as watched past this share of its length
    resume_after: int = Field(ge=0, le=600)       # seconds before it counts as started (saved, Continue Watching)


class HomeRowIn(BaseModel):
    id: str = Field(min_length=1, max_length=100)
    show: bool


class PrefsIn(BaseModel):
    home_hero: bool | None = None
    home_rows: list[HomeRowIn] | None = Field(None, max_length=auth.MAX_HOME_ROWS)  # Home's rows, in order
    watchlist_name: str | None = Field(None, max_length=auth.MAX_LIST_NAME)  # "" = the default name


class HlsIn(BaseModel):
    audio: int = Field(0, ge=0, le=31)
    height: int | None = Field(None, ge=144, le=4320)  # quality picker; None = as large as the encoder allows
    auto: bool = False       # automatic quality: several sizes, the player picks by throughput
    remux: bool = False      # audio-only remux: the video is copied, only the audio converted
    channels: int = Field(2, ge=1, le=8)  # 6 = keep 5.1 when the source has it
    # picture subtitles to paint onto the picture: a track id ("e1" embedded, "x0-0" a VobSub sidecar), or the
    # number of an embedded subtitle stream
    burn: int | str | None = None
    passthrough: bool = False  # remux: copy AC3/EAC3 audio as-is (the player's device says it decodes it)
    ts: bool = False           # remux: MPEG-TS segments instead of fMP4 (the TV app: Samsung's player takes no fMP4 HLS)
    start: float = Field(0, ge=0)  # where the player starts, so the first FFmpeg run starts there


class LoginIn(BaseModel):
    name: str = Field(max_length=100)
    password: str = Field(max_length=1024)
    code: str | None = Field(None, max_length=20)  # the authenticator app's code, for accounts with two-step sign-in


class HolidayTagIn(BaseModel):
    tagged: bool | None  # True: in the holiday, False: not, None: whatever its words say (holidays.py)


class SwitchIn(BaseModel):
    user_id: int  # an account signed in on this browser (quick switching)


class TokenLoginIn(LoginIn):
    device: str = Field("TV", max_length=100)  # shown in Settings → Your TVs


class ServerNameIn(BaseModel):
    name: str = Field(max_length=60)  # "" = the default


def default_server_name(con: sqlite3.Connection) -> str:
    """"<first admin>'s BAM Server": named after the oldest admin account (the one made at setup, unless it was
    removed since); the computer's name until there is one."""
    r = con.execute("SELECT name FROM users WHERE is_admin=1 ORDER BY created_at, id LIMIT 1").fetchone()
    return f"{r['name']}'s BAM Server" if r else socket.gethostname()


def server_name(con: sqlite3.Connection) -> dict:
    """{name, default, custom}: the admin's name for this server (settings.server_name), else the default."""
    default = default_server_name(con)
    custom = get_setting(con, "server_name")
    return {"name": custom or default, "default": default, "custom": bool(custom)}


class LinkStartIn(BaseModel):
    name: str = Field("TV", max_length=100)


class LinkPollIn(BaseModel):
    secret: str = Field(max_length=200)


class LinkCodeIn(BaseModel):
    code: str = Field(max_length=20)


class PasswordIn(BaseModel):
    current: str = Field(max_length=1024)
    new: str = Field(max_length=1024)


class UserIn(BaseModel):
    name: str = Field(max_length=100)
    password: str = Field(max_length=1024)
    is_admin: bool = False
    must_change_password: bool = False  # they set their own password at their first sign-in
    can_download: bool = False  # may download to the Android app (admins always may)


class UserPatch(BaseModel):
    name: str | None = Field(None, max_length=100)
    password: str | None = Field(None, max_length=1024)
    is_admin: bool | None = None
    must_change_password: bool | None = None  # on: signs them out; their next sign-in asks for a new password
    can_download: bool | None = None


class TwoFactorIn(BaseModel):
    secret: str = Field(pattern="^[A-Z2-7]{16,64}$")  # from POST /api/auth/2fa/setup
    code: str = Field(max_length=20)
    password: str = Field(max_length=1024)


class PasswordCheckIn(BaseModel):
    password: str = Field(max_length=1024)


class LockoutIn(BaseModel):
    threshold: int = Field(ge=1, le=security.MAX_THRESHOLD)


class IpEntry(BaseModel):
    cidr: str = Field(max_length=60)
    note: str = Field("", max_length=100)


class IpListsIn(BaseModel):
    mode: str = Field(pattern="^(allow_all|allowlist)$")
    allow: list[IpEntry] = Field(default_factory=list, max_length=security.MAX_IP_ENTRIES)
    block: list[IpEntry] = Field(default_factory=list, max_length=security.MAX_IP_ENTRIES)


class NetflowIn(BaseModel):
    folder: str | None = Field(None, max_length=1000)  # "" = back to the default folder
    max_bytes: int | None = Field(None, ge=netflow.MIN_MAX_BYTES, le=netflow.MAX_MAX_BYTES)


class LockIn(BaseModel):
    locked: bool


class UserPlaylistIn(BaseModel):
    name: str = Field(max_length=200)
    description: str | None = Field(None, max_length=2000)
    items: list[int] = Field(default_factory=list, max_length=10000)  # songs, albums, artists to start with
    copy_of: int | None = None  # an imported playlist ("Make a copy")


class UserPlaylistPatch(BaseModel):
    name: str | None = Field(None, max_length=200)
    description: str | None = Field(None, max_length=2000)


class PlaylistItemsIn(BaseModel):
    items: list[int] = Field(max_length=10000)


class PlaylistTracksIn(BaseModel):
    tracks: list[int] = Field(max_length=100000)


class ProgressIn(BaseModel):
    position: float = Field(ge=0)
    duration: float | None = Field(None, gt=0)


class WatchedIn(BaseModel):
    watched: bool


# ------------------------------------------------------------------ login

PUBLIC_API = frozenset({"/api/auth/state", "/api/auth/login", "/api/auth/setup",
                        # apps on other devices (devices.py): find the server, sign in or link with a code
                        "/api/hello", "/api/auth/token", "/api/devices/link", "/api/devices/link/poll"})
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# all an account that must set a new password (auth.py) can do until it has
MUST_CHANGE_API = frozenset({"/api/auth/password", "/api/auth/logout"})


class CodeNeeded(Exception):
    """A sign-in whose password was right but which needs (another) two-step code: 401 with `code_required`, so
    the client shows the code box."""

    def __init__(self, message: str):
        self.message = message


def bearer_token(req: Request) -> str | None:
    """The session token an app sends as `Authorization: Bearer <token>` (the TV app; browsers use the cookie)."""
    scheme, _, token = (req.headers.get("authorization") or "").partition(" ")
    return token.strip() or None if scheme.lower() == "bearer" else None


def request_token(req: Request) -> str | None:
    return req.cookies.get(auth.COOKIE) or bearer_token(req)


class LoginRequired:
    """ASGI middleware: every /api/ route except signing in needs a valid session: the browser's cookie, an
    app's `Authorization: Bearer` token, or a media ticket in the path (`/api/t/<ticket>/files/...`, GET only,
    media only; devices.py). The signed-in user goes into `request.state.user`, the session's digest into
    `request.state.session`. Changes (POST/PUT/PATCH/DELETE) from another site's page are refused; that only
    matters for the cookie, which browsers attach by themselves (a bearer token never is).
    Plain ASGI rather than BaseHTTPMiddleware, which would sit between FFmpeg's streams and the client."""

    def __init__(self, app, lookup, tickets: devices.Tickets):
        self.app, self.lookup, self.tickets = app, lookup, tickets

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] != "http" or not path.startswith("/api/") or path in PUBLIC_API:
            return await self.app(scope, receive, send)
        req = Request(scope)
        digest, cookie = None, False
        tp = devices.split_ticket_path(path)
        if tp:
            # the route sees the real path; the traffic log too (the Gate reads this same scope afterwards)
            scope["path"], scope["raw_path"] = tp[1], tp[1].encode()
        if tp and scope.get("method") in ("GET", "HEAD"):
            digest = self.tickets.check(tp[0])
        # anything else needs the session itself, ticket path or not: a client that keeps a server's media links
        # as ticket URLs (another server's, in the web app) can POST/DELETE them with its token (opening or
        # closing an HLS session); a ticket alone never changes anything
        elif token := req.cookies.get(auth.COOKIE):
            digest, cookie = auth.digest(token) if len(token) <= 100 else None, True
        elif token := bearer_token(req):
            digest = auth.digest(token) if len(token) <= 100 else None
        user = await anyio.to_thread.run_sync(self.lookup, digest) if digest else None
        if user is None:
            return await JSONResponse({"detail": "Sign in to BAMS first."}, status_code=401)(scope, receive, send)
        if cookie and scope.get("method") not in _SAFE_METHODS and not same_origin(req):
            return await JSONResponse({"detail": "Refused: the request came from another site."},
                                      status_code=403)(scope, receive, send)
        if user.get("must_change") and scope.get("path") not in MUST_CHANGE_API:
            return await JSONResponse({"detail": "Set a new password for your account first.",
                                       "must_change_password": True}, status_code=403)(scope, receive, send)
        state = scope.setdefault("state", {})
        state["user"], state["session"] = user, digest
        return await self.app(scope, receive, send)


def same_origin(req: Request) -> bool:
    """Browsers send Origin with every cross-site POST/PUT/DELETE; tools like curl send none (and no cookie
    unless given one). A sandboxed page's "null" origin doesn't match."""
    origin = req.headers.get("origin")
    return not origin or urlsplit(origin).netloc == req.headers.get("host")


def current_user(request: Request) -> dict:
    return request.state.user


def admin_only(request: Request) -> dict:
    u = request.state.user
    if not u["is_admin"]:
        raise HTTPException(403, "Only an admin can do that.")
    return u


ADMIN = [Depends(admin_only)]


# ------------------------------------------------------------------ app

class SpaFiles(StaticFiles):
    """Static files, but unknown paths (client-side routes like /settings) get index.html."""

    async def get_response(self, path, scope):
        try:
            resp = await super().get_response(path, scope)
        except StarletteHTTPException as e:
            p = path.replace("\\", "/")  # OS-normalised path
            if e.status_code != 404 or p.startswith(("api/", "assets/")):  # a missing script stays a 404
                raise
            resp = await super().get_response("index.html", scope)
        if resp.media_type == "text/html":
            # the page names this build's scripts: browsers must re-check it, or after an update they keep
            # an old page whose scripts no longer exist (the hashed scripts themselves can be cached)
            resp.headers["cache-control"] = "no-cache"
        return resp


class TheatreFiles(StaticFiles):
    """The TV page for theatre PCs (/theatre/): static files, the page itself never cached (like SpaFiles), and no
    fallback to index.html: the TV page has no URL routes, so a missing file is a 404."""

    async def get_response(self, path, scope):
        resp = await super().get_response(path, scope)
        if resp.media_type == "text/html":
            resp.headers["cache-control"] = "no-cache"
        return resp


def create_app(paths: Paths, *, start_scheduler: bool = True, web_dir: Path | None = None,
               theatre_dir: Path | None = None) -> FastAPI:
    bootstrap(paths)
    scheduler = Scheduler(paths)
    _con = connect(paths.db)
    try:
        stream.set_preferred(get_setting(_con, "video_encoder"))  # CPU or GPU, as the admin chose (else automatic)
    finally:
        _con.close()

    def transcode_limit() -> int:
        """Simultaneous video conversions allowed: the setting, or 4 on a GPU encoder / 2 on the CPU."""
        con = connect(paths.db)
        try:
            n = int(get_setting(con, "max_transcodes", "0") or 0)
        finally:
            con.close()
        return n or auto_transcode_limit()

    def auto_transcode_limit() -> int:
        return 4 if stream.video_encoder() in stream.HARDWARE else 2

    transcodes = hls.Transcodes(paths.transcode, transcode_limit)
    keyframes = hls.Keyframes(paths.cache / "keyframes")
    audio_cache = stream.AudioCache(paths.cache / "audio")
    throttle = auth.Throttle()
    sec = security.Security(paths.security_db, paths.db)
    sec.load_policy()
    _con = connect(paths.db)
    try:
        flows = netflow.Netflow(Path(get_setting(_con, "netflow_dir") or paths.netflow),
                                int(get_setting(_con, "netflow_max_bytes") or netflow.DEFAULT_MAX_BYTES))
    finally:
        _con.close()

    # Signed-in users by session (its stored digest), for a minute: a playing video asks for a segment every few
    # seconds, and each would otherwise be a DB lookup. Signing out / password changes clear it.
    seen: dict[str, tuple[float, dict]] = {}
    seen_lock = threading.Lock()

    def lookup_digest(digest: str | None) -> dict | None:
        if not digest:
            return None
        t = time.monotonic()
        with seen_lock:
            hit = seen.get(digest)
            if hit and t - hit[0] < 60:
                return hit[1]
        con = connect(paths.db)
        try:
            u = auth.session_user_by_digest(con, digest)
        finally:
            con.close()
        user = {"id": u["id"], "name": u["name"], "is_admin": bool(u["is_admin"]),
                "must_change": bool(u["must_change_password"]), "can_download": auth.may_download(u)} if u else None
        with seen_lock:
            if len(seen) > 1000:
                seen.clear()
            if user:
                seen[digest] = (t, user)
            else:
                seen.pop(digest, None)
        return user

    def lookup(token: str | None) -> dict | None:
        return lookup_digest(auth.digest(token)) if token and len(token) <= 100 else None

    tickets = devices.Tickets()
    link_codes = devices.LinkCodes()
    link_throttle = auth.Throttle()  # wrong TV codes, per account: codes are short

    def forget_sessions() -> None:
        with seen_lock:
            seen.clear()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        transcodes.start()
        if start_scheduler:
            scheduler.start()
            # find the video encoder now (a few test encodes) rather than on the first play
            threading.Thread(target=stream.video_encoder, name="encoder-detect", daemon=True).start()
            # a finished update: its Task Scheduler task and the installer it ran go
            threading.Thread(target=updates.tidy, args=(paths.root / "updates",), name="update-tidy", daemon=True).start()
        yield
        scheduler.stop()
        transcodes.shutdown()

    app = FastAPI(title="BAMS", version=VERSION, lifespan=lifespan,
                  description="Bad Ass Media Server API. Media folders are read-only to this server.")
    app.state.paths = paths
    app.state.scheduler = scheduler
    app.state.transcodes = transcodes
    app.state.security = sec
    app.state.netflow = flows
    app.state.opensubtitles_transport = None  # tests: an httpx.MockTransport standing in for OpenSubtitles
    app.add_middleware(LoginRequired, lookup=lookup_digest, tickets=tickets)
    # Apps on other devices (the TV app runs from its own origin) may call the API with a bearer token. "*" never
    # lets another site use a browser's cookie: browsers don't send credentials to a wildcard origin.
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"],
                       allow_headers=["authorization", "content-type"], max_age=3600)
    app.add_middleware(security.Gate, security=sec, flows=flows)  # added last = outermost: sees every request

    def db() -> Iterator[sqlite3.Connection]:
        con = connect(paths.db)
        try:
            yield con
        finally:
            con.close()

    @app.exception_handler(library.LibraryError)
    async def _lib_err(_req: Request, e: library.LibraryError):
        return JSONResponse({"detail": str(e)}, status_code=400)

    @app.exception_handler(CodeNeeded)
    async def _code_needed(_req: Request, e: CodeNeeded):
        return JSONResponse({"detail": e.message, "code_required": True}, status_code=401)

    # -- signing in, accounts
    def _set_cookie(resp: Response, request: Request, token: str) -> None:
        resp.set_cookie(auth.COOKIE, token, max_age=auth.SESSION_DAYS * 86400, httponly=True, samesite="lax",
                        secure=request.url.scheme == "https", path="/")

    def _client(request: Request) -> str:
        return request.client.host if request.client else "?"

    @app.get("/api/auth/state")
    def auth_state(request: Request, con=Depends(db)):
        """Who is signed in (null if nobody), and whether the first admin account still has to be created
        (`setup`), which this browser may do only from the server itself (`setup_here`)."""
        u = lookup(request_token(request))
        row = auth.get_user(con, u["id"]) if u else None
        keep = ("id", "name", "is_admin", "prefs", "must_change_password", "two_factor", "can_download")
        u = {k: v for k, v in auth.public(row).items() if k in keep} if row else None
        empty = auth.user_count(con) == 0
        return {"user": u, "setup": empty, "setup_here": empty and auth.is_loopback(_client(request))}

    @app.post("/api/auth/setup")
    def auth_setup(body: LoginIn, request: Request, response: Response, con=Depends(db)):
        """Create the first account (an admin). Only while there are no accounts, and only from a browser on
        the server itself; elsewhere, `bams user add NAME --admin` on the server does it."""
        if not same_origin(request):
            raise HTTPException(403, "Refused: the request came from another site.")
        if not auth.is_loopback(_client(request)):
            raise HTTPException(403, "The first account can only be created on the server itself (open BAMS at "
                                     "http://localhost:8484 there), or with `bams user add NAME --admin`.")
        with Tx(con):
            if auth.user_count(con):
                raise HTTPException(409, "BAMS already has an admin. Sign in instead.")
            try:
                uid = auth.create_user(con, body.name, body.password, is_admin=True)
            except auth.AuthError as e:
                raise HTTPException(400, str(e)) from None
        sec.forget_name(body.name)
        ua = request.headers.get("user-agent")
        sec.log("sign-in", "ok", name=body.name, user_id=uid, ip=_client(request), reason="first admin created",
                user_agent=ua)
        _set_cookie(response, request, auth.new_session(con, uid, ua))
        return auth.public(auth.get_user(con, uid))

    def _wait_text(s: float) -> str:
        s = max(1, round(s))
        return f"{s} second{'s' if s != 1 else ''}" if s < 120 else f"{round(s / 60)} minutes"

    @app.post("/api/auth/login")
    def auth_login(body: LoginIn, request: Request, response: Response, con=Depends(db)):
        """Sign in. Each wrong password makes the account wait (1 s, then doubling) and enough of them in a row
        lock it (Settings -> Security). Every attempt goes into the sign-in log."""
        if not same_origin(request):
            raise HTTPException(403, "Refused: the request came from another site.")
        u = _sign_in(body, request, con)
        _set_cookie(response, request, auth.new_session(con, u["id"], request.headers.get("user-agent")))
        return auth.public(u)

    @app.post("/api/auth/token")
    def auth_token(body: TokenLoginIn, request: Request, con=Depends(db)):
        """Sign in from an app (the TV app): the same checks as the web sign-in, but the session token comes back
        in the body, for `Authorization: Bearer`. No cookie is set, so it can't be used by another site."""
        u = _sign_in(body, request, con)
        if u["must_change_password"]:
            # apps have no "set your new password" screen
            raise HTTPException(403, f"{u['name']} must set a new password first: sign in to "
                                     f"{server_name(con)['name']} in a web browser, then try again.")
        return {"token": auth.new_session(con, u["id"], _tv_agent(body.device)), "user": auth.public(u)}

    def _tv_agent(device: str) -> str:
        name = " ".join((device or "TV").split())[:100] or "TV"
        return f"{devices.TV_AGENT} · {name}"

    def _sign_in(body: LoginIn, request: Request, con: sqlite3.Connection) -> sqlite3.Row:
        """Check a name and password (waits, lockout, sign-in log); the user's row, or an HTTPException."""
        ip, ua, name = _client(request), request.headers.get("user-agent"), body.name.strip()

        def refuse(status: int, why: str, msg: str, uid: int | None = None, headers: dict | None = None):
            sec.log("sign-in", "failed", name=name, user_id=uid, ip=ip, reason=why, user_agent=ua)
            raise HTTPException(status, msg, headers=headers)

        if throttle.blocked(ip):
            refuse(429, "too many wrong passwords from this address",
                   "Too many wrong passwords. Wait ten minutes and try again.")
        known = auth.get_user(con, name)
        uid = known["id"] if known else None
        key = security.account_key(uid, name)
        with sec.attempt(key):
            stop = sec.refusal(key)
            if stop and stop[0] == "locked":
                refuse(403, "account locked", "This account is locked. Ask an admin to unlock it.", uid)
            if stop:
                refuse(429, "tried again too soon", f"Wait {_wait_text(stop[1])} before trying again.", uid,
                       {"Retry-After": str(max(1, round(stop[1])))})
            u = auth.authenticate(con, name, body.password)
            if not u:
                throttle.fail(ip)
                n, locked = sec.failed(key, security.threshold(con))
                log.warning("failed sign-in for %r from %s", name[:40], ip)
                why = "wrong password" if known else "no such account"
                if locked:
                    refuse(403, f"{why}; locked after {n} in a row",
                           "Wrong name or password. That was too many: the account is now locked. Ask an admin "
                           "to unlock it.", uid)
                refuse(401, why, f"Wrong name or password. Wait {_wait_text(security.wait_after(n))} before "
                                 "trying again.", uid)
            if u["totp_secret"]:
                # the password alone neither counts as a failure nor resets the count: otherwise someone who knows
                # it could try codes forever
                if not (body.code or "").strip():
                    raise CodeNeeded("Enter the 6-digit code from your authenticator app.")
                if not auth.check_code(con, u, body.code):
                    throttle.fail(ip)
                    n, locked = sec.failed(key, security.threshold(con))
                    log.warning("wrong two-step code for %r from %s", name[:40], ip)
                    if locked:
                        refuse(403, f"wrong two-step code; locked after {n} in a row",
                               "Wrong code. That was too many: the account is now locked. Ask an admin to unlock "
                               "it.", uid)
                    sec.log("sign-in", "failed", name=name, user_id=uid, ip=ip, reason="wrong two-step code",
                            user_agent=ua)
                    raise CodeNeeded(f"That code isn't right (or was already used). Wait "
                                     f"{_wait_text(security.wait_after(n))} and try again with the code the app "
                                     "shows now.")
            sec.succeeded(key)
        throttle.ok(ip)
        sec.log("sign-in", "ok", name=name, user_id=u["id"], ip=ip, user_agent=ua)
        return u

    # -- quick account switching (web, owner 2026-10-19): the other accounts signed in on this browser keep their
    # sessions in a second HttpOnly cookie, so the page never sees a token; switching swaps which one is current.
    OTHERS = "bams_others"
    MAX_OTHERS = 4

    def _others(request: Request) -> list[str]:
        return [t for t in (request.cookies.get(OTHERS) or "").split() if 0 < len(t) <= 100][:MAX_OTHERS]

    def _set_others(resp: Response, request: Request, tokens: list[str]) -> None:
        if tokens:
            resp.set_cookie(OTHERS, " ".join(tokens[:MAX_OTHERS]), max_age=auth.SESSION_DAYS * 86400, httponly=True,
                            samesite="lax", secure=request.url.scheme == "https", path="/")
        else:
            resp.delete_cookie(OTHERS, path="/")

    def _account_list(request: Request) -> tuple[list[dict], list[tuple[str, dict]]]:
        """This browser's accounts (the current one first) and the other sessions still valid, with their user."""
        valid = [(t, u) for t in _others(request) if (u := lookup(t))]
        me = request.state.user
        accounts = [{"id": me["id"], "name": me["name"], "is_admin": bool(me["is_admin"]), "current": True}]
        accounts += [{"id": u["id"], "name": u["name"], "is_admin": bool(u["is_admin"]), "current": False}
                     for _, u in valid if u["id"] != me["id"]]
        return accounts, valid

    @app.get("/api/auth/accounts")
    def auth_accounts(request: Request, response: Response):
        """The accounts signed in on this browser (Switch account), the current one first. Sessions that ended
        elsewhere (signed out, password changed, locked) drop off the list."""
        accounts, valid = _account_list(request)
        if len(valid) != len(_others(request)):
            _set_others(response, request, [t for t, _ in valid])
        return accounts

    @app.post("/api/auth/accounts")
    def auth_add_account(body: LoginIn, request: Request, response: Response, con=Depends(db)):
        """Sign another account in on this browser and switch to it (the one signed in now stays on the list).
        The same checks as signing in (waits, lockout, two-step code)."""
        if not same_origin(request):
            raise HTTPException(403, "Refused: the request came from another site.")
        u = _sign_in(body, request, con)
        current = request_token(request)
        keep = [t for t in _others(request) if (x := lookup(t)) and x["id"] != u["id"]]
        if request.state.user["id"] != u["id"] and current:
            keep = [current] + keep
        if len(keep) > MAX_OTHERS:
            raise HTTPException(409, f"This browser has {MAX_OTHERS + 1} accounts signed in already: sign one out first.")
        _set_cookie(response, request, auth.new_session(con, u["id"], request.headers.get("user-agent")))
        _set_others(response, request, keep)
        return auth.public(u)

    @app.post("/api/auth/switch")
    def auth_switch(body: SwitchIn, request: Request, response: Response):
        """Switch to another account signed in on this browser: no password (it signed in here before)."""
        current = request_token(request)
        others = _others(request)
        pick = next((t for t in others if (u := lookup(t)) and u["id"] == body.user_id), None)
        if pick is None:
            raise HTTPException(404, "That account isn't signed in on this browser (any more): sign it in again.")
        _set_cookie(response, request, pick)
        _set_others(response, request, [current] + [t for t in others if t != pick] if current else
                    [t for t in others if t != pick])
        return {"switched": True}

    @app.delete("/api/auth/accounts/{user_id}", status_code=204)
    def auth_remove_account(user_id: int, request: Request, response: Response, con=Depends(db)):
        """Sign one of this browser's other accounts out (its session ends)."""
        keep = []
        for t in _others(request):
            u = lookup(t)
            if u and u["id"] == user_id:
                auth.end_session(con, t)
            elif u:
                keep.append(t)
        forget_sessions()
        _set_others(response, request, keep)

    @app.post("/api/auth/logout", status_code=204)
    def auth_logout(request: Request, response: Response, con=Depends(db)):
        """Sign out. If other accounts are signed in on this browser, the first of them becomes the current one."""
        auth.end_session(con, request_token(request))
        forget_sessions()
        rest = [t for t in _others(request) if lookup(t)]
        if request.cookies.get(auth.COOKIE) and rest:
            _set_cookie(response, request, rest[0])
            _set_others(response, request, rest[1:])
        else:
            response.delete_cookie(auth.COOKIE, path="/")
            if request.cookies.get(OTHERS):
                _set_others(response, request, rest)

    # -- apps on other devices (devices.py): finding the server, linking with a code, media tickets
    @app.get("/api/hello")
    def hello():
        """Public: tells an app looking around the network that this is a BAMS server, and which. `id` stays the
        same whatever address it's reached at (the Android app keeps a server's downloads under it)."""
        con = connect(paths.db)
        try:
            uid = get_setting(con, "server_id")
            if not uid:
                with Tx(con):
                    uid = get_setting(con, "server_id") or uuid.uuid4().hex
                    set_setting(con, "server_id", uid)
            return {"app": "bams", "version": VERSION, "name": server_name(con)["name"], "id": uid}
        finally:
            con.close()

    @app.post("/api/devices/link")
    def link_start(body: LinkStartIn):
        """Public: a TV asks for a code to show. Someone signed in enters it (POST /api/devices/approve or the
        web page /link); the TV polls with `secret` until then."""
        try:
            return link_codes.start(" ".join(body.name.split())[:100] or "TV")
        except devices.LinkError as e:
            raise HTTPException(429, str(e)) from None

    @app.post("/api/devices/link/poll")
    def link_poll(body: LinkPollIn, request: Request, con=Depends(db)):
        """Public: {status: waiting|expired} or, once the code was entered, {status: linked, token, user}
        (once; the token is a session like any other)."""
        status, uid, name = link_codes.poll(body.secret)
        if status != "linked":
            return {"status": status}
        u = auth.get_user(con, uid)
        if not u:  # removed in the meantime
            return {"status": "expired"}
        sec.log("sign-in", "ok", name=u["name"], user_id=uid, ip=_client(request), reason=f"TV linked: {name}",
                user_agent=request.headers.get("user-agent"))
        return {"status": "linked", "token": auth.new_session(con, uid, _tv_agent(name)), "user": auth.public(u)}

    @app.post("/api/devices/approve")
    def link_approve(body: LinkCodeIn, request: Request, me=Depends(current_user)):
        """Link the TV showing `code` to your account."""
        who = f"u{me['id']}"
        if link_throttle.blocked(who):
            raise HTTPException(429, "Too many wrong codes. Wait ten minutes and try again.")
        try:
            name = link_codes.approve(body.code, me["id"])
        except devices.LinkError as e:
            link_throttle.fail(who)
            raise HTTPException(400, str(e)) from None
        return {"name": name}

    @app.get("/api/devices")
    def list_devices(con=Depends(db), me=Depends(current_user)):
        """Your linked TVs (their sessions), newest first."""
        rows = con.execute("""SELECT token, created_at, last_seen_at, user_agent FROM sessions
                              WHERE user_id=? AND user_agent LIKE ? ORDER BY created_at DESC""",
                           (me["id"], devices.TV_AGENT + "%")).fetchall()
        return [{"id": r["token"][:16], "name": r["user_agent"][len(devices.TV_AGENT):].lstrip(" ·") or "TV",
                 "created_at": r["created_at"], "last_seen_at": r["last_seen_at"]} for r in rows]

    @app.delete("/api/devices/{device_id}", status_code=204)
    def remove_device(device_id: str, con=Depends(db), me=Depends(current_user)):
        """Sign one of your TVs out."""
        if not (len(device_id) == 16 and all(c in "0123456789abcdef" for c in device_id)):
            raise HTTPException(404, "no such TV")
        n = con.execute("DELETE FROM sessions WHERE user_id=? AND substr(token, 1, 16)=? AND user_agent LIKE ?",
                        (me["id"], device_id, devices.TV_AGENT + "%")).rowcount
        if not n:
            raise HTTPException(404, "no such TV")
        forget_sessions()

    @app.get("/api/media-ticket")
    def media_ticket(request: Request):
        """A path prefix that opens this session's media (files, HLS, images) without headers, for players and
        <img> tags that can't send any: replace "/api/" in a media URL with `prefix` + "/"."""
        return {"prefix": f"/api/t/{tickets.make(request.state.session)}", "expires_in": devices.TICKET_TTL}

    @app.put("/api/auth/password")
    def change_password(body: PasswordIn, request: Request, response: Response, con=Depends(db),
                        me=Depends(current_user)):
        """Change your own password (also the one an admin asked you to change). Signs you out everywhere else."""
        try:
            with Tx(con):
                auth.change_own_password(con, me["id"], body.current, body.new)
        except auth.AuthError as e:
            raise HTTPException(400, str(e)) from None
        forget_sessions()
        _set_cookie(response, request, auth.new_session(con, me["id"], request.headers.get("user-agent")))
        return auth.public(auth.get_user(con, me["id"]))

    # -- two-step sign-in (auth.py): codes from an authenticator app such as Google Authenticator
    @app.post("/api/auth/2fa/setup")
    def two_factor_setup(con=Depends(db), me=Depends(current_user)):
        """A new secret to show as a QR code; nothing changes until POST /api/auth/2fa confirms a code from it."""
        secret = auth.new_totp_secret()
        return {"secret": secret, "uri": auth.totp_uri(secret, me["name"], server_name(con)["name"])}

    @app.post("/api/auth/2fa")
    def two_factor_on(body: TwoFactorIn, request: Request, con=Depends(db), me=Depends(current_user)):
        """Turn on two-step sign-in: your password, the secret from /setup and a code the app shows for it."""
        u = auth.get_user(con, me["id"])
        if not auth.verify_password(body.password, u["password"]):
            raise HTTPException(400, "Your password isn't right.")
        try:
            auth.enable_two_factor(con, me["id"], body.secret, body.code)
        except auth.AuthError as e:
            raise HTTPException(400, str(e)) from None
        sec.log("2fa", "ok", name=me["name"], user_id=me["id"], ip=_client(request), reason="two-step sign-in on",
                user_agent=request.headers.get("user-agent"))
        return auth.public(auth.get_user(con, me["id"]))

    @app.post("/api/auth/2fa/off")
    def two_factor_off(body: PasswordCheckIn, request: Request, con=Depends(db), me=Depends(current_user)):
        """Turn off your own two-step sign-in (needs your password)."""
        u = auth.get_user(con, me["id"])
        if not auth.verify_password(body.password, u["password"]):
            raise HTTPException(400, "Your password isn't right.")
        auth.disable_two_factor(con, me["id"])
        sec.log("2fa", "ok", name=me["name"], user_id=me["id"], ip=_client(request), reason="two-step sign-in off",
                user_agent=request.headers.get("user-agent"))
        return auth.public(auth.get_user(con, me["id"]))

    @app.delete("/api/users/{user_id}/2fa", dependencies=ADMIN)
    def two_factor_reset(user_id: int, request: Request, con=Depends(db), me=Depends(current_user)):
        """Admins: turn off someone's two-step sign-in (a lost phone). They can sign in with their password again."""
        u = auth.get_user(con, user_id)
        if not u:
            raise HTTPException(404, "No such user.")
        auth.disable_two_factor(con, user_id)
        sec.log("2fa", "admin", name=u["name"], user_id=user_id, ip=_client(request),
                reason=f"two-step sign-in turned off by {me['name']}", user_agent=request.headers.get("user-agent"))
        return auth.public(auth.get_user(con, user_id))

    @app.put("/api/me/prefs")
    def put_prefs(body: PrefsIn, con=Depends(db), me=Depends(current_user)):
        """Your own display preferences (each account has its own). Only the fields sent change."""
        return auth.set_prefs(con, me["id"], body.model_dump(exclude_none=True))

    @app.get("/api/users", dependencies=ADMIN)
    def list_users(con=Depends(db)):
        return [auth.public(u) for u in con.execute("SELECT * FROM users ORDER BY name COLLATE NOCASE")]

    @app.post("/api/users", status_code=201, dependencies=ADMIN)
    def add_user(body: UserIn, con=Depends(db)):
        try:
            uid = auth.create_user(con, body.name, body.password, body.is_admin, body.must_change_password,
                                   body.can_download)
        except auth.AuthError as e:
            raise HTTPException(400, str(e)) from None
        sec.forget_name(body.name)
        return auth.public(auth.get_user(con, uid))

    @app.patch("/api/users/{user_id}", dependencies=ADMIN)
    def patch_user(user_id: int, body: UserPatch, con=Depends(db)):
        """Rename, reset the password (signs them out), make/unmake an admin, or make them set a new password at
        their next sign-in (signs them out)."""
        try:
            with Tx(con):
                auth.update_user(con, user_id, **body.model_dump())
        except auth.AuthError as e:
            raise HTTPException(400, str(e)) from None
        forget_sessions()
        return auth.public(auth.get_user(con, user_id))

    @app.delete("/api/users/{user_id}", status_code=204, dependencies=ADMIN)
    def remove_user(user_id: int, me=Depends(current_user), con=Depends(db)):
        if user_id == me["id"]:
            raise HTTPException(400, "You can't remove your own account.")
        try:
            with Tx(con):
                auth.delete_user(con, user_id)
        except auth.AuthError as e:
            raise HTTPException(400, str(e)) from None
        sec.forget(user_id)
        forget_sessions()

    # -- security (admins): sign-in lockout and log, IP lists, traffic log
    def _netflow_status(con) -> dict:
        return {"folder": str(flows.folder), "default_folder": str(paths.netflow),
                "custom": bool(get_setting(con, "netflow_dir")), "max_bytes": flows.max_bytes, **flows.usage()}

    @app.get("/api/security", dependencies=ADMIN)
    def get_security(request: Request, con=Depends(db)):
        p = sec.load_policy()
        return {"lockout_threshold": security.threshold(con), "ip": p.public(), "your_ip": _client(request),
                "netflow": _netflow_status(con)}

    @app.put("/api/security/lockout", dependencies=ADMIN)
    def put_lockout(body: LockoutIn, con=Depends(db)):
        """Wrong passwords in a row that lock an account."""
        set_setting(con, "lockout_threshold", str(body.threshold))
        return {"lockout_threshold": body.threshold}

    @app.put("/api/security/ip", dependencies=ADMIN)
    def put_ip_lists(body: IpListsIn, request: Request, con=Depends(db)):
        """The allow and block lists and which one rules. Refused if it would shut out the admin saving it."""
        try:
            security.save_policy(con, body.mode, [e.model_dump() for e in body.allow],
                                 [e.model_dump() for e in body.block], _client(request))
        except security.SecurityError as e:
            raise HTTPException(400, str(e)) from None
        return sec.load_policy().public()

    @app.put("/api/security/netflow", dependencies=ADMIN)
    def put_netflow(body: NetflowIn, con=Depends(db)):
        """Where the traffic log goes ("" = the default folder) and how big it may grow."""
        folder = None
        if body.folder is not None:
            if body.folder.strip():
                try:
                    folder = netflow.check_folder(body.folder, [paths.transcode])
                except ValueError as e:
                    raise HTTPException(400, str(e)) from None
            else:
                folder = paths.netflow
        flows.configure(folder, body.max_bytes)
        if body.folder is not None:
            set_setting(con, "netflow_dir", str(folder) if body.folder.strip() else None)
        if body.max_bytes is not None:
            set_setting(con, "netflow_max_bytes", str(body.max_bytes))
        return _netflow_status(con)

    @app.get("/api/security/netflow/entries", dependencies=ADMIN)
    def netflow_entries(q: str | None = Query(None, max_length=200), before: str | None = Query(None, max_length=200),
                        limit: int = Query(200, ge=1, le=1000)):
        """Newest requests first; `q` keeps lines containing it (an address, a path, a name...)."""
        flows.flush(1.0)
        try:
            return flows.read(q, before, limit)
        except ValueError:
            raise HTTPException(400, "Bad cursor.") from None

    @app.get("/api/security/auth-log", dependencies=ADMIN)
    def auth_log(result: str | None = Query(None, pattern="^(ok|failed|admin)$"), before: int | None = None,
                 limit: int = Query(100, ge=1, le=500)):
        return sec.auth_log(result, before, limit)

    @app.get("/api/security/accounts", dependencies=ADMIN)
    def security_accounts(con=Depends(db)):
        return sec.accounts(list(con.execute("SELECT * FROM users ORDER BY name COLLATE NOCASE")))

    @app.put("/api/security/accounts/{user_id}/lock", dependencies=ADMIN)
    def lock_account(user_id: int, body: LockIn, request: Request, me=Depends(current_user), con=Depends(db)):
        """Lock (signs them out everywhere; they can't sign in until unlocked) or unlock an account."""
        u = auth.get_user(con, user_id)
        if not u:
            raise HTTPException(404, "No such user.")
        if body.locked and user_id == me["id"]:
            raise HTTPException(400, "You can't lock your own account.")
        if body.locked:
            sec.lock(user_id, me["name"])
            con.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
            forget_sessions()
        else:
            sec.unlock(user_id)
        sec.log("lock" if body.locked else "unlock", "admin", name=u["name"], user_id=user_id, ip=_client(request),
                reason=f"by {me['name']}", user_agent=request.headers.get("user-agent"))
        return next(a for a in sec.accounts([u]))

    # -- status & settings
    @app.get("/api/status")
    def status(con=Depends(db), me=Depends(current_user)):
        key = get_setting(con, "tmdb_key")
        enc = stream.video_encoder()
        adm = me["is_admin"]  # where things live on the server is for admins
        return {
            "version": VERSION, "data_dir": str(paths.root) if adm else None,
            "ffprobe": (probe.ffprobe_path() if adm else bool(probe.ffprobe_path())) or None,
            "ffmpeg": (stream.ffmpeg_path() if adm else bool(stream.ffmpeg_path())) or None,
            "tmdb_configured": bool(key),
            "video_encoder": {"id": enc, "name": stream.ENCODER_NAMES[enc], "hardware": enc in stream.HARDWARE,
                              "hw_decode": bool(stream.hwaccel_args(enc))} if enc else None,
            "transcodes": {"running": transcodes.running(), "limit": transcode_limit()},
            "read_only_guard": {"installed": True, "protected_roots": len(readonly.protected_roots())},
            "scans": scheduler.status(),
        }

    # -- updates (Settings -> About): the newest release on GitHub, downloaded and checked, installed on Windows
    @app.get("/api/update", dependencies=ADMIN)
    def update_status(refresh: bool = False):
        return {**updates.status(force=refresh), "updates_dir": str(paths.root / "updates")}

    @app.post("/api/update/download", dependencies=ADMIN)
    def update_download():
        try:
            updates.start_download(paths.root / "updates")
        except ValueError as e:
            raise HTTPException(409, str(e)) from None
        return update_status()

    @app.post("/api/update/install", dependencies=ADMIN)
    def update_install():
        try:
            updates.install(paths.root / "updates")
        except ValueError as e:
            raise HTTPException(409, str(e)) from None
        except RuntimeError as e:
            raise HTTPException(500, str(e)) from None
        return update_status()

    def _tmdb_status(con) -> dict:
        key = get_setting(con, "tmdb_key")
        return {"configured": bool(key), "kind": key_kind(key) if key else None,
                "last4": key[-4:] if key else None, "verified_at": get_setting(con, "tmdb_verified_at")}

    @app.get("/api/settings")
    def get_settings(con=Depends(db), me=Depends(current_user)):
        return {"tmdb": _tmdb_status(con), "language": get_setting(con, "language", "en-US"),
                "music_lookup": music_lookup_enabled(con), "music_output": music_output(con),
                "autofill": identify.autofill_enabled(con),
                "max_transcodes": int(get_setting(con, "max_transcodes", "0") or 0),
                "max_transcodes_auto": auto_transcode_limit(), "watch": watch.thresholds(con),
                "server_name": server_name(con), "opensubtitles": opensubtitles.status(con),
                "listenbrainz": {**_listenbrainz_status(con), **({} if me["is_admin"] else {"user": None})}}

    def _listenbrainz_status(con) -> dict:
        token = get_setting(con, "listenbrainz_token")
        return {"configured": bool(token), "last4": token[-4:] if token else None,
                "user": get_setting(con, "listenbrainz_user") if token else None}

    @app.put("/api/settings/listenbrainz-token", dependencies=ADMIN)
    def put_listenbrainz_token(body: KeyIn, con=Depends(db)):
        """The admin's own ListenBrainz token (Top Played Songs needs one). Checked with ListenBrainz first: a token it
        calls invalid isn't saved; when it can't be reached the token is saved unchecked. Never returned."""
        token = body.key.strip()
        if not token or len(token) > 200 or any(c.isspace() for c in token):
            raise HTTPException(400, "That doesn't look like a ListenBrainz token.")
        try:
            with MusicBrainz() as mb:
                user = mb.listenbrainz_user(token)
        except MusicLookupError:
            user = ""
        if user is None:
            raise HTTPException(400, "ListenBrainz says this token isn't valid. Copy it again from listenbrainz.org/settings.")
        set_setting(con, "listenbrainz_token", token)
        set_setting(con, "listenbrainz_user", user or None)
        return {**_listenbrainz_status(con), "checked": bool(user)}

    @app.delete("/api/settings/listenbrainz-token", dependencies=ADMIN)
    def delete_listenbrainz_token(con=Depends(db)):
        set_setting(con, "listenbrainz_token", None)
        set_setting(con, "listenbrainz_user", None)
        return _listenbrainz_status(con)

    def os_client(con: sqlite3.Connection, key: str | None = None) -> opensubtitles.Client:
        """The OpenSubtitles API with this server's key, or `key` (409 when there's none). Tests set the transport."""
        try:
            return opensubtitles.Client(key or opensubtitles.api_key(con), transport=app.state.opensubtitles_transport)
        except opensubtitles.NotSetUp as e:
            raise HTTPException(409, str(e)) from None

    def os_error(e: opensubtitles.OpenSubtitlesError) -> HTTPException:
        code = 429 if isinstance(e, opensubtitles.QuotaReached) else 409 if isinstance(
            e, (opensubtitles.LoginRefused, opensubtitles.NotSetUp, opensubtitles.InvalidKey)) else 502
        if code == 502:
            log.warning("OpenSubtitles: %s", e)
        return HTTPException(code, str(e))

    @app.put("/api/settings/opensubtitles-key", dependencies=ADMIN)
    def put_opensubtitles_key(body: KeyIn, con=Depends(db)):
        """This server's OpenSubtitles API key, like the TMDB key: checked with OpenSubtitles first (a key they
        refuse isn't kept: 400), never sent back (only its last 4 characters)."""
        key = body.key.strip()
        if not opensubtitles.valid_key_format(key):
            raise HTTPException(400, "That doesn't look like an OpenSubtitles API key (letters and digits, no spaces).")
        with os_client(con, key) as c:
            try:
                return opensubtitles.save_key(con, c)
            except opensubtitles.InvalidKey as e:
                raise HTTPException(400, str(e)) from None

    @app.delete("/api/settings/opensubtitles-key", dependencies=ADMIN)
    def delete_opensubtitles_key(con=Depends(db)):
        return opensubtitles.remove_key(con)

    @app.post("/api/settings/opensubtitles-key/test", dependencies=ADMIN)
    def test_opensubtitles_key(con=Depends(db)):
        """Check the saved key with OpenSubtitles again."""
        with os_client(con) as c:
            try:
                c.check()
            except opensubtitles.OpenSubtitlesError as e:
                return {"ok": False, "message": str(e)}
        return {"ok": True, "message": "OpenSubtitles accepted the key."}

    @app.put("/api/settings/opensubtitles", dependencies=ADMIN)
    def put_opensubtitles(body: OpenSubtitlesAccountIn, con=Depends(db)):
        """The OpenSubtitles account this server downloads subtitles with (checked by signing in; a refused one
        isn't kept). Without one, OpenSubtitles allows 5 downloads a day per IP address."""
        with os_client(con) as c:
            try:
                return opensubtitles.save_account(con, c, body.username.strip(), body.password)
            except opensubtitles.LoginRefused as e:
                raise HTTPException(400, str(e)) from None
            except opensubtitles.OpenSubtitlesError as e:
                raise os_error(e) from None

    @app.get("/api/settings/opensubtitles-save", dependencies=ADMIN)
    def get_opensubtitles_save(con=Depends(db)):
        """Whether the OS lets "Download locally" save subtitles in each TV/movie library folder (checked without
        writing), and on a Linux service the command that allows it."""
        return opensubtitles.save_check(con)

    @app.delete("/api/settings/opensubtitles", dependencies=ADMIN)
    def delete_opensubtitles(con=Depends(db)):
        """Stop using the OpenSubtitles account (downloads go back to 5 a day per IP)."""
        try:
            c = os_client(con)
        except HTTPException:
            c = None
        try:
            opensubtitles.forget_account(con, c)
        finally:
            if c:
                c.close()
        return opensubtitles.status(con)

    @app.put("/api/settings/server-name", dependencies=ADMIN)
    def put_server_name(body: ServerNameIn, con=Depends(db)):
        """What this server is called where apps list servers (the TV's server list, other browsers' sidebars).
        An empty name goes back to the default."""
        set_setting(con, "server_name", " ".join(body.name.split()) or None)
        return server_name(con)

    @app.put("/api/settings/transcoding", dependencies=ADMIN)
    def put_transcoding(body: TranscodingIn, con=Depends(db)):
        """How many videos may be converted at once (0 = automatic: 4 on a GPU encoder, 2 on the CPU)."""
        set_setting(con, "max_transcodes", str(body.max_transcodes))
        return {"max_transcodes": body.max_transcodes, "limit": transcode_limit()}

    @app.put("/api/settings/watch", dependencies=ADMIN)
    def put_watch_settings(body: WatchSettingsIn, con=Depends(db)):
        """When a title counts as watched (% of its length) and as started (seconds in), for everyone."""
        set_setting(con, "watched_percent", str(body.watched_percent))
        set_setting(con, "resume_after", str(body.resume_after))
        return watch.thresholds(con)

    def _encoders() -> dict:
        auto = None
        if not stream.encoder_forced():  # what "Automatic" means here: the best working one
            auto = next(iter(stream.available_encoders()), None)
        return {
            "choice": stream.preferred(), "active": stream.video_encoder(), "automatic": auto,
            "forced": stream.encoder_forced(),
            "options": [{"id": e, "name": stream.ENCODER_NAMES[e], "hardware": e in stream.HARDWARE}
                        for e in stream.available_encoders()],
        }

    @app.get("/api/settings/encoders", dependencies=ADMIN)
    def get_encoders():
        """Which H.264 encoders work on this machine (each test-encoded once), and which one conversions use."""
        return _encoders()

    @app.put("/api/settings/encoder", dependencies=ADMIN)
    def put_encoder(body: EncoderIn, con=Depends(db)):
        """Convert on the CPU or a GPU (None = automatic: the best one that works). New conversions use it."""
        if body.encoder is not None and body.encoder not in stream.available_encoders():
            raise HTTPException(400, f"{body.encoder} doesn't work on this server.")
        set_setting(con, "video_encoder", body.encoder)
        stream.set_preferred(body.encoder)
        return _encoders()

    @app.put("/api/settings/music-lookup", dependencies=ADMIN)
    def put_music_lookup(body: ToggleIn, con=Depends(db)):
        """Turn online music identification (MusicBrainz, Cover Art Archive, Wikipedia) on or off."""
        set_setting(con, "music_lookup", "1" if body.enabled else "0")
        return {"music_lookup": body.enabled}

    @app.put("/api/settings/autofill", dependencies=ADMIN)
    def put_autofill(body: ToggleIn, con=Depends(db)):
        """Auto fill on or off: files the naming rules can't place are placed by a best guess (or not). Takes effect
        at once; a scan of each TV/Movies library follows so newly placed titles are matched on TMDB."""
        set_setting(con, "autofill", "1" if body.enabled else "0")
        with Tx(con):
            identify.replace_unplaced(con)
        if body.enabled:
            for r in con.execute("SELECT id FROM libraries WHERE type IN ('show', 'movie')").fetchall():
                scheduler.request(r["id"], "autofill")
        return {"autofill": body.enabled}

    @app.put("/api/settings/music-output", dependencies=ADMIN)
    def put_music_output(body: MusicOutputIn, con=Depends(db)):
        """What music browsers can't play (ALAC, AIFF, WMA, APE, DSD...) is converted to: AAC 256k or lossless FLAC."""
        set_setting(con, "music_output", body.output)
        return {"music_output": body.output}

    @app.put("/api/settings/tmdb-key", dependencies=ADMIN)
    def put_key(body: KeyIn, con=Depends(db)):
        """Checked with TMDB before saving. A rejected key is not saved; the full key is never returned."""
        try:
            t = Tmdb(body.key)
        except InvalidKey as e:
            raise HTTPException(400, str(e)) from None
        verified = None
        try:
            t.check()
            verified = str(int(time.time()))
        except InvalidKey as e:
            raise HTTPException(400, str(e)) from None
        except TmdbError as e:
            log.warning("saving TMDB key unverified: %s", e)
        finally:
            t.close()
        set_setting(con, "tmdb_key", body.key.strip())
        set_setting(con, "tmdb_verified_at", verified)
        # titles scanned before the key existed get their posters now, not at the next scheduled scan
        for r in con.execute("SELECT id FROM libraries WHERE type IN ('show', 'movie')").fetchall():
            scheduler.request(r["id"], "tmdb-key", retry_unmatched=True)
        return _tmdb_status(con)

    @app.delete("/api/settings/tmdb-key", dependencies=ADMIN)
    def delete_key(con=Depends(db)):
        set_setting(con, "tmdb_key", None)
        set_setting(con, "tmdb_verified_at", None)
        return _tmdb_status(con)

    @app.post("/api/settings/tmdb-key/test", dependencies=ADMIN)
    def test_key(con=Depends(db)):
        """Check the saved key with TMDB right now."""
        key = get_setting(con, "tmdb_key")
        if not key:
            raise HTTPException(409, "no TMDB key configured")
        try:
            t = Tmdb(key)
            t.check()
            t.close()
        except InvalidKey as e:
            return {"ok": False, "message": str(e)}
        except TmdbError as e:
            return {"ok": False, "message": f"couldn't reach TMDB: {e}"}
        set_setting(con, "tmdb_verified_at", str(int(time.time())))
        return {"ok": True, "message": "Key works."}

    @app.get("/api/fs/browse", dependencies=ADMIN)
    def fs_browse(path: str | None = None):
        """List folders on the server, for picking library folders. Names only; nothing is changed."""
        try:
            return fsbrowse.browse(path)
        except fsbrowse.BrowseError as e:
            raise HTTPException(400, str(e)) from None

    # -- libraries
    @app.get("/api/libraries")
    def list_libraries(con=Depends(db)):
        return [library.describe(con, r) for r in library.listed(con)]

    @app.put("/api/libraries/order", dependencies=ADMIN)
    def order_libraries(body: OrderIn, con=Depends(db)):
        """The order libraries are listed in (sidebar, Home, Settings): ids first to last."""
        library.reorder(con, body.ids)
        return [r["id"] for r in library.listed(con)]

    @app.post("/api/libraries", status_code=201, dependencies=ADMIN)
    def create_library(body: LibraryIn, con=Depends(db)):
        lib_id = library.create(con, paths.root, body.name, body.type, body.paths, body.scan_interval_hours)
        scheduler.request(lib_id, "manual")
        return library.describe(con, library.get(con, lib_id))

    @app.get("/api/libraries/{lib_id}")
    def get_library(lib_id: int, con=Depends(db)):
        return library.describe(con, library.get(con, lib_id))

    @app.patch("/api/libraries/{lib_id}", dependencies=ADMIN)
    def patch_library(lib_id: int, body: LibraryPatch, con=Depends(db)):
        library.update(con, paths.root, lib_id, **body.model_dump())
        if body.add_paths or body.remove_paths:
            scheduler.request(lib_id, "manual")  # index the new folder (or drop the removed one's items) now
        return library.describe(con, library.get(con, lib_id))

    @app.delete("/api/libraries/{lib_id}", status_code=204, dependencies=ADMIN)
    def delete_library(lib_id: int, con=Depends(db)):
        """Removes BAMS's records only. Media files are never touched."""
        library.delete(con, lib_id)

    @app.post("/api/libraries/{lib_id}/scan", status_code=202, dependencies=ADMIN)
    def scan_library(lib_id: int, rematch: bool = False, con=Depends(db)):
        library.get(con, lib_id)
        accepted = scheduler.request(lib_id, "manual", retry_unmatched=rematch)  # False: already queued/running
        return {"accepted": accepted, **scheduler.status()}

    @app.get("/api/scans", dependencies=ADMIN)
    def list_scans(library_id: int | None = None, limit: int = Query(20, le=200), con=Depends(db)):
        q = "SELECT * FROM scans" + (" WHERE library_id=?" if library_id else "") + " ORDER BY id DESC LIMIT ?"
        rows = con.execute(q, ((library_id,) if library_id else ()) + (limit,)).fetchall()
        return {"current": scheduler.status(),
                "history": [{**dict(r), "stats": jload(r["stats"])} for r in rows]}

    # -- items
    _SORTS = {"title": "COALESCE(sort_title, title) COLLATE NOCASE", "year": "year DESC, title COLLATE NOCASE",
              "added": "added_at DESC", "rating": "rating DESC",
              # newest first, a show counting from its newest episode (new episodes bring it back up)
              "recent": """COALESCE((SELECT MAX(e.added_at) FROM items s JOIN items e ON e.parent_id = s.id
                                     WHERE s.parent_id = items.id AND items.kind = 'show'), added_at) DESC""",
              "random": "RANDOM()",
              "artist": "parent_title COLLATE NOCASE, year IS NULL, year, title COLLATE NOCASE"}
    _LIB_KINDS = {"show": ("show",), "movie": ("movie",), "music": MUSIC_KINDS}

    @app.get("/api/libraries/{lib_id}/items")
    def library_items(lib_id: int, sort: str = "title", kind: str | None = None, match_status: str | None = None,
                      q: str | None = None, genre: str | None = None, limit: int | None = Query(None, ge=1), offset: int = 0,
                      duplicates_only: bool = Query(False, alias="duplicates"), con=Depends(db), me=Depends(current_user)):
        """Top-level items of a library: shows, movies, or (music, `kind=artist|album|track`) artists by default.
        `genre`: a music library's artists with a track in that genre. Without `limit`, every one: the web Library page
        asks without one, and a default of 500 cut a big Movies library off partway through the alphabet.
        `duplicates=true` (admins): only titles in Settings → Possible duplicates."""
        lib = library.get(con, lib_id)
        allowed = _LIB_KINDS[lib["type"]]
        if kind is not None and kind not in allowed:
            raise HTTPException(400, f"a {lib['type']} library has no {kind!r} items")
        where, args = ["library_id=?", "kind=?"], [lib_id, kind or allowed[0]]
        if match_status:  # one, or several ("pending,unmatched": the Unidentified filter)
            statuses = [x for x in match_status.split(",") if x]
            where.append(f"match_status IN ({','.join('?' * len(statuses))})")
            args += statuses
        if q:
            where.append("title LIKE ?")
            args.append(f"%{q}%")
        if duplicates_only:  # admins' Duplicates filter: this library's titles in Settings → Possible duplicates
            if not me["is_admin"]:
                raise HTTPException(403, "admins only")
            ids = sorted(duplicates.title_ids(con))
            where.append(f"id IN ({','.join('?' * len(ids)) or 'NULL'})")
            args += ids
        if genre:
            if args[1] != "artist":
                raise HTTPException(400, "only artists can be listed by genre")
            where.append(music.GENRE_ARTISTS)
            args += [lib_id, genre]
        rows = con.execute(f"{ITEM_SELECT} WHERE {' AND '.join(where)} ORDER BY {_SORTS.get(sort, _SORTS['title'])} "
                           "LIMIT ? OFFSET ?", (*args, -1 if limit is None else limit, offset)).fetchall()
        return watch.annotate(con, me["id"], [item_summary(r) for r in rows])

    @app.get("/api/libraries/{lib_id}/genres")
    def library_genres(lib_id: int, con=Depends(db)):
        """A music library's genres `[{name, count}]` by name; count = artists in it (Music: the Genres tab)."""
        lib = library.get(con, lib_id)
        if lib["type"] != "music":
            raise HTTPException(400, f"a {lib['type']} library has no music genres")
        return music.library_genres(con, lib_id)

    @app.get("/api/items")
    def all_items(kind: str = Query("show,movie", pattern="^(show|movie|artist|album|track)(,(show|movie|artist|album|track))*$"),
                  sort: str = "added", q: str | None = None, genre: str | None = None,
                  min_rating: float | None = None, limit: int = Query(100, le=5000), con=Depends(db),
                  me=Depends(current_user)):
        """Shows/movies (default) or artists/albums/tracks across every library (Home rows, search)."""
        kinds = kind.split(",")
        where, args = [f"kind IN ({','.join('?' * len(kinds))})"], list(kinds)
        if q:
            where.append("(title LIKE ? OR parsed_title LIKE ?)")
            args += [f"%{q}%", f"%{q}%"]
        if genre:
            where.append("genres LIKE ?")
            args.append(f'%"{genre}"%')
        if min_rating is not None:
            where.append("rating >= ?")
            args.append(min_rating)
        rows = con.execute(f"{ITEM_SELECT} WHERE {' AND '.join(where)} ORDER BY {_SORTS.get(sort, _SORTS['added'])} LIMIT ?",
                           (*args, limit)).fetchall()
        return watch.annotate(con, me["id"], [item_summary(r) for r in rows])

    # -- holidays (holidays.py): the next and the last holiday, and the movies/episodes about each

    def _holiday_pick(which: str) -> tuple[holidays.Holiday, str | None]:
        if which in ("next", "recent"):
            (nh, nd), (rh, rd) = holidays.next_and_recent(holidays.today())
            return (nh, nd.isoformat()) if which == "next" else (rh, rd.isoformat())
        if which in holidays.BY_ID:
            return holidays.BY_ID[which], None
        raise HTTPException(404, "no such holiday")

    @app.get("/api/holidays")
    def get_holidays(con=Depends(db)):
        """The next holiday (today counts) and the last one before today, each with how many movies/episodes are
        about it; and every holiday BAMS knows (`all`)."""
        t = holidays.titles(con)
        out = {}
        for which in ("next", "recent"):
            h, date = _holiday_pick(which)
            out[which] = {"id": h.id, "name": h.name, "date": date, "count": len(t[h.id])}
        out["all"] = [{"id": h.id, "name": h.name} for h in holidays.HOLIDAYS]
        return out

    def _with_show(con: sqlite3.Connection, rows: list[sqlite3.Row]) -> list[dict]:
        """Item summaries; episodes carry their show's title and art (`show`) and their season (`season_id`), as
        watch list entries do (apps show them the same way)."""
        shows: dict[int, dict] = {}
        out = []
        for r in rows:
            d = item_summary(r)
            if r["kind"] == "episode":
                show_id = con.execute("SELECT parent_id FROM items WHERE id=?", (r["parent_id"],)).fetchone()[0]
                if show_id not in shows:
                    s = con.execute("SELECT id, title, poster, backdrop FROM items WHERE id=?", (show_id,)).fetchone()
                    shows[show_id] = {"id": s["id"], "title": s["title"], "poster": _img(s["poster"]),
                                      "backdrop": _img(s["backdrop"])}
                d["show"] = shows[show_id]
                d["season_id"] = r["parent_id"]
            out.append(d)
        return out

    @app.get("/api/holidays/{which}/items")
    def holiday_items(which: str, library: int | None = None, sort: str = Query("title", pattern="^(title|random)$"),
                      limit: int | None = Query(None, ge=1), con=Depends(db), me=Depends(current_user)):
        """The movies and episodes about a holiday (`which`: next, recent or a holiday id), every library or one;
        by title (episodes under their show, in order) or at random (Home). Without `limit`, every one (the holiday
        page and the Library filter ask without one; a default of 500 cut them off)."""
        h, _ = _holiday_pick(which)
        ids = holidays.titles(con)[h.id]
        if not ids:
            return []
        where, args = ["id IN (SELECT value FROM json_each(?))"], [jdump(sorted(ids))]
        if library is not None:
            where.append("library_id=?")
            args.append(library)
        order = "RANDOM()" if sort == "random" else (
            "COALESCE((SELECT sh.title FROM items se JOIN items sh ON sh.id=se.parent_id WHERE se.id=items.parent_id), "
            "title) COLLATE NOCASE, season_number, episode_number, title COLLATE NOCASE")
        rows = con.execute(f"{ITEM_SELECT} WHERE {' AND '.join(where)} ORDER BY {order} LIMIT ?", (*args, -1 if limit is None else limit)).fetchall()
        return watch.annotate(con, me["id"], _with_show(con, rows))

    @app.get("/api/holidays/{which}/random")
    def holiday_random(which: str, kind: str = Query("episode", pattern="^(episode|movie)$"),
                       limit: int = Query(1000, ge=1, le=1000), con=Depends(db)):
        """Shuffle (a holiday's "See all", Episodes): every episode (or movie) about it, in random order, as a video
        queue. Specials count here: holiday episodes are often there."""
        h, _ = _holiday_pick(which)
        ids = holidays.titles(con)[h.id]
        items = _random_videos(con, "v.id IN (SELECT value FROM json_each(?)) AND v.kind=?",
                               (jdump(sorted(ids)), kind), limit, specials=True) if ids else []
        return {"type": "video", "items": items}

    # -- Music Home (owner 2026-11-18): a music library's first tab on web, phone and TV
    MUSIC_HOME_RECENT = 20      # albums in Recently Added
    MUSIC_HOME_HOLIDAY_DAYS = 45  # holidays this close get a section of their songs

    def _music_lib(con, lib_id: int) -> dict:
        lib = library.get(con, lib_id)
        if lib["type"] != "music":
            raise HTTPException(400, "not a music library")
        return lib

    def _this_week() -> tuple[dt.date, dt.date, list[str]]:
        """This calendar week (Sunday to Saturday) and its days as 'MM-DD' (29 February counts on 28 February's week
        in other years)."""
        today = holidays.today()
        start = today - dt.timedelta(days=(today.weekday() + 1) % 7)
        days = [start + dt.timedelta(days=i) for i in range(7)]
        md = [d.strftime("%m-%d") for d in days]
        if "02-28" in md and not any(d.month == 2 and d.day == 29 for d in days):
            md.append("02-29")
        return start, days[-1], md

    def _home_albums(con, lib_id: int, section: str) -> list[sqlite3.Row]:
        if section == "recent":
            return con.execute(f"""{ITEM_SELECT} WHERE library_id=? AND kind='album'
                                   ORDER BY added_at DESC, id DESC LIMIT ?""", (lib_id, MUSIC_HOME_RECENT)).fetchall()
        _, _, md = _this_week()
        return con.execute(f"""{ITEM_SELECT} WHERE library_id=? AND kind='album' AND air_date IS NOT NULL
                               AND substr(air_date, 6, 5) IN ({','.join('?' * len(md))})
                               ORDER BY substr(air_date, 6, 5), air_date DESC, title COLLATE NOCASE""",
                           (lib_id, *md)).fetchall()

    def _holiday_tracks(con, lib_id: int, holiday_id: str) -> list[int]:
        ids = holidays.songs(con).get(holiday_id) or set()
        if not ids:
            return []
        return [r[0] for r in con.execute("""
            SELECT t.id FROM items t JOIN items al ON al.id=t.parent_id JOIN items ar ON ar.id=al.parent_id
            WHERE t.library_id=? AND t.id IN (SELECT value FROM json_each(?))
            ORDER BY ar.title COLLATE NOCASE, al.year, al.title COLLATE NOCASE, t.disc_number, t.track_number""",
                                            (lib_id, jdump(sorted(ids))))]

    @app.get("/api/libraries/{lib_id}/music-home")
    def music_home(lib_id: int, con=Depends(db), me=Depends(current_user)):
        """A music library's Home tab: the latest albums added (`recent`), albums first released this calendar week
        in any year (`week`), and each holiday of the next weeks with its songs (`holidays`, a play queue each; only
        holidays with songs here)."""
        _music_lib(con, lib_id)
        start, end, _ = _this_week()
        out_holidays = []
        for h, date in holidays.upcoming(holidays.today(), MUSIC_HOME_HOLIDAY_DAYS):
            tracks = [t for t in _queue(con, _holiday_tracks(con, lib_id, h.id)) if t["available"]]
            if tracks:
                out_holidays.append({"id": h.id, "name": h.name, "date": date, "tracks": tracks})
        return {
            "recent": watch.annotate(con, me["id"], [item_summary(r) for r in _home_albums(con, lib_id, "recent")]),
            "week": {"start": start, "end": end,
                     "albums": watch.annotate(con, me["id"], [item_summary(r) for r in _home_albums(con, lib_id, "week")])},
            "holidays": out_holidays,
        }

    @app.get("/api/libraries/{lib_id}/music-home/{section}/random")
    def music_home_random(lib_id: int, section: str, limit: int = Query(1000, ge=1, le=5000), con=Depends(db)):
        """Shuffle a Music Home section: every song of its albums (`recent`, `week`) or a holiday's songs (its id),
        in random order."""
        _music_lib(con, lib_id)
        if section in ("recent", "week"):
            albums = [r["id"] for r in _home_albums(con, lib_id, section)]
            ids = [t for a in albums for t in user_playlists.track_ids(con, a)]
        elif section in holidays.BY_ID:
            ids = _holiday_tracks(con, lib_id, section)
        else:
            raise HTTPException(404, "no such section")
        ids = list(dict.fromkeys(ids))
        random.shuffle(ids)
        return {"type": "music", "tracks": [t for t in _queue(con, ids[:limit]) if t["available"]]}

    @app.get("/api/items/{item_id}/holidays", dependencies=ADMIN)
    def item_holidays(item_id: int, con=Depends(db)):
        """Admins: every holiday, whether this movie/episode is in it, and whether that was set by hand."""
        if not con.execute("SELECT 1 FROM items WHERE id=? AND kind IN ('movie','episode')", (item_id,)).fetchone():
            raise HTTPException(404, "Only movies and episodes belong to holidays.")
        return holidays.of_item(con, item_id)

    @app.put("/api/items/{item_id}/holidays/{holiday}", dependencies=ADMIN)
    def tag_holiday(item_id: int, holiday: str, body: HolidayTagIn, con=Depends(db)):
        """Admins: put a movie/episode in a holiday, keep it out, or go back to automatic."""
        if holiday not in holidays.BY_ID:
            raise HTTPException(404, "no such holiday")
        if not con.execute("SELECT 1 FROM items WHERE id=? AND kind IN ('movie','episode')", (item_id,)).fetchone():
            raise HTTPException(404, "Only movies and episodes belong to holidays.")
        with Tx(con):
            holidays.set_tag(con, item_id, holiday, body.tagged)
        return holidays.of_item(con, item_id)

    @app.get("/api/genres")
    def all_genres(con=Depends(db)):
        """Every genre of the shows/movies in any library, most titles first (Home's genre rows)."""
        n: dict[str, int] = {}
        for r in con.execute("SELECT genres FROM items WHERE kind IN ('show','movie') AND genres IS NOT NULL"):
            for g in jload(r["genres"]) or []:
                n[g] = n.get(g, 0) + 1
        return [{"name": g, "count": c} for g, c in sorted(n.items(), key=lambda x: (-x[1], x[0].lower()))]

    @app.get("/api/items/{item_id}")
    def get_item(item_id: int, con=Depends(db), me=Depends(current_user)):
        r = con.execute(f"{ITEM_SELECT} WHERE id=?", (item_id,)).fetchone()
        if not r:
            raise HTTPException(404, "no such item")
        d = item_detail(r)
        # the show / season this belongs to, top-down, so an episode page can show "Show · Season 2"
        d["ancestors"], p = [], r["parent_id"]
        while p:
            a = con.execute(f"{ITEM_SELECT} WHERE id=?", (p,)).fetchone()
            d["ancestors"].insert(0, item_summary(a))
            p = a["parent_id"]
        order = {"show": "season_number", "artist": "year IS NULL, year, title COLLATE NOCASE",
                 "album": "COALESCE(disc_number, 1), track_number IS NULL, track_number, title COLLATE NOCASE",
                 }.get(r["kind"], "episode_number IS NULL, episode_number, title COLLATE NOCASE")  # unnumbered last
        d["children"] = [item_summary(c) for c in con.execute(
            f"{ITEM_SELECT} WHERE parent_id=? ORDER BY {order}", (item_id,))]
        if r["kind"] == "season":  # where each episode's file is (the show page's episode list)
            where: dict[int, list[dict]] = {}
            for f in con.execute("""SELECT fi.item_id, f.rel_path, f.available FROM files f
                                    JOIN file_items fi ON fi.file_id=f.id JOIN items e ON e.id=fi.item_id
                                    WHERE e.parent_id=? ORDER BY f.rel_path""", (item_id,)):
                where.setdefault(f["item_id"], []).append({"path": f["rel_path"], "available": bool(f["available"])})
            for c in d["children"]:
                c["file_paths"] = where.get(c["id"], [])
        playable = r["kind"] in watch.PLAYABLE
        mo = music_output(con) if r["kind"] in MUSIC_KINDS else "aac"
        files_sql = """SELECT f.*, lr.path AS root FROM files f JOIN file_items fi ON fi.file_id=f.id
                       JOIN library_roots lr ON lr.id=f.root_id WHERE fi.item_id=? ORDER BY f.rel_path"""
        rows = con.execute(files_sql, (item_id,)).fetchall()
        if playable and _probe_now(con, rows):
            rows = con.execute(files_sql, (item_id,)).fetchall()
        d["files"] = [file_info(f, with_subtitles=playable, music_out=mo) for f in rows]
        if playable:
            for f in d["files"]:
                f["subtitles"] = opensubtitles.listing(con, f["id"], f["subtitles"])  # + downloaded, without copies
            d["opensubtitles"] = opensubtitles.api_key(con) is not None  # the player offers "Check OpenSubtitles"
        if r["kind"] == "movie" and len(rows) > 1:  # several files: what each one's name says, which can be split out
            split = duplicates.split_readings(con, item_id)
            for f, row in zip(d["files"], rows):
                f["name"] = duplicates.name_of(jload(row["parse"]))
                f["split_ok"] = f["id"] in split
                if f["id"] in split:  # the title it would get: its own name, or its folder's
                    f["split_name"] = duplicates.name_of(split[f["id"]].to_dict())
        if r["kind"] == "show":  # episodes found under several show names (folded together): admins can split one out
            d["show_names"] = duplicates.show_names(con, item_id)
        if r["kind"] in ("movie", "show"):  # files the last scan didn't find (admins can remove them on the page)
            d["missing_files"] = len(item_graph.missing_files(con, item_id))
        watch.annotate(con, me["id"], [d, *d["children"], *d["ancestors"]])
        if r["kind"] == "episode":
            d["next_id"] = watch.next_episode(con, item_id)
        return d

    # -- watch state (per user)
    def _playable(con, item_id: int) -> None:
        r = con.execute("SELECT kind FROM items WHERE id=?", (item_id,)).fetchone()
        if not r or r["kind"] not in watch.PLAYABLE:
            raise HTTPException(404, "no such movie/episode")

    @app.put("/api/items/{item_id}/progress")
    def put_progress(item_id: int, body: ProgressIn, con=Depends(db), me=Depends(current_user)):
        """The player's position in a movie/episode (sent every few seconds while playing). Past 90% it counts
        as watched."""
        _playable(con, item_id)
        return watch.record_progress(con, me["id"], item_id, body.position, body.duration)

    @app.put("/api/items/{item_id}/watched")
    def put_watched(item_id: int, body: WatchedIn, con=Depends(db), me=Depends(current_user)):
        """Mark a movie/episode, or every episode of a season or show, watched or not."""
        n = watch.set_watched(con, me["id"], item_id, body.watched)
        if not n:
            raise HTTPException(404, "nothing to mark: not a movie, episode, season or show")
        return {"items": n, "watched": body.watched}

    @app.get("/api/continue")
    def continue_watching(limit: int = Query(20, le=100), con=Depends(db), me=Depends(current_user)):
        """Continue Watching: titles stopped part-way ("resume"), and the next episode of shows whose last
        watched episode was finished ("next"). Episodes carry their show's title and art."""
        picks = watch.continue_watching(con, me["id"], limit)
        out = []
        for item_id, why, at in picks:
            r = con.execute(f"{ITEM_SELECT} WHERE id=?", (item_id,)).fetchone()
            if not r:
                continue
            d = item_summary(r)
            d["reason"] = why
            d["last_watched_at"] = at  # when, for apps that merge several servers' rows (web/src/everywhere.ts)
            if r["kind"] == "episode":
                show = con.execute("""SELECT sh.id, sh.title, sh.poster, sh.backdrop FROM items s
                                      JOIN items sh ON sh.id=s.parent_id WHERE s.id=?""", (r["parent_id"],)).fetchone()
                d["show"] = {"id": show["id"], "title": show["title"], "poster": _img(show["poster"]),
                             "backdrop": _img(show["backdrop"])}
                d["season_id"] = r["parent_id"]  # the card's episode line opens that season
            out.append(d)
        return watch.annotate(con, me["id"], out)

    @app.delete("/api/continue/{item_id}")
    def hide_continue(item_id: int, con=Depends(db), me=Depends(current_user)):
        """Take a card out of Continue Watching: the movie, or the episode's whole show. It comes back once it's
        watched again."""
        if not watch.hide_continue(con, me["id"], item_id):
            raise HTTPException(404, "not a movie, episode, season or show")
        return {"hidden": True}

    # -- the watch list (per user; apps that show several servers put every server's list together)
    @app.get("/api/watchlist")
    def get_watchlist(limit: int = Query(500, ge=1, le=5000), con=Depends(db), me=Depends(current_user)):
        """The signed-in user's watch list, most recently added first: movies, shows, seasons and episodes, each
        with `listed_at` (when it was added: apps merge several servers' lists by it). Seasons and episodes carry
        their show's title and art (`show`), episodes their season (`season_id`)."""
        shows: dict[int, dict] = {}

        def show_of(show_id: int) -> dict:
            if show_id not in shows:
                s = con.execute("SELECT id, title, poster, backdrop FROM items WHERE id=?", (show_id,)).fetchone()
                shows[show_id] = {"id": s["id"], "title": s["title"], "poster": _img(s["poster"]),
                                  "backdrop": _img(s["backdrop"])}
            return shows[show_id]

        out = []
        for item_id, at in watch.watch_list(con, me["id"], limit):
            r = con.execute(f"{ITEM_SELECT} WHERE id=?", (item_id,)).fetchone()
            if not r:
                continue
            d = item_summary(r)
            d["listed_at"] = at
            if r["kind"] == "season":
                d["show"] = show_of(r["parent_id"])
            elif r["kind"] == "episode":
                d["show"] = show_of(con.execute("SELECT parent_id FROM items WHERE id=?", (r["parent_id"],)).fetchone()[0])
                d["season_id"] = r["parent_id"]
            out.append(d)
        return watch.annotate(con, me["id"], out)

    @app.put("/api/watchlist/{item_id}")
    def add_to_watchlist(item_id: int, con=Depends(db), me=Depends(current_user)):
        """Put a movie, show, season or episode on your watch list (already there: nothing changes)."""
        at = watch.add_to_list(con, me["id"], item_id)
        if at is None:
            raise HTTPException(404, "Only movies, shows, seasons and episodes can go on a watch list.")
        return {"watchlist": True, "listed_at": at}

    @app.delete("/api/watchlist/{item_id}")
    def remove_from_watchlist(item_id: int, con=Depends(db), me=Depends(current_user)):
        """Take an item off your watch list (not on it: nothing changes)."""
        return {"watchlist": False, "removed": watch.remove_from_list(con, me["id"], item_id)}

    @app.get("/api/items/{item_id}/tracks")
    def item_tracks(item_id: int, con=Depends(db)):
        """Every playable track of an artist, album or track, in play order: what a music queue needs."""
        try:
            return _queue(con, user_playlists.track_ids(con, item_id))
        except user_playlists.PlaylistError:
            raise HTTPException(404, "no such artist/album/track") from None

    @app.get("/api/items/{item_id}/top-tracks")
    def artist_top_tracks(item_id: int, limit: int = Query(10, ge=1, le=1000), con=Depends(db)):
        """The artist's songs in this library, most listened to worldwide first (ListenBrainz), as a play queue with
        `listens`; `total` = how many there are beyond `limit` too. Asks ListenBrainz when its ranking is missing or old
        (never when the owner turned music lookups off), outside any transaction; if that fails, what's kept stands."""
        r = con.execute("SELECT kind, mbid FROM items WHERE id=?", (item_id,)).fetchone()
        if not r or r["kind"] != "artist":
            raise HTTPException(404, "no such artist")
        token = get_setting(con, "listenbrainz_token")
        refused = None  # "missing" / "refused": ListenBrainz wants a token (Settings -> Music)
        if r["mbid"] and music_lookup_enabled(con) and music.popular_stale(con, item_id):
            try:
                with MusicBrainz() as mb:
                    recordings = mb.top_recordings(r["mbid"], token)
            except ListenBrainzRefused:
                recordings, refused = None, "refused" if token else "missing"
            if recordings is not None:
                music.store_popular(con, item_id, recordings)
        listens, total = music.top_tracks(con, item_id, limit)
        return {"tracks": [{**t, "listens": listens[t["id"]]} for t in _queue(con, list(listens))], "total": total,
                "token": refused}

    @app.get("/api/items/{item_id}/singles")
    def artist_singles(item_id: int, con=Depends(db)):
        """The songs of an artist's singles (music.single_sql) as a play queue, oldest single first; each carries its
        single's `year`."""
        r = con.execute("SELECT kind FROM items WHERE id=?", (item_id,)).fetchone()
        if not r or r["kind"] != "artist":
            raise HTTPException(404, "no such artist")
        singles = music.single_ids(con, item_id)
        year = {a["id"]: a["year"] for a in con.execute(
            f"SELECT id, year FROM items WHERE id IN ({','.join('?' * len(singles))})", singles)} if singles else {}
        ids = [t for a in singles for t in user_playlists.track_ids(con, a)]
        return [{**t, "year": year.get(t["album_id"])} for t in _queue(con, ids)]

    def _queue(con, ids: list[int]) -> list[dict]:
        """Tracks as a play queue, in the order of `ids` (a playlist may repeat one). A track with several files
        (merged copies of one album) plays the best: available, then playable as-is, then the biggest (lossless).
        CUE tracks carry `start`/`end`: the stretch of their file to play (seconds; end None = to its end)."""
        out_fmt = music_output(con)
        best: dict[int, tuple] = {}
        uniq = list(dict.fromkeys(ids))
        for i in range(0, len(uniq), 500):
            chunk = uniq[i:i + 500]
            for t in con.execute(f"""
                    SELECT t.id, t.title, t.artist, t.track_number, t.disc_number, t.duration,
                           al.id album_id, al.title album, al.poster, ar.id artist_id, ar.title album_artist,
                           f.id file_id, f.rel_path, f.probe, f.size, f.available, fi.cue_start, fi.cue_end
                    FROM items t JOIN items al ON al.id=t.parent_id JOIN items ar ON ar.id=al.parent_id
                    JOIN file_items fi ON fi.item_id=t.id JOIN files f ON f.id=fi.file_id
                    WHERE t.kind='track' AND t.id IN ({','.join('?' * len(chunk))})""", chunk):
                pb = stream.plan_audio(jload(t["probe"]), t["rel_path"], out_fmt)
                rank = (bool(t["available"]), pb["mode"] == "file", t["size"])
                if t["id"] not in best or rank > best[t["id"]][0]:
                    best[t["id"]] = (rank, t, pb)
        out = []
        for i in ids:
            if i not in best:
                continue
            _, t, pb = best[i]
            pb = {**pb, "url": f"/api/files/{t['file_id']}/{'audio' if pb['mode'] == 'transcode' else 'stream'}"}
            span = t["cue_end"] - t["cue_start"] if t["cue_end"] is not None and t["cue_start"] is not None else None
            out.append({
                "id": t["id"], "title": t["title"], "artist": t["artist"] or t["album_artist"],
                "album": t["album"], "album_id": t["album_id"], "artist_id": t["artist_id"],
                "album_artist": t["album_artist"], "poster": _img(t["poster"]),
                "track_number": t["track_number"], "disc_number": t["disc_number"],
                "duration": t["duration"] or span or pb["duration"], "file_id": t["file_id"],
                "start": t["cue_start"], "end": t["cue_end"],
                "available": bool(t["available"]), "playback": pb,
            })
        return out

    # -- Play Random: a random selection of a library, show or artist (web: random.tsx)
    _HAS_FILE = """EXISTS (SELECT 1 FROM file_items fi JOIN files f ON f.id=fi.file_id
                           WHERE fi.item_id=v.id AND f.available)"""

    def _random_videos(con, where: str, args: tuple, limit: int, specials: bool = False) -> list[dict]:
        """Movies/episodes with a file to play, in random order (Specials left out unless `specials`), as a video
        play queue."""
        rows = con.execute(f"""
            SELECT v.id, v.kind, v.title, v.season_number, v.episode_number, v.runtime, v.year,
                   COALESCE(v.still, v.poster, sh.poster) AS art, sh.title AS show_title
            FROM items v LEFT JOIN items se ON se.id=v.parent_id AND v.kind='episode'
                         LEFT JOIN items sh ON sh.id=se.parent_id
            WHERE {where} AND {_HAS_FILE} AND ({int(specials)} OR v.kind='movie' OR COALESCE(v.season_number, 1) > 0)
            ORDER BY RANDOM() LIMIT ?""", (*args, limit)).fetchall()
        return [{"id": r["id"], "kind": r["kind"], "title": r["title"], "show": r["show_title"],
                 "season_number": r["season_number"], "episode_number": r["episode_number"],
                 "runtime": r["runtime"], "year": r["year"], "art": _img(r["art"])} for r in rows]

    def _random_tracks(con, where: str, args: tuple, limit: int) -> list[dict]:
        ids = [x[0] for x in con.execute(f"""
            SELECT t.id FROM items t JOIN items al ON al.id=t.parent_id JOIN items ar ON ar.id=al.parent_id
            WHERE t.kind='track' AND {where} ORDER BY RANDOM() LIMIT ?""", (*args, limit))]
        return [t for t in _queue(con, ids) if t["available"]]

    @app.get("/api/libraries/{lib_id}/random")
    def library_random(lib_id: int, limit: int = Query(100, ge=1, le=1000), con=Depends(db)):
        """A random selection from a whole library: tracks (music) or movies/episodes, in play order."""
        lib = library.get(con, lib_id)
        if lib["type"] == "music":
            return {"type": "music", "tracks": _random_tracks(con, "t.library_id=?", (lib_id,), limit)}
        kind = "movie" if lib["type"] == "movie" else "episode"
        return {"type": "video", "items": _random_videos(con, "v.library_id=? AND v.kind=?", (lib_id, kind), limit)}

    @app.get("/api/items/{item_id}/random")
    def item_random(item_id: int, limit: int = Query(100, ge=1, le=1000), con=Depends(db)):
        """A random selection of a show's episodes (or a season's), or an artist's (album's) tracks."""
        r = con.execute("SELECT kind FROM items WHERE id=?", (item_id,)).fetchone()
        if not r or r["kind"] not in ("show", "season", "artist", "album"):
            raise HTTPException(404, "no such show/season/artist/album")
        if r["kind"] == "artist":
            return {"type": "music", "tracks": _random_tracks(con, "ar.id=?", (item_id,), limit)}
        if r["kind"] == "album":
            return {"type": "music", "tracks": _random_tracks(con, "al.id=?", (item_id,), limit)}
        where = "se.parent_id=?" if r["kind"] == "show" else "se.id=?"
        return {"type": "video", "items": _random_videos(con, f"v.kind='episode' AND {where}", (item_id,), limit)}

    # -- playlists (imported from .m3u/.m3u8/.pls files in music libraries; see playlists.py)
    def _playlist_summary(con, r: sqlite3.Row) -> dict:
        covers = [_img(c[0]) for c in con.execute(
            """SELECT al.poster FROM playlist_items pi JOIN items t ON t.id=pi.item_id JOIN items al ON al.id=t.parent_id
               WHERE pi.playlist_id=? AND al.poster IS NOT NULL GROUP BY al.id ORDER BY MIN(pi.position) LIMIT 4""",
            (r["id"],))]
        n, length = con.execute("""SELECT COUNT(*), SUM(t.duration) FROM playlist_items pi JOIN items t ON t.id=pi.item_id
                                   WHERE pi.playlist_id=?""", (r["id"],)).fetchone()
        return {"id": r["id"], "library_id": r["library_id"], "name": r["name"], "path": r["rel_path"],
                "track_count": n, "duration": length, "missing": r["missing"], "covers": covers,
                "updated_at": r["updated_at"]}

    @app.get("/api/libraries/{lib_id}/playlists")
    def library_playlists(lib_id: int, con=Depends(db)):
        """A music library's playlists (imported from playlist files in its folders), by name."""
        library.get(con, lib_id)
        return [_playlist_summary(con, r) for r in con.execute(
            "SELECT * FROM playlists WHERE library_id=? ORDER BY name COLLATE NOCASE", (lib_id,))]

    @app.get("/api/playlists/{playlist_id}")
    def get_playlist(playlist_id: int, con=Depends(db)):
        """One playlist with its tracks, in its own order, ready to queue."""
        r = con.execute("SELECT * FROM playlists WHERE id=?", (playlist_id,)).fetchone()
        if not r:
            raise HTTPException(404, "no such playlist")
        ids = [x[0] for x in con.execute(
            "SELECT item_id FROM playlist_items WHERE playlist_id=? ORDER BY position", (playlist_id,))]
        return {**_playlist_summary(con, r), "library_name": library.get(con, r["library_id"])["name"],
                "tracks": _queue(con, ids)}

    # -- your own playlists (user_playlists.py): private to their account, editable
    def _user_playlist_summary(con, r: sqlite3.Row) -> dict:
        covers = [_img(c[0]) for c in con.execute(
            """SELECT al.poster FROM user_playlist_items pi JOIN items t ON t.id=pi.item_id JOIN items al ON al.id=t.parent_id
               WHERE pi.playlist_id=? AND al.poster IS NOT NULL GROUP BY al.id ORDER BY MIN(pi.position) LIMIT 4""",
            (r["id"],))]
        n, length = con.execute("""SELECT COUNT(*), SUM(t.duration) FROM user_playlist_items pi
                                   JOIN items t ON t.id=pi.item_id WHERE pi.playlist_id=?""", (r["id"],)).fetchone()
        return {"id": r["id"], "user": True, "name": r["name"], "description": r["description"],
                "track_count": n, "duration": length, "covers": covers,
                "created_at": r["created_at"], "updated_at": r["updated_at"]}

    def _own_playlist(con, me: dict, playlist_id: int) -> sqlite3.Row:
        r = user_playlists.get(con, me["id"], playlist_id)
        if not r:
            raise HTTPException(404, "no such playlist")
        return r

    def _playlist_error(f):
        try:
            return f()
        except user_playlists.PlaylistError as e:
            raise HTTPException(400, str(e)) from None

    @app.get("/api/user-playlists")
    def my_playlists(con=Depends(db), me=Depends(current_user)):
        """Your own playlists, by name (nobody else sees them)."""
        return [_user_playlist_summary(con, r) for r in user_playlists.all_of(con, me["id"])]

    @app.post("/api/user-playlists", status_code=201)
    def new_playlist(body: UserPlaylistIn, con=Depends(db), me=Depends(current_user)):
        """Make a playlist: empty, with songs/albums/artists in it, or as a copy of an imported playlist."""
        tracks: list[int] = []
        if body.copy_of is not None:
            if not con.execute("SELECT 1 FROM playlists WHERE id=?", (body.copy_of,)).fetchone():
                raise HTTPException(404, "no such playlist")
            tracks = [x[0] for x in con.execute(
                "SELECT item_id FROM playlist_items WHERE playlist_id=? ORDER BY position", (body.copy_of,))]
        for i in body.items:
            tracks += _playlist_error(lambda: user_playlists.track_ids(con, i))
        pid = _playlist_error(lambda: user_playlists.create(con, me["id"], body.name, body.description, tracks))
        return _user_playlist_summary(con, user_playlists.get(con, me["id"], pid))

    @app.get("/api/user-playlists/{playlist_id}")
    def my_playlist(playlist_id: int, con=Depends(db), me=Depends(current_user)):
        """One of your playlists with its tracks, in its order, ready to queue."""
        r = _own_playlist(con, me, playlist_id)
        return {**_user_playlist_summary(con, r), "tracks": _queue(con, user_playlists.items(con, playlist_id))}

    @app.patch("/api/user-playlists/{playlist_id}")
    def edit_playlist(playlist_id: int, body: UserPlaylistPatch, con=Depends(db), me=Depends(current_user)):
        """Rename it or change its description."""
        _own_playlist(con, me, playlist_id)
        _playlist_error(lambda: user_playlists.update(con, playlist_id, body.name, body.description))
        return _user_playlist_summary(con, _own_playlist(con, me, playlist_id))

    @app.post("/api/user-playlists/{playlist_id}/items")
    def add_to_playlist(playlist_id: int, body: PlaylistItemsIn, con=Depends(db), me=Depends(current_user)):
        """Add songs, albums or artists at the end (each track once: ones already in it are skipped)."""
        _own_playlist(con, me, playlist_id)
        added, skipped = _playlist_error(lambda: user_playlists.add(con, playlist_id, body.items))
        return {"added": added, "skipped": skipped, **_user_playlist_summary(con, _own_playlist(con, me, playlist_id))}

    @app.put("/api/user-playlists/{playlist_id}/tracks")
    def set_playlist_tracks(playlist_id: int, body: PlaylistTracksIn, con=Depends(db), me=Depends(current_user)):
        """Its tracks in a new order, or with some taken out (the full list, as it should be)."""
        _own_playlist(con, me, playlist_id)
        user_playlists.set_tracks(con, playlist_id, body.tracks)
        return my_playlist(playlist_id, con, me)

    @app.delete("/api/user-playlists/{playlist_id}", status_code=204)
    def delete_playlist(playlist_id: int, con=Depends(db), me=Depends(current_user)):
        _own_playlist(con, me, playlist_id)
        user_playlists.delete(con, playlist_id)

    def _unrecognized(con, lib_id: int | None) -> list[dict]:
        """Files the parser couldn't place (each with a hint about why), files placed by a best guess (auto fill,
        `guessed`: to review), and files identified by hand, except the ones the admin kept (`manual.kept`)."""
        rows = con.execute(f"""SELECT f.*, lr.path AS root, l.name AS library_name, l.type AS library_type
                               FROM files f JOIN library_roots lr ON lr.id=f.root_id JOIN libraries l ON l.id=f.library_id
                               WHERE (f.id NOT IN (SELECT file_id FROM file_items) OR f.manual IS NOT NULL
                                      OR json_extract(f.parse, '$.guessed'))
                                     AND json_extract(f.manual, '$.kept') IS NULL
                               {"AND f.library_id=?" if lib_id is not None else ""}
                               ORDER BY l.name COLLATE NOCASE, f.rel_path""", (() if lib_id is None else (lib_id,)))
        out = []
        for r in rows:
            manual = jload(r["manual"])
            parsed = jload(r["parse"]) or {}
            guessed = not manual and bool(parsed.get("guessed"))
            out.append({**file_info(r), "library_id": r["library_id"], "library_name": r["library_name"],
                        "library_type": r["library_type"], "manual": manual, "guessed": guessed,
                        "hint": None if manual or guessed else unrecognized_hint(r["rel_path"], r["library_type"]),
                        "guess": {k: parsed.get(k) for k in ("title", "year", "season", "episodes", "episode_title")}})
        return out

    @app.get("/api/libraries/{lib_id}/unrecognized", dependencies=ADMIN)
    def unrecognized(lib_id: int, con=Depends(db)):
        library.get(con, lib_id)
        return _unrecognized(con, lib_id)

    @app.get("/api/unrecognized", dependencies=ADMIN)
    def all_unrecognized(con=Depends(db)):
        """Every library's unrecognised (and hand-identified) files: Settings → Unrecognized files."""
        return _unrecognized(con, None)

    @app.get("/api/libraries/{lib_id}/names", dependencies=ADMIN)
    def library_names(lib_id: int, con=Depends(db)):
        """Shows (with seasons and episodes) or movies already in a library, for the identify form's suggestions."""
        lib = library.get(con, lib_id)
        return identify.names(con, lib_id, lib["type"])

    @app.post("/api/identify/lookup", dependencies=ADMIN)
    def identify_lookup(body: LinkIn, con=Depends(db)):
        """A pasted TMDB / IMDb link -> the identify form's fields."""
        lib = library.get(con, body.library_id)
        t = tmdb_client(con)
        if not t:
            raise HTTPException(409, "Links need a TMDB key (Settings → Metadata). You can still fill the fields in by hand.")
        try:
            return identify.lookup(t, body.link, lib["type"])
        except identify.LinkError as e:
            raise HTTPException(400, str(e)) from None
        except TmdbError as e:
            raise HTTPException(502, f"TMDB: {e}") from None
        finally:
            t.close()

    @app.put("/api/files/{file_id}/identify", dependencies=ADMIN)
    def identify_file(file_id: int, body: IdentifyIn, con=Depends(db)):
        """Say what a file is. Kept across rescans. With a TMDB id the title is matched to it right away."""
        f = con.execute("SELECT f.id, l.type FROM files f JOIN libraries l ON l.id=f.library_id WHERE f.id=?",
                        (file_id,)).fetchone()
        if not f:
            raise HTTPException(404, "no such file")
        if f["type"] == "music":
            raise HTTPException(400, "Music is identified from its tags.")
        if f["type"] == "show" and body.season is None:
            raise HTTPException(422, "Which season? (0 = Specials)")
        manual = body.model_dump(exclude_none=True)
        manual["title"] = manual["title"].strip()
        for k in (("season", "episodes", "episode_title") if f["type"] == "movie" else ("edition",)):
            manual.pop(k, None)
        with Tx(con):
            [target, *_] = identify.store(con, file_id, manual)
        title_id = identify.title_of(con, target)
        note = None
        it = con.execute("SELECT match_status FROM items WHERE id=?", (title_id,)).fetchone()
        t = tmdb_client(con)
        if t and (body.tmdb_id or it["match_status"] == "pending"):
            try:
                matcher.match_title(con, t, paths.images, title_id, tmdb_id=body.tmdb_id, manual=bool(body.tmdb_id))
            except TmdbError as e:
                note = f"Saved, but TMDB couldn't be reached ({e}). The next scan will try again."
            finally:
                t.close()
        elif t:
            t.close()
        # a merge on matching may have folded the title into another one
        target = con.execute("SELECT item_id FROM file_items WHERE file_id=? ORDER BY item_id LIMIT 1",
                             (file_id,)).fetchone()["item_id"]
        return {"item_id": target, "title_id": identify.title_of(con, target), "note": note}

    @app.get("/api/files/{file_id}/guess", dependencies=ADMIN)
    def guess_file(file_id: int, con=Depends(db)):
        """The identify form's "Best guess" button: Auto fill's guess for one file, forced (also where auto fill holds
        back, e.g. a movie in its own folder in a TV library). Only fills the form; nothing is saved."""
        f = con.execute("SELECT f.rel_path, l.type FROM files f JOIN libraries l ON l.id=f.library_id WHERE f.id=?",
                        (file_id,)).fetchone()
        if not f:
            raise HTTPException(404, "no such file")
        if f["type"] == "music":
            raise HTTPException(400, "Music is identified from its tags.")
        g = guess(f["rel_path"], f["type"], force=True)
        if not g:
            raise HTTPException(422, "Nothing in this file's name or folders to guess from.")
        out = {"title": g.title, "year": g.year}
        if f["type"] == "show":
            out |= {"season": g.season, "episodes": g.episodes, "episode_title": g.episode_title}
        else:
            out["edition"] = g.edition
        return out

    @app.put("/api/files/{file_id}/skip", dependencies=ADMIN)
    def skip_file(file_id: int, con=Depends(db)):
        """Don't place this file (an auto fill guess that's wrong, a sample, junk). Kept like a hand identification;
        DELETE /identify undoes it."""
        f = con.execute("SELECT l.type FROM files f JOIN libraries l ON l.id=f.library_id WHERE f.id=?",
                        (file_id,)).fetchone()
        if not f:
            raise HTTPException(404, "no such file")
        if f["type"] == "music":
            raise HTTPException(400, "Music is identified from its tags.")
        with Tx(con):
            identify.store(con, file_id, {"skip": True})
        return {"recognized": False}

    @app.put("/api/files/{file_id}/keep", dependencies=ADMIN)
    def keep_file(file_id: int, con=Depends(db)):
        """This file's hand identification (or auto fill's guess, saved as one) is right: take it off the
        Unrecognized list. Kept across rescans; DELETE /identify forgets it."""
        f = con.execute("SELECT l.type FROM files f JOIN libraries l ON l.id=f.library_id WHERE f.id=?",
                        (file_id,)).fetchone()
        if not f:
            raise HTTPException(404, "no such file")
        if f["type"] == "music":
            raise HTTPException(400, "Music is identified from its tags.")
        with Tx(con):
            if not identify.keep(con, file_id):
                raise HTTPException(409, "Nothing to keep: identify the file first.")
        return {"kept": True}

    @app.delete("/api/files/{file_id}/identify", dependencies=ADMIN)
    def unidentify_file(file_id: int, con=Depends(db)):
        """Forget a hand identification: the file is placed by its name again (maybe unrecognised)."""
        if not con.execute("SELECT 1 FROM files WHERE id=?", (file_id,)).fetchone():
            raise HTTPException(404, "no such file")
        with Tx(con):
            targets = identify.store(con, file_id, None)
        return {"recognized": bool(targets)}

    @app.get("/api/tmdb/search", dependencies=ADMIN)
    def tmdb_search(q: str, kind: str = Query(pattern="^(show|movie)$"), year: int | None = None, con=Depends(db)):
        t = tmdb_client(con)
        if not t:
            raise HTTPException(409, "TMDB key not configured")
        try:
            res = t.search_tv(q, year) if kind == "show" else t.search_movie(q, year)
        except TmdbError as e:
            raise HTTPException(502, str(e)) from None
        finally:
            t.close()
        return [{"tmdb_id": x["id"], "title": x.get("name") or x.get("title"),
                 "year": matcher._year(x.get("first_air_date") or x.get("release_date")),
                 "overview": x.get("overview"), "poster_path": x.get("poster_path")} for x in res[:20]]

    @app.post("/api/items/{item_id}/match", dependencies=ADMIN)
    def fix_match(item_id: int, body: MatchIn, con=Depends(db), me=Depends(current_user)):
        """Fix match: pin a show/movie to a specific TMDB id."""
        r = con.execute("SELECT kind FROM items WHERE id=?", (item_id,)).fetchone()
        if not r or r["kind"] not in ("show", "movie"):
            raise HTTPException(404, "no such show/movie")
        t = tmdb_client(con)
        if not t:
            raise HTTPException(409, "TMDB key not configured")
        try:
            matcher.match_title(con, t, paths.images, item_id, tmdb_id=body.tmdb_id, manual=True)
        except TmdbError as e:
            raise HTTPException(502, str(e)) from None
        finally:
            t.close()
        keep = con.execute("SELECT id FROM items WHERE tmdb_id=? AND kind=? ORDER BY id LIMIT 1",
                           (body.tmdb_id, r["kind"])).fetchone()
        return get_item(keep["id"], con, me)

    def _matched_show(con, item_id: int):
        r = con.execute("SELECT kind, tmdb_id FROM items WHERE id=?", (item_id,)).fetchone()
        if not r or r["kind"] != "show":
            raise HTTPException(404, "no such show")
        if not r["tmdb_id"]:
            raise HTTPException(409, "Identify this show on TMDB first (Fix match)")
        t = tmdb_client(con)
        if not t:
            raise HTTPException(409, "TMDB key not configured")
        return r["tmdb_id"], t

    @app.get("/api/items/{item_id}/episode-orders", dependencies=ADMIN)
    def episode_orders(item_id: int, con=Depends(db)):
        """The episode orders TMDB knows for a show (DVD, absolute, story arc...) and the one picked, for shows whose
        files are numbered in another order than TMDB's seasons. → {current, orders: [{id, name, type...}]}."""
        tv_id, t = _matched_show(con, item_id)
        try:
            groups = t.episode_groups(tv_id)
        except TmdbError as e:
            raise HTTPException(502, str(e)) from None
        finally:
            t.close()
        return {"current": matcher.episode_group(con, item_id),
                "orders": [{"id": g.get("id"), "name": g.get("name"), "type": g.get("type"),
                            "type_label": matcher.GROUP_TYPES.get(g.get("type")),
                            "episode_count": g.get("episode_count"), "group_count": g.get("group_count"),
                            "description": g.get("description") or None} for g in groups if g.get("id")]}

    @app.put("/api/items/{item_id}/episode-order", dependencies=ADMIN)
    def set_episode_order(item_id: int, body: EpisodeOrderIn, con=Depends(db), me=Depends(current_user)):
        """Pick the order a show's episode numbers follow (a TMDB episode group, or null for TMDB's seasons): its
        episodes take their titles, descriptions and pictures from that order at once. Files are never touched."""
        tv_id, t = _matched_show(con, item_id)
        try:
            group = None
            if body.group_id:
                found = next((g for g in t.episode_groups(tv_id) if g.get("id") == body.group_id), None)
                if not found:
                    raise HTTPException(404, "TMDB has no such episode order for this show")
                group = {"id": found["id"], "name": found.get("name"), "type": found.get("type")}
            matcher.set_episode_group(con, t, paths.images, item_id, group)
        except TmdbError as e:
            raise HTTPException(502, str(e)) from None
        finally:
            t.close()
        log.info("Episode order of show %d set to %s", item_id, group and group["id"])
        return get_item(item_id, con, me)

    @app.get("/api/items/{item_id}/folders", dependencies=ADMIN)
    def item_folders(item_id: int, con=Depends(db)):
        """Where a show's or movie's files are, so Fix match can say which folder is being fixed: a show's folders
        (as the parser picks them: the one above the season folders) or a movie's files, with how many files each."""
        r = con.execute("SELECT kind FROM items WHERE id=?", (item_id,)).fetchone()
        if not r or r["kind"] not in ("show", "movie"):
            raise HTTPException(404, "no such show/movie")
        rows = con.execute(
            """WITH RECURSIVE t(id) AS (SELECT ? UNION ALL SELECT i.id FROM items i JOIN t ON i.parent_id=t.id)
               SELECT DISTINCT f.id, f.rel_path, f.available, lr.path root FROM t JOIN file_items fi ON fi.item_id=t.id
               JOIN files f ON f.id=fi.file_id JOIN library_roots lr ON lr.id=f.root_id""", (item_id,)).fetchall()
        found: dict[tuple[str, str], list[int]] = {}  # (root, folder) -> [files, missing]
        seen: dict[str, str] = {}  # parent folder -> its title folder (the parser reads each folder once)
        for f in rows:
            parent = f["rel_path"].rpartition("/")[0]
            if r["kind"] == "movie" or not parent:  # a movie's file, or an episode loose at the top of the library
                where = f["rel_path"]
            else:
                if parent not in seen:
                    seen[parent] = title_folder(f["rel_path"], "show")
                where = seen[parent]
            n = found.setdefault((f["root"], where), [0, 0])
            n[0] += 1
            n[1] += not f["available"]
        out = [{"path": os.path.join(root, *where.split("/")) if where else root, "files": n, "missing": m}
               for (root, where), (n, m) in found.items()]
        out.sort(key=lambda x: (-x["files"], x["path"].casefold()))
        return {"folders": out[:20], "more": max(0, len(out) - 20)}

    @app.get("/api/duplicates", dependencies=ADMIN)
    def duplicates_report(con=Depends(db)):
        """Settings → Possible duplicates: titles holding files found under different names (folded together on
        matching), a film or episode with several files, one title in several libraries, same-named titles."""
        return duplicates.report(con)

    @app.post("/api/items/{item_id}/split", dependencies=ADMIN)
    def split_show(item_id: int, body: SplitShowIn, con=Depends(db)):
        """Take a show's episodes found under another show name (`show_names[].key` in its details) out as a show of
        their own: never merged again, picked on TMDB with Fix match. Kept across rescans. → {item_id}."""
        try:
            with Tx(con):
                new_id = duplicates.split_show(con, item_id, body.key)
        except duplicates.SplitError as e:
            raise HTTPException(409, str(e)) from None
        log.info("Split show name %r of item %d out into its own show %d", body.key, item_id, new_id)
        return {"item_id": new_id}

    @app.post("/api/files/{file_id}/split", dependencies=ADMIN)
    def split_file(file_id: int, con=Depends(db)):
        """Take a file out of the movie it was merged into: it becomes a title of its own, named by the file and
        never merged again (pick its TMDB title with Fix match). Kept across rescans. → {item_id}."""
        try:
            with Tx(con):
                new_id = duplicates.split(con, file_id)
        except duplicates.SplitError as e:
            raise HTTPException(409, str(e)) from None
        log.info("Split file %d out into its own movie %d", file_id, new_id)
        return {"item_id": new_id}

    @app.post("/api/items/{item_id}/remove-missing", dependencies=ADMIN)
    def remove_missing(item_id: int, con=Depends(db)):
        """Forget a movie's or show's files that are gone from disk (deleted on purpose), and the movie/episodes
        left without a file. Scans never do this by themselves (a half-mounted share would empty a library), so
        each file is checked again first: its library folder must be reachable and the file still not there.
        Media folders are only read. → {removed (files), kept (back on disk), title_removed}."""
        r = con.execute("SELECT kind, library_id FROM items WHERE id=?", (item_id,)).fetchone()
        if not r or r["kind"] not in ("movie", "show"):
            raise HTTPException(404, "no such show/movie")
        rows = item_graph.missing_files(con, item_id)
        if not rows:
            return {"removed": 0, "kept": 0, "title_removed": False}
        reachable: dict[str, bool] = {}
        gone = []
        for f in rows:  # disk first, outside any write
            if f["root"] not in reachable:
                reachable[f["root"]] = readonly.root_status(Path(f["root"]))["readable"]
            if not reachable[f["root"]]:
                raise HTTPException(409, f"The library folder {f['root']} can't be reached right now, so BAMS can't "
                                         "tell whether the files are really gone. Try again when it's back.")
            if not (Path(f["root"]) / f["rel_path"]).exists():
                gone.append(f["id"])
        with Tx(con):
            item_graph.remove_files(con, r["library_id"], gone)
        title_removed = not con.execute("SELECT 1 FROM items WHERE id=?", (item_id,)).fetchone()
        log.info("Removed %d missing file(s) of item %d%s", len(gone), item_id, " and the title" if title_removed else "")
        return {"removed": len(gone), "kept": len(rows) - len(gone), "title_removed": title_removed}

    @app.get("/api/musicbrainz/search", dependencies=ADMIN)
    def musicbrainz_search(kind: str = Query(pattern="^(album|artist)$"), q: str = Query(min_length=1),
                           artist: str | None = None):
        """Fix match for music: candidate releases (albums) or artists on MusicBrainz."""
        try:
            with MusicBrainz() as mb:
                if kind == "artist":
                    return [{"mbid": a["id"], "title": a.get("name"), "sort_name": a.get("sort-name"),
                             "type": a.get("type"), "country": a.get("country"),
                             "disambiguation": a.get("disambiguation") or None,
                             "years": "–".join(filter(None, [(a.get("life-span") or {}).get("begin", "")[:4],
                                                            (a.get("life-span") or {}).get("end", "")[:4]])) or None}
                            for a in mb.search_artists(q, limit=15)]
                rels = mb.search_releases(q, artist or None, limit=25)
        except MusicLookupError as e:
            raise HTTPException(502, str(e)) from None
        return [{"mbid": r["id"], "title": r.get("title"), "artist": music_match.credit_name(r.get("artist-credit")),
                 "date": r.get("date"), "country": r.get("country"), "track_count": r.get("track-count"),
                 "format": ", ".join(dict.fromkeys(m.get("format") or "?" for m in r.get("media") or [])) or None,
                 "type": (r.get("release-group") or {}).get("primary-type"), "status": r.get("status"),
                 "disambiguation": r.get("disambiguation") or None} for r in rels]

    @app.post("/api/items/{item_id}/music-match", dependencies=ADMIN)
    def music_fix_match(item_id: int, body: MusicMatchIn, con=Depends(db), me=Depends(current_user)):
        """Fix match for music: pin an album to a MusicBrainz release, or an artist to a MusicBrainz artist."""
        r = con.execute("SELECT kind, library_id FROM items WHERE id=?", (item_id,)).fetchone()
        if not r or r["kind"] not in ("album", "artist"):
            raise HTTPException(404, "no such album/artist")
        fn = music_match.match_album if r["kind"] == "album" else music_match.match_artist
        try:
            with MusicBrainz() as mb:
                fn(con, mb, paths.images, item_id, mbid=body.mbid.lower(), manual=True, lang=language(con))
        except MusicLookupError as e:
            raise HTTPException(502, str(e)) from None
        if r["kind"] == "album" and not con.execute("SELECT 1 FROM items WHERE id=?", (item_id,)).fetchone():
            # merged into the library's other album pinned to the same release: that one is the album now
            item_id = con.execute("SELECT id FROM items WHERE library_id=? AND kind='album' AND mbid=? ORDER BY id",
                                  (r["library_id"], body.mbid.lower())).fetchone()["id"]
        return get_item(item_id, con, me)

    # -- files & images
    def _file_path(con, file_id: int) -> tuple[Path, str]:
        r = con.execute("""SELECT f.rel_path, f.available, lr.path root FROM files f
                           JOIN library_roots lr ON lr.id=f.root_id WHERE f.id=?""", (file_id,)).fetchone()
        if not r:
            raise HTTPException(404, "no such file")
        root = Path(r["root"])
        p = (root / r["rel_path"]).resolve()
        if os.path.commonpath([str(p), str(root.resolve())]) != str(root.resolve()):
            raise HTTPException(400, "file path escapes its library folder")
        if not r["available"] or not p.is_file():
            raise HTTPException(410, "file is not available (moved, deleted, or drive offline)")
        return p, Path(r["rel_path"]).name

    @app.get("/api/files/{file_id}/stream")
    def stream_file(file_id: int, con=Depends(db)):
        """Original file with HTTP Range support (seeking), for playing. Opened read-only. No file name is sent:
        BAMS offers no downloads (owner's decision), so nothing suggests saving it."""
        p, name = _file_path(con, file_id)
        return FileResponse(p, media_type=mimetypes.guess_type(name)[0] or "application/octet-stream")

    # -- downloads to the Android app (owner 2026-10-13; the web and TV apps still offer none): an admin turns
    # them on per account. The app asks for a manifest (what to fetch for a title), then fetches the original files.
    def _may_download(me: dict) -> None:
        if not me.get("can_download"):
            raise HTTPException(403, "Downloads aren't turned on for your account. An admin can turn them on in "
                                     "Settings → Accounts.")

    @app.get("/api/files/{file_id}/download")
    def download_file(file_id: int, con=Depends(db), me=Depends(current_user)):
        """The original file, with its name, for the Android app's downloads (Range: a broken download resumes)."""
        _may_download(me)
        p, name = _file_path(con, file_id)
        return FileResponse(p, media_type=mimetypes.guess_type(name)[0] or "application/octet-stream",
                            filename=name)

    def _images_in(obj, out: set) -> None:
        if isinstance(obj, dict):
            for v in obj.values():
                _images_in(v, out)
        elif isinstance(obj, list):
            for v in obj:
                _images_in(v, out)
        elif isinstance(obj, str) and obj.startswith("/api/images/"):
            out.add(obj)

    def _manifest(con, me, root: dict, details: list[dict], tracks: list[dict] | None = None) -> dict:
        """What the Android app saves for a download: the items as the API shows them (so the app can show them
        offline the same way), music's play queue, each file once (a CUE album's tracks share one), the text
        subtitles as WebVTT and every picture they mention."""
        files: dict[int, dict] = {}
        for d in details:
            for f in d.get("files") or []:
                if f["available"] and (d["kind"] in watch.PLAYABLE or d["kind"] == "track"):
                    e = files.setdefault(f["id"], {
                        "id": f["id"], "name": Path(f["path"]).name, "size": f["size"],
                        "url": f"/api/files/{f['id']}/download", "items": [],
                        "audio": [a.get("codec") for a in (f["probe"] or {}).get("audio") or []],
                        "video": ((f["probe"] or {}).get("video") or {}).get("codec"),
                        "subtitles": [{"id": t["id"], "label": t["label"], "language": t["language"],
                                       "forced": t["forced"], "url": t["url"]}
                                      for t in f.get("subtitles") or [] if t.get("url")]})
                    e["items"].append(d["id"])
        for t in tracks or []:
            if t["available"] and t["file_id"] not in files:
                r = con.execute("SELECT rel_path, size, probe FROM files WHERE id=?", (t["file_id"],)).fetchone()
                audio = [a.get("codec") for a in (jload(r["probe"]) or {}).get("audio") or []]
                files[t["file_id"]] = {"id": t["file_id"], "name": Path(r["rel_path"]).name, "size": r["size"],
                                       "url": f"/api/files/{t['file_id']}/download", "items": [],
                                       "audio": audio, "video": None, "subtitles": []}
            if t["file_id"] in files and t["id"] not in files[t["file_id"]]["items"]:
                files[t["file_id"]]["items"].append(t["id"])
        images: set[str] = set()
        _images_in([details, tracks or []], images)
        # Music Home offline (owner 2026-11-18): each song's holidays, and those holidays' dates for years ahead
        # (the phone can't work them out: Easter, Hanukkah, Lunar New Year)
        calendar: dict[str, dict] = {}
        if tracks:
            songs = holidays.songs(con)
            tracks = [{**t, "holidays": [h for h, ids in songs.items() if t["id"] in ids]} for t in tracks]
            this_year = holidays.today().year
            for hid in sorted({h for t in tracks for h in t["holidays"]}):
                h = holidays.BY_ID[hid]
                calendar[hid] = {"name": h.name, "dates": [d.isoformat() for y in range(this_year, this_year + 10)
                                                           if (d := h.date(y))]}
        return {"root": root, "items": details, "tracks": tracks or [], "files": list(files.values()),
                "images": sorted(images), "bytes": sum(f["size"] or 0 for f in files.values()),
                "holidays": calendar}

    @app.get("/api/items/{item_id}/download")
    def item_download(item_id: int, con=Depends(db), me=Depends(current_user)):
        """What to fetch to have a movie, episode, season, show, track, album or artist on the phone."""
        _may_download(me)
        r = con.execute("SELECT kind, title FROM items WHERE id=?", (item_id,)).fetchone()
        if not r:
            raise HTTPException(404, "no such item")
        root = {"kind": r["kind"], "id": item_id, "title": r["title"]}
        top = get_item(item_id, con, me)
        # the show and season above an episode/season too, so the phone can list it under its show offline
        details = [get_item(a["id"], con, me) for a in top["ancestors"]] + [top]
        if r["kind"] in MUSIC_KINDS:
            if r["kind"] == "artist":
                details += [get_item(c["id"], con, me) for c in top["children"]]
            return _manifest(con, me, root, details, item_tracks(item_id, con))
        todo = [c["id"] for c in top["children"]]
        while todo:  # show -> seasons -> episodes
            d = get_item(todo.pop(0), con, me)
            details.append(d)
            if d["kind"] in ("season", "show"):
                todo += [c["id"] for c in d["children"]]
        return _manifest(con, me, root, details)

    @app.get("/api/playlists/{playlist_id}/download")
    def playlist_download(playlist_id: int, con=Depends(db), me=Depends(current_user)):
        """What to fetch to have a playlist on the phone: its tracks (and their albums and artists, to show)."""
        _may_download(me)
        pl = get_playlist(playlist_id, con)
        albums = list(dict.fromkeys(t["album_id"] for t in pl["tracks"]))
        artists = list(dict.fromkeys(t["artist_id"] for t in pl["tracks"]))
        details = [get_item(i, con, me) for i in artists + albums]
        m = _manifest(con, me, {"kind": "playlist", "id": playlist_id, "title": pl["name"]}, details, pl["tracks"])
        m["playlist"] = {k: v for k, v in pl.items() if k != "tracks"}
        return m

    @app.get("/api/user-playlists/{playlist_id}/download")
    def user_playlist_download(playlist_id: int, con=Depends(db), me=Depends(current_user)):
        """What to fetch to have one of your playlists on the phone."""
        _may_download(me)
        pl = my_playlist(playlist_id, con, me)
        albums = list(dict.fromkeys(t["album_id"] for t in pl["tracks"]))
        artists = list(dict.fromkeys(t["artist_id"] for t in pl["tracks"]))
        details = [get_item(i, con, me) for i in artists + albums]
        m = _manifest(con, me, {"kind": "user_playlist", "id": playlist_id, "title": pl["name"]}, details, pl["tracks"])
        m["playlist"] = {k: v for k, v in pl.items() if k != "tracks"}
        return m

    @app.get("/api/files/{file_id}/seek")
    def seek_point(file_id: int, t: float = Query(0, ge=0), con=Depends(db)):
        """Where a remux asked to start at `t` will really start (the keyframe at/before t).
        Transcodes start exactly at `t`, so they don't need this."""
        p, _ = _file_path(con, file_id)
        return {"t": stream.remux_start(p, t)}

    @app.get("/api/files/{file_id}/subtitles/{track}.vtt")
    def subtitle(file_id: int, track: str, shift: float = Query(0, ge=0), con=Depends(db)):
        """A text subtitle track (embedded "e{n}" or sidecar file "x{n}") as WebVTT. `shift`: the live stream's
        start, for players of the remux/plain transcode streams, whose clock starts at 0 there."""
        p, _ = _file_path(con, file_id)
        row = con.execute("SELECT probe, mtime_ns FROM files WHERE id=?", (file_id,)).fetchone()
        tr = next((x for x in subtitles.tracks(jload(row["probe"]), p, file_id) + opensubtitles.tracks(con, file_id)
                   if x["id"] == track), None)
        if not tr:
            raise HTTPException(404, "no such subtitle track")
        if tr["image"]:
            raise HTTPException(400, "This is a picture-based subtitle track; it's burned into a converted video "
                                     "instead.")
        src = opensubtitles.stored(paths.root, con, tr) if tr["source"] == "download" else None
        try:
            vtt = subtitles.webvtt(p, tr, paths.cache / "subtitles", row["mtime_ns"], src)
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as e:
            log.warning("subtitle %s of file %s: %s", track, file_id, e)
            raise HTTPException(500, f"Couldn't convert these subtitles: {e}") from None
        return Response(subtitles.shift(vtt, shift), media_type="text/vtt; charset=utf-8",
                        headers={"cache-control": "private, max-age=300"})

    @app.get("/api/files/{file_id}/opensubtitles")
    def opensubtitles_search(file_id: int, languages: str = Query("", max_length=100), con=Depends(db)):
        """Subtitles OpenSubtitles has for this file (its title's TMDB/IMDb id, season/episode and the file's
        moviehash; else its name), in `languages` ("en", "en,fr"; empty = all). Results made for this exact file
        come first (`hash_match`); `track` is set on ones this file already has."""
        if not con.execute("SELECT 1 FROM files WHERE id=?", (file_id,)).fetchone():
            raise HTTPException(404, "no such file")
        with os_client(con) as c:
            try:
                return opensubtitles.search(con, c, file_id, languages)
            except ValueError as e:
                raise HTTPException(422, str(e)) from None
            except opensubtitles.OpenSubtitlesError as e:
                raise os_error(e) from None

    @app.post("/api/files/{file_id}/opensubtitles")
    def opensubtitles_download(file_id: int, body: SubtitlePickIn, con=Depends(db), me=Depends(current_user)):
        """Download one of the search's subtitles for this file: it becomes one of the file's subtitle tracks (for
        everyone), returned as `track`, with the downloads OpenSubtitles still allows today (`remaining`)."""
        with os_client(con) as c:
            try:
                return opensubtitles.download(con, c, paths.root, file_id, body.file_id, body.language, body.release,
                                              body.hearing_impaired, me["id"])
            except LookupError:
                raise HTTPException(404, "no such file") from None
            except opensubtitles.OpenSubtitlesError as e:
                raise os_error(e) from None

    @app.delete("/api/files/{file_id}/subtitles/{track}", status_code=204)
    def delete_subtitle(file_id: int, track: str, con=Depends(db), me=Depends(current_user)):
        """Take a downloaded subtitle ("d<n>") off a file: whoever downloaded it, or an admin. The file's own
        subtitles can't be removed (media folders are read-only)."""
        t = next((x for x in opensubtitles.tracks(con, file_id) if x["id"] == track), None)
        if not t:
            raise HTTPException(404, "no such downloaded subtitle")
        if not me["is_admin"] and t["added_by"] != me["id"]:
            raise HTTPException(403, "Only an admin or whoever downloaded it can remove it.")
        opensubtitles.remove(con, paths.root, t["index"])

    @app.post("/api/files/{file_id}/subtitles/{track}/local")
    def save_subtitle_locally(file_id: int, track: str, con=Depends(db), me=Depends(current_user)):
        """The player's "Download locally": save a downloaded subtitle ("d<n>") next to its video under the video's
        name ("Episode.srt"; "Episode.en.srt" if that's taken). Who downloaded it, or an admin. Never overwrites
        (readonly.create_sidecar, the one write BAMS makes in media folders)."""
        t = next((x for x in opensubtitles.tracks(con, file_id) if x["id"] == track), None)
        if not t:
            raise HTTPException(404, "no such downloaded subtitle")
        if not me["is_admin"] and t["added_by"] != me["id"]:
            raise HTTPException(403, "Only an admin or whoever downloaded it can save it next to the video.")
        try:
            return {"saved": opensubtitles.save_locally(con, paths.root, file_id, t["index"])}
        except opensubtitles.SaveError as e:
            raise HTTPException(409, str(e)) from None

    def _probe_of(file_id: int) -> tuple[Path, dict]:
        con = connect(paths.db)
        try:
            p, _ = _file_path(con, file_id)
            row = con.execute("SELECT probe, parse FROM files WHERE id=?", (file_id,)).fetchone()
        finally:
            con.close()
        return p, {"probe": jload(row["probe"]) or {}, "parse": jload(row["parse"])}

    def _channels(pr: dict, audio: int, want: int) -> int:
        tracks = pr.get("audio") or []
        return stream.audio_channels(tracks[audio] if audio < len(tracks) else None, want)

    def _copy_audio(pr: dict, audio: int, passthrough: bool) -> bool:
        """Whether a remux copies the audio track as-is: the player asked (its device decodes Dolby) and it's
        AC3/EAC3. Anything else is converted to AAC as usual."""
        tracks = pr.get("audio") or []
        return passthrough and audio < len(tracks) and tracks[audio].get("codec") in stream.PASSTHROUGH_AUDIO

    def _burn(pr: dict, p: Path, file_id: int, burn: int | str | None):
        """The picture subtitles to paint on, for `stream`: an embedded stream number, or a track id."""
        if burn is None or burn == "":
            return None
        if isinstance(burn, int) or burn.isdigit():
            if not 0 <= int(burn) <= 99:
                raise HTTPException(422, "burn: no such subtitle stream")
            return int(burn)
        tr = next((x for x in subtitles.tracks(pr, p, file_id) if x["id"] == burn), None)
        if not tr or not tr["image"]:
            raise HTTPException(422, "burn: no such picture subtitle track")
        return subtitles.burn_source(tr, p)

    def _video(p: Path, pr: dict, encoder: str | None) -> dict | None:
        """The probe's video summary, plus pixel shape and scan type when an all-GPU Quick Sync / AMF / VAAPI run
        needs them and the file was probed before BAMS recorded them (a quick ffprobe of the stream header)."""
        v = pr.get("video")
        if v and "sar" not in v and encoder in ("h264_qsv", "h264_amf", "h264_vaapi"):
            if g := probe.video_geometry(p):
                v = {**v, **g}
        return v

    @app.get("/api/files/{file_id}/remux")
    async def remux_file(file_id: int, t: float = Query(0, ge=0), audio: int = Query(0, ge=0, le=31),
                         ch: int = Query(2, ge=1, le=8), passthrough: bool = Query(False)):
        """Video copied as-is, audio converted to AAC (`ch=6`: 5.1 when the track has it), as fragmented MP4
        starting at `t` seconds. For files whose audio browsers can't decode (AC3/EAC3/DTS/TrueHD), or another
        audio track than the first. `passthrough`: the player's device decodes Dolby, so AC3/EAC3 is copied too.
        Seek = request again with ?t=. (The player prefers HLS: POST /hls copy.)"""
        p, info = await anyio.to_thread.run_sync(_probe_of, file_id)
        pr = info["probe"]
        vcodec = stream.plan(pr, info["parse"])["video_codec"]
        split = await anyio.to_thread.run_sync(stream.audio_lags, p, audio, t)
        return _pipe(stream.remux_cmd, (p, t, vcodec, audio, _channels(pr, audio, ch),
                                        _copy_audio(pr, audio, passthrough), split), "video/mp4")

    @app.get("/api/files/{file_id}/transcode")
    async def transcode_file(file_id: int, t: float = Query(0, ge=0), audio: int = Query(0, ge=0, le=31),
                             h: int | None = Query(None, ge=144, le=4320), ch: int = Query(2, ge=1, le=8),
                             sub: str | None = Query(None, max_length=20)):
        """Video converted to H.264 (GPU when available) and audio to AAC, as fragmented MP4 starting
        exactly at `t` seconds, at most `h` pixels high. For codecs the browser can't decode (Xvid, MPEG-2,
        VC-1, HEVC in Firefox...) when it can't use HLS (`POST /hls`). Seek = request again with ?t=.
        `sub`: picture subtitles to burn in (a track id, or an embedded subtitle stream number)."""
        p, info = await anyio.to_thread.run_sync(_probe_of, file_id)
        pr = info["probe"]
        burn = await anyio.to_thread.run_sync(_burn, pr, p, file_id, sub)
        try:
            transcodes.check()
        except hls.Busy as e:
            raise HTTPException(503, str(e)) from None
        split = await anyio.to_thread.run_sync(stream.audio_lags, p, audio, t)
        return _pipe(stream.transcode_cmd, (p, t, pr.get("video"), audio, None, h, _channels(pr, audio, ch), burn,
                                            split), "video/mp4", on_start=transcodes.add_pipe)

    @app.post("/api/files/{file_id}/hls")
    def hls_start(file_id: int, body: HlsIn, con=Depends(db)):
        """Start an HLS session for a video. Converted (H.264 + AAC, 4-second segments made on demand; `auto`
        lists several sizes for the player to choose between, `height` caps the size, `burn` paints an image
        subtitle track on) or, with `remux`, the video copied and only the audio converted (segments at the
        file's own keyframes). The player loads `playlist` and seeks by itself. Close it with
        DELETE /api/hls/{id} (or it closes when idle)."""
        p, _ = _file_path(con, file_id)
        row = con.execute("SELECT probe, parse, size, mtime_ns FROM files WHERE id=?", (file_id,)).fetchone()
        pr = jload(row["probe"]) or {}
        if not pr.get("duration"):
            raise HTTPException(409, "This file hasn't been probed yet, so its length isn't known and it can't be "
                                     "split into segments.")
        if not stream.ffmpeg_path():
            raise HTTPException(503, "The server can't convert video: FFmpeg wasn't found.")
        ch = _channels(pr, body.audio, body.channels)
        copy_audio = False
        if body.remux:
            kf = keyframes.get(file_id, p, row["size"], row["mtime_ns"])
            if not kf:
                raise HTTPException(409, "Couldn't list this file's keyframes, so it can't be split without "
                                         "converting the video.")
            copy_audio = _copy_audio(pr, body.audio, body.passthrough)
            s = transcodes.create(file_id, p, pr.get("video"), pr["duration"], body.audio, channels=ch,
                                  keyframes=kf, start=body.start, bitrate=pr.get("bitrate"), copy_audio=copy_audio,
                                  ts=body.ts,
                                  video_codec=stream.plan(pr, jload(row["parse"]))["video_codec"])
        else:
            enc = stream.video_encoder()
            if not enc:
                raise HTTPException(503, "The server can't convert video: FFmpeg has no working H.264 encoder.")
            burn = _burn(pr, p, file_id, body.burn)
            video = _video(p, pr, enc)
            heights = hls.ladder(video, enc) if body.auto and not body.height else [body.height]
            try:
                s = transcodes.create(file_id, p, video, pr["duration"], body.audio, heights, channels=ch,
                                      burn=burn, start=body.start, encoder=enc)
            except hls.Busy as e:
                raise HTTPException(503, str(e)) from None
        return {"id": s.id, "playlist": f"/api/hls/{s.id}/index.m3u8", "duration": s.duration,
                "variants": [{"height": v.resolution[1] if v.resolution else v.height, "bandwidth": v.bandwidth}
                             for v in s.variants], "copy": body.remux, "channels": ch, "passthrough": copy_audio}

    def _session(sid: str) -> hls.Session:
        try:
            return transcodes.get(sid)
        except KeyError:
            raise HTTPException(404, "no such conversion (it was closed, or the server restarted)") from None

    _M3U8 = {"media_type": "application/vnd.apple.mpegurl", "headers": {"cache-control": "no-store"}}

    @app.get("/api/hls/{sid}/index.m3u8")
    def hls_master(sid: str):
        return Response(_session(sid).playlist(), **_M3U8)

    @app.get("/api/hls/{sid}/{v}/index.m3u8")
    def hls_playlist(sid: str, v: int):
        s = _session(sid)
        try:
            return Response(transcodes.variant(s, v).playlist(), **_M3U8)
        except KeyError:
            raise HTTPException(404, "no such variant") from None

    def _segment_errors(fn):
        try:
            return fn()
        except KeyError:
            raise HTTPException(404, "no such segment") from None
        except hls.SegmentGone:
            raise HTTPException(409, "the player moved on") from None
        except hls.Busy as e:
            raise HTTPException(503, str(e)) from None
        except TimeoutError:
            raise HTTPException(504, "the segment took too long to make") from None
        except (RuntimeError, OSError) as e:
            raise HTTPException(500, str(e)) from None

    @app.get("/api/hls/{sid}/{v}/init.mp4")
    def hls_init(sid: str, v: int):
        s = _session(sid)
        f = _segment_errors(lambda: transcodes.init(s, v))
        return FileResponse(f, media_type="video/mp4", headers={"cache-control": "no-store"})

    @app.get("/api/hls/{sid}/{v}/{seg}")
    def hls_segment(sid: str, v: int, seg: str):
        """One segment (`{k}.ts` converted, `{k}.m4s` copied), made first if needed (waits up to a minute).
        Sync: runs in the thread pool."""
        k, _, ext = seg.partition(".")
        if not k.isdigit() or ext not in ("ts", "m4s"):
            raise HTTPException(404, "no such segment")
        s = _session(sid)
        f = _segment_errors(lambda: transcodes.segment(s, v, int(k)))
        return FileResponse(f, media_type="video/mp2t" if ext == "ts" else "video/iso.segment",
                            headers={"cache-control": "no-store"})

    @app.delete("/api/hls/{sid}", status_code=204)
    def hls_stop(sid: str):
        transcodes.close(sid)

    @app.get("/api/files/{file_id}/audio")
    async def audio_file(file_id: int, t: float = Query(0, ge=0), whole: bool = Query(False),
                         end: float | None = Query(None, gt=0)):
        """Music in a format browsers can't play (ALAC, AIFF, WMA, APE, DSD...), converted to AAC (fragmented
        MP4) or, when Settings say so, lossless FLAC, starting at `t` seconds. Seek = request again with ?t=.

        `whole`: converted completely first and sent as a file with its length and Range (seekable), for Apple's
        player (the iPad app), which refuses a stream without them. `t`..`end` converts just that stretch (a CUE
        track). Kept in the cache (`audio_cache`), so asking again is instant."""
        con = connect(paths.db)
        try:
            p, _ = _file_path(con, file_id)
            row = con.execute("SELECT probe FROM files WHERE id=?", (file_id,)).fetchone()
            out = music_output(con)
        finally:
            con.close()
        audio = (jload(row["probe"]) or {}).get("audio") or [{}]
        media_type = "audio/flac" if out == "flac" else "audio/mp4"
        if whole:
            if not stream.ffmpeg_path():
                raise HTTPException(503, "The server can't convert music: FFmpeg wasn't found.")
            try:
                f = await anyio.to_thread.run_sync(audio_cache.get, file_id, p, audio[0], out, t, end)
            except (RuntimeError, OSError, subprocess.TimeoutExpired) as e:
                raise HTTPException(500, str(e)) from None
            return FileResponse(f, media_type=media_type, headers={"cache-control": "no-store"})
        return _pipe(stream.audio_cmd, (p, t, audio[0], out), media_type)

    def _pipe(make_cmd, args: tuple, media_type: str, on_start=None) -> StreamingResponse:
        """Run FFmpeg and stream its stdout; it's killed as soon as the client goes away."""
        try:
            proc = stream.spawn(make_cmd(*args))
        except (RuntimeError, OSError) as e:
            raise HTTPException(503, f"can't start FFmpeg: {e}") from None
        if on_start:
            on_start(proc)

        async def body():
            try:
                while True:
                    chunk = await anyio.to_thread.run_sync(proc.stdout.read, 256 * 1024)
                    if not chunk:
                        break
                    yield chunk
            finally:  # client went away (seek, stop, closed tab) or stream ended
                if proc.poll() is None:
                    proc.kill()
                proc.wait()

        return StreamingResponse(body(), media_type=media_type, headers={"cache-control": "no-store"})

    @app.get("/api/images/{rel:path}")
    def image(rel: str):
        base = paths.images.resolve()
        p = (base / rel).resolve()
        if os.path.commonpath([str(p), str(base)]) != str(base) or not p.is_file():
            raise HTTPException(404, "no such image")
        return FileResponse(p, headers={"cache-control": "public, max-age=604800"})

    # -- theatre mode: the TV app's page for PCs at a TV (tv/ built), before the web UI so "/" doesn't swallow it.
    # Starlette's mount doesn't match "/theatre" without the slash (it would fall through to the web UI), and the
    # page's ./assets paths only resolve under the slash.
    if theatre_dir and (theatre_dir / "index.html").is_file():
        @app.get("/theatre", include_in_schema=False)
        def theatre_slash():
            return RedirectResponse("/theatre/", status_code=308)

        app.mount("/theatre", TheatreFiles(directory=theatre_dir, html=True), name="theatre")

    # -- web UI (the built React app), if present
    if web_dir and (web_dir / "index.html").is_file():
        app.mount("/", SpaFiles(directory=web_dir, html=True), name="web")

    return app
