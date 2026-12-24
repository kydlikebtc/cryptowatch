import { useBlock } from "../app/hooks.ts";
import { useServices } from "../app/servicesContext.ts";
import { StateView } from "../components/StateView.tsx";
import { APP_CONFIG } from "../config.ts";
import { ReplayEntry } from "../features/replay/ReplayEntry.tsx";
import { useReplaying } from "../features/replay/replayContext.ts";
import { SqueezeView } from "../features/squeeze/SqueezeView.tsx";

/** 还没有榜单可看时的页面骨架。回放入口照样在：归档里可能有以前的榜单。 */
function Shell({ children }: { readonly children: React.ReactNode }) {
  return (
    <div className="page">
      <div className="pagehead">
        <div>
          <h1 className="pagehead__title">妖币雷达</h1>
          <p className="pagehead__sub">{APP_CONFIG.productTagline}</p>
        </div>
        <ReplayEntry />
      </div>
      {children}
    </div>
  );
}

/** 没有数据：实时是还没推送过；回放是那个时刻没有快照，等也不会有。 */
function NoData() {
  const replaying = useReplaying();
  return (
    <StateView
      kind="no_data"
      size="page"
      title={replaying ? "该时刻没有快照" : "暂无数据"}
      detail={
        replaying
          ? "归档里没有这个时刻的妖币雷达数据：当时可能还没有上线，或计算节点停着。"
          : "计算节点还没有推送过妖币雷达数据。首轮扫描完成后这里会自动出现内容，无需刷新。"
      }
    />
  );
}

/** 妖币页：根据 squeeze 块的状态显示加载中 / 无数据 / 出错 / 完整页面。 */
export function SqueezePage() {
  const { blockStore } = useServices();
  const squeeze = useBlock("squeeze");

  if (squeeze.envelope) return <SqueezeView envelope={squeeze.envelope} />;

  if (squeeze.status === "no_data") {
    return (
      <Shell>
        <NoData />
      </Shell>
    );
  }

  if (squeeze.status === "error") {
    return (
      <Shell>
        <StateView
          kind="error"
          size="page"
          title="数据加载失败"
          detail={squeeze.error ?? "未知错误"}
          action={
            <button
              type="button"
              className="btn btn--primary"
              disabled={squeeze.refreshing}
              onClick={() => {
                void blockStore.refresh("squeeze");
              }}
            >
              重试
            </button>
          }
        />
      </Shell>
    );
  }

  return (
    <Shell>
      <StateView kind="loading" size="page" title="正在加载妖币雷达数据…" />
    </Shell>
  );
}
