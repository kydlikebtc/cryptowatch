import { useBlock } from "../app/hooks.ts";
import { useServices } from "../app/servicesContext.ts";
import { StateView } from "../components/StateView.tsx";
import { APP_CONFIG } from "../config.ts";
import { SqueezeView } from "../features/squeeze/SqueezeView.tsx";

function Shell({ children }: { readonly children: React.ReactNode }) {
  return (
    <div className="page">
      <div className="pagehead">
        <div>
          <h1 className="pagehead__title">妖币雷达</h1>
          <p className="pagehead__sub">{APP_CONFIG.productTagline}</p>
        </div>
      </div>
      {children}
    </div>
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
        <StateView
          kind="no_data"
          size="page"
          title="暂无数据"
          detail="计算节点还没有推送过妖币雷达数据。首轮扫描完成后这里会自动出现内容，无需刷新。"
        />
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
