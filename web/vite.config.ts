/// <reference types="vitest/config" />
import react from "@vitejs/plugin-react";
import { defineConfig, type Plugin } from "vite";

// GitHub Pages can't send headers, so the build carries its Content-Security-Policy in a <meta> tag.
// Same policy as the local server's header (src/agentclearance/dashboard/api.py), minus what a meta
// tag can't express (frame-ancestors). Build only: the dev server injects inline scripts.
export const CSP = [
  "default-src 'self'",
  "script-src 'self'",
  "style-src 'self'",
  "img-src 'self' data:",
  "connect-src 'self'",
  "object-src 'none'",
  "base-uri 'none'",
  "form-action 'none'",
].join("; ");

function metaCsp(): Plugin {
  return {
    name: "agentclearance-meta-csp",
    apply: "build",
    transformIndexHtml: () => [
      { tag: "meta", attrs: { "http-equiv": "Content-Security-Policy", content: CSP }, injectTo: "head-prepend" },
    ],
  };
}

// The build goes into the Python package, so `agentclearance dashboard` can serve it.
// base "./": relative asset URLs work at any path (localhost root, or GitHub Pages under /<repo>/).
export default defineConfig({
  plugins: [react(), metaCsp()],
  base: "./",
  build: {
    outDir: "../src/agentclearance/dashboard/static",
    emptyOutDir: true,
  },
  server: {
    // `npm run dev` talks to a running `agentclearance dashboard` for data.
    proxy: { "/api": "http://127.0.0.1:8765" },
  },
  test: {
    environment: "jsdom",
  },
});
