/** PDF 可见区域（pt），已包含文件自身的旋转，尚未应用阅读器的视图旋转。 */
export type PageSize = [number, number];

/** 100% 按 96 DPI 显示，PDF 的 1 pt 是 1/72 英寸。 */
export const ZOOM_TO_PDF_SCALE = 96 / 72;
const PAGE_GAP = 26;

/** 从当前页显示的百分比切到相邻整十档，手动缩放范围为 30%–300%。 */
export function stepZoom(scale: number, direction: -1 | 1) {
  const tenths = Math.round(scale * 100) / 10;
  const next = direction > 0 ? Math.floor(tenths) + 1 : Math.ceil(tenths) - 1;
  return Math.min(3, Math.max(0.3, next / 10));
}

export function buildPageLayout(sizes: PageSize[], viewRotate: number, scale: number, fitWidth: number | null) {
  const swap = viewRotate % 180 !== 0;
  let height = 0;
  let width = 0;
  const pages = sizes.map((size) => {
    const w = size[swap ? 1 : 0] * ZOOM_TO_PDF_SCALE;
    const h = size[swap ? 0 : 1] * ZOOM_TO_PDF_SCALE;
    // 仅底栏显示时取整，避免超大纸张四舍五入后撑出横向滚动条。
    const zoom = fitWidth === null ? scale : Math.min(3, fitWidth / w);
    const page = { top: height, width: w * zoom, height: h * zoom, scale: zoom };
    height += page.height + PAGE_GAP;
    width = Math.max(width, page.width);
    return page;
  });
  return { pages, height, width };
}

export type PageLayout = ReturnType<typeof buildPageLayout>;

/** 固定倍率下所有页在最宽页的中线对齐。窄页居中，宽页保留能看到正文的横向滚动位置。 */
export function pageScrollLeft(trackWidth: number, pageWidth: number, availableWidth: number, left: number) {
  const center = Math.max(0, (trackWidth - availableWidth) / 2);
  const pan = Math.max(0, (pageWidth - availableWidth) / 2);
  return Math.max(center - pan, Math.min(center + pan, left));
}

/** 查找起点不超过给定位置的最后一页，返回从 1 开始的页码。 */
export function pageAtOffset(pages: PageLayout["pages"], offset: number) {
  let lo = 0, hi = pages.length;
  while (lo + 1 < hi) {
    const mid = Math.floor((lo + hi) / 2);
    if (pages[mid].top <= offset) lo = mid;
    else hi = mid;
  }
  return lo + 1;
}
