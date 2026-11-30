import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// iOS 15 too: the iPad app runs on an iPad Air 2, whose last iPadOS (15.8) has Safari 15's engine. Vite's own default
// (iOS 16.4) could let a change slip through that breaks it.
const TARGET = ["es2022", "chrome107", "edge107", "firefox104", "safari15", "ios15"];

export default defineConfig({
  plugins: [react()],
  build: { target: TARGET, cssTarget: TARGET },
  server: {
    port: 5173,
    host: true,
    // Native file events were being missed on Windows (edits not picked up, stale modules served),
    // so poll instead. Cheap at this project size.
    watch: { usePolling: true, interval: 250 },
    // the BAMS server (python -m bams serve)
    proxy: { "/api": "http://127.0.0.1:8484" },
  },
});
