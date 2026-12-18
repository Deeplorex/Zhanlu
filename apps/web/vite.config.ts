import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { viteStaticCopy } from "vite-plugin-static-copy";

export default defineConfig({
  plugins: [
    react(),
    // PDF.js 按文件名动态加载中文 CMap、图像解码器和 JS 回退模块。开发与打包使用相同路径。
    viteStaticCopy({
      targets: [
        { src: "node_modules/pdfjs-dist/cmaps/*", dest: "cmaps", rename: { stripBase: true } },
        {
          src: "node_modules/pdfjs-dist/wasm/{openjpeg*,jbig2*,qcms_bg.wasm,LICENSE*}",
          dest: "wasm",
          rename: { stripBase: true },
        },
      ],
    }),
  ],
  base: "./", // 相对路径：引擎静态服务直接可用
  build: { outDir: "dist", emptyOutDir: true },
  server: {
    port: 5173,
    // 开发代理到本机引擎（引擎以 --dev 启动）
    proxy: { "/api": `http://127.0.0.1:${process.env.ZHANLU_ENGINE_PORT || "8741"}` },
  },
});
