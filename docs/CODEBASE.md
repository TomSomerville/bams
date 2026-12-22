# BAMS codebase map

What each file does, how the pieces connect, and where to change things. For *why* things are the way they
are, see [STATUS.md](STATUS.md) §3 (decisions) and [PLAN.md](PLAN.md). For *who did what recently*, see the
STATUS.md §8 Work log.

> Several agents edit this repo. This map can lag the code; when they disagree, trust the code and update this
> file as part of finishing your work (see CLAUDE.md, "Multiple agents work on this repo").

---

## 1. Tree

```
bams/
├── CLAUDE.md                  Rules + pitfalls for Claude sessions (auto-loaded)
├── CLAUDE.local.md            NOT IN GIT (ignored): the owner's machines, addresses, key locations (auto-loaded)
├── README.md                  Project intro, how to run
├── LICENSE                    MIT
├── .gitignore / .gitattributes   (LF line endings everywhere; data/, .venv/, node_modules/, dist/, local files ignored)
├── .claude/launch.json        NOT IN GIT (ignored): preview-pane servers ("web" :5173, scratch servers on :8485+)
├── .claude/skills/            NOT IN GIT (ignored): bams-server (SSH to the owner's server), tv-connection (sdb to the TV)
├── tools/privacy_check.py     Pre-commit check for personal/sensitive content (docs/SECURITY-PRACTICES.md)
│
├── docs/
│   ├── PLAN.md                Architecture, how Plex works, metadata licensing, phases
│   ├── STATUS.md              Build status, requirements, decisions log, dev environment
│   ├── CODEBASE.md            ← this file
│   ├── FORMATS.md             Every container/codec/subtitle/music format: browser support + BAMS handling
│   ├── READ-ONLY.md           How media folders are kept read-only (code + OS setup per platform)
│   ├── SECURITY-PRACTICES.md  What must never be committed, where personal details go, the pre-commit check
│   └── THEATRE.md             Theatre mode for a PC at a TV: using it, automatic sign-in, Chrome kiosk at start-up
│
├── server/                    ── Python server (FastAPI + SQLite) ──────────────────────────
│   ├── pyproject.toml         Package "bams"; deps: fastapi, uvicorn, httpx, guessit; dev: pytest
│   ├── README.md              Server usage, CLI, API table
│   ├── bams/
│   │   ├── __main__.py        CLI entry (`python -m bams …` / `bams …`): serve, library, scan, tmdb-key, user, status; `_web_dir` / `_theatre_dir` find the built pages
│   │   ├── app.py             FastAPI app: bootstrap, serialisers, LoginRequired middleware, ALL HTTP routes, SPA hosting (web UI at `/`, the TV page at `/theatre/`: `TheatreFiles`)
│   │   ├── auth.py            Accounts: scrypt hashes, users CRUD (last-admin rules), must-change-password, TOTP two-step codes, sessions (hashed tokens), Throttle
│   │   ├── devices.py         Apps on other devices (the TV): LinkCodes (code + secret, approve, poll), Tickets (signed
│   │   │                      media-path tickets), split_ticket_path, TV_AGENT
│   │   ├── security.py        Sign-in waits/lockout + sign-in log (security.db), IP allow/block policy, Gate middleware (IP check + traffic record)
│   │   ├── netflow.py         Traffic log: background writer of JSON-lines files under a size cap, backwards reader/search, folder check
│   │   ├── watch.py           Watch state: record_progress, set_watched, annotate (counts, `watchlist` flags), next_episode, continue_watching, hide_continue (take a title out of it), thresholds (admin settings); the watch list (LISTABLE, add_to_list, remove_from_list, watch_list)
│   │   ├── holidays.py        Upcoming/Recent Holiday: 16 holidays (US + more) computed locally (fixed dates, nth weekdays, Easter computus, Hanukkah from Hebrew-calendar arithmetic, Lunar New Year table 2020–2050); next_and_recent(today) (today counts as upcoming); titles(con) = holiday → movie/episode ids from words in title/tagline/overview + TMDB keywords, with `holiday_tags` overrides, cached in memory until items or tags change; of_item / set_tag; upcoming(today, days); songs(con) = holiday → track ids (song/album titles, genre tags, `SONG_WORDS` carols; own cache) for Music Home
│   │   ├── subtitles.py       Subtitle tracks (embedded + sidecars incl. VobSub .idx/.sub, language labels), WebVTT
│   │   │                      conversion + cache, shift(), burn_source() (what stream paints on)
│   │   ├── opensubtitles.py   OpenSubtitles.com: Client (the server's API key, USER_AGENT, throttle), the admin's key +
│   │   │                      optional account (status, save_key, sign_in token cache), lookup/search (TMDB/IMDb id +
│   │   │                      moviehash, else name), download → data dir, tracks() ("d<n>"), remove()
│   │   ├── config.py          Data-dir resolution, Paths, ports, VIDEO_EXTS, AUDIO_EXTS, art file names, skip-folder lists
│   │   ├── db.py              SQLite schema (v1 + migration steps to v15), connect(), migrate(), Tx, settings, JSON helpers
│   │   ├── readonly.py        Read-only media access + the audit-hook guard + walker (+ side files) + quick_hash + read_text
│   │   ├── library.py         Library CRUD, folder validation, guard refresh, describe() for the API, order (ORDER, listed, reorder)
│   │   ├── scanner.py         scan_library(): walk → diff → parse → link → probe (music: probe before parse/link)
│   │   ├── parse.py           Filename/folder → Parsed (show/season/episode or movie). Pure functions; every name is read through `_read` (guessit, with hyphenated words kept whole: `_protect`); `_show_dir`/`_show_dir_at` pick the folder that names the show (`title_folder` for Fix match); `guess()` = Auto fill's best guess when the rules can't place a file; `edition_of` reads an edition ("No Laugh Track", "Director's Cut", Plex's `{edition-…}`) from a show folder or a movie's name, only when set apart from the name; `country_tag` makes a show's country tag ("(US)", "UK") its edition, `edition_country` turns it back into TMDB's code
│   │   ├── items.py           Item graph: get-or-create show/season/episode/movie (an edition is its own title: key `<title>~<edition>`, name `edition_name` "M*A*S*H (No Laugh Track)"), link files (a re-read file copies its watched state to its new item), merge, cleanup, a title's missing files (`missing_files`, `remove_files`)
│   │   ├── identify.py        Files identified by hand (files.manual, {skip} = don't place, kept = off the Unrecognized list): parsed_for() (scanner), from_name() (rules, then Auto fill guess), store(), keep(), replace_unplaced(), TMDB/IMDb link lookup, names for suggestions
│   │   ├── duplicates.py      Settings → Possible duplicates (`report`), Split out a merged show name (`show_names`, `split_show`) or movie file (`split`, `split_readings`: its own name, else its folder's when the file is named like the movie; hand identification with `apart`, `is_apart`/`APART_SQL` for the matcher)
│   │   ├── matcher.py         TMDB matching + metadata/artwork fill + refresh + merge duplicates (never an `apart` title); a show's picked episode order (`episode_group`, `group_seasons`, `set_episode_group`); movie keywords into `items.extra.keywords` (with the match, else `fill_keywords`: 50 per scan); `restore_images`: pictures the library names but the data dir lost, downloaded again each scan
│   │   ├── tmdb.py            TMDB HTTP client (Bearer or api_key), throttle/retry, image cache download (`image`; `restore`: again from a cached path), episode groups
│   │   ├── probe.py           ffprobe discovery + JSON → compact summary (codecs, resolution, HDR + DV profile, sar +
│   │   │                      field_order via geometry(), tracks); video_geometry() for older probes
│   │   ├── stream.py          Playback plan (direct play / direct stream file|remux / transcode), FFmpeg remux,
│   │   │                      video transcode (encoder detection, GPU decode, all-GPU filters for NVENC/QSV/
│   │   │                      VAAPI/AMF + failure memory, output_size, filter chain, tone-mapping, subtitle burn-in,
│   │   │                      transcode_cmd, hls_cmd; audio_lags() → split_audio), keyframes() (index + _index_agrees, else a full read) + hls_copy_cmd; Dolby pass-through (PASSTHROUGH_AUDIO);
│   │   │                      music: plan_audio() + audio_cmd() (any audio → AAC fMP4, or FLAC)
│   │   ├── music.py           Music: parse_track() (tags + folder layout), parse_cue_tracks(), link_tracks(), album_alias(),
│   │   │                      rollup(), fill_artwork() (folder art wins, picked up when added later; poster_src)
│   │   ├── cue.py             CUE sheets: parse() → CueSheet/CueFile/CueTrack (start/end s), file_for(), splits()
│   │   ├── playlists.py       Imported .m3u/.m3u8/.pls: parse(), import_files() (per root, follows the files), resolve() (entries → tracks)
│   │   ├── user_playlists.py  Playlists made in BAMS (private per account): track_ids() (an artist/album/track → tracks in play order), create/update/add (each track once)/set_tracks/delete
│   │   ├── music_match.py     Music identification: match_album/match_artist/match_music_library (MusicBrainz & co.),
│   │   │                      _artist_by_songs (same-named artists told apart by their songs; ARTIST_RULES retries),
│   │   │                      merge_same_release/merge_albums, refresh after REFRESH_AFTER, lost downloaded art fetched again (`poster_src.lost`)
│   │   ├── musicbrainz.py     HTTP clients: MusicBrainz (1 req/s, shared; releases, artists, recordings), Cover Art Archive, ListenBrainz (top_recordings), Wikidata/Wikipedia/Commons
│   │   ├── hls.py             HLS sessions of variants (sizes / copy): segments on demand, restarts, reaper (sleep/wake), limit,
│   │   │                      copy runs' pieces published as segments (_publish), Keyframes cache
│   │   ├── keyindex.py        Keyframe times from a file's own index (MKV Cues, MP4/MOV sample tables), for stream.keyframes
│   │   ├── jobs.py            run_scan() (scan + match/identify + record) and the Scheduler (worker + timer threads, scan progress)
│   │   └── fsbrowse.py        Server-side folder listing for the UI folder picker (names only)
│   └── tests/                 pytest: 346 tests, see §7
│
├── web/                       ── React 19 + Vite + TypeScript UI ──────────────────────────
│   ├── index.html · vite.config.ts (port 5173, /api proxy → :8484, polling watcher) · tsconfig.json
│   ├── phone/index.html · vite.app.config.ts   The Android app's own pages: `npm run build:app` → dist-app (git-ignored), bundled into the APK
│   ├── test/localNames.test.mjs  `npm test`: Local Files' names, grouping and next episode (node --test)
│   ├── public/                favicon.png, brand/ (logo cut-outs used by the sidebar)
│   └── src/
│       ├── main.tsx           Mount: BrowserRouter > AuthProvider > SettingsProvider > MusicProvider > App; font import; "start in theatre mode" redirect (`bams.startTheatre`, not with `?web`)
│       ├── auth.tsx           AuthProvider/useAuth: sign-in + first-admin screens until signed in; re-keyed per user
│       ├── App.tsx            Routes + layout (Sidebar, ConfigBanner, TopBar); /play/:id is full-screen
│       ├── api.ts             fetch wrapper (ApiError; a 401 fires SIGNED_OUT) + TypeScript types for every server shape
│       ├── useApi.ts          useApi<T>(path) → {data, error, loading, reload}
│       ├── settings.tsx       SettingsProvider: server TMDB status (configured/last4), serverError
│       ├── random.tsx         Play Random: VideoQueueProvider/useVideoQueue (video queue the player follows, sessionStorage; `untracked` for a holiday Shuffle: the player sends no progress when reached with navigation state `shuffle`), PlayRandomButton
│       ├── music.tsx          MusicProvider/useMusic: the one <audio>, queue, play/seek (file vs transcode), Media Session; in the Android app (0.2.1+) AppMusicProvider: the app's player plays (musicStream, ticket URLs), the page shows its state
│       ├── tmdb.ts            keyKind() (token vs api key), TMDB signup URL
│       ├── servers.tsx        Other BAMS servers of this browser (localStorage `bams.servers`): connect (hello + /api/auth/token), direct calls with bearer + ticket links (`rewrite`), RemotesProvider, `/r/:rid` RemoteScope, useScope (call/media/to/libName), useSources + useEverywhere (Home/Search); this browser's names, hidden flags and order for each server's libraries (`setLibrary`, `setLibraryOrder`; `describe` applies the order)
│       ├── everywhere.ts      Home rows (`homeSpecs`) and Search across every server, and how answers merge (newest, interleave, Continue Watching by `last_watched_at`, genres, the watch list by `listed_at`: `listedOrder`; `listedLook` = how an entry looks); SHARED with the TV app (no React/router)
│       ├── subtitleLangs.ts   OpenSubtitles' language list, names, the default pick; SHARED with the TV app (no React/storage)
│       ├── homeRows.ts        Home's rows: defaultRows(libs, genres, list) (default order, labels; `watchlist` after `continue`; one `genre:<name>` row per genre) + homeRows(saved, libs, genres, list) (user order merged with what exists; an old `genres` entry expands in place); `listName` / `WATCHLIST_NAME` ("My Watch List")
│       ├── format.ts          sxe(), fmtRuntime(), fmtSize(), seasonsLabel(), subLabel(), PLAY_LABEL, recordsLabel(),
│       │                      sortSingles()/singleNote() (the TV app imports these: no React/router/storage)
│       ├── quality.ts         The quality line under a playing song ("FLAC · 24-bit / 96 kHz", "MP3 · 320 kbps", "ALAC … → AAC 256 kbps"): fileQuality(), qualityLine(playback, converted); SHARED with the TV app and the phone pages (no React)
│       ├── android.ts         The Android app's bridge (`window.bamsAndroid`, WebMessageListener) and the iPad app's (`window.bamsApp`, same messages; `iosHas(feature)`): inApp, appPlatform, appDevice ("phone"/"iPad"), appDownloads (Android only), appAtLeast, appPlaysMusic / appVideoFullscreen (Android: version gates; iPad: features), app(type, args), appApi (info, download, status, remove, location, Wi-Fi only, open Downloads/Servers), DOWNLOADS_CHANGED, unplayableAudio(); SHARED with the phone pages (no React)
│       ├── phone/             The Android app's own pages (offline, bundled in the APK; HashRouter): lib.ts (catalog + manifests → one library per server, pictures as /dl/<sid>/images/…), App.tsx (shell, online/offline banner, music bar from the app's player; loadLibrary: manifests one by one in pieces, only changed ones), pages.tsx (Downloads, Movies, TV Shows, Music (+ Shuffle All: every downloaded song), title/album/artist/playlist pages, Servers, start screen)
│       │   ├── LocalPage.tsx  Local Files (0.2.16): tabs Home / Shows / Movies / Music / Folders (`?tab=`), folder picking, rescan
│       │   ├── local.ts       the app's scan → a library like a server's (server id `local`), continueWatching, upNext, localApi (bridge calls)
│       │   └── localNames.ts  what a file is from its name and folders (episodeName, movieName, isExtra, mainArtist); no regex lookbehind
│       ├── styles.css         Whole theme: palette tokens (from the logo), layout, every component
│       ├── components/
│       │   ├── Sidebar.tsx    Logo, Home, the watch list (`/watchlist`, the user's name for it), this server's libraries under its name (`/api/hello`, reloaded on `bams:server-name`) in the admin's order (admins drag to reorder), each other server's shown libraries under its name (`RemoteLibraries`: anyone drags; order kept in this browser), Downloads (Android app only), Settings
│       │   ├── Accounts.tsx   Switch account (sidebar button above Settings → dialog): accounts signed in on this browser (`/api/auth/accounts`), switch with no password, add one (name + password + two-step code), sign one out of this browser; the page reloads at "/" after a switch
│       │   ├── HolidayTags.tsx  Admins: a movie's/episode's holidays, each Auto / In / Out (`/api/items/{id}/holidays`)
│       │   ├── useReorder.ts  Drag-to-reorder hook (pointer + arrow keys, drop line): music queue, sidebar libraries, Home rows
│       │   ├── TopBar.tsx     Search box (live → /search), "Scanning…" pill from /api/status, account menu (Theatre mode → /theatre/, not in the phone app)
│       │   ├── TheatreSettings.tsx  Settings → This browser → Theatre mode: open it, start this browser in it, start-up lines (Mint/Windows) with this address
│       │   ├── AccountSettings.tsx  Your account (password + confirm, sign out) + admins' "Who can sign in" (users CRUD)
│       │   ├── RemoteSettings.tsx  Settings → Other BAMS servers: connect form, per-server card (rename/hide libraries, sign in again, disconnect)
│       │   ├── ServerNameSettings.tsx  Settings → This server → Server name (admins; saving fires `SERVER_RENAMED` for the sidebar)
│       │   ├── HomeSettings.tsx  Your Home page: banner pref + rows on/off and order (drag/arrow keys/▲▼), reset → `home_rows` pref
│       │   ├── PasswordInput.tsx  Password field with a show/hide button (sign-in, setup, accounts)
│       │   ├── WatchSettings.tsx  Playback card: "started after" seconds and "watched at" %
│       │   ├── SecuritySettings.tsx  Settings → Security: wrong-password threshold, account locks, IP lists, sign-in log, traffic log
│       │   ├── Duplicates.tsx  Settings → Possible duplicates (admins; `GET /api/duplicates`, links to each title)
│       │   ├── Identify.tsx   UnrecognizedFiles list (all libraries or one) + IdentifyForm (link lookup, fields with suggestions, undo)
│       │   ├── Combo.tsx      Text field with as-you-type suggestions (keyboard + mouse)
│       │   ├── ConfigBanner.tsx  "TMDB key not configured" (admins) → /settings#tmdb; "can't reach server"
│       │   ├── Row.tsx        Horizontal shelf with arrow buttons (`sub`, `actions`, `empty`: Music Home)
│       │   ├── Fireplace.tsx  The fireplace: looping yule log (public/fireplace.mp4, credit kept on screen) full screen over everything (portal); open = navigation state `fire` (useFireplace, Back closes; asks Fullscreen from the tap), wake lock + app bridge `keepAwake` (0.2.11+); FireplaceButton in FullPlayer and NowPlaying
│       │   ├── Cards.tsx      PosterCard (+ WatchMarks, hover bookmark), ListToggle (on/off the watch list: button / round icon / small icon), ListedCard + listedPage (a watch list entry), ContinueCard (picture → play, name → show, episode line →
│       │   │                  its season; long press / right-click → ContinueMenu "Remove from Continue Watching",
│       │   │                  useLongPress), AlbumCard, ArtistCard, ItemCard, PlayBadge
│       │   ├── NowPlaying.tsx Bottom bar: track (+ quality line), prev/play/next, seek, volume, queue panel (drag/arrow-key reorder), stop; on phones (≤720 px) tapping it opens FullPlayer
│       │   ├── FullPlayer.tsx Full-screen player (phones): art, song/artist/album links, quality, add to playlist, queue, seek, controls; open = navigation state `player` (useFullPlayer, Back closes); shared by NowPlaying and the phone pages' bar; `useAppPlayerRequest`: the Android app's music notification opens it (bridge `bams:player` → `takePlayer`, 0.2.14+)
│       │   ├── Playlists.tsx  Your own playlists: AddToPlaylist (button / small icon) → AddToPlaylistDialog (pick one or make one), NewPlaylistDialog, EditPlaylistDialog, PlaylistForm
│       │   ├── Download.tsx   Android app only: DownloadButton (item / playlist / user_playlist; state from the app, audio warning, remove), useAppInfo
│       │   ├── PhoneSettings.tsx  Android app only: Settings → This phone (storage volume, Wi-Fi only, space used, Downloads, Servers)
│       │   ├── MusicFixMatch.tsx  Modal: MusicBrainz search → POST /api/items/{id}/music-match
│       │   ├── MusicSettings.tsx  Music identification on/off + converted-music format (AAC/FLAC) card
│       │   ├── TranscodeSettings.tsx  Playback card: encoder in use, CPU/GPU choice (EncoderChoice), conversion limit
│       │   ├── Art.tsx        Poster / Backdrop with gradient fallback when there's no artwork
│       │   ├── FolderPicker.tsx  Modal: browse server folders via /api/fs/browse
│       │   ├── EpisodeOrder.tsx  Modal (admins, show page): TMDB's episode orders (GET /api/items/{id}/episode-orders) → PUT /api/items/{id}/episode-order
│       │   ├── FixMatch.tsx   Modal: the title's folders on the server (/api/items/{id}/folders) + TMDB search → POST /api/items/{id}/match
│       │   ├── FindSubtitles.tsx  Player dialog "Check OpenSubtitles": language, results (made for this file first), pick → track; downloaded ones: use/remove (`.find-subs*` CSS: a scrolling downloads box, compact on phones)
│       │   ├── OpenSubtitlesSettings.tsx  Settings → Playback: the server's OpenSubtitles API key (like TMDB's) + optional account
│       │   ├── TmdbSettings.tsx  TMDB key card (save = server-verified; test; replace; remove)
│       │   └── Icon.tsx       Inline SVG icon set
│       └── pages/
│           ├── Home.tsx       Hero + rows (Continue Watching, the watch list, Recently Added, libraries, Top Rated, one row per genre from /api/genres) in the user's order (homeRows.ts)
│           ├── HolidayPage.tsx  /holiday/next|recent: a Home holiday row's "See all": every server's movies and episodes about it (useEverywhere + holidayOrder), kind chips; under Episodes a Shuffle chip (this server's episodes about it → the video queue)
│           ├── Library.tsx    /library/:id grid, sort, filter chips (Upcoming / Recent holiday, admins' Unidentified = `match_status=pending,unmatched`, clicking one opens Fix match; admins' Duplicates = `duplicates=true`; genres); admins: Unrecognized tab (?tab=unrecognized) (music libraries → MusicLibrary)
│           ├── Detail.tsx     /title/:id[?season=<season id>[&episode=<id>]]: show (season tabs → episodes, watched + watch list toggles; `episode` picked out) or movie (Resume, admins' `ShowNames` (split a show name out); episodes list their file paths; TechInfo with `FileHead` (file name + path; one box per file when there are several, admins' Split out)); watch list buttons; admins: `MissingFiles` (files gone from disk → Remove from BAMS), Episode order (shows); music → MusicDetail
│           ├── Watchlist.tsx  /watchlist: every server's watch list as one grid (useEverywhere + listedOrder), sort, kind chips, rename (`watchlist_name` pref), empty state
│           ├── MusicHome.tsx  A music library's Home tab: Recently Added, Released This Week, Upcoming Holiday sections (GET …/music-home), each with Shuffle (…/music-home/<section>/random → playRandom)
│           ├── Music.tsx      MusicLibrary (Home (default, no `view`)/Artists/Albums/Playlists/Genres tabs, kept in the address as `view`/`genre`; TopSongs + `/top-songs/:id`: your playlists + New playlist, then imported), artist page, album page + TrackList (add-to-playlist / download icons; `edit`: drag + take out), Fix match,
│           │                  PlaylistPage (/playlist/:id, Make a copy), UserPlaylistPage (/my-playlist/:id), PlaylistCard + cover Mosaic
│           ├── Player.tsx     /play/:id (keyed by id, inside a lasting `.player-stage` that is what goes full screen): file/remux/transcode, HLS (copy remux, Auto ABR), resume + progress, up-next
│           │                  (at the end and CREDITS = 30 s before it; next-episode button), skip +30 / −10 s (SKIP_*),
│           │                  sound / subtitles / quality menus, canDecode() fallback, keyboard; sleep mode (SLEEP_MORE,
│           │                  location.state.sleep), "Check OpenSubtitles…" (FindSubtitles, found/dropped tracks)
│           ├── Search.tsx     /search?q= (shows & movies, artists, albums, tracks)
│           └── Settings.tsx   Admins: libraries, unrecognized files, possible duplicates, TMDB, music, playback, accounts. Viewers: their account only
│
├── tv/                       ── Samsung TV app (Tizen web app, React + Vite + TS; tv/README.md; also the Fire TV app's page and theatre mode's, served at /theatre/) ──
│   ├── tizen/config.xml       Manifest (app id BAMSmedia1.BAMS, privileges, pointing-device-support off) + icon.png
│   ├── vite.config.ts         Build as ONE classic deferred script (IIFE, ES2019): Tizen loads it from file://
│   ├── scripts/wgt.mjs        Stage dist + manifest, sign with Tizen Studio profile (TIZEN_PROFILE, "BAMS"), --install/--run/--release
│   ├── scripts/test.mjs       `npm test`: builds tv/test into one page, runs it in headless Chrome/Edge (CHROME_PATH) at 1920×1080, prints results
│   ├── test/                  nav.test.ts (spatial navigation on fixture pages with the app's CSS), hold.test.ts (holding OK), subtitles.test.ts (WebVTT parsing, the cue on screen at a time, Timing), avplay.test.ts (an overtaken AVPlay load leaves the player alone; fake webapis.avplay), firetv.test.ts (Fire TV bridge, ExoEngine incl. stalls and app-side pauses, soundToAac, device caps; fake bridge), pckeys.test.ts (PC/remote keys, type-to-search), harness.ts (test/eq/mount), run.ts, index.html
│   └── src/
│       ├── App.tsx            Phases (connect → link → main; adding another server), screen stack (routes carry `rid`; `root` lights the rail) + focus restore (`useFocusOnReady` → `settleFocus`), the one keydown handler (music media keys)
│       ├── music.tsx          The TV's music player (one <audio>, queue, CUE stretches, conversion fallback; jump/move/remove for Up next); MusicProvider in main.tsx
│       ├── random.tsx         Play Random: the video queue (module store, sessionStorage; queueNext for the player; `startQueue`, `untracked`: a holiday Shuffle, kept nowhere when the player route has `shuffle`), PlayRandomButton
│       ├── Queue.tsx          "Up next" panel ([data-trap]): rows with ▲ ▼ ✕, OK plays; video queue (Player) and music queue (NowPlaying)
│       ├── api.ts             Server address, bearer token, fetch wrapper, media ticket + media() URL rewriting; other servers of this TV (extras: apiFor/mediaFor(rid), checkExtras, sources() for everywhere.ts)
│       ├── platform.ts        Which device: tizen / firetv / theatre (served at /theatre/) / dev; pc(); `local`/`session` storage with `bams.theatre.` keys in theatre mode
│       ├── pckeys.ts          PCs: PC and remote keys → the remote's codes (press), Home/Menu/Search actions, type-to-search, Media Center shortcuts, Media Session, Back history trap (spare entries added only during a key press or click: TRAP_DEPTH); key watcher for Settings' remote test
│       ├── scale.ts · pointer.ts  PCs: zoom the 1920-wide page to the window (--page-h, pageZoom) · the mouse (pointer shown while moving, hover focus, wheel, hidden-pointer clicks go to the focused element)
│       ├── nav.ts             Spatial navigation (reveal() works in unzoomed pixels: layoutRect; arrows → nearest focusable; rows remember focus; [data-group]/[data-entry]/[data-trap]; rail [data-side]: only Left enters, Right returns to the last page element; music bar [data-cover]; settleFocus: focus a screen once its content arrives)
│       ├── hold.ts            Holding OK: on a [data-hold] element a long press sends "contextmenu" instead of a click (key-up before HOLD_MS = press; repeats = hold, for remotes without key-ups); App.tsx calls okDown/okUp
│       ├── tizen.ts           Key codes, registerKeys, exit, device name, the TV's IP (webapis, else tizen.systeminfo; on a Fire TV the bridge's); a theatre PC's name from the user agent
│       ├── firetv.ts          Fire TV bridge: window.BamsAndroid (device info + FireCaps, exit, player calls) and window.bamsHost (keys, player events incl. `stalled`); no-op elsewhere
│       ├── engine.ts          AvplayEngine (webapis.avplay) / ExoEngine (Fire TV, ExoPlayer via the bridge) / VideoEngine (<video> + hls.js) behind one interface (AvplayEngine.load hands the player over once overtaken: `loads`; ExoEngine also reports `onStall` and `onPaused`)
│       ├── plan.ts            What the TV decodes (TV caps, Fire TV device caps incl. sizes, a PC's browser asked like the web's canDecode) → direct / remux / convert; convertHeight, pickFile, pickAudio; soundToAac (a Fire TV's stuck Dolby sound → retry as AAC)
│       ├── vtt.ts             Text subtitles: parseVtt (the server's WebVTT → cues), cueAt (the cue at a player time, with the Timing control)
│       ├── prefs.ts           Per-TV settings (always convert, DTS, languages, subtitle delay, theatre Quality)
│       ├── ListMenu.tsx       Hold-OK menu: on/off the watch list (`setListed` on the item's server), `useListName`
│       ├── PlaylistMenus.tsx  Your own playlists: HoldMenu, AddToPlaylistMenu, NewPlaylistMenu, EditPlaylistMenu, PlaylistTrackMenu (move up/down, take out)
│       ├── Rail.tsx · Cards.tsx (Poster: `look` for watch list entries, `onHold`) · Icon.tsx · format.ts · keys.ts · styles.css (1920×1080 10-foot UI)
│       └── screens/           Connect, Link (code + QR / password; also for adding a server), Home (+ ContinueMenu: hold OK on a Continue Watching card) + Search (everywhere.ts), Watchlist (every server's list; hold OK: take off), Library, Detail (watch list button; hold OK on an episode: ListMenu), Holiday (route `holiday`: a holiday row's "See all", beside its title or as its last card; All/Movies/Episodes chips, Shuffle under Episodes), Accounts (theatre mode only: switch / add / sign out accounts kept on this PC), Music (library tabs incl. your playlists, artist/album/playlist + your playlist (`my-playlist`), hold OK on a song: add to a playlist; NowPlaying bar + quality line), Library (holiday chips beside the genres), Settings (other servers), Player (+ sleep mode: route `sleep`; a PC: Quality menu (`qualityFor`/`sizesFor`, forces `convert` in `begin()`); FindSubs = Check OpenSubtitles; Subtitles menu: Remove beside a downloaded subtitle, for whoever downloaded it or an admin; `begin()` stops when a later start or leaving made it stale (`starts`): the TV has one AVPlay; `fail()` restarts a stream that played 10 s+ the same way once a minute before falling back)
├── firetv/                   ── Fire TV app (Fire OS 6+): Android shell around the tv/ page (firetv/README.md) ──
│   ├── build.mjs              `cd tv && npm run firetv [-- --install --device <ip> --run --release]`: Gradle build, adb install, release APK → dist/BAMS-FireTV-<v>.apk
│   ├── app/build.gradle.kts   copies tv/dist into assets/www each build; version from tv/package.json; release signing from keystore.properties (git-ignored)
│   ├── app/src/main/java/media/bams/firetv/
│   │   ├── MainActivity.kt    full-screen WebView over ExoPlayer's view; see-through page while playing; Back/OK/media keys → page (Samsung key codes); OK on a text box = simulated tap (keyboard); onStop/onStart park/unpark the player
│   │   ├── Bridge.kt          window.BamsAndroid: device name/model/IP/version + caps, exit, player load/play/pause/seek/stop
│   │   ├── Video.kt           ExoPlayer (one per load) under the page; events back to the page (firetv.ts FirePlayerEvent); its own text tracks off (the page draws subtitles); `park`/`unpark` release it in the background and remake it paused; `watch` sends `stalled` after 8 s stuck while playing
│   │   ├── Diag.kt            the app's own log on the device (`bams-tv.log` in its external files folder, read over adb): lifecycle, keys + the page's answers, player, page errors, watchdog
│   │   ├── Watchdog.kt        restarts the app when its main thread (20 s) or the page's script (30 s) stops answering; keeps when/what/where for Settings → About (`FireInfo.restarted`)
│   │   └── Caps.kt            what this device decodes (Android codec list + audio output) in BAMS probe names, with sizes
│   └── art.py                 launcher icons + TV banner from the logo (Pillow)
├── android/                  ── Android phone app (Android 8+): the server's web UI + downloads, offline pages (android/README.md) ──
│   ├── app/build.gradle.kts   copies web/dist-app into assets/app each build; version `bamsVersion` (gradle.properties); release signing from keystore.properties (git-ignored)
│   └── app/src/main/java/media/bams/phone/
│       ├── MainActivity.kt    WebView: the server's page or the app's own (WebViewAssetLoader /app/, /dl/ pictures); finds a server at start, falls back to Downloads when its page fails; full-screen video (the web player's, bridge `videoFullscreen`, 0.2.2: bars hidden, landscape); `open=player` (the music notification, 0.2.14): keeps the page, holds the request for `takePlayer`, Back (out of full screen first), insets
│       ├── Updater.kt         the app updates itself: newest BAMS-Android-<v>.apk in the GitHub releases, checked against GitHub's digest, PackageInstaller; asked once a day; Downloads has a button (phone/pages.tsx AppUpdate)
│       ├── Bridge.kt          window.bamsAndroid (origin rules: the app's servers + its own pages): download/status/remove/info/settings; own pages only: library, servers, playVideo, music, Local Files (localLibrary, localScan, localAddFolder, localRemoveFolder, localWatched)
│       ├── Servers.kt         servers by `/api/hello` id, each with every address (home/away), reach() tries them; cookie sign-in shared between addresses
│       ├── Store.kt           downloads catalog: roots (what was asked for + manifest) and files (each once, ref-counted), status, library() (roots with a manifest `stamp`, not the manifests); location / Wi-Fi only settings; targets() (many files' paths, storages asked once); summary() (what the app needs of a manifest, streamed with JsonReader), manifestPiece() (the pages fetch manifests in pieces); add() again = Update (drops files no longer listed)
│       ├── DownloadService.kt foreground service: one file at a time, HTTP Range resume, Wi-Fi only wait, pictures + subtitles, notification
│       ├── PlayerActivity.kt  offline video (ExoPlayer + PlayerView, downloaded WebVTT subtitles, resume, next episode, picture-in-picture, sleep mode)
│       ├── PlayerControls.kt  its controls, like the web player's (0.2.17): bars, timeline, menus (subtitles, sound, speed), notes, up next, messages; icons copied from web Icon.tsx
│       ├── MusicService.kt · Music.kt  the app's one music player (Media3 session: screen off, lock screen): downloaded tracks (`play`) and music streamed from a server's page (`stream`); the pages' controller for it
│       ├── Streams.kt         streamed tracks by queue key; Streams.Player (ForwardingPlayer): converted tracks seek by starting over (`?t=`), report time/length, not "live"; fallback to the conversion; SEEK session command; shuffle plays the current song first (shuffleFromCurrent)
│       ├── Progress.kt        where you stopped offline, sent to the server when reached
│       ├── Local.kt           Local Files: picked folders (Android's picker, read-only), scan, `local.json` (ids that survive a move), lengths/tags, pictures in the app's storage (`/dl/local/images/…`)
│       └── Volumes.kt · Caps.kt · Http.kt · App.kt   storage volumes (phone / SD card), decoders, HTTP with cookie/bearer, singletons + events
├── ios/                      ── iPad app (iPadOS 15+, TrollStore): the server's web UI, no downloads (ios/README.md, docs/IOS-PLAN.md) ──
│   ├── project.yml            XcodeGen project (made in CI, no .xcodeproj in git): bundle `media.bams.ios`, `MARKETING_VERSION` = the app's version, iPad only; BAMS/app = web/dist-app (copied in CI, git-ignored)
│   └── BAMS/
│       ├── AppDelegate.swift  `App`: servers, version, `features` (["fullscreen","music"]), user agent, `log` (NSLog "BAMS …")
│       ├── WebController.swift the WKWebView: finds a server at start, the app's pages at `bams-app://app/app/#/…` (start, servers, offline), a new web view per switch, cookies shared between addresses, full-screen video, links to other sites in Safari, crash reload, update offer (daily, not test builds) and hand-over to TrollStore (closes itself after)
│       ├── Bridge.swift       `window.bamsApp` shim at document start; messages checked by origin (the app's servers + its own pages); `AppPages` scheme handler for the bundled pages
│       ├── Music.swift        AVQueuePlayer: the app's own queue, next song preloaded, CUE stretches, whole-file conversion fallback (`audio?whole=1`), Now Playing + remote commands, interruptions, headphones out
│       ├── Updater.swift      newest BAMS-iOS-<v>.ipa across the GitHub releases (test builds: pre-releases too), SHA-256 checked
│       └── Servers.swift · Http.swift   servers by `/api/hello` id with every address; HTTP session
├── .github/workflows/ios-app.yml  builds the IPA on a macOS runner: test build (artifact, `test-build` marker, get-task-allow) on pushes to claude/ios-*, release build onto a release (+ SHA256SUMS) with a tag
├── web/public/help/tmdb.html   TMDB key guide with screenshots (img/), served at /help/tmdb.html; linked from TmdbSettings
├── deploy/                    Installers (see deploy/README.md; user guide docs/INSTALL.md)
│   ├── build.py               `build.py windows|deb|all [--skip-web] [--version X]` → dist/BAMS-Setup-<v>.exe, dist/bams_<v>_all.deb
│   ├── pins.json              pinned downloads + SHA-256: embeddable Python, WinSW, FFmpeg (fetched by the .exe, never bundled)
│   ├── requirements.txt       locked Python packages with hashes (uv pip compile --universal); used by both installers
│   ├── windows/bams.iss       Inno Setup script: install/update/uninstall, FFmpeg download, WinSW service, firewall, data-dir ACL
│   ├── windows/bams.cmd       installed CLI wrapper (BAMS_DATA_DIR=%ProgramData%\BAMS); bams.ico, wizard-small.png
│   ├── linux/debian/          control, postinst (user pick, /etc/default/bams, drop-in, venv from wheels, ufw), prerm, postrm
│   ├── linux/bams             /usr/bin/bams wrapper (runs as the service account); bams.desktop, bams.png
│   └── linux/bams.service     Hardened systemd unit (ProtectSystem=strict → media read-only by kernel), settings from /etc/default/bams
├── branding/logo/             Owner-supplied logo + transparent cut-outs (re-rendered by tools/brand_art)
├── branding/archive/          Old comic-style concept logos (PNGs gitignored, contact sheet kept)
├── tools/brand_art/rework.py  Redraws the logo set via local ComfyUI (render candidates → finalize picks)
├── tools/hwcheck/             Hardware check for choosing a server machine: bams-hwcheck.ps1 (Windows) / .sh (Linux) time video
│                              conversion (GPU/CPU via FFmpeg), media drive reads, network and memory, score them alike; read-only
└── data/                      (gitignored) dev data dir: bams.db, images/, logs/, backups/, cache/ (subtitles, keyframes, audio),
                               transcode/ (HLS segments, wiped at start)
```

## 2. Architecture

```
 Browser (React, web/dist served by the server at :8484, or Vite :5173 with /api proxy)
     │  JSON over /api/*     media bytes: /stream (Range) · /remux · /transcode (FFmpeg pipes) · /api/hls (segments)
     ▼
 app.py (FastAPI) ── per-request SQLite connection (db.connect)
     │                                   │
     │ library.py (CRUD, validation)     │ Scheduler (jobs.py)
     │ matcher.py (Fix match)            │   timer thread: every 30 s, queue libraries that are due
     │ stream.py, hls.py (playback)      │   worker thread: run_scan() one library at a time
     ▼                                   ▼
 SQLite (data/bams.db)  ◄──────  run_scan = scanner.scan_library → matcher.match_library (if TMDB key)
 Image cache (data/images/tmdb/…,      music: → music.fill_artwork → music_match (MusicBrainz, CAA, Wikimedia)
              data/images/music/…)  ◄── tmdb.image() / music._store_image()   │
                                                                    ▼
 Media folders (READ-ONLY) ◄── readonly.walk / open_ro / quick_hash · probe (ffprobe) · stream (ffmpeg)
                               audit hook blocks any write inside them
```

**Startup** (`app.bootstrap`): create the data dir → migrate the schema → install the audit hook → register
library roots as protected. Then `create_app` starts the Scheduler in the FastAPI lifespan.

**Every request** first passes `security.Gate` (outermost ASGI middleware): addresses the IP lists keep out get 403,
and every request, allowed or blocked, goes to the traffic log (`netflow.Netflow.record`, written by a background
thread) when it finishes.

**Every request to `/api/`** passes `LoginRequired` (plain ASGI middleware): the `bams_session` cookie, else an
`Authorization: Bearer` token (the TV app), else a media ticket path `/api/t/<ticket>/files|hls|images/…` (GET/HEAD: the ticket signs it in; other methods need
the cookie/bearer as usual, so a client keeping media links as ticket URLs can POST/DELETE them;
the path is rewritten to the real one, so routes and the traffic log never see the ticket) → `lookup_digest()`
(cached a minute per token, cleared on sign-out / password / user changes) → `auth.session_user` → the user dict in
`request.state.user` (+ `state.session` = the session's digest), else 401. An account with `must_change_password`
gets 403 `{must_change_password: true}` on everything but `MUST_CHANGE_API` (`/api/auth/password`, `/api/auth/logout`). Non-GET cookie requests whose Origin isn't this
host get 403 (bearer requests can't be forged by another site). `CORSMiddleware` (`*`, no credentials) sits between
`LoginRequired` and `Gate`. Routes take
`me=Depends(current_user)`; admin routes have `dependencies=ADMIN`. Public: `/api/auth/state|login|setup`, the
web UI, `/docs`.

## 3. Data model (`db.py`, schema v18)

| Table | Holds | Key columns |
|---|---|---|
| `settings` | key/value | `server_id` (`/api/hello` `id`, made once), `tmdb_key`, `tmdb_verified_at`, `language`, `music_lookup` ("1"/"0", default on), `music_output` ("aac" default \| "flac": what unplayable music is converted to), `max_transcodes` (0 = automatic), `watched_percent` (default 90), `resume_after` (s, default 30), `video_encoder` (an `stream.ENCODERS` id; absent = automatic), `opensubtitles_key` (+ `opensubtitles_verified_at`), `opensubtitles_user`/`opensubtitles_password` (optional account) + `opensubtitles_account` (JSON: level, downloads a day) |
| `libraries` | a library | `name` (unique), `type` movie\|show\|music, `scan_interval_hours`, `last_scan_at/status`, `sort_order` (v7: the admin's order; `library.ORDER`) |
| `library_roots` | its folders | `library_id`, `path` (absolute, as given) |
| `artist_popularity` | an artist's songs by listens worldwide | `item_id` (artist), `ranking` (JSON `[{mbid, title, listens}]`, best first, from ListenBrainz), `fetched_at` (asked again after 30 days) |
| `items` | **what something is** | `kind` movie\|show\|season\|episode\|artist\|album\|track, `parent_id` (season→show, episode→season, album→artist, track→album), music: `sort_title`, `disc_number`, `track_number`, `artist` (track performer if not the album artist), `duration` (s), `mbid` (MusicBrainz release/artist/recording), `extra` (JSON: release group, type, Wikipedia link, photo credit, `matched_by` tag\|search\|manual…), `poster_src` (v8, JSON: where the poster came from: `{from: folder, file, size, mtime_ns}` \| `embedded` \| `caa` \| `commons`, or `{from: null, checked}`); `title`, `parsed_title`, `title_key`, `year`, `season_number`, `episode_number`, metadata (`overview`, `genres` JSON, `rating`, `runtime`, `air_date` (episodes; albums since v19: the release day, `music.fill_release_dates`), `tagline`), ids (`tmdb_id`, `imdb_id`, `tvdb_id`), art (`poster`, `backdrop`, `still` = paths under data/images), `match_status` pending\|matched\|unmatched\|manual, `match_score`, `metadata_at` |
| `item_keys` | grouping aliases | (`library_id`, `kind`, `title_key`, `year`) → `item_id`; survives merges so renamed folders keep joining the same show. Merged albums: `kind='album'`, `title_key` = `music.album_alias(artist, album)` ("artistkey\|albumkey", names not ids) |
| `files` | **actual files** | `root_id` + `rel_path` ('/'-separated, relative to root), `size`, `mtime_ns`, `quick_hash`, `parse` JSON (incl. `v` = parser version; `manual: true` when identified by hand; music: `cues` = the folder's cue sheets as [rel, size, mtime], `cue` = {sheet, tracks} when split), `probe` JSON (`pv` = `probe.PROBE_VERSION`; `cuesheet` when the tags hold one), `available`, `missing_since`, `manual` (v6: JSON identification entered by hand, used instead of the name) |
| `file_items` | file ↔ items | many-to-many: one file can be several episodes; a movie can have several files (versions); a CUE image is several tracks, `cue_start`/`cue_end` (v8, s; end NULL = to the end of the file); a merged album's track can have several files |
| `playlists` | imported playlists (v8) | `library_id`, `root_id` + `rel_path` of the playlist file, `name`, `size`/`mtime_ns` (re-read when they change), `entries` JSON as written ({path, title, duration}), `missing` |
| `playlist_items` | playlist → tracks (v8) | (`playlist_id`, `position`) → `item_id`; rebuilt by `playlists.resolve` after every scan |
| `scans` | scan history | `trigger`, `status` ok\|partial\|error, `stats` JSON |
| `users` | accounts | `name` (unique, NOCASE), `password` (scrypt string from `auth.hash_password`), `is_admin`, `last_login_at`, `prefs` (v5: JSON display preferences, `auth.PREFS`), v9: `must_change_password` (0/1), `totp_secret` (base32, NULL = two-step off), `totp_last` (time step of the last code used), v14: `can_download` (0/1: downloads to the Android app; admins always, `auth.may_download`) |
| `user_playlists` | playlists made in BAMS (v15) | `user_id` (private to that account), `name`, `description`, `created_at`, `updated_at` |
| `user_playlist_items` | their tracks (v15) | (`playlist_id`, `position`) → `item_id` (a track; cascades when the track goes), `added_at` |
| `sessions` | signed-in browsers | `token` = SHA-256 of the cookie value, `user_id`, `last_seen_at` (sliding 30 days, refreshed hourly) |
| `subtitle_downloads` | subtitles downloaded for a file (v10) | `file_id`, `provider` ('opensubtitles'), `ext_id` (their file id; unique per file), `language`, `release` (label), `hearing_impaired`, `path` (relative to the data dir: `cache/subtitles/opensubtitles/<ext_id>.srt`, before 0.15.0 `subtitles/opensubtitles/…`; shared by files that picked the same one), `added_by`, `added_at`, `sidecar` (v13: the name "Download locally" saved it under next to the video, NULL = none) |
| `continue_hidden` | titles a user took out of Continue Watching (v11) | (`user_id`, `item_id` = a movie or a show), `hidden_at`: out while the title's latest activity is not newer |
| `watchlist` | each user's watch list (v12) | (`user_id`, `item_id` = a movie, show, season or episode), `added_at`; apps merge several servers' lists by it. Cascades with the user/item; `items.merge_titles` moves entries (`_move_watchlist`) |
| `holiday_tags` | admins' holiday overrides (v16) | (`item_id` = a movie or episode, `holiday` = `holidays.BY_ID` id), `tagged` 1 = always in, 0 = never; no row = automatic (words + TMDB keywords). Cascades with the item |
| `watch_state` | a user's state of a movie/episode | (`user_id`, `item_id`), `position` (s; 0 = start/finished), `duration`, `watched`, `play_count`, `last_watched_at` |

Schema changes: bump `SCHEMA_VERSION` and add a step to `db.MIGRATIONS` (`{version: fn}`). New databases are
created at v1 and run every step too, so each step is exercised by every test. Before migrating an existing DB,
`migrate()` copies it to `data/backups/bams-schema-v{N}-{time}.db`. v2 rebuilt `items` (SQLite can't change a
CHECK constraint) with foreign keys off; v3 only adds columns; v4 adds `users`, `sessions`, `watch_state`. v8 adds CUE columns, `poster_src`, playlists. v11 adds `continue_hidden`. v12 adds `watchlist`. v16 adds `holiday_tags`. v17 adds `items.edition`. v18 adds `artist_popularity`. v19 fills albums' `air_date` (release day). Music items: tracks are 1:1 with files (Plex-style) except CUE images
(one file, many tracks) and merged albums (one track, several files);
albums are found by `(parent_id=artist, title_key)` from the *parsed* title, so renaming an album to its
MusicBrainz title doesn't break grouping; artists use `item_keys` (`kind='artist'`).

## 4. Key flows

### 4.1 Scan (`jobs.run_scan` → `scanner.scan_library`)
1. For each root: `readonly.root_status`. If it's offline → skip it (its files are **not** marked missing).
2. `readonly.walk` (no symlinked dirs, skips OS junk and nested extras folders) → `FileEntry(rel, size, mtime)`.
3. Diff against `files`: unchanged → touch `last_seen` (and re-parse if `PARSER_VERSION` is newer). Changed →
   reset probe and re-parse. New → `quick_hash`. If it can't be opened, it's counted as "busy" and retried next scan.
4. New file whose hash and size match a vanished file → **moved**: the row is updated in place.
5. Each parse → `identify.parsed_for` (the file's `manual` identification, else `parse.parse(rel, lib_type)`, else with
   Auto fill on (`settings.autofill`, default on) `parse.guess` → `Parsed.guessed`, stored in `files.parse`) →
   `items.link_file` (get-or-create show/season/episode or movie through `item_keys`; an unnumbered file in a season
   folder becomes an episode with no number, found again by title). Unrecognised files stay indexed, unlinked
   (listed by `/unrecognized` with a hint). Walking and hashing happen **outside** transactions; writes go in
   batches of 200, so other writers (logins, adding a library) never wait on the disks.
6. Vanished files → `available=0` (never deleted). `items.cleanup_orphans`. An admin forgets them per title from its
   page (`POST /api/items/{id}/remove-missing` → `items.remove_files`; re-checks the disk first).
7. ffprobe every unprobed available file (4 threads) → `files.probe`, saved in batches of 200 as results arrive.
   Every step reports `progress(step, done, total, bytes_done, bytes_total)` ("Looking for files", "Adding new
   files", "Reading file details", "Reading tags", then "Matching on TMDB" / "Identifying albums…"); the Scheduler
   keeps it in `/api/status` → `scans.running` with `step_elapsed`, and Settings shows N of M, size and time left.
8. If a TMDB key exists → `matcher.match_library`.

### 4.1b Music scan (`scanner.scan_library` with a music library)
Walk with `AUDIO_EXTS` (no extras-folder skipping) → diff as above, but new/changed/moved files are **not** linked
yet → ffprobe (8 threads) → `music.parse_track(rel, probe)` (tags first, then the folder layout) →
`music.link_tracks` (artist/album get-or-create via `_album`, which checks merge aliases first; track rows reused per
file, by track number for CUE files) → `cleanup_orphans` → `music.rollup` (album year/duration/genres, artist genres;
matched albums keep MusicBrainz's year) → `playlists.resolve`. The walk also collects **side files** (`.cue`, images,
playlists: `readonly.walk(side_exts, side)`, kept in `ScanStats.side` by folder): `sheet_for` picks the cue sheet
that splits a file (`.cue` next to it, else a CUESHEET tag) → `music.parse_cue_tracks`; an unchanged file whose
folder's cue sheets changed (`parse.cues`) is re-read; files ≥ 10 min probed before `PROBE_VERSION` 2 are probed
again; `playlists.import_files` per root. Then in `jobs.run_scan`: `music.fill_artwork(side)` (each album's best
folder image vs `poster_src`: new/changed → replaces any art; else the embedded picture via FFmpeg, only when a track
changed since the last look; same for `artist.jpg`, which drops a Commons credit), then
`music_match.match_music_library` if `music_lookup` is on.
`music.PARSER_VERSION` is separate from `parse.PARSER_VERSION`.

### 4.2 Match (`matcher.match_title`)
1. Explicit id in path (`{tmdb-}` / `{imdb-}` / `{tvdb-}`) → `/find`; else `search_tv`/`search_movie`, retried
   without the year → `best_match` (title similarity + year ±, threshold `ACCEPT=0.80`).
2. Below threshold → `match_status='unmatched'`, stop.
3. Details (+external_ids) → images downloaded **before** the DB transaction → `_apply_title`.
4. `_merge_duplicate`: if another item with the same edition (or none) already has this TMDB id, `items.merge_titles` folds this one in. Another edition keeps its own title with the same TMDB information (episodes, pictures); `_apply_title` puts the edition after the TMDB name.
5. Shows: `_apply_seasons` (season + episode titles, overviews, stills; missing episodes → 'unmatched').
6. Later scans refresh only what's pending or older than `REFRESH_AFTER` (150 days, under TMDB's 6-month limit).

### 4.3 Playback (`stream.plan` → `Player.tsx`)
`file_info()` embeds `playback = {method, mode, url, transcode_url, video_codec, audio_codec, duration}`. A movie's/episode's
files that no scan has probed yet are probed when `GET /api/items/{id}` is asked (`app._probe_now`), so playback never
runs on the file-name guess with no duration (no HLS, no timeline, no saved position):
- `mode:"file"` → `<video src=/api/files/{id}/stream>`: the original bytes; the browser seeks with Range.
- `mode:"remux"` (browser-OK video, but AC3/EAC3/DTS/TrueHD/PCM… audio, or a container the browser can't open; the
  player also uses it for another audio track than the first) → **HLS with the video copied** (4.3c, `remux:true`),
  else (no MSE/native HLS, or keyframes unreadable → 409) the live stream `<video src=/api/files/{id}/remux?t=X>`. FFmpeg runs `-noaccurate_seek -ss X -c:v copy -c:a aac -ac 2` (`-noaccurate_seek`: the audio starts at the same keyframe as the copied video, not exactly at X, or the picture runs behind) (or `-c:a copy`
  with `passthrough`, + `delay_moov`, see Dolby below) → fragmented MP4 on
  stdout, streamed by an async generator. The process is killed when the client disconnects. To seek, the
  player asks `/seek?t=X` for the real start (an FFmpeg dry run reports the first keyframe it lands on), sets
  `offset`, and reloads `src`. The clock shows `offset + currentTime` and the duration comes from the probe.
- `mode:"transcode"` (video no browser decodes: `stream.video_copyable()` is false for Xvid, MPEG-2, VC-1, 10-bit
  H.264…). Both outputs share `stream._transcode_parts`: `hwaccel_args` (GPU decoding with a GPU encoder) +
  `transcode_filters` (bwdif for interlaced frames → square pixels + size cap: 4K on a GPU encoder, 1080p on the
  CPU, lower with `max_height` from the quality menu → `tonemap_mode`: libplacebo for Dolby Vision, zscale/tonemap
  for HDR10/HLG → the encoder's pixel format) + `video_encoder()` with quality-based settings capped by
  `quality_bitrate`. Two outputs:
  - **HLS (what the player uses)**, see 4.3c.
  - **fMP4 fallback** (no MSE and no native HLS, or no duration known): `<video src=/api/files/{id}/transcode?t=X&h=>`,
    `transcode_cmd` → fragmented MP4 on stdout, a keyframe every 2 s. Re-encoding makes the seek exact, so the player
    just restarts at `?t=` (no `/seek`).
- `video_encoder()` test-encodes a tiny clip with each of `ENCODERS` (NVENC, QSV, AMF, VAAPI on Linux, libx264,
  Media Foundation on Windows) once per FFmpeg, **with its real options** (`_encoder_args`), and caches the first that
  works; `BAMS_VIDEO_ENCODER` forces one (still test-run, to learn the next point). A VAAPI driver that refuses a
  bitrate (Ubuntu's free Intel driver: CQP only) is retried at constant QP (`-rc_mode CQP -qp VAAPI_QP`), remembered
  in `_vaapi_cqp`, and `_encoder_args` then uses CQP for it.
  The app warms it in a thread at startup; `/api/status.video_encoder` reports it. `has_libplacebo()` likewise
  test-runs libplacebo once (it needs Vulkan).
- HEVC/AV1/VP9 are pass-through on the server (only the browser knows if it decodes them). `Player.tsx`
  `canDecode()` asks `MediaSource.isTypeSupported` (and `dvh1` for Dolby Vision profile 5); if no, or the video
  errors / has no picture, it switches to the conversion from the current position. Picking a size in the quality
  menu converts any video: sizes up to the file's own (the 16:9 box it fills), 4K/1440p only when
  `/api/status.video_encoder.hardware`; the choice is kept in `localStorage` `bams.quality` and, from another video,
  only shrinks bigger files.
- No FFmpeg → every mode falls back to `"file"` (best effort). FFmpeg's stderr (`-loglevel error`) is logged.
- Audio: `file_info.audio_tracks` (labels via `subtitles.language`); every converting endpoint takes the track
  (`audio`) and a channel wish (`ch`/`channels` 6 → `stream.audio_channels`: 5.1 AAC 384k if the track has ≥ 6
  channels, else stereo 192k). The player picks: remembered language → browser language → default-flagged track.
- Sound stored far from its picture (some converters' files: the sound for 0:00 minutes into the file):
  `stream.audio_lags()` (ffprobe packet read, > `AUDIO_LAG_LIMIT` 5 s, cached per file + track) → `hls_cmd` /
  `transcode_cmd(split_audio=True)` read the sound through a second input of the same file (`_with_audio_input`).
  Set per HLS session (`Session.split_audio`) and per live `/transcode` request. Copy-HLS (the TV apps; Samsung's
  MPEG-TS too) does the same in `hls_copy_cmd(split_audio, landed)`: the sound's input is seeked exactly to
  `Variant.landed`, the keyframe the picture's seek lands on (`remux_start` dry run), since that input can't use the
  picture's `-noaccurate_seek`. The live remux (`remux_cmd(split_audio)`, `/remux`) seeks it to the same landing keyframe
  (`remux_start`) and moves it onto the picture's clock (`-itsoffset landed - start`). Without it the segments had no
  sound and the live streams sent the sound ~20 s behind the picture (FFmpeg reads in file order).
- GPU: `stream.gpu_filters()` keeps SDR, non-burn conversions of GPU-decodable codecs on the GPU. NVENC:
  `-hwaccel cuda` + `bwdif_cuda`/`scale_cuda` (size and pixel shape worked out per frame). Quick Sync: `-hwaccel qsv`
  + `vpp_qsv`; VAAPI: `-hwaccel vaapi` + `deinterlace_vaapi=auto=1`/`scale_vaapi`; AMF (Windows): `-hwaccel d3d11va
  -hwaccel_output_format d3d11` + `vpp_amf` (`_GPU_DECODER`, `_GPU_SCALER`, `_gpu_filter_chain`). Those three get the
  size as numbers (`stream.output_size`, from the probe's `sar`) and a deinterlacer only when `stream.interlaced()`
  says so; they need `sar`/`field_order` in the probe (`app._video` reads them with `probe.video_geometry` for older
  probes). Interlaced on AMF and unknown scan type on QSV → hybrid. A failed HLS run sets `Variant.gpu=False`, retries
  on the hybrid path, and `stream.gpu_failed()` remembers that encoder + codec/profile/bit depth until restart
  (`_gpu_broken`). The live `/transcode` uses only NVIDIA's all-GPU path (it can't retry). QSV/AMF untested on
  real hardware; VAAPI works on an Intel HD 630 (Ubuntu 24.04, constant QP).
- **Dolby pass-through:** `Player.tsx` `canPassThrough()` asks `MediaSource.isTypeSupported('audio/mp4;
  codecs="ac-3"|"ec-3"')`; if yes (and `bams.passthrough` isn't "0") a remux sends `passthrough` →
  `app._copy_audio` (track codec in `stream.PASSTHROUGH_AUDIO` = AC3/EAC3) → `-c:a copy` in `remux_cmd` /
  `hls_copy_cmd` (`Session.copy_audio`). A media error then → `passFailed`, the same stream with AAC from there.
  Conversions always output AAC.

### 4.3c HLS sessions (`hls.py`)
`POST /api/files/{id}/hls {remux?, auto?, height?, audio?, channels?, burn?, passthrough?, start?}` → `Transcodes.create` →
a `Session` (`data/transcode/<sid>/`) of one or more **variants** (`Variant`, folder `<sid>/<v>/`), each with its own
FFmpeg, `bounds` (segment start times), `wanted`, `job_start`:
- a fixed size → one conversion variant; `auto` → `hls.ladder()`: full size + 1080/720/480 below it (hls.js ABR,
  `capLevelToPlayerSize`); `burn` (track id or embedded stream number → `app._burn`) → `stream._transcode_parts(burn=)`;
- `remux` → one **copy** variant (`ts`: MPEG-TS segments `{k}.ts`, no `init.mp4`; the TV app asks for it, Samsung's AVPlay
  plays no fMP4 HLS): bounds = the file's keyframes (`Keyframes.get` → `stream.keyframes`, cached as
  `data/cache/keyframes/{file}-{size}-{mtime}.json`): from its index (`keyindex.read`: MKV Cues, MP4/MOV stss/stts/ctts/elst,
  well under a second) once `_index_agrees` finds every listed keyframe is one FFmpeg cuts at in three short stretches
  (ffprobe `-read_intervals`), else ffprobe reads every packet (7–80 s over a NAS). An index may list **fewer**
  keyframes than FFmpeg cuts at (mkvmerge Cues; FFmpeg's H.264 parser flagging I-frames the container doesn't).
  Segments `{k}.m4s` + `init.mp4` (or `{k}.ts`): each run of `hls_copy_cmd` (`-noaccurate_seek -ss`: the sound
  starts where the copied picture lands, a keyframe or two early) writes into its own folder
  `<v>/run<n>/` (pieces `{i}.m4s|ts` from 0, `ffmpeg_0.m3u8`, `init_0.mp4`; bare init name, FFmpeg started there with
  `spawn(cwd=)`: FFmpeg ≤ 6.1 prefixes the playlist's folder even to an absolute name). `_publish` (under the session
  lock, from `segment`, `init` and the reaper) times each listed piece from the run's start (the dry run's landing,
  `remux_start(zero=True)`, or `first_key` for a run from 0) plus FFmpeg's EXTINF durations (exact), starts segment k
  when a piece begins on `bounds[k]` (`Variant.starting`, `PIECE_TOLERANCE`) and appends any other piece to the segment
  before; a segment is renamed into `<v>/` once the next one begins or the run ended (exit 0). On Windows FFmpeg's
  rename of its list fails while it's read here: the list is read only when its stat changes, and a leftover
  `ffmpeg_0.m3u8.tmp` is the newest once the run is over. `init.mp4` is copied from the first run. `_kill` drops a
  run's unpublished pieces. Copy sessions don't count against the limit. `passthrough` (AC3/EAC3 track) →
  `Session.copy_audio`: audio copied too.
`GET /api/hls/{sid}/index.m3u8` = master playlist (one `STREAM-INF` per variant) → `/{v}/index.m3u8` (VOD, every
segment listed up front) → `/{v}/{k}.ts|m4s` → `Transcodes.segment(s, v, k)` (blocking, thread pool):
- on disk → served. Missing but within `SOON` of what the running FFmpeg is making → waited for. Otherwise FFmpeg
  is restarted at k: `stream.hls_cmd` (`-ss k*4 -copyts -start_at_zero`, keyframes forced every 4 s from there,
  scene-cut/periodic keyframes off, `-output_ts_offset 10`, hls muxer with `-start_number k`, `temp_file`). Kept
  timestamps + aligned keyframes = segments from different runs line up.
- `wanted` = the last segment asked for. A request superseded by a seek (wanted moved, its segment not coming)
  gives up with 409 rather than restarting FFmpeg and fighting the newer request.
- The reaper thread (every 2 s, `reap`): stops a variant's FFmpeg once it's `AHEAD` (60 s) past `wanted` (restarted
  when the player gets there) or when another variant was asked for and this one not for `SWITCHED` (10 s), deletes
  segments more than `KEEP` (300 s) from `wanted`. A session idle for `IDLE` (90 s; a paused player asks for nothing)
  **sleeps** (`_sleep`: FFmpeg stopped, segments deleted, not counted against the limit); its next request wakes it
  (`_wake`: Busy if a conversion took its place) and FFmpeg restarts there. Closed after `FORGET` (24 h) unused.
  The player DELETEs its session when it leaves (also on `pagehide`).
- The limit (`settings.max_transcodes`, 0 = automatic: 4 GPU / 2 CPU) counts open sessions + running fMP4
  transcodes (`add_pipe`). A session keeps its place however often FFmpeg restarts.
- `data/transcode/` is wiped at startup and on shutdown. The player loads hls.js with a dynamic `import()` only
  when it needs it; Safari without MSE gets the playlist natively.

### 4.3d Subtitles (`subtitles.py`)
`file_info(with_subtitles=True)` (a movie's/episode's own page) lists `subtitles.tracks()`: embedded streams `e{n}`
then sidecars `x{n}` (`Name.srt`, `Name.en.forced.srt`… in the video's folder, listed with `os.scandir`). A VobSub
pair (`Name.idx` with `Name.sub` beside it) gives one picture track per `id:` line of the .idx (`x{n}-{k}`,
`vobsub_streams`, read with `readonly.open_ro`; language from the .idx, else the file name). Text tracks
have a `url` → `GET /api/files/{id}/subtitles/{track}.vtt?shift=` → `subtitles.webvtt` (FFmpeg → WebVTT, cached in
`data/cache/subtitles/`; sidecars decoded UTF-8/UTF-16/cp1252 and copied as UTF-8 into the cache first) → `shift()`
for live streams. The player adds a `<track>` and sets its mode. Image tracks (`image:true`) are burned in: the player
sends the track id as `burn` (HLS) / `sub` (`/transcode`); `app._burn` → `subtitles.burn_source` = the embedded
stream number, or `(sidecar .idx, k)`. The overlay reads `[1:s:n]` from a second input: the same file seeked
`SUB_LEAD` (30 s) earlier, or the .idx (always, even from 0). Both outputs keep the file's clock with `-copyts
-start_at_zero` (the fMP4 transcode then `-output_ts_offset -t`); the .idx has no start time, so it needs no offset.

### 4.3f½ "Download locally" (`opensubtitles.save_locally` → `readonly.create_sidecar`)
Downloads live in `data/cache/subtitles/opensubtitles/<id>.srt` (0.15.0). The dialog's **Download locally** (who
downloaded it, or an admin) → `POST /api/files/{id}/subtitles/d<n>/local` → `save_locally`: `_local_names` gives
`<video stem>.srt`, then `<stem>.<lang>[.sdh].srt`, then numbers; `_write_beside` skips taken names (reuses one with
identical bytes) and creates through `readonly.create_sidecar`, the audit hook's one opening (thread-local target,
`open(…, "xb")` only). Disk first, then a short write: `subtitle_downloads.sidecar` = the name (`tracks()` returns it;
the dialog shows "Saved as …"). OSError (EROFS = the Linux service's sandbox, EACCES = permissions, the video offline)
→ `SaveError` → 409 with the reason. `listing()` drops
BAMS's own copies from the player's tracks (`get_item`). `save_check()` (Settings): `os.access(W_OK)` per TV/movie root
(`null` on Windows) and, under systemd (`INVOCATION_ID`), the `ReadWritePaths=-…` drop-in command for the blocked ones.

### 4.3f OpenSubtitles (`opensubtitles.py`)
Off until an admin saves an API key (Settings → Playback → OpenSubtitles; `PUT /api/settings/opensubtitles-key` →
`Client.check()`, a search: their 403 "You cannot consume this service" = refused, 400, not kept; unreachable = kept
unchecked). `get_item` sets `opensubtitles: true` on movies/episodes then, and the players offer "Check
OpenSubtitles". `GET /api/files/{id}/opensubtitles?languages=` → `search`: `lookup` builds the ask from the file's
item (episode: show `parent_tmdb_id` else `parent_imdb_id` + season/episode; movie: `tmdb_id` else `imdb_id`) + the
file's `quick_hash` as `moviehash` (≥ 128 KiB), parameters sorted and lowercase (their caching advice); nothing
found → by name (`query`, year). Results with one file only; `hash_match` first (their order); `track` = this file
already has it. `POST …/opensubtitles {file_id}` → `download`: a subtitle this file has is returned as it is; one the
server has for another file is reused (no download); else `sign_in` (the account's token, cached per key + account,
refused credentials kept in `_refused` and not retried) → `/download` (a refused token is re-made once) → the link →
UTF-8 text checked to be a subtitle → `data/cache/subtitles/opensubtitles/<id>.srt` → a `subtitle_downloads` row →
the track (`tracks()`: "d<row id>", label language · release · SDH) + `remaining`. The `.vtt` route converts it like a
sidecar (`subtitles.webvtt(src=)`). Errors: no key/refused key or account → 409, quota (406/429) → 429, else 502.
`DELETE /api/files/{id}/subtitles/d<n>`: whoever downloaded it or an admin; the file goes once no row uses it.

### 4.3g Sleep mode (players only)
Web `Player.tsx`: `sleep` = episodes still to start after this one (null off, 0 stop after this); the bed button sets
`SLEEP_MORE` (2) on an episode with a next one, else 0. `goNext` passes `{sleep: sleep - 1}` in the navigation state
(the player is re-created per episode); at 0 the credits/end countdown doesn't start and the end shows "Sleep mode
stopped playback here". TV `screens/Player.tsx`: the same with the route's `sleep` and `st.current.sleep` (the
engine's `onEnd` reads it).

### 4.3h Watch list (`watch.py`, 0.13.0)
Per account, per server: `PUT /api/watchlist/{id}` → `add_to_list` (movies, shows, seasons, episodes: `LISTABLE`;
adding again keeps the first `added_at`), `DELETE` → `remove_from_list`, `GET /api/watchlist` → `watch_list` (newest
first) serialised like Continue Watching (`show` on seasons/episodes, `season_id` on episodes) + `listed_at`.
`watch.annotate` adds `watchlist: bool` to every movie/show/season/episode it annotates (library lists, `/api/items`,
item pages and their children/ancestors), so buttons know their state; an older server's items have no field and the
apps then show no button. Clients ask **every** connected server (`everywhere.WATCHLIST_PATH`) and merge by
`listed_at` (`listedOrder`); each entry is toggled on its own server (`callFor(rid)` / TV `setListed`). The name is
the pref `watchlist_name` of the client's first server (`homeRows.listName`). Web: sidebar → `pages/Watchlist.tsx`,
Home row `watchlist`, `ListToggle` on title pages / episode rows / posters (hover only: `@media (hover: hover)`),
`ListedCard` → `listedPage` (episode: its season tab with `&episode=` picked out). TV: rail → `screens/Watchlist.tsx`,
the Home row, Detail's button, holding OK on an episode or a list entry → `ListMenu`.

### 4.3i Holidays (`holidays.py`)
`GET /api/holidays` → `{next, recent, all}` (the next one, today included, and the one just past, each with `date` and
`count`). `GET /api/holidays/{next|recent|<id>}/items?library=&sort=title|random&limit=` → movies and episodes
(episodes carry `show`, `season_id`, like the watch list). `holidays.titles(con)` reads every movie and episode once
(title, tagline, overview, `extra.keywords`), matches each holiday's word-boundary patterns, applies `holiday_tags`
and keeps the result in memory keyed by a fingerprint (item count, last change, tags); nothing is matched again until
those change, so Home costs one dictionary lookup. Movie keywords come from TMDB (`append_to_response=keywords`,
`matcher._store_keywords`); matched movies without them are backfilled 50 per scan (`fill_keywords`). Clients: Home
rows `holiday_next` / `holiday_recent` (`homeRows.defaultRows`, `everywhere.homeSpecs` kind `holiday`, random 30,
min 1: an empty row is hidden; "See all" → web `/holiday/:which`, TV route `holiday`), library chips (web and TV),
admins' `HolidayTags` on title pages (web only).

### 4.3e Watch state (`watch.py`)
The player PUTs `/api/items/{id}/progress {position, duration}` every 10 s, on pause, on leaving (keepalive) and at
the end; only after playback really started (`duration` null if unknown). Until something played, the player's position is
the start it's about to resume from (`startAt`), so a stream that fails early (copy-HLS → live remux) keeps the resume point. `record_progress`: ≥ 90% → watched, position 0, `play_count` +1 once
per viewing; else position (< 10 s → 0). `PUT …/watched` marks a movie/episode or all episodes of a season/show.
`watch.annotate` adds `progress` to movies/episodes and `episodes`/`unwatched` to shows/seasons in every item list
(batched). `/api/continue` = `continue_watching()` (recent activity: resume ≥ 30 s; per show, the most recent activity
decides: resume it, or the next unwatched episode via `next_episode`; episodes carry `show` and `season_id` for the
card's links). `DELETE /api/continue/{id}` = `hide_continue()`: the movie, or the episode's/season's show, goes into
`continue_hidden` with `hidden_at` = now; `continue_watching` skips a title whose deciding row's `updated_at` is not
newer (the show still counts as decided, so an older episode doesn't surface), so watching it again (≥ the "started"
threshold, or marking an episode watched) brings it back. Web: long press / right-click on a `ContinueCard`; TV:
holding OK (`hold.ts` → `contextmenu` → Home's `ContinueMenu`). `get_item` adds `next_id` for episodes (the player's up-next countdown, shown at the end and from 30 s
before it, and its next-episode button; leaving from the countdown or "Play now" reports the episode as finished). `items.merge_titles` moves watch state (and `continue_hidden`) to the kept item.

### 4.3b Music playback (`stream.plan_audio` → `music.tsx`)
`GET /api/items/{id}/tracks` (and `/api/playlists/{id}` → `tracks`) returns a play queue built by `app._queue`:
one file per track (available, then playable as-is, then biggest), `start`/`end` for CUE tracks, `playback` per
track: `mode:"file"` (MP3, AAC, FLAC, Ogg Vorbis/Opus/FLAC, WAV: `/api/files/{id}/stream`) or `mode:"transcode"`
(`/api/files/{id}/audio?t=X`: FFmpeg → AAC 256k stereo fMP4 ≤48 kHz, or with `music_output=flac` FLAC (24-bit kept,
≤96 kHz, channels kept), `playback.output` says which). Audio seeks are sample-accurate, so the player restarts at
`?t=` and offsets its clock. `MusicProvider` (in `main.tsx`, above the router) keeps **two** `<audio>` elements alive
across pages: the next track is loaded into the idle one `PRELOAD_BEFORE` (20 s) before the end and started at the
end (a timer armed `ARM_BEFORE` from the element's clock where the end is known: CUE end or a file's duration;
`ended` otherwise); only the active element's events count. CUE tracks: seek to `start`, move on at `end`;
consecutive CUE tracks of one file (`continuous()`) keep the same stream. `App.tsx` pauses music when `/play/:id`
(video) opens.

### 4.4 Read-only guard (`readonly.py`)
`install_guard()` adds `sys.addaudithook(_hook)`, which raises `ReadOnlyViolation` for write-mode `open`,
`os.remove/rename/mkdir/rmdir/chmod/chown/utime/truncate/link/symlink…`, `shutil.copy*/move/rmtree`,
`tempfile.mk*`, `sqlite3.connect` targeting a path inside any root in `_roots` (normcased abspath + realpath).
`library.refresh_guard()` updates the roots after every library change. FFmpeg/ffprobe subprocesses are outside
the hook but only read (output goes to a pipe). The OS layer is in deploy/ and docs/READ-ONLY.md.

### 4.4b Music identification (`music_match.py`)
Albums (pending, or unmatched on a rematch scan) first: a `musicbrainz_albumid` tag → lookup; else
`search_releases(album, artist)` (retried without the artist) → `best_release` (title 0.6 + artist 0.4, ± track
count, + year, + official; `ACCEPT=0.85`) → `release` lookup (recordings + release-group url-rels) → CAA cover only
if no local art → Wikidata → Wikipedia summary → one transaction: title, original year, overview, `mbid`, `extra`,
track `mbid`s, titles for tracks whose `parse.source=="path"`, and the artist's MusicBrainz id when the credit is
clearly them (the first credit: albums are filed under the main artist). Then artists: that id, or an exact name
search (several of that name: `_artist_by_songs` asks who recorded up to 3 of its songs; only one answer counts;
`ARTIST_RULES` makes the next scan retry unmatched artists once) → artist lookup (url-rels) → Wikidata
(P18 photo, sitelinks) → Wikipedia summary + Commons photo with credit (only if no local art) → `sort_title` =
MusicBrainz sort name. "Various Artists"/"Unknown Artist" are never looked up. Five service errors in a row stop
the run (rest waits for the next scan). All network calls happen outside transactions. MusicBrainz is throttled
process-wide (`_mb_lock`), so Fix match and the scan worker together stay at 1 request/second.
`link_track` keeps a matched track's title when the file has no title tag; `rollup` keeps a matched album's year.
After an album match, `merge_same_release` folds other albums of the library with the same release into the oldest,
when both are pinned (`_pinned`: Fix match, `extra.matched_by` tag/manual, or score ≥ `MERGE_SCORE` 0.95):
`merge_albums` moves tracks (same disc + number + similar title → one track with both files), adds the
`album_alias`, deletes an emptied artist. Then up to `REFRESH_PER_SCAN` (50) matched albums/artists older than
`REFRESH_AFTER` (120 days) are looked up again (`refresh=True`: keeps status, score, `matched_by`; re-downloads art
only when `poster_src` is caa/commons; a 404 just bumps `metadata_at`). A merged-away MusicBrainz id is replaced by
the id MusicBrainz answers with.

### 4.4c Accounts (`auth.py`)
`GET /api/auth/state` → `{user, setup, setup_here}`. No users → the UI shows "create your admin account", which
`POST /api/auth/setup` accepts only from loopback (else `bams user add NAME --admin`). `POST /api/auth/login` →
`authenticate` (constant-ish time for unknown names) → `new_session` → cookie `bams_session` (HttpOnly, Lax,
30 days, Secure on https). `Throttle`: 10 failures / 10 min per address → 429. Password changes and resets delete the
user's sessions. Last admin can't be demoted/removed; nobody removes themselves.
**Must change password:** `create_user/update_user(must_change_password=)`; turning it on (or a reset without it)
deletes their sessions; `change_own_password` clears it (new ≠ current). `/api/auth/token` refuses flagged accounts.
**Two-step (TOTP):** `new_totp_secret` → `totp_uri` (QR, issuer = server name) → `enable_two_factor` checks a code;
`_sign_in` after a right password: no `code` → `CodeNeeded` (401 `{detail, code_required: true}`, nothing counted),
wrong → `sec.failed` (waits/lockout) + 401 `code_required`; `check_code` accepts ±1 step, only steps after `totp_last`.
Turned off by the user (`/api/auth/2fa/off`, password), an admin (`DELETE /api/users/{id}/2fa`) or `bams user 2fa-off`.

**Switch account (web):** the other accounts signed in on this browser keep their session tokens in a second HttpOnly
cookie `bams_others` (space-separated, at most 4; `app.OTHERS`/`MAX_OTHERS`), so the page never sees a token.
`POST /api/auth/accounts` signs another in with the usual `_sign_in` checks and makes it current (the old token joins
`bams_others`); `POST /api/auth/switch {user_id}` swaps tokens (no password); `DELETE /api/auth/accounts/{id}` ends
that session; `GET /api/auth/accounts` drops sessions that ended elsewhere. Logout ends the current session and
promotes the next one. All of them are cookie POST/DELETEs, so the same-origin check applies. **Theatre mode**
keeps its own list in `bams.theatre.others` (`tv/src/api.ts` `stashAccount`/`switchAccount`/`nextAccount`/
`dropAccount`: each waiting account's bearer token, user and its own other-servers list).

### 4.4e Security (`security.py`, `netflow.py`)
Outside `bams.db`: `security.db` (data dir) has `login_state` (`key` = `u<id>` or `n:<casefolded name>`,
`failures`, `last_fail`, `locked_at`, `locked_by` NULL = wrong passwords / admin name) and `auth_log` (`event`
sign-in|lock|unlock, `result` ok|failed|admin, name, user_id, ip, reason, user_agent; newest `AUTH_LOG_KEEP` kept).
Settings in `bams.db` `settings`: `lockout_threshold`, `ip_mode`, `ip_allow`, `ip_block`, `netflow_dir`,
`netflow_max_bytes`.
Login (`app.auth_login`): same-origin → `Throttle` (per address) → `Security.attempt(key)` lock → `refusal()`
(locked → 403, waiting → 429 + Retry-After; neither counted) → `authenticate` → wrong: `failed()` (count, lock at the
threshold) → 401/403; right: `succeeded()` (count back to 0). Every outcome → `Security.log`. `wait_after(n)` = 2^(n-1) s.
IP policy: `IpPolicy.allowed(host)`: loopback always; block list wins; `allowlist` mode needs an allow match.
`Security.load_policy()` on save and every 10 s from `Gate`. `save_policy` refuses to block the saver.
Traffic log: `Netflow` files `netflow-<ms>.jsonl`, rotated at `segment_size(cap)` (cap/10, 1–256 MB), `_trim` deletes the
oldest past the cap; `read(q, before, limit)` walks backwards (`_lines_backwards`), cursor `"<file>:<offset>"`.
Recovery CLI: `bams user unlock NAME`, `bams security allow-all`.

### 4.4d Identify by hand (`identify.py`)
Settings → Unrecognized files (`GET /api/unrecognized`) and a library's Unrecognized tab list unplaced files (hint +
the parser's `guess`) and hand-identified ones (`manual`). The form loads `GET /api/libraries/{id}/names` once for its
suggestions (`Combo.tsx`). A pasted link → `POST /api/identify/lookup` → `identify.lookup`: TMDB URLs carry the id
(+ season/episode), IMDb ids go through TMDB `/find` (episode → show + numbers); wrong library type refused.
`PUT /api/files/{id}/identify` → `identify.store` (in one transaction: `files.manual`, `parse` rewritten from it incl.
`ids.tmdb`, relink, orphan cleanup) → `matcher.match_title` with the TMDB id (or a search if the title is still
pending). `DELETE` clears it and re-parses from the name. `PUT /api/files/{id}/skip` stores `{skip: true}` (never placed).
`PUT /api/files/{id}/keep` → `identify.keep`: the hand identification gets `kept: true` (an Auto fill guess is stored
as one first); `_unrecognized` leaves kept files out, so the list empties as files are confirmed. 409 when there's
nothing to keep (unplaced, or "Don't place").

**Auto fill** (`parse.guess`): files the rules can't place are placed by a best guess and listed with `guessed: true`
(review: Keep = PUT /identify with the guess, Change = the form, Don't place = /skip). A film (title + year) under a
show's folder → that show's Specials, even inside its own folder (`_names_film`); "Complete Series" etc. dropped from
guessed show names (`_decollect`). The form's "Best guess" button → `GET /api/files/{id}/guess` → `guess(force=True)`
(also guesses what auto fill leaves alone; saves nothing). `PUT /api/settings/autofill`
→ `identify.replace_unplaced` re-places every unplaced or guessed, non-manual file at once (+ a scan per TV/Movies library
when turned on, for TMDB matching). `library.describe` → `files.guessed` (to review), `files.unrecognized` (skips excluded).

### 4.5 TMDB key
UI `TmdbSettings` → `PUT /api/settings/tmdb-key` (server verifies with `/3/authentication`; a 401 → 400 and it isn't
saved) → `settings.tmdb_key`. `GET /api/settings` returns only `{configured, kind, last4, verified_at}`.
CLI alternative: `bams tmdb-key` (hidden prompt). Images are fetched with a separate client that never sends the key.
Saving a key queues a scan of every TV/movie library (`tmdb-key+rematch`), so titles indexed before the key get matched
at once. The how-to-get-a-key guide is a static page, `web/public/help/tmdb.html` (built into `dist/help/`).

### 4.6 Installed copies (`deploy/`)
**Windows** (`{app}` = `C:\Program Files\BAMS`): `python\` (embeddable; `._pth` = `python313.zip`, `.`, `..\lib`,
`..pp`), `lib\` (locked packages), `appams\` (+ `web\`), `ffmpegin\` (downloaded by the installer;
`probe.app_ffmpeg_dir` finds it next to the interpreter), `serviceams-service.exe` (WinSW 2.12) + `bams-service.xml`
(written by the installer, read at every service start: `python -m bams serve --host … --port 8484`,
`BAMS_DATA_DIR=C:\ProgramData\BAMS`). Service `BAMS`, LocalSystem, automatic. **Linux:** `/opt/bams/lib/bams` (+ `web`),
`/opt/bams/wheels`, venv `/opt/bams/venv` (made by `postinst`, `bams.pth` → `/opt/bams/lib`), unit
`/usr/lib/systemd/system/bams.service` + drop-in `/etc/systemd/system/bams.service.d/10-user.conf` (User/Group from
`/etc/default/bams`), data `/var/lib/bams`. Updates: see deploy/README.md "How updates keep everything".

## 5. HTTP API (`app.py`)

| Route | Purpose | Used by (web) |
|---|---|---|
| `POST /api/auth/2fa/setup` → `{secret, uri}` · `POST /api/auth/2fa {secret, code, password}` · `POST /api/auth/2fa/off {password}` · `DELETE /api/users/{id}/2fa` (admin) | two-step sign-in on/off | AccountSettings |
| `GET /api/auth/state` · `POST /api/auth/login {name,password,code?}` · `POST /api/auth/logout` · `POST /api/auth/setup` · `PUT /api/auth/password {current,new}` | signing in, first admin (loopback), own password | auth.tsx, AccountSettings |
| `GET /api/auth/accounts` → `[{id, name, is_admin, current}]` · `POST /api/auth/accounts {name,password,code?}` (sign another in and switch; 409 past 5) · `POST /api/auth/switch {user_id}` (404: not signed in here) · `DELETE /api/auth/accounts/{id}` | Switch account: the accounts signed in on this browser (`bams_others` cookie); logout moves to the next | components/Accounts.tsx, auth.tsx |
| `GET /api/hello` (public) → `{app, version, name, id}` (`id`: the same at every address; the Android app keys downloads by it) · `POST /api/auth/token {name,password,device}` (public) → `{token, user}` | find a BAMS server (name = `server_name`); sign an app in (bearer token, no cookie) | tv, web servers.tsx, Sidebar (this server's name) |
| `PUT /api/settings/server-name {name}` (admin; `""` = default) → `{name, default, custom}` (also in `GET /api/settings` → `server_name`) | what the server is called in apps' lists; default "<oldest admin>'s BAM Server" (`app.default_server_name`) | ServerNameSettings |
| `POST /api/devices/link {name}` (public) → `{code, secret, expires_in}` · `POST /api/devices/link/poll {secret}` (public) → `{status}` or `{status: linked, token, user}` · `POST /api/devices/approve {code}` · `GET /api/devices` · `DELETE /api/devices/{id}` | TV link codes; your linked TVs, sign one out | tv, TvSettings, LinkTv |
| `GET /api/media-ticket` → `{prefix, expires_in}` | `/api/t/<ticket>`: media URLs for players and `<img>` that can't send headers | tv |
| `GET/POST /api/users` · `PATCH/DELETE /api/users/{id}` (admin; `must_change_password`, `can_download` on add/patch) | accounts | AccountSettings |
| `GET /api/security` (admin) → `{lockout_threshold, ip{mode,allow,block}, your_ip, netflow{folder,default_folder,custom,max_bytes,bytes,files,oldest,dropped}}` | security settings + traffic-log usage | SecuritySettings |
| `PUT /api/security/lockout {threshold 1–50}` · `PUT /api/security/ip {mode, allow[{cidr,note}], block[…]}` (400 if it would block you) · `PUT /api/security/netflow {folder?, max_bytes?}` (`""` = default folder) (admin) | change them | SecuritySettings |
| `GET /api/security/accounts` · `PUT /api/security/accounts/{id}/lock {locked}` (admin) | lock state per account / lock (signs out) or unlock | SecuritySettings |
| `GET /api/security/auth-log?result=ok\|failed\|admin&before=&limit=` · `GET /api/security/netflow/entries?q=&before=&limit=` (admin) → `{entries, next}` | sign-in log / traffic log, newest first | SecuritySettings |
| `GET /api/watchlist?limit=` (items + `listed_at`; seasons/episodes carry `show`, episodes `season_id`) · `PUT /api/watchlist/{id}` → `{watchlist, listed_at}` (404: not a movie/show/season/episode) · `DELETE /api/watchlist/{id}` → `{watchlist: false, removed}` | the signed-in user's watch list on this server; every item list/page has `watchlist` (watch.annotate) | Watchlist, Cards (ListToggle), Detail, Home |
| `PUT /api/items/{id}/progress {position,duration}` · `PUT /api/items/{id}/watched {watched}` · `GET /api/continue` (items carry `reason`, `last_watched_at`) · `DELETE /api/continue/{id}` (take the movie / the episode's show out until it's watched again) | watch state of the signed-in user | Player, Detail, Home |
| `GET /api/status` | version, data dir, ffprobe/ffmpeg paths, `video_encoder` `{id,name,hardware,hw_decode}`, `transcodes` `{running,limit}`, TMDB configured, guard, scan running/queued | TopBar, Settings |
| `GET /api/settings` | TMDB status (never the key) | SettingsProvider |
| `PUT /api/settings/tmdb-key` · `DELETE` · `POST …/test` | save (verified) / remove / re-check | TmdbSettings |
| `GET /api/fs/browse?path=` | list server folders (drives/mounts when no path) | FolderPicker |
| `PUT /api/libraries/order {ids}` (admin) → ids in the new order | library order (omitted ids keep their place after, unknown ignored) | Sidebar, Settings |
| `GET/POST /api/libraries` · `GET/PATCH/DELETE /api/libraries/{id}` | CRUD (listed in the admin's order); PATCH with add/remove paths triggers a scan | Settings, Sidebar, Home |
| `POST /api/libraries/{id}/scan[?rematch=true]` → `{accepted, running, queued}` | queue a scan | Settings |
| `GET /api/scans?library_id=` | current + history | — |
| `GET /api/libraries/{id}/music-home` → `{recent, week: {start, end, albums}, holidays: [{id, name, date, tracks}]}` · `GET /api/libraries/{id}/music-home/{recent\|week\|<holiday id>}/random` → `{type: "music", tracks}` | a music library's Home tab and its Shuffles | MusicHome.tsx; tv Music |
| `GET /api/holidays` → `{next, recent, all}` · `GET /api/holidays/{which}/random?kind=episode\|movie` → `{type: "video", items}` (every one, random order, Specials included: Shuffle) · `GET /api/holidays/{next\|recent\|id}/items?library=&sort=title\|random&limit=` (no `limit` = every one) · `GET /api/items/{id}/holidays` · `PUT /api/items/{id}/holidays/{holiday} {tagged: true\|false\|null}` (admin) | Upcoming / Recent Holiday rows, pages and filters; admins' overrides | Home, HolidayPage (+ Shuffle → random.tsx `playRandom`), Library, HolidayTags; tv Home/Holiday/Library |
| `GET /api/libraries/{id}/items?sort=&kind=&q=&match_status=&limit=&offset=` (comma list: `pending,unmatched` = Unidentified) | shows, movies, or (music) `kind=artist\|album\|track`; `sort=artist` for albums; no `limit` = every one (the web Library page relies on it) | Library, MusicLibrary |
| `GET /api/libraries/{id}/genres` | a music library's genres `[{name, count}]` by name, count = artists (`?genre=` on `/items?kind=artist` lists them) | Music Genres tab |
| `GET /api/items/{id}/singles` | an artist's singles' songs (`music.single_sql`), oldest single first, a play queue with each single's `year` | artist page Singles |
| `PUT`/`DELETE /api/settings/listenbrainz-token` | the admin's ListenBrainz user token (checked with ListenBrainz, never returned; `GET /api/settings` → `listenbrainz`) | Settings → Music identification |
| `GET /api/items/{id}/top-tracks?limit=` | an artist's songs in this library in ListenBrainz's order, a play queue with `listens`, + `total`, + `token` ("missing"/"refused" when ListenBrainz wanted one); asks ListenBrainz when its ranking is missing or older than 30 days | artist page, Top Songs page |
| `GET /api/genres` | every show/movie genre `[{name, count}]`, most titles first | Home, HomeSettings (genre rows) |
| `GET /api/items?kind=show,movie&sort=&q=&genre=&limit=` | across all libraries; `kind` may also list artist/album/track | Home, Search, Detail ("more like this") |
| `GET /api/items/{id}` | detail + `ancestors` + `children` (with `child_count`) + `files` (probe, playback; a movie's/episode's unprobed files are probed now) + `ids.musicbrainz` + `extra` | Detail, Player, Music pages |
| `GET /api/libraries/{id}/random`, `GET /api/items/{id}/random` | Play Random: `{type:"music", tracks}` (queue like /tracks) or `{type:"video", items}` (movies/episodes with a file, random, no Specials; `limit` ≤ 1000, default 100); items: show, season, artist, album | random.tsx |
| `GET /api/items/{id}/tracks` | play queue of an artist/album/track, each with `playback`, `start`/`end` (CUE) | Music pages, NowPlaying |
| `GET /api/libraries/{id}/playlists` · `GET /api/playlists/{id}` | imported playlists (`track_count`, `duration`, `missing`, `covers`) · one with its `tracks` (queue) | MusicLibrary, PlaylistPage |
| `GET/POST /api/user-playlists` (`{name, description?, items?, copy_of?}`) · `GET/PATCH/DELETE /api/user-playlists/{id}` · `POST …/items {items}` → `{added, skipped, …}` · `PUT …/tracks {tracks}` (new order / taken out) | your own playlists (404 for anyone else's); items = songs, albums, artists | MusicLibrary, UserPlaylistPage, Playlists.tsx, TV PlaylistMenus |
| `GET /api/items/{id}/download` · `GET /api/playlists/{id}/download` · `GET /api/user-playlists/{id}/download` · `GET /api/files/{id}/download` (Range, file name) | Android app downloads (403 unless `can_download`): manifest `{root, items, tracks, files[{id,name,size,url,items,audio,video,subtitles}], images, bytes, playlist?}`, then the original files | Android app (Bridge/DownloadService) |
| `GET /api/musicbrainz/search?kind=album\|artist&q=&artist=` · `POST /api/items/{id}/music-match {mbid}` | music Fix match | MusicFixMatch |
| `PUT /api/settings/music-lookup {enabled}` (state in `GET /api/settings` → `music_lookup`) | identification on/off | MusicSettings |
| `PUT /api/settings/music-output {output: aac\|flac}` (admin; state in `GET /api/settings` → `music_output`) | what unplayable music is converted to | MusicSettings |
| `GET /api/settings/encoders` · `PUT /api/settings/encoder {encoder\|null}` (admin) → `{choice, active, automatic, forced, options[{id,name,hardware}]}` | CPU/GPU choice (only encoders that pass a test encode; 400 otherwise) | TranscodeSettings |
| `PUT /api/settings/transcoding {max_transcodes}` (state in `GET /api/settings` → `max_transcodes`, `max_transcodes_auto`) | conversion limit | TranscodeSettings |
| `GET /api/unrecognized` · `GET /api/libraries/{id}/unrecognized` (admin) | unplaced files (`hint`, `guess`), files placed by Auto fill (`guessed: true`) + hand-identified/skipped ones (`manual`), with `library_*` | Identify.tsx |
| `GET /api/files/{id}/guess` (admin) | the form's "Best guess": forced guess → `{title, year, season, episodes, episode_title}` / `{title, year, edition}`; 422 nothing to go on | Identify.tsx |
| `PUT /api/files/{id}/skip` (admin) | don't place this file (`files.manual = {skip: true}`; `DELETE …/identify` undoes) | Identify.tsx |
| `PUT /api/files/{id}/keep` (admin) → `{kept: true}` | its hand identification (or guess) is right: off the Unrecognized list for good (409 nothing to keep, 400 music) | Identify.tsx |
| `PUT /api/settings/autofill {enabled}` (admin; state in `GET /api/settings` → `autofill`) | Auto fill on/off; re-places unplaced/guessed files at once | Identify.tsx `AutofillSettings` |
| `PUT /api/files/{id}/identify {title, year, season, episodes, episode_title, edition, tmdb_id}` · `DELETE` (admin) | identify a file by hand / forget it → `{item_id, title_id, note}` / `{recognized}` | Identify.tsx |
| `POST /api/identify/lookup {link, library_id}` · `GET /api/libraries/{id}/names` (admin) | TMDB/IMDb link → fields (409 without a key, 400 wrong type/unreadable) · names in a library for suggestions | Identify.tsx |
| `PUT /api/me/prefs {home_hero?, home_rows?: [{id, show}], watchlist_name?}` | the signed-in user's display prefs (returned in `/api/auth/state` → `user.prefs`); only sent fields change | auth.tsx, HomeSettings |
| `PUT /api/settings/watch {watched_percent 50–100, resume_after 0–600}` (admin; state in `GET /api/settings` → `watch`) | when titles count as watched / started | WatchSettings |
| `GET /api/tmdb/search?kind=&q=` · `POST /api/items/{id}/match {tmdb_id}` | Fix match | FixMatch |
| `GET /api/files/{id}/stream` | original bytes (Range), for playing; no file name sent (downloads are only for the Android app, `/download`) | Player |
| `GET /api/files/{id}/remux?t=&audio=&ch=&passthrough=` · `/seek?t=` | audio-converting live stream (fallback; `passthrough`: AC3/EAC3 copied) / its real start | Player |
| `GET /api/files/{id}/transcode?t=&audio=&h=&ch=&sub=` | video → H.264 + audio → AAC (fMP4), starting exactly at `t` (fallback; 503 at the limit). `sub` = picture track id or embedded stream number | Player |
| `POST /api/files/{id}/hls {remux?, auto?, height?, audio?, channels?, burn?, passthrough?, start?}` → `{id, playlist, variants, copy, channels, passthrough}` | open an HLS session (503 at the limit, 409 if not probed / no keyframes, 422 unknown `burn` track) | Player |
| `GET /api/hls/{sid}/index.m3u8` · `/{v}/index.m3u8` · `/{v}/init.mp4` · `/{v}/{k}.ts\|m4s` · `DELETE /api/hls/{sid}` | master / variant playlist / copy header / segment (made on demand; 409 superseded, 504 too slow) / close | Player (hls.js) |
| `GET /api/files/{id}/subtitles/{track}.vtt?shift=` | a text subtitle track (embedded `e<n>`, sidecar `x<n>`, downloaded `d<n>`) as WebVTT (400 for picture tracks) | Player |
| `PUT /api/settings/opensubtitles-key {key}` · `DELETE` · `POST …/test` (admin; state in `GET /api/settings` → `opensubtitles` `{configured, last4, verified_at, user, account, error}`) | the server's OpenSubtitles API key: checked first (400 refused; spaces/too short/a pasted sign-in token refused without asking them, `opensubtitles._sign_in_token`), never returned | OpenSubtitlesSettings |
| `PUT /api/settings/opensubtitles {username, password}` · `DELETE` (admin) | the optional OpenSubtitles account (signed in first; 400 refused; 409 without a key) | OpenSubtitlesSettings |
| `GET /api/settings/opensubtitles-save` (admin) → `{roots: [{library, path, exists, writable}], fix}` | can "Download locally" write in each TV/movie folder + the Linux drop-in command | OpenSubtitlesSettings (`SaveBeside`) |
| `POST /api/files/{id}/subtitles/d<n>/local` → `{saved}` | "Download locally": save a downloaded subtitle next to its video as `<stem>.srt` (403 not yours/admin, 404, 409 the OS refused) | FindSubtitles |
| `GET /api/files/{id}/opensubtitles?languages=` → `{what, by, results, account}` · `POST /api/files/{id}/opensubtitles {file_id, language, release, hearing_impaired}` → `{track, remaining, message}` | search for a file / download one as its track (409 no key, 429 daily limit, 502 OpenSubtitles failed) | FindSubtitles, TV Player |
| `DELETE /api/files/{id}/subtitles/d<n>` | remove a downloaded subtitle (who downloaded it, or an admin) | FindSubtitles |
| `GET /api/items/{id}/folders` (admin) → `{folders: [{path, files, missing}], more}` | a show's folders / a movie's files on the server | FixMatch |
| `GET /api/libraries/{id}/items?duplicates=true` (admin; 403 otherwise) | a library's titles in Possible duplicates (`duplicates.title_ids`): the Duplicates filter chip | Library.tsx |
| `GET /api/duplicates` (admin) → `[{type, kind, library, item_id, title, year, note, entries}]` | possible duplicates: `names` (one title with files found under different names), `copies`, `episode`, `libraries`, `same_title` | Duplicates.tsx |
| `GET /api/items/{id}/episode-orders` · `PUT /api/items/{id}/episode-order {group_id\|null}` (admin) | a show's TMDB episode orders (`{current, orders}`) / pick one and apply it now (→ item detail; `extra.episode_group`); 409 unmatched show or no TMDB key, 404 unknown order | EpisodeOrder |
| `POST /api/items/{id}/split {key}` (admin) → `{item_id}` | split a show's episodes found under another show name (`show_names[].key`) out as a show of their own (kept apart, `unmatched` until Fix match); 409 unknown/only name. `GET /api/items/{id}` of a show has `show_names`; of a season, each episode child has `file_paths` | Detail (ShowNames, episode list) |
| `POST /api/files/{id}/split` (admin) → `{item_id}` | take a movie's differently named file out as its own title (kept apart, `unmatched` until Fix match); 409 with the reason (own file, copies, only file, not a movie). `GET /api/items/{id}` of a movie with several files has `name`, `split_ok` and `split_name` (the title it would get) on each file | Detail (FileHead) |
| `POST /api/items/{id}/remove-missing` (admin) → `{removed, kept, title_removed}` | forget a movie's/show's files gone from disk and the movie/episodes left without one; 409 while the library folder can't be reached; `GET /api/items/{id}` of a movie/show has `missing_files` | Detail (MissingFiles) |
| `GET /api/files/{id}/audio?t=` | music converted to AAC (fMP4, `audio/mp4`) or FLAC (`audio/flac`, per `music_output`) from `t` | music.tsx |
| `GET /api/files/{id}/audio?whole=1[&t=&end=]` | the whole song (or a CUE stretch) converted into `cache/audio` (`stream.AudioCache`, 1 GB, oldest out) and served with Range/length; 503 without FFmpeg | iPad app `Music.swift` (Apple's player refuses a stream with no length) |
| `GET /api/images/{path}` | cached artwork (path-traversal checked) | everywhere |
| `GET /theatre` → 308 `/theatre/`, `/theatre/…` | the TV page (`tv/dist`; installed `bams/theatre`), no fallback, page not cached (`TheatreFiles`) | — |
| everything else | `web/dist` with SPA fallback (`SpaFiles`) | — |

Every `/api/` route needs a session except `/api/auth/state|login|setup` (401 otherwise; the UI then shows the
sign-in screen). Admin-only: library changes, scans list, settings changes, fs browse, unrecognised files, TMDB/
MusicBrainz search + Fix match, users. `/api/status` hides server paths from viewers.
Errors: `library.LibraryError` → 400 `{detail}`; the UI shows `detail` verbatim, so write messages for humans.

## 6. Configuration

| Setting | Where |
|---|---|
| Data dir | `--data-dir` > `BAMS_DATA_DIR` > systemd `STATE_DIRECTORY` > `%LOCALAPPDATA%\BAMS` / `~/.local/share/bams` (`config.default_data_dir`) |
| Host/port | `bams serve --host --port` (default 127.0.0.1:8484; `0.0.0.0` for the LAN, login required) |
| Accounts | web UI (Settings → Accounts), or `bams user add NAME [--admin] \| list \| passwd NAME \| remove NAME \| unlock NAME`; session length `auth.SESSION_DAYS`, `auth.MIN_PASSWORD` |
| Security | Settings → Security: `settings.lockout_threshold` (default 5), `ip_mode`/`ip_allow`/`ip_block`, `netflow_dir` (default `data/netflow`), `netflow_max_bytes` (default 10 GB); `bams security allow-all` |
| ffprobe / ffmpeg | `BAMS_FFPROBE` / `BAMS_FFMPEG`, then the Windows installer's `<install>fmpegin` (`probe.app_ffmpeg_dir`), PATH, winget package folder |
| Video encoder | Settings → Playback (`settings.video_encoder`, `stream.set_preferred`), else auto-detected (`stream.ENCODERS`); `BAMS_VIDEO_ENCODER=h264_nvenc\|h264_qsv\|h264_amf\|h264_vaapi\|libx264\|h264_mf`; VAAPI device `BAMS_VAAPI_DEVICE` (default `/dev/dri/renderD128`) |
| GPU decoding | on with a GPU encoder (`stream.hwaccel_args`); `BAMS_HWACCEL=none` turns it off, or names a method (`cuda`, `d3d11va`, `vaapi`…) |
| All-GPU filters (NVIDIA, Quick Sync, VAAPI, AMF) | on for SDR GPU-decodable codecs (`stream.gpu_filters`); `BAMS_GPU_FILTERS=0` turns them off; `BAMS_HWACCEL` other than auto / the encoder's own method turns them off too |
| Conversion limit | Settings → Playback (`settings.max_transcodes`); HLS tuning constants at the top of `hls.py` |
| Web UI dir | `bams/web` inside the package (installed copies), else `../web/dist` (repo checkout); `__main__._web_dir` |
| Installed service settings | Windows: tasks in the installer (rewritten into `serviceams-service.xml`); Linux: `/etc/default/bams` (`BAMS_USER`, `BAMS_HOST`, `BAMS_PORT`) + `sudo dpkg-reconfigure bams` |
| Indexed extensions | `config.VIDEO_EXTS` (FORMATS.md §1), `config.AUDIO_EXTS` (FORMATS.md §5) |
| Music art file names | `config.ALBUM_ART_NAMES`, `ARTIST_ART_NAMES`, `ART_EXTS` |
| Music identification | `settings.music_lookup`; MusicBrainz User-Agent in `musicbrainz.USER_AGENT` |
| Skipped folders | `config.SKIP_DIRS` (anywhere), `config.EXTRAS_DIRS` (only inside a title folder) |

## 7. Tests (`server/tests/`)

| File | Covers |
|---|---|
| `conftest.py` | `env` fixture (data dir + media dir + connection; resets guard roots), `unguarded` (temporarily lift the guard to mutate a media tree), `make_tree()`, `signed_in(app, name, admin)` (a TestClient with an account, signed in: every API test needs it) |
| `test_devices.py` | /api/hello + server name (default from the first admin, admin-only, reset), link codes (approve, used/wrong codes, throttle, expiry), token sign-in, bearer requests, cookie cross-site still refused, CORS without credentials, media tickets (media-only, GET-only, forged/expired, end with the session; POST/DELETE on a ticket path with the token), traffic log shows the real path |
| `test_editions.py` | edition names (and names that only look like one: "Uncut Gems", "The Final Cut"), editions kept apart from the plain title but matched to the same TMDB show, an older merge split by the next scan, movie editions; country tags ("(US)"/"(UK)" shows apart, watched state kept, each matched to its country's TMDB show) |
| `test_music_home.py` | Music Home: song holiday words (no false hits), upcoming holidays, release days from tags and MusicBrainz (reissue days passed over), sections and shuffles, 20 recent, leap day, not-music 400, manifests' holidays |
| `test_holidays.py` | holiday dates (Easter, Hanukkah, Lunar New Year, nth weekdays against known years), next/recent (today = upcoming), word matching (no false hits), routes (rows, library filter, random), admin overrides (in/out/auto, 403 for viewers), the Unidentified filter, TMDB movie keywords stored and matched |
| `test_switch.py` | Switch account: add/switch/remove (tokens only in HttpOnly cookies), wrong password and other sites refused, sign-out moves to the next account, sessions ended elsewhere drop off |
| `test_auth.py` | hashing, 401 everywhere, first admin only from loopback, sign in/out, throttle, viewer 403s, users CRUD + last-admin rules, own password, cross-site refusal, v4 migration |
| `test_security.py` | waits doubling + 429 not counted, lockout + unlock (API, CLI), reset on success, threshold, unknown names alike, admin lock signs out, sign-in log filter/paging, IP rules (v4/v6/mapped) + API + self-block refusal + `allow-all`, traffic log (every/blocked request, user, bytes), size cap + paging + search, folder/size settings. A `clock` fixture patches `security.now` |
| `test_watchlist.py` | the watch list: add/list/remove (newest first, `show`/`season_id`), video kinds only, `watchlist` flags on lists and pages, per account (+ removed with the account), 401, merges keep entries, deleted items leave, `watchlist_name` pref, v12 migration |
| `test_watch.py` | progress / 90% rule / play count, mark show watched, Continue Watching + next episode (seasons, specials, `season_id`, `last_watched_at`), taking a title out until it's watched again, per user, merges keep state, threshold settings, per-user prefs, Home rows pref (order, dedupe, validation) |
| `test_identify.py` | unrecognised list + names, identify (episode / extra), rescan keeps it, undo, validation + viewer 403, TMDB/IMDb link lookup against a fake TMDB; Auto fill: guesses placed + listed, keep, skip, rescan keeps both, setting off/on; Keep (hand-identified and guessed files leave the list, 409/404/403) |
| `test_opensubtitles.py` | against a fake OpenSubtitles (`app.state.opensubtitles_transport`): search by TMDB id + season/episode + the file's hash (sorted, lowercase), by name for a movie without ids, the key like TMDB's (refused/not kept, never returned, test, removed = off), account refused/kept, token reused and re-made, download into the data dir (media untouched), no second download, quota 429, removal rights |
| `test_subtitles.py` | language names, sidecar matching + labels, VobSub sidecar listing (languages from the .idx, lone .idx/.sub ignored), shift, real SRT/cp1252 sidecar through the API (media untouched), a hand-written PGS track and a VobSub sidecar burned in (HLS from 0 and mid-line, live stream mid-line) |
| `vobsub.py` (helper) | writes `.idx` + `.sub` pairs from 2-bit bitmaps (pictures split over 2048-byte packs), for tests and test media |
| `test_readonly.py` | 15 write attempts must all raise and leave the tree byte-identical; reads allowed; full scan leaves media untouched; root validation |
| `test_parse.py` | hyphenated names (Catch-22 folder, Ant-Man/Spider-Man/Obi-Wan/She-Ra/9-1-1, "Naruto-01" stays an episode, lowercase scene groups), `title_folder`; real-world names: scene packs, nested packs (megapack/show/S03/release/…), Plex layout, friend's quoted format, multi-ep, ranges, id tags, release-tag brackets, extras with the season in their name, Series-N folders, movies; `guess()` cases (and where it gives up) |
| `test_scanner.py` | grouping, idempotent rescan, moved file keeps its row, deleted → flagged, offline root, movie versions, no write lock while walking/hashing, unnumbered extras in season folders (+ merge), progress reports (done/total/bytes) + Scheduler record |
| `test_duplicates.py` | Possible duplicates and Split out: a merge listed with both files on the page, the split title stays apart across rescans/matching/Fix match, copies and CD parts, an episode with two files, a file named like the movie in another film's folder, a season's episode files, a merged show split back |
| `test_remove_missing.py` | Remove from BAMS on a title's page: a deleted movie removed (stays gone after a rescan), one missing version keeps the movie, a show loses only its missing episodes, a file back on disk kept, unreachable folder → 409, admins and movies/shows only |
| `test_episode_order.py` | a show's episode order (fake TMDB episode groups): group → seasons, picking DVD order retitles the episodes, kept through a refresh, back to TMDB's seasons, Fix match to another show forgets it; the API (admins only) |
| `test_matcher.py` | fake TMDB (httpx.MockTransport): match, merge of two folders, episode fill, unmatched, no key sent to the image CDN, exact title beats a wrong year, franchise-prefix tail rule; pictures missing from the data dir restored (dropped by TMDB, image server down, path check) |
| `test_api.py` | library CRUD/validation, fs browse, SPA fallback, key never returned, saving a key queues TV/movie libraries, cross-thread connection, movie-in-TV-library hint, library order + v7 migration, files are streamed but never offered for download (no route, no `download_url`, no file name) |
| `test_stream.py` | audio channels, burn-in + GPU filter commands (NVENC; QSV/VAAPI/AMF chains, interlaced/unknown, failure memory), output_size with SAR, probe sar/field_order, copy-HLS command (temp_file, audio copy), a real remux over HLS (+ AC3 pass-through over HLS and live) through the API (5.1 AAC, segments from two runs line up); playback plan table (incl. transcode cases, Hi10P, no FFmpeg); encoder detection (order, platform, override, cache; the test uses the real options, VAAPI falls back to constant QP), encoder choice (fallback, env wins, API, restart); transcode filter chain + command, tone-map choice, GPU decode args, HLS command, DV profile from ffprobe; a real FFmpeg remux of a generated AC3 file, the live remux's audio starting at the keyframe (correlation with the original), an unprobed file probed when its episode is opened, and a real Xvid → H.264 transcode through the API (skipped if FFmpeg/an encoder is missing) |
| `test_audio_lag.py` | files storing their sound 20 s behind the picture (HEVC; AAC 5.1 with a PCE = "unknown" layout, mono, stereo with no language and default=0): `audio_lags` finds them (not interleaved files), the old HLS command loses the sound, HLS segments from 0 and after a seek + the live stream carry it, the TV apps' copy-HLS (MPEG-TS and fMP4, from 0 and a run after a seek), the live remux (sound in the stream's first seconds, in step with the picture after a seek: correlation), through the API (real FFmpeg) |
| `test_keyindex.py` | index keyframes = a full ffprobe read (MKV, MP4, faststart MP4, MOV; B-frames, a delayed video track), sparse Cues used and played as real TS copy-HLS (every segment exactly its frames, a seek first), an index listing a non-keyframe refused, a long file checked in three stretches, no index (piped MKV, fragmented MP4, AVI) → full read |
| `test_copy_hls_playback.py` | what the TV apps get, real FFmpeg, MPEG-TS (Samsung) and fMP4 (Fire TV): an AC3 episode with sparse Cues played, paused past `IDLE` (asleep, segments gone), resumed, re-made and seeked; every segment exactly its frames, one clock for all runs (subtitle timing), sound covering each segment (incl. the first of a run started mid-file) and continuous within a run |
| `test_hls.py` | playlists (master, copy), ladder; sessions against a fake FFmpeg (on-demand restarts, start position, superseded requests, failure → GPU-less retry, stop-ahead + pruning, Auto switch, copy numbering from the dry run + runs in their own folder, pieces at keyframes the list lacks joined to their segment, the last segment of a finished run (also from a leftover `.tmp` list), idle sleep + wake, a sleeping conversion gives its place up, limit), keyframe cache, a real Xvid HLS conversion through the API, settings API |
| `test_music.py` | music path/tag parsing, tag normalisation, codec names, scanning/moves/parser bumps, a real FLAC/ALAC/MP3 album (tags, embedded + folder art, transcode stream, media untouched), `plan_audio`, v1→v3 migration |
| `test_music_extras.py` | cue parsing, CUE image split / sheet edited or removed, queue `start`/`end`, real FLAC with an embedded sheet; playlist parsing, import, follow-the-file; a cover/artist image added later vs CAA/Commons; album merge + rescan + best file, unsure matches not merged; refresh; FLAC command + API; music art missing from the data dir restored |
| `test_downloads.py` | Android downloads: the per-account switch (admins always; turned on/off), the original file with its name + Range resume, manifests for a movie, show/season/episode (with ancestors, sidecar subtitles as WebVTT), artist/album/track and an imported playlist |
| `test_user_playlists.py` | your own playlists: make/fill (album, artist: each track once)/reorder/take out/rename/delete, private (404 for others), copy of an imported playlist, download manifest; quality fields on tracks, a real 24-bit FLAC |
| `test_music_match.py` | identification against fake MusicBrainz/CAA/Wikimedia (`httpx.MockTransport`): matching, tag ids, unmatched/ambiguous, rescans keep data, local art wins, service down, settings toggle + Fix match API |

## 8. Where to change X

| I want to… | Go to |
|---|---|
| Theatre mode: a remote's key, the mouse, screen size | `tv/src/pckeys.ts` (+ a row in `tv/test/pckeys.test.ts`), `pointer.ts`, `scale.ts`; anything PC-only checks `platform.pc()` |
| Theatre mode: what a PC's browser plays, the fallback order | `tv/src/plan.ts` (`pcCaps`), `screens/Player.tsx` `begin` / `fail` |
| What counts as a single (vs an album) | `music.SINGLE_MAX_TRACKS`, `music.single_sql` (MusicBrainz type `Single`, else track count); counts in `app.ITEM_SELECT` (`single`, `single_count`); labels `web/src/format.ts` `recordsLabel`/`sortSingles` (shared with the TV) |
| Top Played Songs: which songs match ListenBrainz's ranking | `music.top_tracks` (recording id, title, `song_key`), `app.artist_top_tracks`; artists without an id: `music_match.match_artist` / `_artist_by_songs` |
| Phones' full-screen music player | `web/src/components/FullPlayer.tsx` (+ `.fp*` CSS); online `NowPlaying.tsx`, offline `phone/App.tsx` `NowPlaying` / `OfflineQueue` (play order from the app's `Music.state` `order`) |
| Theatre mode: the Quality menu (sizes, Auto, remembered choice) | `tv/src/screens/Player.tsx` `QUALITIES` / `qualityFor` / `chooseQuality`, `prefs.quality` |
| Recognise a new naming pattern | `parse.py` (+ a case in `test_parse.py`, bump `PARSER_VERSION`) |
| How hyphenated names are read | `parse._read` / `_protect` / `_GLUED` (what the other half may have been read as) |
| OpenSubtitles: what's asked, how results are shown | `opensubtitles.lookup` / `_params` / `_result` / `search`; web `FindSubtitles.tsx`, TV `FindSubs` (`screens/Player.tsx`); languages in `web/src/subtitleLangs.ts` |
| OpenSubtitles key, account, limits | `opensubtitles.save_key`, `sign_in`, `_MIN_INTERVAL`, `download`; routes `/api/settings/opensubtitles*` in `app.py`; `OpenSubtitlesSettings.tsx` |
| Sleep mode (how many episodes) | `SLEEP_MORE` in `web/src/pages/Player.tsx` and `tv/src/screens/Player.tsx` |
| Change Auto fill's best guesses | `parse.guess` (`_folder_show`, `_names_film`, `_decollect`, `_tidy`, `_loose_number`, `_LOOSE_EP_RE`, `_LOOSE_SEASON_DIR_RE`, `_DISC_DIR_RE`, `_bare`) + a case in `test_parse.py`, bump `PARSER_VERSION` |
| Change how files group into shows | `items.get_or_create_title`, `parse.title_key` |
| Tune TMDB matching | `matcher.score` (tail-of-ours rule), `matcher.best_match`, `matcher.choose` (exact title vs wrong year), `ACCEPT`, `EXACT` |
| Make failed TMDB matches get retried | bump `matcher.MATCHER_VERSION` (per-library setting `matcher_version:<id>`, `jobs.should_rematch`); one-off: `POST /api/libraries/{id}/scan?rematch=true` |
| Change which folder names the show | `parse._show_dir` (season folder → the folder above; else deepest season-pack folder), `parse._folder_year` |
| Add an API field the UI needs | serialiser in `app.py` (`item_summary`/`item_detail`/`file_info`) + type in `web/src/api.ts` |
| Add a page | `web/src/pages/*.tsx` + route in `App.tsx` (+ Sidebar link) |
| Change playback rules or codecs | `stream.plan` / `stream.video_copyable` (+ `test_stream.py`, FORMATS.md) |
| Tune transcode quality / size / encoders | `stream._encoder_args`, `_max_bitrate`, `_box`, `QUALITIES`, `ENCODERS`, `transcode_filters` |
| Change how libraries are ordered | `library.ORDER` / `listed` / `reorder`; UI `Sidebar.tsx`, Settings ▲▼. Other servers' libraries (per browser): `servers.tsx` `setLibraryOrder` / `describe`, `Sidebar.tsx` `RemoteLibraries` |
| Add a scan step to the progress display | call `progress(step, done, total, bytes_done, bytes_total)`; units per step in `unitOf()` (`Settings.tsx`) |
| Tune HLS segment length | `stream.SEGMENT` (conversions; copies follow the file's keyframes) |
| Which codecs the browser is asked about | `canDecode()` in `web/src/pages/Player.tsx` |
| Which audio may pass through untouched | `stream.PASSTHROUGH_AUDIO` + `PASS_TYPES` in `Player.tsx` (must go into MP4 cleanly) |
| All-GPU path for an encoder | `stream._GPU_DECODER`, `_GPU_SCALER`, `gpu_filters`, `_gpu_filter_chain` (+ `test_all_gpu_filters_…`) |
| How the TV app signs in / opens media | `devices.py` (`LinkCodes`, `Tickets`, `MEDIA_PREFIXES`), `LoginRequired` in `app.py`; TV side `tv/src/api.ts` |
| What the TV plays as-is / how | `tv/src/plan.ts` (`TV` caps), `tv/src/screens/Player.tsx` `begin` (copy-HLS in TS on the TV) |
| TV remote navigation | `tv/src/nav.ts` (`move`, `reveal`, `settleFocus`), key handling in `tv/src/App.tsx`, player keys + controls fade (`wake`, `OSD_HIDE`) in `Player.tsx`; tests `tv/test/nav.test.ts` (`cd tv && npm test`) |
| Build / sign / install the TV app | `tv/README.md`, `tv/scripts/wgt.mjs`, `tv/tizen/config.xml` |
| Build / sign / install the Fire TV app | `firetv/README.md`, `firetv/build.mjs`, `firetv/app/build.gradle.kts` (release key: `firetv/keystore.properties`, git-ignored) |
| What a Fire TV plays as-is / how | `firetv/.../Caps.kt` (device caps) → `tv/src/plan.ts` `fireCaps`/`convertHeight`; player `Video.kt` ↔ `ExoEngine` (`tv/src/engine.ts`); keys `MainActivity.kt`; stalls / refused Dolby sound → `Player.tsx` `stall`/`fail` + `plan.soundToAac` |
| Web player quality menu sizes | `QUALITIES`, `qualityName`, `srcSize`/`maxSize`/`fullSize` in `web/src/pages/Player.tsx` (server side `stream._box`, `QUALITIES`) |
| Who may call a route | `dependencies=ADMIN` / `me=Depends(current_user)` in `app.py`; public routes in `PUBLIC_API` |
| Password / session rules | `auth.py` (`MIN_PASSWORD`, `SESSION_DAYS`, `_SCRYPT`, `Throttle`) |
| Wrong-password waits / lockout / sign-in log | `security.py` (`wait_after`, `MAX_WAIT`, `DEFAULT_THRESHOLD`, `AUTH_LOG_KEEP`), login flow `app.auth_login` |
| IP list rules | `security.IpPolicy` (`allowed`), `clean_entries`, `save_policy`; UI `SecuritySettings.tsx` `IpCard` |
| What the traffic log records / how it rotates | record dict in `security.Gate`; `netflow.py` (`segment_size`, `SCAN_BUDGET`, `DEFAULT_MAX_BYTES`) |
| When something counts as watched, what Continue Watching offers | admin settings via `watch.thresholds` (defaults `WATCHED_PERCENT`, `RESUME_AFTER`), `continue_watching`, `next_episode`; what "Remove from Continue Watching" hides and what brings it back: `hide_continue` + `taken_out` |
| Long press: web / holding OK on the TV | web `useLongPress` in `components/Cards.tsx` (`LONG_PRESS`); TV `tv/src/hold.ts` (`HOLD_MS`, `NO_UP_WAIT`; any element with `data-hold` + `onContextMenu`), tests `tv/test/hold.test.ts` |
| Episodes have another episode's title (DVD vs aired order) | admins' Episode order on the show page; `matcher.group_seasons` (how a TMDB episode group maps to seasons/episodes), `_apply_seasons` |
| What counts as a possible duplicate / when a file can be split out | `duplicates.py` (`report`, `split_readings`, `split`), `matcher._merge_duplicate` |
| What a hand identification can say / how links are read | `identify.py` (`manual_parsed`, `lookup`, `_TMDB_URL`), `IdentifyIn` in `app.py`, `Identify.tsx` |
| Add a per-user preference | `auth.PREFS` (+ `auth._valid` if it isn't a bool) + `PrefsIn` in `app.py` + `Prefs` in `web/src/api.ts` / `DEFAULT_PREFS` in `auth.tsx` |
| The watch list: what can go on it, order, how entries look | `watch.LISTABLE` / `add_to_list` / `watch_list`, route `get_watchlist` in `app.py`; merge + look `everywhere.listedOrder` / `listedLook` (shared with the TV); web `Cards.tsx` `ListToggle` / `ListedCard` / `listedPage`, `pages/Watchlist.tsx`; TV `ListMenu.tsx`, `screens/Watchlist.tsx`; default name `homeRows.WATCHLIST_NAME` |
| Editions: which words make one, how it's named (a show's country tag: `parse.country_tag`, TMDB preference in `matcher.best_match`) | `parse._EDITION_RE` / `edition_of` (+ `test_editions.py`; bump `parse.PARSER_VERSION`), `items.edition_name`, `matcher._merge_duplicate` |
| Holidays: which ones, their dates or words | `server/bams/holidays.py` `HOLIDAYS` (id, name, date rule, words; ids are stored in `holiday_tags`, keep them stable) + `test_holidays.py`; labels `everywhere.holidayLabel`/`holidayTitle` |
| Switch account (how many, what happens on sign-out) | `app.py` `OTHERS`/`MAX_OTHERS`, `auth_*account*` routes, `auth_logout`; web `components/Accounts.tsx`, `auth.tsx` signOut; theatre `tv/src/api.ts` `stashAccount`…, `screens/Accounts.tsx`, `Rail.tsx` (test `tv/test/accounts.test.ts`) |
| Add or change a Home row | `web/src/homeRows.ts` `defaultRows` (id, label, default place) + what it asks and how servers merge in `web/src/everywhere.ts` `homeSpecs`/`mergeRow` (web `pages/Home.tsx` and TV `tv/src/screens/Home.tsx` both use them); ids are saved in users' `home_rows`, so keep old ids stable |
| Other BAMS servers in a client | web `web/src/servers.tsx` (connect, `rewrite` of links, `/r/:rid` scope; pages use `useScope()`), `components/RemoteSettings.tsx`; TV `tv/src/api.ts` (extras, `apiFor`/`mediaFor`), `screens/Settings.tsx`, Connect/Link (`adding`/`target`) |
| How Home/Search merge servers | `web/src/everywhere.ts` (`newestFirst`, `interleave`, `continueOrder`, `mergeGenres`, `byTitle`) |
| Music on the TV | `tv/src/music.tsx` (player), `tv/src/screens/Music.tsx` (pages, NowPlaying, MusicHomeShelves), media keys in `tv/src/App.tsx`; the fireplace `tv/src/Fireplace.tsx` |
| Music Home (sections, sizes, which songs are a holiday's) | server `app.py` `music_home` (`MUSIC_HOME_RECENT`, `MUSIC_HOME_HOLIDAY_DAYS`, `_this_week`), `holidays.songs`/`SONG_WORDS`, release days `music.fill_release_dates` + `music_match.match_album`; web `pages/MusicHome.tsx`, phone offline `phone/lib.ts` `musicHome` + `pages.tsx` `OfflineMusicHome`, TV `screens/Music.tsx` `MusicHomeShelves`; dates `web/src/format.ts` (`thisWeek`, labels; shared) + `test_music_home.py` |
| The fireplace clip | `web/public/fireplace.mp4` + `tv/public/fireplace.mp4` (same file) and `fireplace-CREDITS.txt`; credit text in both `Fireplace.tsx` |
| Recognise more sidecar subtitle names / languages | `subtitles.sidecars`, `subtitles.tracks` (`_FLAGS`), `subtitles.language`; VobSub: `vobsub_streams` |
| Auto quality sizes | `hls.LADDER`, `hls.ladder` |
| How far ahead / behind HLS works | `AHEAD`, `SOON`, `KEEP`, `SWITCHED`, `IDLE`, `FORGET` in `hls.py` (seconds) |
| Copy-HLS keyframes (index formats, the check) | `keyindex.py` (`_matroska`, `_mp4`), `stream.keyframes` / `_index_agrees` (`INDEX_CHECKS`); tests `test_keyindex.py` |
| Add a file type to index | `config.VIDEO_EXTS` / `config.AUDIO_EXTS` + FORMATS.md |
| Recognise a new music folder/file layout | `music.parse_track` / `_clean_title` (+ a case in `test_music.py`, bump `music.PARSER_VERSION`) |
| Which music formats play as-is | `stream.BROWSER_AUDIO_FILES` (+ `test_plan_audio`, FORMATS.md §5) |
| Tune music matching | `music_match.score_release`, `ACCEPT`; artist rule in `match_artist` |
| When albums merge / how often music refreshes | `music_match._pinned`, `MERGE_SCORE`; `REFRESH_AFTER`, `REFRESH_PER_SCAN` |
| CUE sheet reading / which sheet applies | `cue.parse`, `cue.file_for`; `scanner.scan_library` → `sheet_for` |
| Playlist formats / entry matching | `playlists.parse_*`, `playlists.resolve` (`find`) |
| Your own playlists (rules, what can go in) | `user_playlists.py` (`track_ids`, `add`, `set_tracks`), routes `/api/user-playlists*` in `app.py`; web `components/Playlists.tsx` + `UserPlaylistPage`; TV `PlaylistMenus.tsx` + `UserPlaylistScreen` |
| The quality line under a playing song | `web/src/quality.ts` (shared: web NowPlaying, TV NowPlaying, phone App.tsx); fields from `stream.plan_audio` (`sample_rate`, `bit_depth`, `bitrate`, `channels`, `convert_to`) |
| iPad app: build, install, update | `ios/README.md`, `.github/workflows/ios-app.yml`, `ios/project.yml` (`MARKETING_VERSION`); updates `Updater.swift` |
| iPad app: what the page may ask of it | `ios/BAMS/AppDelegate.swift` `features` + `web/src/android.ts` `iosHas`; messages `Bridge.swift` |
| Android app: what's downloaded / how | server `_manifest`, `item_download`, `download_file` in `app.py`; app `Store.kt`, `DownloadService.kt`, `Bridge.kt`; web `components/Download.tsx`, `android.ts` |
| Android app: streamed music (lock screen) | web `music.tsx` `AppMusicProvider` (gate `android.appPlaysMusic`); app `Music.stream`, `Streams.kt`, bridge `musicStream` |
| Android app: offline pages, offline playback | `web/src/phone/` (rebuild `npm run build:app`, then the APK); `PlayerActivity.kt`, `MusicService.kt`, `Music.kt` |
| Android app: offline video controls, sleep mode | `PlayerControls.kt` (look, menus, `SKIP_*`, `CREDITS`), `PlayerActivity.kt` (queue, `sleep`, `SLEEP_MORE`); the web's twin is `pages/Player.tsx` |
| Android app: Local Files | names → show/movie: `web/src/phone/localNames.ts` (+ `web/test/localNames.test.mjs`, `cd web && npm test`); library, next episode: `local.ts`; page: `LocalPage.tsx`; folders, scan, tags, file types: `Local.kt`; playing: `Bridge.kt` `playVideo`/`musicPlay` with sid `local`, `PlayerActivity.kt` / `Music.kt` `uri` items |
| Build / install the Android phone app | `android/README.md` (source the Android `env.sh`, `./gradlew assembleDebug`) |
| Gapless timing / music player behaviour | `web/src/music.tsx` (`PRELOAD_BEFORE`, `ARM_BEFORE`, `advance`, `tick`) |
| Converted-music formats | `stream.MUSIC_OUTPUTS`, `stream.audio_cmd`; setting in `app.put_music_output` |
| Pictures missing from the data dir (moved server) | `matcher.restore_images` + `Tmdb.restore`; music `music._drop_lost_art` → `fill_artwork`, `match_music_library` (`poster_src.lost`) |
| Add a music metadata source | `musicbrainz.py` (client) + `music_match.py` (apply) + credit in `pages/Music.tsx` `About` |
| Add a DB column/table | `db.SCHEMA` + `SCHEMA_VERSION` + migration step |
| Anything that touches media files | **only** through `readonly.py`; never write (the one exception: `readonly.create_sidecar` for subtitle copies); keep `test_readonly.py` green |
| "Download locally" (names, rights, the Linux command) | `opensubtitles._local_names`, `_write_beside`, `save_locally`, `save_check`; route `save_subtitle_locally` in `app.py`; the write itself `readonly.create_sidecar` |
| Theme / colours | `:root` tokens at the top of `web/src/styles.css` |
| Release a new version | bump `config.VERSION`, `deploy/build.py all` (deploy/README.md) |
| Change what the installers install / ask | Windows `deploy/windows/bams.iss`; Linux `deploy/linux/debian/postinst` (+ `prerm`/`postrm`) |
| Bump Python, WinSW or the downloaded FFmpeg | `deploy/pins.json` (url + version + sha256 together) |
| Change Python dependencies | `server/pyproject.toml`, then re-lock `deploy/requirements.txt` (command in deploy/README.md) |
| The TMDB key guide | `web/public/help/tmdb.html` (+ screenshots in `help/img/`) |

## 9. Conventions

- Tests never touch the network: real-service code gets a `transport=` (`httpx.MockTransport`), and music
  `run_scan` calls in tests pass `do_match=False`.
- Server: stdlib `sqlite3` (no ORM). Explicit `Tx` for multi-statement writes. Network calls happen **outside**
  transactions. Comment the *why*. Type hints throughout. No new dependency without checking its license.
- Web: function components + hooks. No state library, no CSS framework. Fetch via `api.ts`/`useApi`. All
  colours come from CSS tokens. Real data only, with empty states.
- Cross-platform: `pathlib`/`os.path`, POSIX-style `rel_path` in the DB, `normcase` comparisons for roots.
