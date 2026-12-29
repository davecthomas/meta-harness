import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

// `npm run dev` serves the app with hot reload and sends /v1 to the local edge (`make serve`),
// which adds the operator's identity and routes each path to its owning service. A socket under /v1 goes the
// same way (ws): a spoken conversation is one (src/features/speech).
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: { "/v1": { target: "http://127.0.0.1:8300", changeOrigin: false, ws: true } },
  },
  build: {
    outDir: "dist",
    sourcemap: true,
    // A small file is written into the script that uses it, as a data: address. The file a browser runs apart
    // from the page (*.worklet.js) is always shipped as a file: the page's content policy takes a script only
    // from the console's own address.
    assetsInlineLimit: (file) => (file.endsWith(".worklet.js") ? false : undefined),
    // React and Mantine change less often than the app, so browsers keep them cached across deploys.
    rollupOptions: {
      output: {
        manualChunks: {
          react: ["react", "react-dom", "react-router-dom"],
          mantine: ["@mantine/core", "@mantine/hooks", "@mantine/notifications"],
        },
      },
    },
  },
  // The worker that colors code (src/code/tokenizer.worker.ts) fetches each language's grammar as a file of its own the
  // first time it needs it, which only a worker built as a module can do.
  worker: { format: "es" },
  // A test may take this long. Vitest's own limit of 5 seconds failed tests that pass alone in a fraction of it,
  // once the whole suite ran at once on a busy machine. A passing test is not slowed by it. The limit for one wait
  // inside a test is in src/test-setup.ts.
  test: { environment: "jsdom", globals: true, setupFiles: ["./src/test-setup.ts"], testTimeout: 30_000 },
});
