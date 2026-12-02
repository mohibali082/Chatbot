import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// In development (`npm run dev`), /api is proxied to the FastAPI server.
// In Docker, nginx does the same (see nginx.conf).
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: { "/api": { target: "http://localhost:8000", changeOrigin: true } },
  },
});
