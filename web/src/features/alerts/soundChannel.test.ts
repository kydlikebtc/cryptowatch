import { describe, expect, it } from "vitest";

import { stubAudioContext } from "../../test/browserAlerts.ts";
import { flushLocks, stubLocks } from "../../test/fakeLocks.ts";
import { createSoundChannel } from "./soundChannel.ts";

const BEEP = { freqsHz: [880, 1175], toneS: 0.12, gapS: 0.05, gain: 0.08 };
const LOCK = "cd.test.sound";
const channel = () => createSoundChannel(BEEP, LOCK);

describe("createSoundChannel · 同一声提示只有一个标签页响", () => {
  it("两个标签页都开着：只有先能出声的那个响；它关掉后另一个接上", async () => {
    stubLocks();
    const audio = stubAudioContext();
    const [first, second] = [channel(), channel()];
    for (const tab of [first, second]) {
      tab.setOn(true);
      tab.unlock(false);
      await flushLocks();
    }
    expect([first.play(), second.play()]).toEqual([true, false]);
    expect(audio.oscillators).toHaveLength(2); // 一声 = 两个音
    first.close();
    await flushLocks();
    expect(second.play()).toBe(true);
  });

  it("没点过页面、出不了声的标签页不去占位子", async () => {
    const locks = stubLocks();
    stubAudioContext({ state: "suspended" });
    const muted = channel();
    muted.setOn(true);
    await flushLocks();
    expect(locks.isHeld(LOCK)).toBe(false);
    muted.unlock(false);
    await flushLocks();
    expect(locks.isHeld(LOCK)).toBe(true);
  });

  it("关掉开关（或进入回放）就让位，之后不响；再打开重新排队", async () => {
    const locks = stubLocks();
    stubAudioContext();
    const tab = channel();
    tab.setOn(true);
    tab.unlock(false);
    await flushLocks();
    tab.setOn(false);
    await flushLocks();
    expect(locks.isHeld(LOCK)).toBe(false);
    expect(tab.play()).toBe(false);
    tab.setOn(true);
    await flushLocks();
    expect(tab.play()).toBe(true);
  });

  it("系统中途打断了音频：让给别的标签页", async () => {
    const locks = stubLocks();
    const audio = stubAudioContext();
    const tab = channel();
    tab.setOn(true);
    tab.unlock(false);
    await flushLocks();
    audio.contexts[0]!.moveTo("interrupted");
    await flushLocks();
    expect(locks.isHeld(LOCK)).toBe(false);
  });

  it("浏览器不支持 Web Locks：和以前一样，各响各的", () => {
    stubAudioContext();
    const [first, second] = [channel(), channel()];
    for (const tab of [first, second]) {
      tab.setOn(true);
      tab.unlock(false);
    }
    expect([first.play(), second.play()]).toEqual([true, true]);
  });
});
