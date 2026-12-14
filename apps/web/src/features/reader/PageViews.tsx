import React, { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import * as pdfjs from "pdfjs-dist";
import { buildPageLayout, pageAtOffset, pageScrollLeft, ZOOM_TO_PDF_SCALE, type PageLayout, type PageSize } from "./pageLayout";

type PDFDoc = pdfjs.PDFDocumentProxy;

export const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v));

export type Zoom = number | "fit" | "auto";

/** 侧栏、转换面板、窗口和全屏都会改变实际可用宽度。 */
export function usePageLayout(sizes: PageSize[] | null, viewRotate: number, zoom: Zoom,
                              scrollRef: React.RefObject<HTMLElement | null>, enabled: boolean) {
  const [{ width, height }, setViewport] = useState({ width: 0, height: 0 });
  useLayoutEffect(() => {
    const el = scrollRef.current;
    if (!enabled || !el) return;
    const measure = () => setViewport({ width: Math.max(1, el.clientWidth - 48), height: el.clientHeight });
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, [scrollRef, enabled]);

  const fit = zoom === "fit" || (zoom === "auto" && !!width &&
    !!sizes?.some((size) => size[viewRotate % 180 === 0 ? 0 : 1] * ZOOM_TO_PDF_SCALE > width));
  const target = fit ? width : null;
  const scale = typeof zoom === "number" ? zoom : 1;
  const layout = useMemo(() => sizes && target !== 0 ? buildPageLayout(sizes, viewRotate, scale, target) : null,
    [sizes, viewRotate, scale, target]);
  return { layout, fit, viewportHeight: height };
}

export interface PageHighlight {
  query: string;
  matches: Map<number, { itemIdx: number; start: number; len: number }[]>;
}

// ---------------- 单页渲染（画布 + 文字层 + 高亮） ----------------
// scale 是本页的实际显示缩放（100% = 1），画布、文字和高亮共用。

export function PageView({ doc, number, scale, viewRotate, needText, highlight, onSelection }: {
  doc: PDFDoc; number: number; scale: number; viewRotate: number;
  needText: boolean; highlight: PageHighlight | null;
  onSelection?: (text: string, page: number) => void;
}) {
  const wrapRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const textRef = useRef<HTMLDivElement>(null);
  const hlRef = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState<{ w: number; h: number } | null>(null);

  const rotation = (viewRotate % 360 + 360) % 360;

  // 画布渲染
  useEffect(() => {
    let cancelled = false;
    let render: pdfjs.RenderTask | null = null;
    doc.getPage(number).then((page) => {
      if (cancelled) return;
      const viewport = page.getViewport({ scale: scale * ZOOM_TO_PDF_SCALE, rotation: (page.rotate + rotation) % 360 });
      setSize({ w: viewport.width, h: viewport.height });
      const canvas = canvasRef.current;
      if (!canvas) return;
      const dpr = Math.min(2, window.devicePixelRatio || 1);
      canvas.width = Math.floor(viewport.width * dpr);
      canvas.height = Math.floor(viewport.height * dpr);
      canvas.style.width = `${viewport.width}px`;
      canvas.style.height = `${viewport.height}px`;
      const ctx = canvas.getContext("2d")!;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      render = page.render({ canvas, canvasContext: ctx, viewport } as never);
      render.promise.catch(() => {});
    }).catch(() => {});
    return () => { cancelled = true; render?.cancel(); };
  }, [doc, number, scale, rotation]);

  // 文字层（可选中/可复制）+ 高亮带
  useEffect(() => {
    if (!needText || !size) return;
    let cancelled = false;
    const pageP = doc.getPage(number);
    pageP.then(async (page) => {
      if (cancelled || !textRef.current) return;
      try {
        const viewport = page.getViewport({ scale: scale * ZOOM_TO_PDF_SCALE, rotation: (page.rotate + rotation) % 360 });
        const content = await page.getTextContent();
        if (cancelled || !textRef.current || !hlRef.current) return;
        const container = textRef.current;
        container.innerHTML = "";
        // 逐项 span，保持可选中
        for (const item of content.items as any[]) {
          if (!("str" in item) || !item.str) continue;
          const tx = pdfjs.Util.transform(viewport.transform, item.transform);
          const fontHeight = Math.hypot(tx[2], tx[3]) || 10;
          const width = (item.width || 0) * viewport.scale;
          const span = document.createElement("span");
          span.textContent = item.str;
          span.style.left = `${tx[4]}px`;
          span.style.top = `${tx[5] - fontHeight}px`;
          span.style.fontSize = `${fontHeight}px`;
          if (width > 0) span.style.width = `${width}px`;
          container.appendChild(span);
        }
        // 高亮带（对齐文字行宽，暖黄底）
        const hl = hlRef.current;
        hl.innerHTML = "";
        const pageMatches = highlight?.matches.get(number);
        if (pageMatches && highlight?.query) {
          for (const m of pageMatches) {
            const item = (content.items as any[])[m.itemIdx];
            if (!item || !("str" in item)) continue;
            const tx = pdfjs.Util.transform(viewport.transform, item.transform);
            const fontHeight = Math.hypot(tx[2], tx[3]) || 10;
            const width = (item.width || 0) * viewport.scale;
            const len = Math.max(1, item.str.length);
            const left = tx[4] + (m.start / len) * width;
            const w = (m.len / len) * width;
            const box = document.createElement("i");
            box.style.left = `${left}px`;
            box.style.top = `${tx[5] - fontHeight}px`;
            box.style.width = `${w}px`;
            box.style.height = `${fontHeight}px`;
            hl.appendChild(box);
          }
        }
      } catch { /* 单页文字层失败不影响阅读 */ }
    }).catch(() => {});
    return () => { cancelled = true; };
  }, [doc, number, scale, rotation, needText, size, highlight]);

  const handleUp = () => {
    const sel = window.getSelection();
    const text = sel?.toString().trim() || "";
    if (text && onSelection) onSelection(text, number);
  };

  return (
    <div className="pdf-page" ref={wrapRef} data-page={number}
         style={size ? { width: size.w, height: size.h } : { minHeight: 400 }}>
      <canvas ref={canvasRef} aria-label={`第 ${number} 页`} />
      {needText && <>
        <div className="hl-layer" ref={hlRef} aria-hidden="true" />
        <div className="text-layer" ref={textRef} onMouseUp={handleUp} />
      </>}
    </div>
  );
}

// ---------------- 连续模式（窗口化渲染，R01 大文档不冻结） ----------------

export function ContinuousPages({ doc, layout, viewportHeight, viewRotate, pageNum, jumpToken, scrollRef, onCurrentPage, needText, highlight, onSelection }: {
  doc: PDFDoc; layout: PageLayout; viewportHeight: number; viewRotate: number; pageNum: number; jumpToken: number;
  scrollRef: React.RefObject<HTMLElement | null>; onCurrentPage: (p: number) => void;
  needText: boolean;
  highlight: PageHighlight | null;
  onSelection?: (text: string, page: number) => void;
}) {
  const { pages, width, height } = layout;
  const previous = useRef<{ layout: PageLayout; jumpToken: number } | null>(null);

  // 翻页跳到页首。仅画布变宽/变窄或尺寸数据补齐时，保留当前页内的阅读位置。
  // 从页面网格返回时，滚动容器和本组件一起挂载，需等父元素的 ref 就绪。
  useEffect(() => {
    const el = scrollRef.current;
    const page = pages[pageNum - 1];
    if (!el || !page) return;
    const old = previous.current;
    const prior = old?.layout.pages[pageNum - 1];
    const fraction = prior && old?.jumpToken === jumpToken
      ? clamp((el.scrollTop - prior.top) / prior.height, 0, 1) : 0;
    el.scrollTop = page.top + fraction * page.height;
    el.scrollLeft = pageScrollLeft(width, page.width, el.clientWidth - 48, 0);
    previous.current = { layout, jumpToken };
    // 滚动引起的页码变化不能反过来触发跳页。
  }, [jumpToken, layout, scrollRef]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    const onScroll = () => {
      const atEnd = el.scrollTop > 0 && el.scrollTop + el.clientHeight >= el.scrollHeight - 1;
      const p = atEnd ? pages.length : pageAtOffset(pages, el.scrollTop + 80);
      if (p !== pageNum) {
        el.scrollLeft = pageScrollLeft(width, pages[p - 1].width, el.clientWidth - 48, el.scrollLeft);
        onCurrentPage(p);
      }
    };
    el.addEventListener("scroll", onScroll, { passive: true });
    return () => el.removeEventListener("scroll", onScroll);
  }, [pages, width, pageNum, onCurrentPage, scrollRef]);

  // 只挂载当前页附近的窗口；远距离滚动也不扩展到整份文档。
  const start = Math.max(1, Math.min(pageNum - 2, pageAtOffset(pages, height - viewportHeight)));
  const bottom = (pages[pageNum]?.top ?? height) + viewportHeight;
  const end = Math.min(pages.length, Math.max(pageNum + 3, pageAtOffset(pages, bottom) + 1));

  return (
    <div className="continuous-track" style={{ height, minWidth: width + 48 }}>
      {Array.from({ length: end - start + 1 }, (_, k) => {
        const number = start + k;
        const page = pages[number - 1];
        const active = highlight?.matches.has(number);
        return (
          <div key={number} className="continuous-slot" style={{ top: page.top }} data-page={number}>
            <PageView doc={doc} number={number} scale={page.scale} viewRotate={viewRotate}
                      needText={needText && Math.abs(number - pageNum) <= 1}
                      highlight={active ? highlight : null} onSelection={onSelection} />
          </div>
        );
      })}
    </div>
  );
}
