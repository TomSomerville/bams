// The BAMS apps: Android (android/: the web UI in its WebView, plus downloads of the original files, to watch and
// listen with no connection) and the iPad (ios/: the web UI, no downloads). The Android app injects
// `window.bamsAndroid` (a WebMessageListener, only for the servers it was given), the iPad app `window.bamsApp` (same
// messages); in a browser both are missing and none of this shows.
//
// Shared with the app's own pages (android/web: Downloads, Servers), which are built from this folder and run
// even with no server: keep it free of React, the router and server-only imports.

/** A server as the app knows it: the address this page reached it at and, for another server, its token. */
export type AppServer = { url: string; name: string; token: string | null };

export type Volume = { id: string; label: string; free: number; total: number; removable: boolean };

export type AppInfo = {
  version: string;
  /** where new downloads go (a Volume id) */
  location: string;
  volumes: Volume[];
  wifiOnly: boolean;
  /** bytes the downloads take */
  used: number;
  /** what this phone decodes, in BAMS's probe names ("AAC", "AC3", "H.264", "HEVC"…) */
  codecs: { audio: string[]; video: string[] };
};

/** One download as the app tracks it: a title, a season, a show, an album, an artist or a playlist. */
export type DownloadState = {
  state: "none" | "queued" | "downloading" | "paused" | "done" | "failed";
  /** 0..1 */
  progress: number;
  bytes: number;
  error?: string | null;
  /** part of another download (an episode of a downloaded season): it can't be removed on its own */
  within?: string | null;
};

/** Fired on window when downloads changed (queued, progress, done, removed): buttons ask again. */
export const DOWNLOADS_CHANGED = "bams:downloads";

type Port = { postMessage(m: string): void; addEventListener(t: "message", f: (e: { data: string }) => void): void };

/** The iPad app (ios/) injects `window.bamsApp` at document start: the same messages as `bamsAndroid`, plus what this
 *  version of the app can do (`features`), so nothing here depends on its version number. */
type IosPort = Port & { platform: "ios"; version: string; features: string[] };

const ios = (window as unknown as { bamsApp?: IosPort }).bamsApp ?? null;
const port: Port | null = ios ?? (window as unknown as { bamsAndroid?: Port }).bamsAndroid ?? null;

/** In one of the BAMS apps (Android or iPad), or in a browser. */
export const inApp = port !== null;

/** Which app: "android" (downloads, its own Downloads screen) or "ios" (the iPad: no downloads). */
export const appPlatform: "android" | "ios" | null = ios ? "ios" : port ? "android" : null;

/** The device the app runs on, for wording ("This phone", "This iPad"). */
export const appDevice = appPlatform === "ios" ? "iPad" : "phone";

/** Downloads (buttons, the Downloads screen, storage settings): the Android app only. */
export const appDownloads = appPlatform === "android";

/** The iPad app says it has `feature`. */
const iosHas = (feature: string) => !!ios?.features?.includes(feature);

/** The Android app's version, from its user agent ("… BAMS-Android/0.2.1"); null in a browser and the iPad app (its
 *  0.x numbers mean nothing next to Android's: it says what it can do in `features`). */
export const appVersion = /BAMS-Android\/([\d.]+)/.exec(navigator.userAgent)?.[1] ?? null;

/** `appVersion` is `min` or later ("0.2.1"). */
export function appAtLeast(min: string): boolean {
  if (!appVersion) return false;
  const a = appVersion.split(".").map(Number), b = min.split(".").map(Number);
  for (let i = 0; i < Math.max(a.length, b.length); i++) {
    if ((a[i] ?? 0) !== (b[i] ?? 0)) return (a[i] ?? 0) > (b[i] ?? 0);
  }
  return true;
}

/** The app plays music from the server itself (lock screen, screen off): app 0.2.1 or later. An older app gets
 *  the page's own player, as before. */
export const appPlaysMusic = ios ? iosHas("music") : inApp && appAtLeast("0.2.1");

/** The app plays the web player's videos full screen from the start (no full-screen button; Back leaves full screen,
 *  then the player): app 0.2.2 or later. An older app keeps the button. */
export const appVideoFullscreen = ios ? iosHas("fullscreen") : inApp && appAtLeast("0.2.2");

/** A tap on the app's music notification brings the app back with the full-screen player (`bams:player`, then
 *  "takePlayer"): Android app 0.2.14 or later (an older one opened its Downloads page instead). The iPad app doesn't
 *  ask (no feature "player" yet). */
export const appOpensPlayer = ios ? iosHas("player") : inApp && appAtLeast("0.2.14");

let next = 1;
const waiting = new Map<number, { ok: (v: unknown) => void; fail: (e: Error) => void }>();

port?.addEventListener("message", (e) => {
  let m: { reply?: number; ok?: boolean; data?: unknown; error?: string; event?: string };
  try {
    m = JSON.parse(e.data);
  } catch {
    return;
  }
  if (m.reply !== undefined) {
    const w = waiting.get(m.reply);
    waiting.delete(m.reply);
    if (m.ok) w?.ok(m.data);
    else w?.fail(new Error(m.error || "The app couldn't do that."));
  } else if (m.event) {
    window.dispatchEvent(new CustomEvent(`bams:${m.event}`, { detail: m.data }));
  }
});

/** Ask the app something ({type, ...args}); rejects outside the app. */
export function app<T>(type: string, args: Record<string, unknown> = {}): Promise<T> {
  if (!port) return Promise.reject(new Error("Only the BAMS app can do that."));
  const id = next++;
  return new Promise<T>((ok, fail) => {
    waiting.set(id, { ok: ok as (v: unknown) => void, fail });
    port.postMessage(JSON.stringify({ id, type, ...args }));
  });
}

/** "item:5" / "playlist:3" / "user_playlist:2": what the app keys a download by, on its server. */
export const downloadKey = (kind: "item" | "playlist" | "user_playlist", id: number) => `${kind}:${id}`;

export const appApi = {
  info: () => app<AppInfo>("info"),
  /** queue a download: the app asks `server` for the manifest at `path` (/api/items/5/download…) and fetches it */
  download: (server: AppServer, key: string, path: string, title: string) =>
    app<void>("download", { server, key, path, title }),
  status: (server: AppServer, keys: string[]) => app<Record<string, DownloadState>>("status", { server, keys }),
  remove: (server: AppServer, key: string) => app<void>("remove", { server, key }),
  setLocation: (volume: string) => app<AppInfo>("setLocation", { volume }),
  setWifiOnly: (on: boolean) => app<AppInfo>("setWifiOnly", { on }),
  /** the app's own Downloads screen (works with no server) */
  openDownloads: () => app<void>("openDownloads"),
  /** the app's server list (add another server, another address of this one) */
  openServers: () => app<void>("openServers"),
};

/** Audio codecs of a file this phone can't play offline (the server converts them when streaming). */
export function unplayableAudio(info: AppInfo | null, codecs: (string | null | undefined)[]): string[] {
  if (!info) return [];
  const ok = info.codecs.audio.map((c) => c.toLowerCase());
  const known = codecs.filter((c): c is string => !!c);
  return known.length && !known.some((c) => ok.includes(c.toLowerCase())) ? known : [];
}
