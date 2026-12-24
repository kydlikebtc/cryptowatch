import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";

import { AppRoutes } from "../app/AppRoutes.tsx";
import { PrefsProvider } from "../app/PrefsProvider.tsx";
import { ServicesContext } from "../app/servicesContext.ts";
import { SessionProvider } from "../app/SessionProvider.tsx";
import { TERMINAL_BLOCK_NAMES } from "../contract/index.ts";
import type { BlockName, EnvelopeByBlock } from "../contract/index.ts";
import type { FetchSnapshotFn, FetchSnapshotResult, HistoryIndex } from "../data/history.ts";
import { ReplayProvider } from "../features/replay/ReplayProvider.tsx";
import { fmtTime } from "../lib/format.ts";
import { stubAudioContext, stubNotification } from "../test/browserAlerts.ts";
import { blockFixture } from "../test/fixtures.ts";
import { FIXTURE_NOW_MS, fakeServices } from "../test/render.tsx";
import { panel } from "../test/terminal.tsx";

/** 回放接进终端页：与 main.tsx 相同的嵌套（路由之内、会话之外），走真实的整页路由。 */
const MIN = 60_000;
const DAY = 24 * 60 * MIN;
/** 两天前的整点。 */
const AT = FIXTURE_NOW_MS - MIN - 2 * DAY;
const LIVE_SCORE = "+38 偏多";
const INDEX: HistoryIndex = { firstMs: AT - DAY, lastMs: FIXTURE_NOW_MS, blocks: [] };
/** 要把整张终端页重画几遍的用例：全量并行时单条接近默认的 5 秒，单独放宽。 */
const WHOLE_PAGE_TIMEOUT_MS = 15_000;

/** 每个时刻的评分不同（−10 到 −89），用来认出页面上是哪个时刻。 */
function historicScore(atMs: number): number {
  return -10 - (Math.floor(atMs / MIN) % 80);
}
function historicText(atMs: number): string {
  return `−${Math.abs(historicScore(atMs))} 偏空`;
}

interface SetupOptions {
  readonly missing?: readonly BlockName[];
  /** 归档里的内容比正在看的时刻早多久；当时一直在正常确认。 */
  readonly contentAgeMs?: number;
  /** 这些块到正在看的时刻已经多久没有再被确认；不给的块当时一直在正常确认。 */
  readonly silentMs?: { readonly [N in BlockName]?: number };
}

function snapshotAt(
  name: BlockName,
  atMs: number,
  { contentAgeMs = 30_000, silentMs = {} }: SetupOptions,
): FetchSnapshotResult<BlockName> {
  const base: EnvelopeByBlock[BlockName] = blockFixture(name);
  const generatedMs = atMs - contentAgeMs;
  const score = blockFixture("score").payload;
  const live = { ...score.live, score: historicScore(atMs), band: "bear" as const, band_label: "偏空" };
  const payload = name === "score" ? { ...score, live } : base.payload;
  return {
    status: "ok",
    envelope: { ...base, payload, generated_ms: generatedMs } as EnvelopeByBlock[BlockName],
    snapshot: { generatedMs, lastSeenMs: atMs - (silentMs[name] ?? 30_000) },
  };
}

function setup(route: string, options: SetupOptions = {}) {
  const { missing = [] } = options;
  const services = fakeServices();
  const fetchSnapshotFn = vi.fn((name: BlockName, atMs: number) =>
    Promise.resolve(
      missing.includes(name) ? { status: "no_snapshot" as const } : snapshotAt(name, atMs, options),
    ),
  );
  const fetchIndexFn = () => Promise.resolve(INDEX);
  render(
    <ServicesContext value={services}>
      <PrefsProvider>
        <MemoryRouter initialEntries={[route]}>
          <ReplayProvider
            fetchSnapshotFn={fetchSnapshotFn as unknown as FetchSnapshotFn}
            fetchIndexFn={fetchIndexFn}
          >
            <SessionProvider initialCode={null}>
              <AppRoutes />
            </SessionProvider>
          </ReplayProvider>
        </MemoryRouter>
      </PrefsProvider>
    </ServicesContext>,
  );
  return { services, fetchSnapshotFn };
}

const scoreCard = () => screen.getByRole("group", { name: "综合评分" });
const banner = () => screen.findByRole("region", { name: "历史回放" });

async function showsScore(text: string): Promise<void> {
  await waitFor(() => {
    expect(scoreCard()).toHaveTextContent(text);
  });
}

describe("终端页 · 历史回放", () => {
  it("页头的「回放」进入，横幅出现、卡片换成当时的内容；「回到实时」换回来", async () => {
    const { services, fetchSnapshotFn } = setup("/terminal");
    await screen.findByRole("heading", { name: "BTC 终端" });
    await showsScore(LIVE_SCORE);

    await userEvent.click(screen.getByRole("button", { name: "回放" }));
    const bar = within(await banner());
    const entered = FIXTURE_NOW_MS - (FIXTURE_NOW_MS % MIN);
    await showsScore(historicText(entered));
    expect(new Set(fetchSnapshotFn.mock.calls.map(([name]) => name))).toEqual(new Set(TERMINAL_BLOCK_NAMES));
    expect(screen.queryByRole("button", { name: "回放" })).not.toBeInTheDocument();
    expect(services.startSync).toHaveBeenCalledTimes(1);

    await userEvent.click(bar.getByRole("button", { name: "回到实时" }));
    await showsScore(LIVE_SCORE);
    expect(screen.queryByRole("region", { name: "历史回放" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "回放" })).toBeInTheDocument();
    expect(services.startSync).toHaveBeenCalledTimes(2);
  }, WHOLE_PAGE_TIMEOUT_MS);

  it("换时刻：内容跟着换，不会拿旧时刻算年龄而误报延迟 / 过期", async () => {
    setup(`/terminal?at=${AT}`);
    await showsScore(historicText(AT));
    const bar = within(await banner());
    await userEvent.selectOptions(bar.getByRole("combobox", { name: "步长" }), "1 小时");
    // 先往早走：时钟若还停在原来的时刻，早一小时的快照会被算成一小时没更新。
    for (const [button, atMs] of [["前一格", AT - 60 * MIN], ["后一格", AT], ["后一格", AT + 60 * MIN]] as const) {
      await userEvent.click(bar.getByRole("button", { name: button }));
      await showsScore(historicText(atMs));
      expect(screen.queryByText(/数据过期|数据延迟/)).not.toBeInTheDocument();
    }
  }, WHOLE_PAGE_TIMEOUT_MS);

  it("那个时刻还没有评分与体检（P4 上线之前）：横幅说明，其余卡片照常", async () => {
    setup(`/terminal?at=${AT}`, { missing: ["score", "sentinel_stats"] });
    const bar = await banner();
    await waitFor(() => {
      expect(bar).toHaveTextContent(/该时刻没有快照：.*综合评分/);
    });
    expect(bar).toHaveTextContent("哨兵体检");
    expect(scoreCard()).toHaveTextContent("该时刻没有评分的快照");
    expect(panel("宏观")).toHaveTextContent("稳定币总市值");
  });

  it("缺快照的卡片说的是那个时刻，不说「还没有推送、会自动出现」；顶部也不再报一遍", async () => {
    setup(`/terminal?at=${AT}`, { missing: ["market", "score", "derivatives"] });
    await waitFor(() => {
      expect(panel("资金费率")).toHaveTextContent("该时刻没有快照");
    });
    expect(screen.getByText(/该时刻没有行情概览的快照/)).toBeInTheDocument();
    expect(document.body).not.toHaveTextContent(/没有推送|尚未推送|会自动出现/);
    expect(screen.getByTestId("health-banner")).not.toHaveTextContent("部分数据暂缺");
  });

  it("那个时刻链上服务还没上线：链上卡片、双源卡片与 KPI 都说那个时刻没有快照", async () => {
    setup(`/terminal?at=${AT}`, {
      missing: ["hl_positions", "cex_positions", "liq_est", "panorama", "chain_ladder", "chain_sentinels"],
    });
    await waitFor(() => {
      expect(panel("主战区全景图")).toHaveTextContent("该时刻没有快照");
    });
    expect(screen.getByRole("group", { name: "HL 清算磁力" })).toHaveTextContent("该时刻没有快照");
    expect(panel("价格梯度图")).toHaveTextContent("链上侧在该时刻没有快照，当前只显示行情侧。");
    expect(panel("哨兵")).toHaveTextContent("链上侧在该时刻没有快照，当前只显示行情侧。");
    expect(document.body).not.toHaveTextContent(/没有推送|尚未推送|会自动出现/);
  });

  it("归档抽稀后：卡片标的是内容真正的时刻，不标成最后确认的时刻，也不误报过期", async () => {
    setup(`/terminal?at=${AT}`, { contentAgeMs: 4 * MIN });
    await waitFor(() => {
      expect(panel("资金费率").querySelector(".fresh__time")).toHaveTextContent(fmtTime(AT - 4 * MIN));
    });
    expect(panel("资金费率").querySelector(".fresh__time")).toHaveAttribute("title", "生成于 4 分钟前");
    expect(screen.queryByText(/数据过期|数据延迟/)).not.toBeInTheDocument();
    expect(await banner()).toHaveTextContent("的内容生成于更早的时刻");
  });

  it("内容早、当时又真停更了：标记、说明与悬停都从最后确认的时刻算，同一件事只有一个数", async () => {
    setup(`/terminal?at=${AT}`, {
      contentAgeMs: 50 * MIN,
      silentMs: { hl_positions: 5 * MIN, chain_ladder: 5 * MIN },
    });
    await waitFor(() => {
      expect(panel("价格梯度图")).toHaveTextContent("链上侧数据过期（最后更新于 5 分钟前）");
    });
    const ladderTag = within(panel("价格梯度图")).getByText("数据过期");
    expect(ladderTag).toHaveAttribute("title", expect.stringContaining("最后更新于 5 分钟前"));
    const magnet = within(screen.getByRole("group", { name: "HL 清算磁力" })).getByText("数据过期");
    expect(magnet).toHaveAttribute("title", "最后更新于 5 分钟前");
    expect(screen.getByTestId("health-banner")).toHaveTextContent("HL 持仓层（5 分钟前）");
  });

  it("顶栏写明实时已暂停，不说成断线；回到实时恢复原来的状态", async () => {
    setup(`/terminal?at=${AT}`);
    await showsScore(historicText(AT));
    const top = within(screen.getByRole("banner"));
    expect(top.getByText("回放中 · 实时已暂停")).toHaveAttribute("title", "回放期间不接收实时推送，回到实时后自动恢复");
    expect(top.queryByText("未连接")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "回到实时" }));
    expect(await top.findByText("实时")).toBeInTheDocument();
  });

  it("两个提醒开关停用并说明原因：点了不试听、不弹授权，偏好不变", async () => {
    const audio = stubAudioContext();
    const notification = stubNotification({ permission: "default" });
    setup(`/terminal?at=${AT}`);
    await showsScore(historicText(AT));
    const card = within(panel("哨兵"));
    for (const name of ["提示音", "浏览器通知"]) {
      const toggle = card.getByRole("switch", { name });
      expect(toggle).toBeDisabled();
      await userEvent.click(toggle);
    }
    expect(card.getByText("回放时不提醒，回到实时后按你的设置恢复")).toBeInTheDocument();
    expect(audio.oscillators).toHaveLength(0);
    expect(notification.requestPermission).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "回到实时" }));
    expect(await within(panel("哨兵")).findByRole("switch", { name: "提示音" })).toBeEnabled();
  });
});
