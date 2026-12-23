import { DASH } from "../../../../src/lib/format.ts";

interface CodeRef {
  readonly code_id: number | null;
  readonly label: string | null;
}

/** 「标签 #编号」；登录失败时可能根本对不上任何订阅码。 */
export function codeName({ code_id, label }: CodeRef): string {
  if (code_id === null) return DASH;
  return label === null ? `#${code_id}` : `${label} #${code_id}`;
}
