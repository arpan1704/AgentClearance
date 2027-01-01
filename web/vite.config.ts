/// <reference types="vitest/config" />
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The build goes into the Python package, so `agentclearance dashboard` can serve it.
// base "./": relative asset URLs work at any path (localhost root, or GitHub Pages under /<repo>/).
export default defineConfig({
  plugins: [react()],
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
