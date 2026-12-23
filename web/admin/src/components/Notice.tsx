import type { ActionNotice } from "../lib/useAction.ts";

/** 操作结果提示。 */
export function Notice({ notice }: { readonly notice: ActionNotice | null }) {
  if (!notice) return null;
  return (
    <p className={`notice notice--${notice.tone}`} role={notice.tone === "error" ? "alert" : "status"}>
      {notice.text}
    </p>
  );
}
