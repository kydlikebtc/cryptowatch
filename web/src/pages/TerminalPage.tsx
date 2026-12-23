import { TerminalView } from "../features/terminal/TerminalView.tsx";

/** BTC 终端页。各卡片独立处理自己的加载 / 无数据 / 出错状态，页面本身没有整页状态。 */
export function TerminalPage() {
  return <TerminalView />;
}
