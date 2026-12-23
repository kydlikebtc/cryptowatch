import { describe, expect, it } from "vitest";

import { DEFAULT_PREFS, PREFS_KEY, applyPrefs, loadPrefs, nextScale, savePrefs } from "./prefs.ts";

describe("偏好", () => {
  it("没有存储时用默认值（深色、第 2 档字号，两个哨兵提醒开关都关）", () => {
    expect(loadPrefs(window.localStorage)).toEqual(DEFAULT_PREFS);
    expect(DEFAULT_PREFS).toEqual({ theme: "dark", scale: 2, sentinelSound: false, sentinelNotify: false });
  });

  it("保存后可读回", () => {
    const prefs = { theme: "light", scale: 4, sentinelSound: true, sentinelNotify: true } as const;
    savePrefs(window.localStorage, prefs);
    expect(loadPrefs(window.localStorage)).toEqual(prefs);
  });

  it("旧版本存下的偏好没有提醒开关：主题与字号照常读回，开关按「关」", () => {
    window.localStorage.setItem(PREFS_KEY, JSON.stringify({ theme: "light", scale: 3 }));
    expect(loadPrefs(window.localStorage)).toEqual({ ...DEFAULT_PREFS, theme: "light", scale: 3 });
  });

  it("提醒开关只认布尔值 true，其它写法一律按「关」", () => {
    const stored = { theme: "dark", scale: 2, sentinelSound: "yes", sentinelNotify: 1 };
    window.localStorage.setItem(PREFS_KEY, JSON.stringify(stored));
    expect(loadPrefs(window.localStorage)).toEqual(DEFAULT_PREFS);
  });

  it("损坏或非法的存储回落到默认值", () => {
    window.localStorage.setItem(PREFS_KEY, "{not json");
    expect(loadPrefs(window.localStorage)).toEqual(DEFAULT_PREFS);
    window.localStorage.setItem(PREFS_KEY, JSON.stringify({ theme: "neon", scale: 9 }));
    expect(loadPrefs(window.localStorage)).toEqual(DEFAULT_PREFS);
  });

  it("存储不可用时不抛错", () => {
    const broken = {
      getItem: () => {
        throw new Error("denied");
      },
      setItem: () => {
        throw new Error("quota");
      },
    };
    expect(loadPrefs(broken)).toEqual(DEFAULT_PREFS);
    expect(() => {
      savePrefs(broken, DEFAULT_PREFS);
    }).not.toThrow();
  });

  it("applyPrefs 写到根元素的 data 属性", () => {
    const root = document.createElement("html");
    applyPrefs(root, { ...DEFAULT_PREFS, theme: "light", scale: 3 });
    expect(root.dataset["theme"]).toBe("light");
    expect(root.dataset["scale"]).toBe("3");
  });

  it("nextScale 在 4 档内步进且不越界", () => {
    expect(nextScale(2, 1)).toBe(3);
    expect(nextScale(4, 1)).toBe(4);
    expect(nextScale(1, -1)).toBe(1);
    expect(nextScale(3, -1)).toBe(2);
  });
});
