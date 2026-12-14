import { useId, useRef } from "react";
import type { JobPreview } from "../../shared/types";
import { paperSizes, validMillimeters, type MergePaper } from "./mergePaper";

const directions = { auto: "自动", portrait: "纵向", landscape: "横向" } as const;
const scales = { fit: "等比适应页面", shrink: "仅缩小不放大" } as const;

export default function MergePaperFields({ paper, onChange, preview }: {
  paper: MergePaper;
  onChange: (paper: MergePaper) => void;
  preview: JobPreview | null;
}) {
  const id = useId();
  const select = useRef<HTMLSelectElement>(null);
  const original = paper.size === "original";
  const custom = paper.size === "custom";
  const directionHint = paper.size === "first" ? "沿用第一页方向" : custom ? "按输入宽高" : "跟随各页方向";
  const invalid = custom && (!validMillimeters(paper.width) || !validMillimeters(paper.height));
  const change = (patch: Partial<MergePaper>) => onChange({ ...paper, ...patch });
  return (
    <>
      <div className="field">
        <div className="merge-label">
          <label htmlFor={id}>页面尺寸</label>
          {original && (preview?.size_count ?? 0) > 1 && (
            <span>检测到 {preview?.size_count} 种尺寸
              <button type="button" className="merge-a4" onClick={() => {
                change({ size: "a4", orientation: "portrait", scale: "fit" });
                select.current?.focus();
              }}>统一为 A4 纵向</button>
            </span>
          )}
          {!original && preview?.target_mm && (
            <span role="status">{preview.target_mm.join(" × ")} mm{preview.mixed_orientation && " · 横竖混排"}</span>
          )}
        </div>
        <div className="merge-paper-select">
          <select ref={select} id={id} className="input" value={paper.size}
                  onChange={(e) => {
                    const size = e.target.value as MergePaper["size"];
                    // 进入按首张或自定义宽高输出时，避免上一次的强制方向颠倒实际宽高。
                    change({ size, orientation: size === "first" || size === "custom" ? "auto" : paper.orientation });
                  }}>
            {Object.entries(paperSizes).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
          <span aria-hidden="true">▾</span>
        </div>
        {custom && (
          <div className="merge-options">
            {(["width", "height"] as const).map((axis) => (
              <label key={axis} className="merge-mm">
                <span>{axis === "width" ? "宽" : "高"}</span>
                <input className="input" inputMode="decimal" value={paper[axis]}
                       aria-label={axis === "width" ? "宽度（毫米）" : "高度（毫米）"}
                       aria-invalid={!validMillimeters(paper[axis])}
                       aria-describedby={invalid ? id + "-error" : undefined}
                       onChange={(e) => change({ [axis]: e.target.value })} />
                <span>mm</span>
              </label>
            ))}
          </div>
        )}
        {invalid && <p className="wf-error" id={id + "-error"} role="alert">宽和高须为 10–5080 mm，可输入小数。</p>}
      </div>
      {!original && (
        <>
          <fieldset className="field">
            <legend className="merge-label">页面方向{paper.orientation === "auto" && <span>{directionHint}</span>}</legend>
            <div className="merge-options">
              {(Object.keys(directions) as MergePaper["orientation"][]).map((orientation) => (
                <label key={orientation} className="merge-option">
                  <input type="radio" name={id + "-orientation"} checked={paper.orientation === orientation}
                         onChange={() => change({ orientation })} />
                  {directions[orientation]}
                </label>
              ))}
            </div>
          </fieldset>
          <fieldset className="field">
            <legend>内容缩放</legend>
            <div className="merge-options">
              {(Object.keys(scales) as MergePaper["scale"][]).map((scale) => (
                <label key={scale} className="merge-option">
                  <input type="radio" name={id + "-scale"} checked={paper.scale === scale}
                         onChange={() => change({ scale })} />
                  {scales[scale]}
                </label>
              ))}
            </div>
          </fieldset>
        </>
      )}
    </>
  );
}
