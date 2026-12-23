import { describe, expect, it, vi } from "vitest";

import { DEFAULT_PANORAMA_PREFS, loadPanoramaPrefs, savePanoramaPrefs, toggleCategory, toggleLayer } from "./prefs.ts";

function storageWith(value: string | null) {
  return { getItem: vi.fn(() => value), setItem: vi.fn() };
}

describe("全景图偏好", () => {
  it("默认：24h、净量热图、全部图层打开", () => {
    expect(loadPanoramaPrefs(storageWith(null))).toBe(DEFAULT_PANORAMA_PREFS);
    expect(DEFAULT_PANORAMA_PREFS).toMatchObject({ viewId: "24h", heat: "net", liqProfile: "major", offCats: [] });
    expect(Object.values(DEFAULT_PANORAMA_PREFS.layers).every(Boolean)).toBe(true);
  });

  it("存取往返", () => {
    const storage = storageWith(null);
    const prefs = { ...toggleLayer(DEFAULT_PANORAMA_PREFS, "lines"), heat: null };
    savePanoramaPrefs(storage, prefs);
    const [key, raw] = storage.setItem.mock.calls[0] as unknown as [string, string];
    expect(key).toBe("cd.panorama.v1");
    expect(loadPanoramaPrefs(storageWith(raw))).toEqual(prefs);
  });

  it("单个字段不合法只回退那一项", () => {
    const raw = JSON.stringify({ viewId: "9y", heat: "hl", layers: { candles: false, lines: "x" }, offCats: 3 });
    expect(loadPanoramaPrefs(storageWith(raw))).toMatchObject({
      viewId: "24h",
      heat: "hl",
      offCats: [],
      layers: { candles: false, lines: true, lanes: true },
    });
  });

  it("不是对象、不是 JSON、存储抛错都退回默认，不影响页面", () => {
    expect(loadPanoramaPrefs(storageWith("7"))).toBe(DEFAULT_PANORAMA_PREFS);
    expect(loadPanoramaPrefs(storageWith("{"))).toBe(DEFAULT_PANORAMA_PREFS);
    const broken = {
      getItem: () => null,
      setItem: () => {
        throw new Error("quota");
      },
    };
    expect(() => {
      savePanoramaPrefs(broken, DEFAULT_PANORAMA_PREFS);
    }).not.toThrow();
  });

  it("切换图层与类别不改原对象", () => {
    const off = toggleCategory(DEFAULT_PANORAMA_PREFS, "options");
    expect(off.offCats).toEqual(["options"]);
    expect(toggleCategory(off, "options").offCats).toEqual([]);
    expect(DEFAULT_PANORAMA_PREFS.offCats).toEqual([]);
    expect(toggleLayer(DEFAULT_PANORAMA_PREFS, "pos").layers.pos).toBe(false);
    expect(DEFAULT_PANORAMA_PREFS.layers.pos).toBe(true);
  });
});
