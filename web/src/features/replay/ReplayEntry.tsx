import { useReplay } from "./replayContext.ts";

/** 进入回放的按钮。已在回放中（退出按钮在横幅上）或页面没接回放时不出现。 */
export function ReplayEntry() {
  const replay = useReplay();
  if (replay?.atMs !== null) return null;
  return (
    <button type="button" className="btn btn--mini" title="查看过去某个时刻页面上显示的内容" onClick={replay.enter}>
      回放
    </button>
  );
}
