import type { ReactNode } from "react";

import { StateView } from "../../../src/components/StateView.tsx";
import type { Resource } from "../lib/useResource.ts";

export interface ResourceViewProps<T> {
  readonly resource: Resource<T>;
  readonly children: (data: T) => ReactNode;
}

/** 读取中 / 失败可重试 / 有数据；刷新失败时保留旧数据并在上面说明。 */
export function ResourceView<T>({ resource, children }: ResourceViewProps<T>) {
  const { data, error, reload } = resource;
  if (data !== null) {
    return (
      <>
        {error === null ? null : (
          <p className="notice notice--error" role="alert">
            刷新失败，下面是上一次的数据：{error}
          </p>
        )}
        {children(data)}
      </>
    );
  }
  if (error === null) return <StateView kind="loading" title="读取中" />;
  const retry = (
    <button type="button" className="btn" onClick={reload}>
      重试
    </button>
  );
  return <StateView kind="error" title="读取失败" detail={error} action={retry} />;
}
