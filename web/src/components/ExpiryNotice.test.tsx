import { screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { Me } from "../data/auth.ts";
import { ReplayContext } from "../features/replay/replayContext.ts";
import type { ReplayApi } from "../features/replay/replayContext.ts";
import { DEMO_ME, FIXTURE_NOW_MS, fakeServices, renderWithApp } from "../test/render.tsx";
import { TopBar } from "./TopBar.tsx";

const HOUR = 3_600_000;
const DAY = 24 * HOUR;

/** 渲染顶栏，订阅在 leftMs 之后到期（null 为长期）。 */
async function renderExpiring(leftMs: number | null, replay: ReplayApi | null = null) {
  const services = fakeServices();
  const me: Me = { ...DEMO_ME, expiresAtMs: leftMs === null ? null : FIXTURE_NOW_MS + leftMs };
  services.auth.fetchMe = () => Promise.resolve(me);
  const ui = replay === null ? <TopBar /> : <ReplayContext value={replay}><TopBar /></ReplayContext>;
  renderWithApp(ui, { services });
  await screen.findByText("演示订阅");
}

describe("顶栏 · 临近到期", () => {
  it("还早或长期有效时不提示", async () => {
    await renderExpiring(7 * DAY + HOUR);
    expect(screen.queryByText(/天到期|小时到期/)).not.toBeInTheDocument();
  });

  it("长期订阅不提示", async () => {
    await renderExpiring(null);
    expect(screen.getByText("长期")).toBeInTheDocument();
    expect(screen.queryByText(/天到期|小时到期/)).not.toBeInTheDocument();
  });

  it("7 天以内：写还有几天，不足一天的零头不算", async () => {
    await renderExpiring(3 * DAY + 5 * HOUR);
    expect(screen.getByText("还有 3 天到期")).toHaveClass("ptag--delayed");
  });

  it("正好 7 天也提示", async () => {
    await renderExpiring(7 * DAY);
    expect(screen.getByText("还有 7 天到期")).toBeInTheDocument();
  });

  it("不超过 1 天：换成更醒目的样式，按小时写", async () => {
    await renderExpiring(5.5 * HOUR);
    const notice = screen.getByText("还有 5 小时到期");
    expect(notice).toHaveClass("ptag--bad");
    expect(notice).toHaveAttribute("role", "alert");
    // dd 自己不能带角色：带了之后读屏就读不出它是「到期」的说明。
    expect(notice.closest("dd")).not.toHaveAttribute("role");
  });

  it("最后一小时与已经到期", async () => {
    await renderExpiring(0.4 * HOUR);
    expect(screen.getByText("不到 1 小时到期")).toBeInTheDocument();
  });

  it("已经过了到期时刻：直说已到期，不出现负数", async () => {
    await renderExpiring(-HOUR);
    expect(screen.getByText("已到期")).toBeInTheDocument();
  });

  it("回放时不提示：那时页面的时钟是历史时刻，拿它算剩余天数是错的", async () => {
    await renderExpiring(DAY, { atMs: 1, enter: vi.fn(), moveTo: vi.fn(), exit: vi.fn() });
    expect(screen.queryByText(/天到期|小时到期/)).not.toBeInTheDocument();
  });
});
