export type WindowControlAction = "minimize" | "toggle_maximize" | "close" | "start_drag" | "is_maximized";

declare global {
  interface Window {
    /** 只由桌面壳注入；浏览器运行不需要此回执。 */
    __ZHANLU_STARTUP__?: (phase: "loading" | "ready" | "error", message?: string) => Promise<void>;
    /** 只由桌面壳注入；控制无边框窗口最小化、最大化/还原、关闭与拖拽。 */
    __ZHANLU_WINDOW__?: {
      isDesktop: boolean;
      control: (action: WindowControlAction) => Promise<boolean>;
    };
  }
}

export function desktopStartup(phase: "loading" | "ready" | "error", message?: string) {
  void window.__ZHANLU_STARTUP__?.(phase, message).catch(error => {
    console.error("桌面启动回执失败", error);
  });
}

/** 当前是否渲染沉浸式桌面窗口控制栏（桌面壳注入，或开发预览 `?chrome=desktop`）。 */
export function isDesktopChrome(): boolean {
  if (window.__ZHANLU_WINDOW__?.isDesktop) return true;
  try {
    return new URLSearchParams(window.location.search).get("chrome") === "desktop";
  } catch {
    return false;
  }
}

export async function windowControl(action: WindowControlAction): Promise<boolean | null> {
  if (!window.__ZHANLU_WINDOW__?.control) return null;
  try {
    return await window.__ZHANLU_WINDOW__.control(action);
  } catch (error) {
    console.error("窗口控制失败", action, error);
    return null;
  }
}
