import type { ReactNode } from "react";
import { useLocation } from "react-router";

import { ErrorBoundary } from "../components/ErrorBoundary.tsx";
import { StateView } from "../components/StateView.tsx";

function reloadPage(): void {
  window.location.reload();
}

/** 外壳一层的错误边界：整页内容画不出来时顶栏与提醒照常；换页面或换回放时刻会自动再试。 */
export function PageBoundary({ children }: { readonly children: ReactNode }) {
  const { pathname, search } = useLocation();
  return (
    <ErrorBoundary
      area="page"
      resetKey={`${pathname}${search}`}
      fallback={() => (
        <div className="page">
          <StateView
            kind="error"
            size="page"
            title="页面显示出错了"
            detail="登录状态和你的设置都还在。重新加载一般就能恢复；如果还不行，先看另一个页面，稍后再试。"
            action={
              <button type="button" className="btn btn--primary" onClick={reloadPage}>
                重新加载
              </button>
            }
          />
        </div>
      )}
    >
      {children}
    </ErrorBoundary>
  );
}
