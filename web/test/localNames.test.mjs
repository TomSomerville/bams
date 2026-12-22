// Local Files' name reading (src/phone/localNames.ts) and what's next (local.ts): `npm test` in web/.
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, test } from "node:test";
import { pathToFileURL } from "node:url";
import { rolldown } from "rolldown";

const dir = mkdtempSync(join(tmpdir(), "bams-web-test-"));
after(() => rmSync(dir, { recursive: true, force: true }));
globalThis.window = globalThis;  // android.ts looks for the app on window, its version in the user agent
globalThis.navigator ??= { userAgent: "" };
async function load(file) {
  const b = await rolldown({ input: new URL(`../src/phone/${file}.ts`, import.meta.url).pathname });
  const out = join(dir, `${file}.mjs`);
  await b.write({ file: out, format: "esm", codeSplitting: false });
  return import(pathToFileURL(out));
}
const { episodeName, movieName, isExtra, mainArtist } = await load("localNames");
const { buildLocal, upNext, continueWatching } = await load("local");

const ep = (path, folder = "TV") => {
  const e = episodeName(path, folder);
  return [e.show, e.season, e.episode, e.title];
};

test("episodes", () => {
  for (const [path, want] of [
    ["My Show/Season 01/My Show - S01E02 - The Pilot.mkv", ["My Show", 1, 2, "The Pilot"]],
    ["My.Show.S02E10.Some.Title.1080p.WEB-DL.x264-GRP.mkv", ["My Show", 2, 10, "Some Title"]],
    ["My Show (2010)/S1/01 - First.mp4", ["My Show", 1, 1, "First"]],
    ["My Show/Season 2/Episode 5.mp4", ["My Show", 2, 5, "Episode 5"]],
    ["My Show/3x07.avi", ["My Show", 3, 7, "Episode 7"]],
    ["My.Show.S03.1080p.BluRay/My.Show.S03E04.mkv", ["My Show", 3, 4, "Episode 4"]],
    ["My.Show.S01E02.720p.HDTV-GRP/my.show.s01e02.mkv", ["My Show", 1, 2, "Episode 2"]],
    ["Megapack/Show One/S03/Show.One.S03E01.mkv", ["Show One", 3, 1, "Episode 1"]],
    ["My Show/Specials/Making Of.mkv", ["My Show", 0, null, "Making Of"]],
    ["My Show/Season 1/My Show S01E01E02.mkv", ["My Show", 1, 1, "Episode 1"]],
    ["Anime Thing - 12 [720p].mkv", ["Anime Thing", 1, 12, "Episode 12"]],
    ["[Group] Anime Thing - 05 (1080p).mkv", ["Anime Thing", 1, 5, "Episode 5"]],
    ["The Daily Thing/The Daily Thing 2024-01-05.mp4", ["The Daily Thing", 2024, 105, "2024-01-05"]],
    ["Catch-22/Season 1/Catch-22 S01E03.mkv", ["Catch-22", 1, 3, "Episode 3"]],
    ["1923/Season 1/1923 S01E01.mkv", ["1923", 1, 1, "Episode 1"]],
  ]) assert.deepEqual(ep(path), want, path);
  // the show's own folder was picked
  assert.deepEqual(ep("Season 1/S01E03.mkv", "My Show"), ["My Show", 1, 3, "Episode 3"]);
  assert.deepEqual(ep("S01E03.mkv", "My Show"), ["My Show", 1, 3, "Episode 3"]);
});

test("movies", () => {
  for (const [path, alone, want] of [
    ["My Movie (2010).mp4", false, ["My Movie", 2010]],
    ["My.Movie.2010.1080p.BluRay.x264-GRP.mkv", false, ["My Movie", 2010]],
    ["Blade Runner 2049 (2017).mkv", false, ["Blade Runner 2049", 2017]],
    ["2012 (2009).mkv", false, ["2012", 2009]],
    ["1917.mkv", false, ["1917", null]],
    ["My Movie (2010)/movie.mkv", true, ["My Movie", 2010]],
    ["Pack (2001)/First One.mkv", false, ["First One", null]],
    ["Holiday video.mp4", false, ["Holiday video", null]],
  ]) {
    const m = movieName(path, alone);
    assert.deepEqual([m.title, m.year], want, path);
  }
  assert.ok(isExtra("My Movie/Sample/x.mkv") && isExtra("My Movie/my.movie-trailer.mp4") && !isExtra("Trailer Park.mkv"));
  assert.equal(mainArtist("One & Two feat. Three"), "One & Two");
});

test("no lookbehind: iPadOS 15's WebKit would refuse the bundle", () => {
  for (const f of ["localNames", "local"]) assert.ok(!/\/[^\n]*\(\?<[!=][^\n]*\/[gimu]*[;,.)]/.test(
    readFileSync(join(dir, `${f}.mjs`), "utf8").replace(/^\s*\/\/.*$/gm, "")));
});

const lib = (progress, paths = ["A/S0/A S00E01.mkv", "A/S1/A S01E01.mkv", "A/S1/A S01E02.mkv", "A/S2/A S02E01.mkv"]) => buildLocal({
  folders: [{ id: 1, kind: "tv", name: "TV", ok: true }], scanning: false, left: 0, progress,
  files: paths.map((path, i) => ({ id: i + 1, kind: "tv", folder: 1, type: "video", path, size: 1, read: true, duration: 1000 })),
});
const next = (progress) => {
  const l = lib(progress);
  return upNext(l, [...l.items.values()].find((i) => i.kind === "show"))?.id ?? null;
};
const done = (at) => ({ position: 1000, duration: 1000, at });

test("what's next", () => {
  assert.equal(next({}), 2);                                                  // not the special
  assert.equal(next({ 2: { position: 400, duration: 1000, at: 1 } }), 2);     // halfway
  assert.equal(next({ 2: done(1) }), 3);
  assert.equal(next({ 2: done(1), 3: done(2) }), 4);                          // into the next season
  assert.equal(next({ 2: done(5), 3: done(5) }), 4);                          // a season marked at once
  assert.equal(next({ 4: done(3) }), null);
  assert.deepEqual(continueWatching(lib({})), []);
  assert.deepEqual(continueWatching(lib({ 2: done(1) })).map((g) => g.item.id), [3]);
});

test("music", () => {
  const song = (id, path, tags) => ({ id, kind: "music", folder: 1, type: "audio", path, size: 1, read: true, ...tags });
  const l = buildLocal({
    folders: [{ id: 1, kind: "music", name: "Music", ok: true }], scanning: false, left: 0, progress: {},
    files: [
      song(1, "Hits/01 a.mp3", { title: "a", artist: "One", album: "Hits" }),
      song(2, "Hits/02 b.mp3", { title: "b", artist: "Two", album: "Hits" }),
      song(3, "Three/Alb/CD1/01 - Song.flac", {}),
      song(4, "Three/Alb/CD2/02 - Other.flac", { artist: "Three feat. X" }),
    ],
  });
  const t = (id) => { const x = l.tracks.get(`local:${id}`); return [x.album_artist, x.album, x.title, x.track_number]; };
  assert.deepEqual([t(1), t(2)], [["Various Artists", "Hits", "a", 1], ["Various Artists", "Hits", "b", 2]]);
  assert.deepEqual([t(3), t(4)], [["Three", "Alb", "Song", 1], ["Three", "Alb", "Other", 2]]);
});
