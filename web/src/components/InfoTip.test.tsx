import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { Drawer } from "./Drawer.tsx";
import { InfoTip } from "./InfoTip.tsx";
import { placeTip } from "./tipPlacement.ts";

const TEXT = "日线收盘价的 55 期均线";
const trigger = () => screen.getByRole("button", { name: "MA55" });
const tip = () => screen.queryByRole("tooltip");

describe("InfoTip · 点按看说明", () => {
  it("点一下打开、再点一下收起；打开时与触发处关联，读屏不打开也念得到", async () => {
    render(<InfoTip text={TEXT}>MA55</InfoTip>);
    expect(tip()).toBeNull();
    expect(trigger()).toHaveAttribute("aria-expanded", "false");
    expect(trigger()).toHaveAttribute("aria-description", TEXT);
    await userEvent.click(trigger());
    expect(tip()).toHaveTextContent(TEXT);
    expect(trigger()).toHaveAttribute("aria-expanded", "true");
    expect(trigger()).toHaveAttribute("aria-describedby", tip()!.id);
    await userEvent.click(trigger());
    expect(tip()).toBeNull();
  });

  it("键盘：Tab 聚焦，回车或空格打开、再按收起，Esc 收起", async () => {
    render(<InfoTip text={TEXT}>MA55</InfoTip>);
    await userEvent.tab();
    expect(trigger()).toHaveFocus();
    expect(tip()).toBeNull();
    for (const key of ["{Enter}", " "]) {
      await userEvent.keyboard(key);
      expect(tip()).toHaveTextContent(TEXT);
      await userEvent.keyboard(key);
      expect(tip()).toBeNull();
    }
    await userEvent.keyboard("{Enter}{Escape}");
    expect(tip()).toBeNull();
    expect(trigger()).toHaveFocus();
  });

  it("空格不滚动页面；按住回车不反复开关；别的键不管", () => {
    render(<InfoTip text={TEXT}>MA55</InfoTip>);
    expect(fireEvent.keyDown(trigger(), { key: " " })).toBe(false);
    expect(tip()).not.toBeNull();
    fireEvent.keyDown(trigger(), { key: "Enter", repeat: true });
    expect(tip()).not.toBeNull();
    expect(fireEvent.keyDown(trigger(), { key: "a" })).toBe(true);
    expect(tip()).not.toBeNull();
  });

  it("点别处、移走焦点、滚动、转屏都收起；同一时刻只开着一个", async () => {
    render(
      <>
        <InfoTip text={TEXT}>MA55</InfoTip>
        <InfoTip text="另一条">DVOL</InfoTip>
        <p>别处</p>
      </>,
    );
    await userEvent.click(trigger());
    await userEvent.click(screen.getByText("别处"));
    expect(tip()).toBeNull();
    await userEvent.click(trigger());
    await userEvent.tab();
    expect(tip()).toBeNull();
    for (const type of ["scroll", "resize"]) {
      await userEvent.click(trigger());
      expect(tip()).not.toBeNull();
      fireEvent(window, new Event(type));
      expect(tip()).toBeNull();
    }
    await userEvent.click(trigger());
    await userEvent.click(screen.getByRole("button", { name: "DVOL" }));
    expect(screen.getAllByRole("tooltip")).toHaveLength(1);
    expect(tip()).toHaveTextContent("另一条");
  });

  it("在抽屉里：Esc 先收起说明，再按一次才关抽屉", async () => {
    const onClose = vi.fn();
    render(
      <Drawer title="抽屉" onClose={onClose}>
        <InfoTip text={TEXT}>MA55</InfoTip>
      </Drawer>,
    );
    await userEvent.click(trigger());
    await userEvent.keyboard("{Escape}");
    expect(tip()).toBeNull();
    expect(onClose).not.toHaveBeenCalled();
    await userEvent.keyboard("{Escape}");
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("自己就是一个标签时：样式与悬停提示都在它身上，照样点得开", async () => {
    render(
      <InfoTip text={TEXT} title={TEXT} className="ptag">
        MA55
      </InfoTip>,
    );
    expect(trigger()).toHaveClass("tip", "ptag");
    expect(trigger()).toHaveAttribute("title", TEXT);
    await userEvent.click(trigger());
    expect(tip()).toHaveTextContent(TEXT);
  });

  it("没有说明：原样显示内容，不多出一个可聚焦的点", () => {
    render(<InfoTip text={undefined}>MA55</InfoTip>);
    expect(screen.getByText("MA55")).toBeInTheDocument();
    expect(screen.queryByRole("button")).toBeNull();
  });
});

describe("placeTip · 说明放在哪里", () => {
  const phone = { width: 375, height: 667 };
  const size = { width: 300, height: 80 };

  it("默认在下方、左边对齐", () => {
    expect(placeTip({ left: 20, top: 100, bottom: 120 }, size, phone)).toEqual({ left: 20, top: 126 });
  });

  it("靠右时往左挪，不出屏幕；比屏幕还宽时贴着左边", () => {
    expect(placeTip({ left: 340, top: 100, bottom: 120 }, size, phone).left).toBe(67);
    expect(placeTip({ left: 340, top: 100, bottom: 120 }, { ...size, width: 600 }, phone).left).toBe(8);
  });

  it("下面放不下放上面；上下都放不下时留在下面", () => {
    expect(placeTip({ left: 20, top: 600, bottom: 620 }, size, phone).top).toBe(514);
    // 刚好贴着下边缘：放得下。
    expect(placeTip({ left: 20, top: 553, bottom: 573 }, size, phone).top).toBe(579);
    expect(placeTip({ left: 20, top: 554, bottom: 574 }, size, phone).top).toBe(468);
    expect(placeTip({ left: 20, top: 40, bottom: 60 }, { ...size, height: 640 }, phone).top).toBe(66);
  });
});
