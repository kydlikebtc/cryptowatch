import { useState } from "react";

import { Panel } from "../../../../src/components/Panel.tsx";
import { fmtDate } from "../../../../src/lib/format.ts";
import type { IssuedCode } from "../../api/schemas.ts";
import { ConfirmButton } from "../../components/ConfirmButton.tsx";
import { DataTable } from "../../components/DataTable.tsx";
import type { Column } from "../../components/DataTable.tsx";
import { Notice } from "../../components/Notice.tsx";
import type { ActionNotice } from "../../lib/useAction.ts";

const COPY_FAILED: ActionNotice = { tone: "error", text: "复制失败，请手动选中订阅码复制。" };

function useCopy() {
  const [notice, setNotice] = useState<ActionNotice | null>(null);
  const copy = (codes: readonly IssuedCode[]): void => {
    const text = codes.map((item) => item.code).join("\n");
    // 失败原因（没有权限、非安全上下文）对处理办法没有影响，统一提示手动复制。
    navigator.clipboard.writeText(text).then(
      () => {
        setNotice({ tone: "ok", text: `已复制 ${codes.length} 个` });
      },
      () => {
        setNotice(COPY_FAILED);
      },
    );
  };
  return { notice, copy };
}

export interface IssuedCodesProps {
  readonly codes: readonly IssuedCode[];
  readonly onClear: () => void;
}

/** 刚生成的明文。只在内存里，清除、刷新或退出后再也看不到。 */
export function IssuedCodes({ codes, onClear }: IssuedCodesProps) {
  const { notice, copy } = useCopy();
  const columns: readonly Column<IssuedCode>[] = [
    { header: "编号", render: (item) => <span className="num">#{item.id}</span> },
    { header: "订阅码", render: (item) => <code className="issued__code num">{item.code}</code> },
    { header: "标签", render: (item) => item.label },
    { header: "到期", render: (item) => <span className="num">{fmtDate(item.expires_ms)}</span> },
    {
      header: "操作",
      render: (item) => (
        <button
          type="button"
          className="btn btn--mini"
          aria-label={`复制 #${item.id}`}
          onClick={() => {
            copy([item]);
          }}
        >
          复制
        </button>
      ),
    },
  ];
  const actions = (
    <span className="confirm">
      <button
        type="button"
        className="btn btn--mini"
        onClick={() => {
          copy(codes);
        }}
      >
        复制全部
      </button>
      <ConfirmButton action="清除" label="已保存，清除" onConfirm={onClear} />
    </span>
  );
  return (
    <Panel title="新生成的订阅码" className="issued" meta="明文只显示这一次，服务端只存哈希" actions={actions}>
      <Notice notice={notice} />
      <DataTable caption="新生成的订阅码" columns={columns} rows={codes} rowKey={(item) => item.id} />
    </Panel>
  );
}
