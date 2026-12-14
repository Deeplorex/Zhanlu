export const paperSizes = {
  original: "保持原始尺寸",
  a4: "A4",
  a3: "A3",
  first: "以第一页为准",
  custom: "自定义尺寸",
} as const;

export interface MergePaper {
  size: keyof typeof paperSizes;
  orientation: "auto" | "portrait" | "landscape";
  scale: "fit" | "shrink";
  width: string;
  height: string;
}

export const defaultPaper: MergePaper = {
  size: "original", orientation: "auto", scale: "fit", width: "210", height: "297",
};

export function validMillimeters(value: string) {
  return /^\d+(?:\.\d*)?$/.test(value.trim()) && Number(value) >= 10 && Number(value) <= 5080;
}

/** 只提交当前模式需要的设置，切回自定义时仍可继续编辑原来的输入。 */
export function mergePaperParams(paper: MergePaper) {
  const { size, orientation, scale, width, height } = paper;
  if (size === "original") return { page_size: size };
  const common = { page_size: size, orientation, scale_mode: scale };
  if (size !== "custom") return common;
  if (!validMillimeters(width) || !validMillimeters(height)) return null;
  return { ...common, width_mm: Number(width), height_mm: Number(height) };
}
