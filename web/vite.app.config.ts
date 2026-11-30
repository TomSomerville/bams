import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// iOS 15 too: the iPad app runs on an iPad Air 2, whose last iPadOS (15.8) has Safari 15's engine. Vite's own default
// (iOS 16.4) could let a change slip through that breaks it.
const TARGET = ["es2022", "chrome107", "edge107", "firefox104", "safari15", "ios15"];

// The Android app's own pages (Downloads, Servers): `npm run build:app` -> dist-app, bundled into the APK by
// android/app/build.gradle.kts. They work with no server, so they're built separately from the server's web UI.
// Paths are relative to web/ (where npm runs), then to `root`.
export default defineConfig({
  root: "phone",
  base: "/app/",
  publicDir: "../public",
  plugins: [react()],
  build: { outDir: "../dist-app", emptyOutDir: true, target: TARGET, cssTarget: TARGET },
});
