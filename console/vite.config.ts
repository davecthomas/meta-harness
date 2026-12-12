import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

// `npm run dev` serves the app with hot reload and sends /v1 to the local edge (`make serve`),
// which adds the operator's identity and routes each path to its owning service.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: { "/v1": { target: "http://127.0.0.1:8300", changeOrigin: false } },
  },
  build: {
    outDir: "dist",
    sourcemap: true,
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
  // A test may take this long. Vitest's own limit of 5 seconds failed tests that pass alone in a fraction of it,
  // once the whole suite ran at once on a busy machine. A passing test is not slowed by it. The limit for one wait
  // inside a test is in src/test-setup.ts.
  test: { environment: "jsdom", globals: true, setupFiles: ["./src/test-setup.ts"], testTimeout: 30_000 },
});
