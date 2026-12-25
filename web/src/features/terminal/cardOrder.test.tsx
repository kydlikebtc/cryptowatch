import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { panel, renderTerminal } from "../../test/terminal.tsx";
import { LADDER_FIRST_KEY } from "./cardOrder.ts";

const CARDS = ["主战区全景图", "波段状态", "价格梯度图", "三级拐点", "哨兵"] as const;
const toggle = (): HTMLElement => screen.getByRole("button", { name: "梯度图在前" });

/** 这几张卡在页面里从上到下的先后。 */
function order(): readonly string[] {
  return [...CARDS].sort((a, b) =>
    panel(a).compareDocumentPosition(panel(b)) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1,
  );
}

const SWAPPED = ["价格梯度图", "波段状态", "主战区全景图", "三级拐点", "哨兵"];

describe("终端页 · 卡片先后", () => {
  it("默认关：全景图在上面整行，梯度图在下面左栏，与没有开关时一样；不往浏览器里存东西", async () => {
    await renderTerminal();
    expect(toggle()).toHaveAttribute("aria-pressed", "false");
    expect(order()).toEqual(CARDS);
    expect(panel("价格梯度图").parentElement).toHaveClass("term__main");
    expect(localStorage.getItem(LADDER_FIRST_KEY)).toBeNull();
  });

  it("打开后两张卡互换位置，其余不动；重新打开页面仍是这个顺序；再点一次换回来", async () => {
    const first = await renderTerminal();
    await userEvent.click(toggle());
    expect(toggle()).toHaveAttribute("aria-pressed", "true");
    expect(order()).toEqual(SWAPPED);
    expect(panel("主战区全景图").parentElement).toHaveClass("term__main");
    first.unmount();

    await renderTerminal();
    expect(order()).toEqual(SWAPPED);
    await userEvent.click(toggle());
    expect(order()).toEqual(CARDS);
  });

  it("存的值读不懂：按默认顺序", async () => {
    localStorage.setItem(LADDER_FIRST_KEY, "\"yes\"");
    await renderTerminal();
    expect(order()).toEqual(CARDS);
  });
});
