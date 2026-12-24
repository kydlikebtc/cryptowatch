import "@testing-library/jest-dom/vitest";

import { cleanup, configure } from "@testing-library/react";
import { afterEach, beforeEach } from "vitest";

import { resetLogger, setLogSink } from "../lib/logger.ts";

// 默认只等 1 秒：整页用例在机器繁忙时（全量并行、CI）来不及渲染就会误报。条件满足即返回，调大不拖慢通过的用例。
configure({ asyncUtilTimeout: 5_000 });

beforeEach(() => {
  // 测试里不往控制台打日志；需要断言日志的用例自己换 sink。
  setLogSink(() => undefined);
});

afterEach(() => {
  cleanup();
  resetLogger();
  // 标了 node 环境的用例（dev:mock 的假中继）没有 window。
  if (typeof window !== "undefined") window.localStorage.clear();
});
