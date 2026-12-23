import "./admin.css";

import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router";

import { createLogger, getRecentLogs } from "../../src/lib/logger.ts";
import { applyPrefs, loadPrefs } from "../../src/lib/prefs.ts";
import { AdminApp } from "./app/AdminApp.tsx";
import { ADMIN_CONFIG } from "./config.ts";

const log = createLogger("admin.main");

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

createRoot(container).render(
  <StrictMode>
    <BrowserRouter basename={ADMIN_CONFIG.basename}>
      <AdminApp />
    </BrowserRouter>
  </StrictMode>,
);
