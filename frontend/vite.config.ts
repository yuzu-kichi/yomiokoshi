import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// API の転送先。Docker Compose ではサービス名 backend を使う。
const apiTarget = process.env.API_TARGET ?? "http://localhost:8020";
// 手法のドキュメント（リポジトリ直下の docs/）を /method.html などとして配信する。
const docsDir = process.env.DOCS_DIR ?? "../docs";
// localhost 以外の名前で開くときに許すホスト名。".local" は Mac の名前（my-mac.local など）を
// すべて許す。ほかに足すときは YOMIOKOSHI_ALLOWED_HOSTS にカンマ区切りで書く。
const allowedHosts = [".local", ...(process.env.YOMIOKOSHI_ALLOWED_HOSTS ?? "").split(",").filter(Boolean)];

export default defineConfig({
  plugins: [react()],
  publicDir: docsDir,
  server: {
    host: true,
    port: 5173,
    allowedHosts,
    proxy: {
      // changeOrigin は付けない。API が「画面と同じサイトからの操作か」を元のホスト名で確かめるため
      "/api": { target: apiTarget },
    },
  },
});
