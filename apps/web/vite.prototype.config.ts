// Build and dev configuration for the contract-mocked prototype only.
// The production app keeps vite.config.ts and index.html. This file never touches dist/.
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  server: { host: "127.0.0.1", port: 5183, open: false },
  preview: { host: "127.0.0.1", port: 4183 },
  worker: { format: "es" },
  optimizeDeps: { exclude: ["@relate/relate-wasm"] },
  build: {
    target: "es2022",
    outDir: "dist-prototype",
    emptyOutDir: true,
    rollupOptions: { input: "prototype.html" },
  },
});
