# BAMS for iPad

An iPad app (iPadOS 15 or later; made for the iPad Air 2, whose last version is 15.8.8) that is the BAMS web UI, plus
what the Android app adds around it (android/), **except downloads** (owner's decision: Apple's player can't play most
original files, MKV, DTS, TrueHD…, so offline copies would need more work; docs/IOS-PLAN.md §9 keeps the options).

- **Online** it shows your server's own web UI in a WKWebView: the same pages as in a browser. Inside the app the page
  hands music to the app's player and asks the app for full-screen video (`web/src/android.ts`, `window.bamsApp`).
- **Servers:** a list of servers, each with every address it was reached at (home and away), tried in turn, the last one
  first. Signed in at one address, signed in at the others too.
- **No server in reach:** the app's own pages (built from `web/src/phone/`, `npm run build:app`, bundled in the app):
  the server list, with "Go online" when the server answers again.
- **Music** plays in Apple's player (`Music.swift`): it carries on with the screen locked and shows on the lock screen,
  in Control Center and on headphone/AirPods buttons. Songs in a format Apple's player can't play (AIFF, Ogg/Opus, WMA,
  APE, DSD…) come from the server converted as a whole file (`/api/files/{id}/audio?whole=1`): Apple's player refuses
  the live conversion, which is a stream with no length.
- **Updates** come from the GitHub releases, through TrollStore (`Updater.swift`).

## How it fits together

| Part | What it does (Android counterpart) |
|---|---|
| `WebController.swift` | the web view (`MainActivity.kt`): finding a server at start, the bundled pages at `bams-app://app/…` when none answers, a new web view at each switch (a WKWebView can't clear its history), links to other sites in the browser, full-screen video, the update offer |
| `Bridge.swift` | `window.bamsApp` (`Bridge.kt`): a script at document start with the app's version and `features`; the same messages as `bamsAndroid`, checked by origin (the app's servers and its own pages); the bundled pages' scheme handler |
| `Servers.swift`, `Http.swift` | servers known by their `/api/hello` `id`, with all their addresses (`Servers.kt`, `Http.kt`) |
| `Music.swift` | AVQueuePlayer with the lock screen and remote commands; the queue is the app's own list (`Music.kt`, `MusicService.kt`, `Streams.kt`) |
| `Updater.swift` | the newest `BAMS-iOS-<v>.ipa` across releases, checked against GitHub's SHA-256, handed to TrollStore (`Updater.kt`) |

The page knows the app by `window.bamsApp` (`android.ts`: `appPlatform` "ios", `appDevice` "iPad", `appDownloads`
false) and what it can do by `bamsApp.features` ("fullscreen", "music"), never by its version number. Older servers'
pages don't know `bamsApp` and act as in Safari.

## Build

There's no Mac: GitHub builds it (`.github/workflows/ios-app.yml`, a macOS runner with Xcode 16.4, free for this public
repo). `ios/project.yml` is the project (XcodeGen makes the Xcode project in CI; none is in git). The app's version is
`MARKETING_VERSION` there: bump it for every IPA handed to the owner.

- **Test build:** every push to a `claude/ios-*` branch, or Actions → iPad app → Run workflow with no tag. The IPA is a
  workflow artifact: `gh run download <run> -n BAMS-iOS-ipa`. Test builds can be inspected over USB (`get-task-allow`),
  never offer an update by themselves, and their update button also finds pre-releases.
- **Release build:** Run workflow with a release tag (`v0.22.0`): the IPA goes on that release with its SHA256SUMS line.
  It goes on the current server release, never a release of its own (that would become "latest", which the server's
  updater reads). The Windows workflow shares the `release-assets` concurrency group (both rewrite SHA256SUMS.txt).
- GitHub's macOS runners sometimes wait 15 minutes and give up ("not acquired… capacity"): run it again.

The IPA is ad-hoc signed only: TrollStore signs apps on the iPad itself. There's no signing key to keep.

## Install on the iPad: TrollStore

TrollStore installs apps permanently, with no Apple ID and no 7-day expiry. It uses an iOS bug Apple never fixed on
iPadOS 15.8.x (and 14.0–16.6.1, 17.0). Don't update iPadOS past 15.8.8 without checking that TrollStore still works.

**Once, from a Linux PC** (TrollRestore, github.com/JJTech0130/TrollRestore; it needs the pymobiledevice3 of its day,
4.14.16, newer ones lack `cli_common.Command`):

1. `usbmuxd` installed; a Python venv with `pymobiledevice3==4.14.16` and TrollRestore's requirements.
2. On the iPad, Find My off (Settings → your name → Find My; if no Apple ID is signed in, it's off already). Plug it in,
   unlock it, tap Trust.
3. `python trollstore.py`, app to replace: `Tips`. The iPad restarts.
4. Open Tips → Install TrollStore (and its persistence helper if offered). Find My back on.

**The app:** open the IPA with TrollStore (a link `apple-magnifier://install?url=<IPA address>` in Safari, or download it
and share it to TrollStore). Updates install over it and keep its data.

**After an update, swipe the app away and open it again:** TrollStore replaces the app on disk but leaves a running copy
running (the old version). The in-app update closes the app itself.

## Debugging from Linux

`pymobiledevice3` (current version, its own venv): `syslog live` shows the app's lines (`BAMS …`, the page's console
errors too); `webinspector js-shell --bundle-id media.bams.ios` runs JavaScript in the page (test builds only, Web
Inspector on in the iPad's Safari settings, iPad unlocked with the app in front).
