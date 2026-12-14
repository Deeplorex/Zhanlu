// Run with: node --test tests/pageLayout.test.cjs
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const ts = require("typescript");

function load() {
  const source = fs.readFileSync(path.join(__dirname, "../src/features/reader/pageLayout.ts"), "utf8");
  const compiled = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText;
  const exports = {};
  vm.runInNewContext(compiled, { exports });
  return exports;
}

const { buildPageLayout, pageAtOffset, pageScrollLeft, stepZoom } = load();
const sizes = [[1908, 2556], [595.2756, 396.8504], [595, 842]];
const cssPixelsPerPoint = 96 / 72;

function near(actual, expected, label) {
  assert.ok(Math.abs(actual - expected) < 1e-8, `${label}：预期 ${expected}，实际 ${actual}`);
}

test("适应宽度逐页缩放并保留横竖页面比例", () => {
  const targetWidth = 720;
  const layout = buildPageLayout(sizes, 0, 1.25, targetWidth);

  assert.equal(layout.pages.length, 3);
  for (const [index, [width, height]] of sizes.entries()) {
    const page = layout.pages[index];
    near(page.width, targetWidth, `第 ${index + 1} 页宽度`);
    near(page.height, targetWidth * height / width, `第 ${index + 1} 页高度`);
    near(page.scale, targetWidth / (width * cssPixelsPerPoint), `第 ${index + 1} 页倍率`);
  }
  near(layout.width, targetWidth, "布局宽度");
});

test("从当前页适宽比例切到相邻整十档，不跳过 100% 或超出手动缩放范围", () => {
  assert.equal(stepZoom(0.984, 1), 1);
  assert.equal(stepZoom(1.016, -1), 1);
  assert.equal(stepZoom(0.274, 1), 0.3);
  assert.equal(stepZoom(0.301, -1), 0.3);
  assert.equal(stepZoom(2.998, 1), 3);
});

test("从宽页滚动到较窄的页，窄页回到视口中央，宽页保留有效的横向位置", () => {
  assert.equal(pageScrollLeft(2544, 794, 1118, 0), 713);
  assert.equal(pageScrollLeft(2544, 794, 1118, 1426), 713);
  assert.equal(pageScrollLeft(2544, 1600, 1118, 650), 650);
  assert.equal(pageScrollLeft(2544, 1600, 1118, 0), 472);
  assert.equal(pageScrollLeft(794, 794, 1118, 42), 0);
});

test("固定倍率以 96 DPI 换算各页尺寸，布局宽度取最宽页", () => {
  const zoom = 1.25;
  const layout = buildPageLayout(sizes, 0, zoom, null);

  assert.equal(layout.pages.length, 3);
  for (const [index, [width, height]] of sizes.entries()) {
    const page = layout.pages[index];
    near(page.width, width * cssPixelsPerPoint * zoom, `第 ${index + 1} 页宽度`);
    near(page.height, height * cssPixelsPerPoint * zoom, `第 ${index + 1} 页高度`);
    assert.equal(page.scale, zoom);
  }
  near(layout.width, 1908 * cssPixelsPerPoint * zoom, "布局宽度");
});

test("适宽按旋转后的宽度计算，90° 与 270° 互换宽高而 180° 保留宽高", () => {
  const width = 720;
  for (const rotation of [90, 270]) {
    const { pages } = buildPageLayout(sizes, rotation, 1, width);
    for (const [index, [originalWidth, originalHeight]] of sizes.entries()) {
      near(pages[index].width, width, `旋转 ${rotation}° 后第 ${index + 1} 页宽度`);
      near(pages[index].height, width * originalWidth / originalHeight, `旋转 ${rotation}° 后第 ${index + 1} 页高度`);
    }
  }

  const { pages } = buildPageLayout(sizes, 180, 1, width);
  for (const [index, [originalWidth, originalHeight]] of sizes.entries()) {
    near(pages[index].width, width, `旋转 180° 后第 ${index + 1} 页宽度`);
    near(pages[index].height, width * originalHeight / originalWidth, `旋转 180° 后第 ${index + 1} 页高度`);
  }
});

test("每页后有 26 px 间距，页码随页面顶端切换且越界时取首尾页", () => {
  const layout = buildPageLayout(sizes, 0, 1, 720);
  const [first, second, third] = layout.pages;

  assert.equal(first.top, 0);
  near(second.top, first.height + 26, "第 2 页顶端");
  near(third.top, first.height + second.height + 52, "第 3 页顶端");
  near(layout.height, first.height + second.height + third.height + 78, "布局总高度");

  for (const [offset, page] of [
    [-100, 1],
    [0, 1],
    [second.top - 0.01, 1],
    [second.top, 2],
    [third.top - 0.01, 2],
    [third.top, 3],
    [layout.height + 100, 3],
  ]) {
    assert.equal(pageAtOffset(layout.pages, offset), page, `偏移 ${offset} px 的页码`);
  }
});

test("适宽可缩到 30% 以下，放大最多 300%", () => {
  const targetWidth = 720;
  const { pages, width } = buildPageLayout([[1908, 2556], [100, 200]], 0, 1, targetWidth);
  const [large, small] = pages;

  assert.ok(large.scale < 0.3, `预期大页倍率低于 30%，实际 ${large.scale}`);
  near(large.width, targetWidth, "大页宽度");
  assert.equal(small.scale, 3);
  near(small.width, 400, "小页宽度");
  near(small.height, 800, "小页高度");
  near(width, targetWidth, "布局宽度");
});
