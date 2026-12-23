import "@testing-library/jest-dom/vitest";

import { cleanup } from "@testing-library/react";
import { afterEach, beforeEach } from "vitest";

import { resetLogger, setLogSink } from "../lib/logger.ts";

beforeEach(() => {
  // 测试里不往控制台打日志；需要断言日志的用例自己换 sink。
  setLogSink(() => undefined);
});

afterEach(() => {
  cleanup();
  resetLogger();
  window.localStorage.clear();
});
