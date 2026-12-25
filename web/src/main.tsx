import "./lib/zodConfig.ts";
import "./styles/index.css";

import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router";

import { AppRoutes } from "./app/AppRoutes.tsx";
import { PrefsProvider } from "./app/PrefsProvider.tsx";
import { ServicesContext, createDefaultServices } from "./app/servicesContext.ts";
import { SessionProvider } from "./app/SessionProvider.tsx";
import { consumeCodeFromHash } from "./data/auth.ts";
import { ReplayProvider } from "./features/replay/ReplayProvider.tsx";
import { createLogger, getRecentLogs } from "./lib/logger.ts";
import { applyPrefs, loadPrefs } from "./lib/prefs.ts";

const log = createLogger("main");

// 带码链接：在渲染之前读取并立刻从地址栏抹掉，避免任何组件或日志看到它。
const initialCode = consumeCodeFromHash(window.location, window.history);

// 首帧之前就套用主题与字号，避免闪烁。
applyPrefs(document.documentElement, loadPrefs(window.localStorage));

// 排查问题时在控制台执行 __cdLogs() 导出最近的结构化日志。
Object.assign(window, { __cdLogs: getRecentLogs });

window.addEventListener("error", (event) => {
  log.error("window.error", { message: event.message, source: event.filename, line: event.lineno });
});
window.addEventListener("unhandledrejection", (event) => {
  log.error("window.unhandled_rejection", { reason: String(event.reason) });
});

const container = document.getElementById("root");
if (!container) throw new Error("找不到 #root 挂载点");

const services = createDefaultServices();
log.info("app.start", { viaCodeLink: initialCode !== null, path: window.location.pathname });

createRoot(container).render(
  <StrictMode>
    <ServicesContext value={services}>
      <PrefsProvider>
        <BrowserRouter>
          <ReplayProvider>
            <SessionProvider initialCode={initialCode}>
              <AppRoutes />
            </SessionProvider>
          </ReplayProvider>
        </BrowserRouter>
      </PrefsProvider>
    </ServicesContext>
  </StrictMode>,
);
