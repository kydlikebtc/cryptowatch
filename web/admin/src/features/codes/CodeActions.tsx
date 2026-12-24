import { fmtDate } from "../../../../src/lib/format.ts";
import { editCode, extendCode, restoreCode, revokeCode } from "../../api/client.ts";
import type { CodeEdit } from "../../api/client.ts";
import type { CodeRow } from "../../api/schemas.ts";
import { ConfirmButton } from "../../components/ConfirmButton.tsx";
import { EditControl } from "./EditControl.tsx";
import { ExtendControl } from "./ExtendControl.tsx";

async function edit(id: number, change: CodeEdit): Promise<string> {
  const { active_devices: active, max_devices: max } = await editCode(id, change);
  if (active <= max) return `已修改 #${id}`;
  return `已修改 #${id}：现有 ${active} 台超过新上限 ${max}，多出的在下次登录时才会踢`;
}

async function restore(id: number): Promise<string> {
  const { state, expires_ms: expiresMs } = await restoreCode(id);
  if (state === "expired") return `已恢复 #${id}，但它在 ${fmtDate(expiresMs)} 已过期，延期后才能用`;
  return `已恢复 #${id}，到期 ${fmtDate(expiresMs)}；之前踢下线的设备要重新登录`;
}

export interface CodeActionsProps {
  readonly row: CodeRow;
  readonly busy: boolean;
  /** 执行一个改动；`task` 返回成功后的提示。 */
  readonly act: (task: () => Promise<string>) => void;
}

/** 一行订阅码能做的操作；已吊销的只能恢复。 */
export function CodeActions({ row, busy, act }: CodeActionsProps) {
  const { id, state } = row;
  if (state === "revoked") {
    return (
      <ConfirmButton
        action="恢复"
        subject={`#${id}`}
        disabled={busy}
        onConfirm={() => {
          act(() => restore(id));
        }}
      />
    );
  }
  return (
    <span className="confirm">
      <ExtendControl
        codeId={id}
        disabled={busy}
        onExtend={(days) => {
          act(async () => `已延期 #${id} 到 ${fmtDate(await extendCode(id, days))}`);
        }}
      />
      <EditControl
        row={row}
        disabled={busy}
        onEdit={(change) => {
          act(() => edit(id, change));
        }}
      />
      <ConfirmButton
        action="吊销"
        subject={`#${id}`}
        disabled={busy}
        onConfirm={() => {
          act(async () => `已吊销 #${id}，踢下线 ${await revokeCode(id)} 个会话`);
        }}
      />
    </span>
  );
}
