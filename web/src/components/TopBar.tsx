import { NavLink } from "react-router";

import { useLiveStatus } from "../app/hooks.ts";
import { usePrefs } from "../app/prefsContext.ts";
import { useSession } from "../app/sessionContext.ts";
import { APP_CONFIG } from "../config.ts";
import type { Me } from "../data/auth.ts";
import type { StreamStatus } from "../data/stream.ts";
import { AlertStatus } from "../features/alerts/AlertStatus.tsx";
import { fmtDate } from "../lib/format.ts";
import { SCALES } from "../lib/prefs.ts";
import { ExpiryNotice } from "./ExpiryNotice.tsx";

const NAV = [
  { to: "/squeeze", label: "妖币雷达" },
  { to: "/terminal", label: "BTC 终端" },
] as const;

const LIVE_TEXT: Readonly<Record<StreamStatus, { text: string; tone: "ok" | "warn" | "off" }>> = {
  open: { text: "实时", tone: "ok" },
  connecting: { text: "连接中", tone: "warn" },
  reconnecting: { text: "重连中 · 轮询兜底", tone: "warn" },
  closed: { text: "未连接", tone: "off" },
  unsupported: { text: "轮询模式", tone: "warn" },
  paused: { text: "回放中 · 实时已暂停", tone: "off" },
};
const LIVE_TITLE = "实时推送通道状态；断线时自动改用定时轮询";
const PAUSED_TITLE = "回放期间不接收实时推送，回到实时后自动恢复";

function BrandMark() {
  return (
    <svg className="brand__mark" viewBox="0 0 24 24" aria-hidden="true">
      <path className="brand__line" d="M3 16l5-6 4 3.5L21 4" />
      <path className="brand__base" d="M3 20h18" />
    </svg>
  );
}

function LiveIndicator() {
  const status = useLiveStatus();
  const { text, tone } = LIVE_TEXT[status];
  return (
    <span className={`live live--${tone}`} title={status === "paused" ? PAUSED_TITLE : LIVE_TITLE}>
      <span className="live__dot" aria-hidden="true" />
      {text}
    </span>
  );
}

function Subscription({ me }: { readonly me: Me | null }) {
  if (!me) return <span className="sub sub--empty">订阅信息读取中</span>;
  return (
    <dl className="sub">
      <div className="sub__item">
        <dt className="sr-only">订阅</dt>
        <dd className="sub__label">{me.label ?? "未命名订阅"}</dd>
      </div>
      <div className="sub__item">
        <dt>到期</dt>
        <dd className="num">{me.expiresAtMs === null ? "长期" : fmtDate(me.expiresAtMs)}</dd>
        {me.expiresAtMs === null ? null : <ExpiryNotice expiresAtMs={me.expiresAtMs} />}
      </div>
      <div className="sub__item" title="当前在线设备数 / 设备上限">
        <dt>设备</dt>
        <dd className="num">{`${me.activeDevices}/${me.maxDevices}`}</dd>
      </div>
    </dl>
  );
}

function ThemeToggle() {
  const { prefs, setTheme } = usePrefs();
  const target = prefs.theme === "dark" ? "light" : "dark";
  return (
    <button
      type="button"
      className="btn btn--ghost btn--icon"
      aria-label={target === "light" ? "切换到浅色主题" : "切换到深色主题"}
      onClick={() => {
        setTheme(target);
      }}
    >
      <span aria-hidden="true">{prefs.theme === "dark" ? "☾" : "☀"}</span>
    </button>
  );
}

function ScaleControl() {
  const { prefs, stepScale } = usePrefs();
  const min = SCALES[0];
  const max = SCALES[SCALES.length - 1];
  return (
    <div className="scale" role="group" aria-label={`字号：第 ${prefs.scale} 档，共 ${SCALES.length} 档`}>
      <button
        type="button"
        className="btn btn--ghost btn--icon scale__btn scale__btn--down"
        aria-label="缩小字号"
        disabled={prefs.scale === min}
        onClick={() => {
          stepScale(-1);
        }}
      >
        A
      </button>
      <span className="scale__dots" aria-hidden="true">
        {SCALES.map((scale) => (
          <span key={scale} className={scale <= prefs.scale ? "scale__dot is-on" : "scale__dot"} />
        ))}
      </span>
      <button
        type="button"
        className="btn btn--ghost btn--icon scale__btn scale__btn--up"
        aria-label="放大字号"
        disabled={prefs.scale === max}
        onClick={() => {
          stepScale(1);
        }}
      >
        A
      </button>
    </div>
  );
}

/** 顶栏：产品名、导航、通道状态、订阅信息、主题 / 字号、退出。 */
export function TopBar() {
  const { state, logout } = useSession();
  const me = state.status === "authed" ? state.me : null;
  return (
    <header className="topbar">
      <div className="brand">
        <BrandMark />
        <span className="brand__name">{APP_CONFIG.productName}</span>
      </div>
      <nav className="nav" aria-label="主导航">
        {NAV.map((item) => (
          <NavLink key={item.to} to={item.to} className="nav__link">
            {item.label}
          </NavLink>
        ))}
      </nav>
      <div className="topbar__status">
        <LiveIndicator />
        <AlertStatus />
        <Subscription me={me} />
      </div>
      <div className="topbar__tools">
        <ScaleControl />
        <ThemeToggle />
        <button
          type="button"
          className="btn btn--ghost"
          onClick={() => {
            void logout();
          }}
        >
          退出
        </button>
      </div>
    </header>
  );
}
