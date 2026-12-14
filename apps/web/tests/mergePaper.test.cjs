const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const ts = require("typescript");

const source = fs.readFileSync(path.join(__dirname, "../src/features/workflows/mergePaper.ts"), "utf8");
const compiled = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } });
const mod = {};
vm.runInNewContext(compiled.outputText, { exports: mod });
const params = (patch = {}) => structuredClone(mod.mergePaperParams({ ...mod.defaultPaper, ...patch }));

test("原尺寸不提交隐藏的方向、缩放及无效草稿", () => {
  assert.deepEqual(params(), { page_size: "original" });
  assert.deepEqual(params({ orientation: "landscape", scale: "shrink", width: "" }), { page_size: "original" });
});

test("标准纸与按首张取尺寸均由引擎根据当前页序计算", () => {
  for (const size of ["a4", "a3", "first"]) {
    assert.deepEqual(params({ size, height: "9" }), { page_size: size, orientation: "auto", scale_mode: "fit" });
  }
  assert.deepEqual(params({ size: "a4", orientation: "portrait", scale: "shrink" }),
    { page_size: "a4", orientation: "portrait", scale_mode: "shrink" });
});

test("自定义宽高保持输入顺序，提交毫米数值，支持小数和上下限", () => {
  for (const [width, height] of [["10", "5080"], [" 297.5 ", "210.25"]]) {
    assert.deepEqual(params({ size: "custom", width, height, orientation: "portrait" }), {
      page_size: "custom", width_mm: Number(width), height_mm: Number(height), orientation: "portrait", scale_mode: "fit",
    });
  }
});

test("未填、越界及非十进制尺寸不可预览或执行", () => {
  for (const bad of ["", " ", "9.99", "5080.01", "-30", "0x10", "1e2", "12mm", "NaN", "Infinity"]) {
    for (const axis of ["width", "height"]) assert.equal(params({ size: "custom", [axis]: bad }), null);
  }
});
