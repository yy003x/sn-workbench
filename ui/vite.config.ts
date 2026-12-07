import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import vue from "@vitejs/plugin-vue";

export default defineConfig({
  plugins: [vue(), react()],
  server: {
    host: "127.0.0.1",
    port: 5678,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:" + (process.env.AGENT_WORKBENCH_API_PORT || "8765"),
        changeOrigin: false,
        ws: true
      }
    }
  }
});
