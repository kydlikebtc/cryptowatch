import { useState } from "react";
import { NavLink, Navigate, Route, Routes } from "react-router";

import { logout } from "../api/client.ts";
import type { IssuedCode } from "../api/schemas.ts";
import { Notice } from "../components/Notice.tsx";
import { ADMIN_CONFIG } from "../config.ts";
import { useAction } from "../lib/useAction.ts";
import { CodesPage } from "../pages/CodesPage.tsx";
import { HealthPage } from "../pages/HealthPage.tsx";
import { SessionsPage } from "../pages/SessionsPage.tsx";
import { VersionsPage } from "../pages/VersionsPage.tsx";

const NAV = [
  { to: "/codes", label: "订阅码" },
  { to: "/sessions", label: "在线会话" },
  { to: "/health", label: "数据健康" },
  { to: "/versions", label: "规则版本" },
] as const;

interface TopBarProps {
  readonly busy: boolean;
  readonly onSignOut: () => void;
}

function TopBar({ busy, onSignOut }: TopBarProps) {
  return (
    <header className="topbar">
      <span className="brand">{ADMIN_CONFIG.title}</span>
      <nav className="nav" aria-label="主导航">
        {NAV.map(({ to, label }) => (
          <NavLink key={to} to={to} className="nav__link">
            {label}
          </NavLink>
        ))}
      </nav>
      <div className="topbar__status">
        <button type="button" className="btn btn--mini" disabled={busy} onClick={onSignOut}>
          退出
        </button>
      </div>
    </header>
  );
}

export interface AdminShellProps {
  readonly onSignedOut: () => void;
}

export function AdminShell({ onSignedOut }: AdminShellProps) {
  const { busy, notice, run } = useAction();
  // 新生成的明文放在外壳里而不是页面里：误点导航再回来还在，清除、退出、刷新才会丢。
  const [issued, setIssued] = useState<readonly IssuedCode[]>([]);
  const signOut = (): void => {
    // 失败时不跳登录页：Cookie 是 HttpOnly 的，前端清不掉，会话很可能还有效。
    void run(async () => {
      await logout();
      return "";
    }).then((ok) => {
      if (ok) onSignedOut();
    });
  };
  return (
    <div className="app app--admin">
      <TopBar busy={busy} onSignOut={signOut} />
      <main className="main">
        {notice?.tone === "error" ? (
          <Notice notice={{ tone: "error", text: `退出失败，会话可能仍然有效：${notice.text}` }} />
        ) : null}
        <Routes>
          <Route path="/codes" element={<CodesPage issued={issued} onIssued={setIssued} />} />
          <Route path="/sessions" element={<SessionsPage />} />
          <Route path="/health" element={<HealthPage />} />
          <Route path="/versions" element={<VersionsPage />} />
          <Route path="*" element={<Navigate to="/codes" replace />} />
        </Routes>
      </main>
    </div>
  );
}
