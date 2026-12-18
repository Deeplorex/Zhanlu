// Run with: node --test tests/pdfAssets.test.cjs
const test = require("node:test");
const assert = require("node:assert/strict");
const { readFile } = require("node:fs/promises");
const path = require("node:path");

test("阅读器能从本机加载扫描图解码器、JS 回退模块和中文 CMap", async (t) => {
  const { createServer } = await import("vite");
  const root = path.resolve(__dirname, "..");
  const server = await createServer({
    root,
    logLevel: "error",
    server: { host: "127.0.0.1", port: 0, hmr: false, watch: null },
    optimizeDeps: { noDiscovery: true },
  });
  t.after(() => server.close());
  await server.listen();

  for (const file of [
    "wasm/openjpeg.wasm", "wasm/openjpeg_nowasm_fallback.js",
    "wasm/jbig2.wasm", "wasm/jbig2_nowasm_fallback.js",
    "cmaps/Adobe-GB1-UCS2.bcmap",
  ]) {
    const response = await fetch(new URL(file, server.resolvedUrls.local[0]));
    assert.equal(response.status, 200, file);
    // 资源缺失时 Vite 可能返回状态 200 的 index.html，必须核对实际内容。
    const source = await readFile(path.join(root, "node_modules/pdfjs-dist", file));
    assert.deepEqual(Buffer.from(await response.arrayBuffer()), source, file);
  }
});
