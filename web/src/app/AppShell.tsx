import { Outlet } from "react-router";

import { TopBar } from "../components/TopBar.tsx";
import { HealthBanner } from "../features/health/HealthBanner.tsx";
import { CodeSwitchPrompt } from "../features/session/CodeSwitchPrompt.tsx";
import { PageBoundary } from "./PageBoundary.tsx";
import { usePriceTitle } from "./usePriceTitle.ts";

/** 登录后的页面框架：顶栏 + 换号确认 + 健康告警 + 页面内容。 */
export function AppShell() {
  usePriceTitle();
  return (
    <>
      <TopBar />
      <CodeSwitchPrompt />
      <HealthBanner />
      <main className="main">
        <PageBoundary>
          <Outlet />
        </PageBoundary>
      </main>
    </>
  );
}
