import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";

const CHUNK_SIZE_WARNING_KB = 750;
// Heavy vendor chunks that only the lazy-loaded viewers need. They must never
// be reachable through static imports from an entry chunk, or every page load
// preloads them.
const LAZY_VENDOR_CHUNKS = ["monaco", "syntax-highlighter", "terminal-vendor"];
// Monaco's editor core alone is several MB, so it is exempt from the size
// warning as long as it stays lazy.
const SIZE_EXEMPT_LAZY_CHUNKS = ["monaco"];

// Vite's chunkSizeWarningLimit is global and cannot exempt one chunk, so this
// replaces it with a per-chunk check plus a guard that heavy vendors stay lazy.
function chunkBudget(): Plugin {
  return {
    name: "codeplane-chunk-budget",
    apply: "build",
    generateBundle(_options, bundle) {
      const chunks = Object.values(bundle).filter((output) => output.type === "chunk");
      const byFile = new Map(chunks.map((chunk) => [chunk.fileName, chunk]));
      const eager = new Set<string>();
      const pending = chunks.filter((chunk) => chunk.isEntry).map((chunk) => chunk.fileName);
      while (pending.length > 0) {
        const fileName = pending.pop()!;
        if (eager.has(fileName)) continue;
        eager.add(fileName);
        pending.push(...(byFile.get(fileName)?.imports ?? []));
      }

      for (const chunk of chunks) {
        const isEager = eager.has(chunk.fileName);
        if (LAZY_VENDOR_CHUNKS.includes(chunk.name) && isEager) {
          this.warn(`${chunk.fileName} is statically reachable from an entry chunk, so it is preloaded on every page.`);
        }
        const sizeKb = chunk.code.length / 1000;
        const exempt = SIZE_EXEMPT_LAZY_CHUNKS.includes(chunk.name) && !isEager;
        if (sizeKb > CHUNK_SIZE_WARNING_KB && !exempt) {
          this.warn(`${chunk.fileName} is ${sizeKb.toFixed(0)} kB, over the ${CHUNK_SIZE_WARNING_KB} kB budget.`);
        }
      }
    },
  };
}

export default defineConfig({
  plugins: [react(), chunkBudget()],
  css: {
    postcss: "./postcss.config.cjs",
  },
  build: {
    outDir: "../backend/web",
    emptyOutDir: true,
    // Replaced by the per-chunk check in chunkBudget().
    chunkSizeWarningLimit: Number.POSITIVE_INFINITY,
    rollupOptions: {
      output: {
        manualChunks(id) {
          // Rollup pulls unassigned dependencies of a manual chunk into that
          // chunk. Without pinning the shared runtime here, React, the CJS
          // interop helpers and Vite's dynamic-import preload helper land in a
          // lazy vendor chunk (monaco or syntax-highlighter), and the entry
          // then has to preload all of it.
          if (
            id.includes("commonjsHelpers") ||
            id.includes("vite/preload-helper") ||
            /node_modules\/(react|react-dom|scheduler|@babel\/runtime)\//.test(id)
          ) {
            return "react-vendor";
          }

          if (!id.includes("node_modules")) {
            return undefined;
          }

          if (id.includes("node_modules/monaco-editor") || id.includes("node_modules/@monaco-editor/")) {
            return "monaco";
          }

          if (id.includes("node_modules/@xterm/")) {
            return "terminal-vendor";
          }

          if (id.includes("node_modules/react-syntax-highlighter") || id.includes("node_modules/refractor") || id.includes("node_modules/prismjs")) {
            return "syntax-highlighter";
          }

          return undefined;
        },
      },
    },
  },
  server: {
    proxy: {
      "/api": {
        target: "http://127.0.0.1:8080",
        ws: true,
      },
    },
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/setupTests.ts"],
    exclude: ["e2e/**", "tracker-e2e/**", "recipe-e2e/**", "node_modules/**"],
  },
});
