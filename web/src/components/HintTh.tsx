import type { ThHTMLAttributes } from "react";

import { InfoTip } from "./InfoTip.tsx";

export interface HintThProps extends Omit<ThHTMLAttributes<HTMLTableCellElement>, "title"> {
  /** 这一列的口径；没有时就是普通表头。 */
  readonly hint: string | undefined;
}

/** 带说明的表头：桌面悬停照旧，触屏点一下、键盘聚焦后按回车也能看到同一段说明。 */
export function HintTh({ hint, children, ...rest }: HintThProps) {
  return (
    <th {...rest} title={hint}>
      <InfoTip text={hint}>{children}</InfoTip>
    </th>
  );
}
