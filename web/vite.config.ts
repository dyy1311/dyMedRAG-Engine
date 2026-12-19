import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { readFileSync } from "node:fs";
import path from "node:path";
import { defineConfig } from "vite";

import { loadConsoleConfig } from "./src/config.ts";

function readShellPort(): number {
  const file = path.resolve(import.meta.dirname, "../tools/frontend/frontend_config.yaml");
  const text = readFileSync(file, "utf8");
  const matched = text.match(/^shell_port:\s*(\d+)\s*$/m);
  if (!matched) throw new Error("frontend_config.yaml 缺少 shell_port");
  return Number(matched[1]);
}

function readConsoleConfig() {
  const file = path.resolve(import.meta.dirname, "console.config.json");
  let text = "";
  try {
    text = readFileSync(file, "utf8");
  } catch {
    throw new Error("console.config.json 缺少 pythonApiBase");
  }
  return loadConsoleConfig(JSON.parse(text));
}

const consoleConfig = readConsoleConfig();
const shellTarget = `http://127.0.0.1:${readShellPort()}`;

const localServer = {
  host: "127.0.0.1",
  proxy: {
    "/home-api": { target: shellTarget, changeOrigin: true },
    "/api": { target: consoleConfig.pythonApiBase, changeOrigin: true },
  },
};

export default defineConfig({
  // 临时副本可以链接同一份 node_modules，预构建缓存必须留在各自的项目根目录。
  cacheDir: ".vite",
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      "@": path.resolve(import.meta.dirname, "src"),
    },
  },
  server: localServer,
  preview: localServer,
});
