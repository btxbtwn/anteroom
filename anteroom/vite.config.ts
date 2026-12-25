/// <reference types="vitest/config" />
import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { totalmem } from "node:os";
import { resolve } from "node:path";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

function defaultVitestMaxWorkers(): number | undefined {
  const override = Number(process.env.VITEST_MAX_WORKERS);
  if (Number.isInteger(override) && override > 0) return override;
  const totalGib = totalmem() / 1024 ** 3;
  if (totalGib <= 8.5) return 2;
  if (totalGib <= 16.5) return 4;
  return undefined;
}

const ROOT = import.meta.dirname;

// The bundle carries the identity of the tree it was built from. The backend
// reads VERSION straight off disk, so without this the two can drift apart and
// the app serves a months-old UI under a current version number.
function buildStamp() {
  const version = readFileSync(resolve(ROOT, "VERSION"), "utf-8").trim();
  let sha = "";
  try {
    sha = execFileSync("git", ["rev-parse", "HEAD"], { cwd: ROOT, encoding: "utf-8" }).trim();
  } catch {
    // Source drops without git history still build; the version check covers them.
  }
  return { version, sha, short_sha: sha.slice(0, 7), built_at: new Date().toISOString() };
}

const stamp = buildStamp();

const apiProxy = {
  "/api": {
    // Same variable the backend reads, so a second Studio can run beside the
    // installed one without the dev server talking to the wrong backend.
    target: `http://127.0.0.1:${process.env.ANTEROOM_PORT || "4318"}`,
    changeOrigin: true,
    // The Claude sign-in terminal is a WebSocket.
    ws: true,
    timeout: 0,
    configure(proxy: import("vite").HttpProxy.Server) {
      proxy.on("proxyRes", (proxyRes, _req, res) => {
        if (String(proxyRes.headers["content-type"] || "").includes("text/event-stream")) {
          res.setHeader("Cache-Control", "no-cache, no-transform");
          res.setHeader("X-Accel-Buffering", "no");
        }
      });
    },
  },
};

function attachHostedSandboxMiddleware(middlewares: import("vite").Connect.Server) {
  if (process.env.VITE_ANTEROOM_SANDBOX !== "1") return;
  middlewares.use((request, _response, next) => {
    // Keep the query: sign-in links arrive as `/?code=…`.
    if (request.url === "/" || request.url?.startsWith("/?")) request.url = `/cloud.html${request.url.slice(1)}`;
    // Where Supabase sends the seller to approve an app; the hosted API serves cloud.html there too.
    else if (request.url === "/oauth/consent" || request.url?.startsWith("/oauth/consent?")) request.url = `/cloud.html${request.url.slice("/oauth/consent".length)}`;
    next();
  });
}

export default defineConfig({
  cacheDir: process.env.VITE_CACHE_DIR,
  define: { __STUDIO_BUILD__: JSON.stringify(stamp) },
  plugins: [
    {
      name: "hosted-development-entry",
      configureServer(server) {
        attachHostedSandboxMiddleware(server.middlewares);
      },
      configurePreviewServer(server) {
        attachHostedSandboxMiddleware(server.middlewares);
      },
    },
    react(),
    tailwindcss(),
    {
      // Written beside index.html so the Python launcher can compare the built
      // bundle against the checkout before it opens a window.
      name: "studio-build-stamp",
      apply: "build",
      generateBundle() {
        this.emitFile({
          type: "asset",
          fileName: "build-stamp.json",
          source: JSON.stringify(stamp, null, 2) + "\n",
        });
      },
    },
  ],
  server: {
    port: Number(process.env.ANTEROOM_WEB_PORT || 5173),
    // Runtime files (the database, logs, settings) live under data/. Watching
    // them reloads the page on every API call, which never lets the form settle.
    watch: {
      ignored: ["**/data/**", "**/.venv/**", "**/__pycache__/**", "**/e2e/results/**", "**/e2e/report/**"],
    },
    proxy: apiProxy,
  },
  preview: {
    port: Number(process.env.ANTEROOM_WEB_PORT || 5173),
    proxy: apiProxy,
  },
  test: {
    exclude: ["**/node_modules/**", "server/**"],
    ...(defaultVitestMaxWorkers() ? { maxWorkers: defaultVitestMaxWorkers() } : {}),
    // Off unless `npm run test:coverage` (vitest run --coverage) asks for it,
    // so the plain `npm test` stays fast. Reported only; there is no threshold.
    coverage: {
      provider: "v8",
      reporter: ["text-summary", "html"],
      reportsDirectory: "coverage",
      include: ["src/**/*.{ts,tsx}"],
    },
  },
  build: {
    outDir: process.env.VITE_OUT_DIR || "dist",
    ...(process.env.ANTEROOM_HOSTED_BUILD === "1" ? { rollupOptions: { input: resolve(ROOT, "cloud.html") } } : {}),
  },
});
