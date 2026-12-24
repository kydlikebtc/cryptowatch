import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { z } from "zod";

import { setLogSink } from "../lib/logger.ts";
import { ServicesContext } from "./servicesContext.ts";
import type { AppServices } from "./servicesContext.ts";
import { usePersistedState } from "./usePersistedState.ts";

const KEY = "cd.test.v1";
const SCHEMA = z.object({ sort: z.enum(["score", "price"]), hidden: z.array(z.string()) });
const FALLBACK: z.infer<typeof SCHEMA> = { sort: "score", hidden: [] };

function render(storage: AppServices["storage"] = window.localStorage) {
  const services = { storage } as unknown as AppServices;
  const wrapper = ({ children }: { readonly children: ReactNode }) => (
    <ServicesContext value={services}>{children}</ServicesContext>
  );
  return renderHook(() => usePersistedState(KEY, SCHEMA, FALLBACK), { wrapper });
}

describe("usePersistedState", () => {
  const events: string[] = [];
  beforeEach(() => {
    events.length = 0;
    setLogSink((entry) => {
      events.push(entry.event);
    });
  });

  it("没存过时用默认值，不写存储", () => {
    const { result } = render();
    expect(result.current[0]).toEqual(FALLBACK);
    expect(window.localStorage.getItem(KEY)).toBeNull();
    expect(events).toEqual([]);
  });

  it("改动写回存储，重新挂载后还在", () => {
    const first = render();
    act(() => {
      first.result.current[1]({ sort: "price", hidden: ["system"] });
    });
    expect(first.result.current[0]).toEqual({ sort: "price", hidden: ["system"] });
    first.unmount();
    expect(render().result.current[0]).toEqual({ sort: "price", hidden: ["system"] });
  });

  it("支持按当前值计算下一个值，连续两次不互相覆盖", () => {
    const { result } = render();
    act(() => {
      result.current[1]((now) => ({ ...now, hidden: [...now.hidden, "a"] }));
      result.current[1]((now) => ({ ...now, hidden: [...now.hidden, "b"] }));
    });
    expect(result.current[0].hidden).toEqual(["a", "b"]);
    expect(JSON.parse(window.localStorage.getItem(KEY)!)).toEqual({ sort: "score", hidden: ["a", "b"] });
  });

  it.each(["{not json", JSON.stringify({ sort: "neon", hidden: [] }), "null"])("存的内容读不懂时退回默认值：%s", (raw) => {
    window.localStorage.setItem(KEY, raw);
    expect(render().result.current[0]).toEqual(FALLBACK);
    expect(events).toEqual(["persisted.invalid"]);
  });

  it("存储不可用时照常工作，只记日志", () => {
    const broken = {
      getItem: vi.fn(() => {
        throw new Error("denied");
      }),
      setItem: vi.fn(() => {
        throw new Error("quota");
      }),
    };
    const { result } = render(broken);
    act(() => {
      result.current[1]({ sort: "price", hidden: [] });
    });
    expect(result.current[0].sort).toBe("price");
    expect(events).toEqual(["persisted.load_failed", "persisted.save_failed"]);
  });
});
