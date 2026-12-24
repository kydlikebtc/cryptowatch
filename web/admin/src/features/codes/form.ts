import { z } from "zod";

import type { CodeEdit, NewCodes } from "../../api/client.ts";
import type { CodeRow } from "../../api/schemas.ts";
import { ADMIN_CONFIG } from "../../config.ts";
import { intField } from "../../lib/intField.ts";

const { defaults, max } = ADMIN_CONFIG.codeForm;

export interface CodeFormValues {
  readonly label: string;
  readonly days: string;
  readonly devices: string;
  readonly count: string;
  readonly note: string;
}

export const INITIAL_VALUES: CodeFormValues = {
  label: "",
  days: String(defaults.days),
  devices: String(defaults.devices),
  count: String(defaults.count),
  note: "",
};

const labelField = z.string().trim().min(1, "请填写标签").max(max.label, `标签最多 ${max.label} 字`);
const devicesField = intField("设备上限", max.devices);
const noteField = z.string().trim().max(max.note, `备注最多 ${max.note} 字`);

const FormSchema = z.object({
  label: labelField,
  days: intField("有效天数", max.days),
  devices: devicesField,
  count: intField("数量", max.count),
  note: noteField.transform((note) => (note === "" ? null : note)),
});

export type Parsed<T> =
  | { readonly ok: true; readonly input: T }
  | { readonly ok: false; readonly message: string };

export function parseForm(values: CodeFormValues): Parsed<NewCodes> {
  const parsed = FormSchema.safeParse(values);
  if (parsed.success) return { ok: true, input: parsed.data };
  return { ok: false, message: parsed.error.issues[0]?.message ?? "填写有误" };
}

export interface EditValues {
  readonly devices: string;
  readonly label: string;
  readonly note: string;
}

const EditSchema = z
  .object({ devices: devicesField, label: labelField, note: noteField })
  .partial();

const EDIT_KEYS = ["devices", "label", "note"] as const;

/** 表单打开时的内容，也用来认出哪几项动过。 */
export function editValues(row: CodeRow): EditValues {
  return { devices: String(row.max_devices), label: row.label, note: row.note ?? "" };
}

/**
 * 只校验、只提交改过的几项；一项都没改时不提交。
 * 命令行给设备上限的范围比网页宽：没动过的那一项超出网页的范围，不该挡住别的修改。
 */
export function parseEdit(row: CodeRow, values: EditValues): Parsed<CodeEdit> {
  const before = editValues(row);
  const touched = EDIT_KEYS.filter((key) => values[key] !== before[key]);
  const parsed = EditSchema.safeParse(
    Object.fromEntries(touched.map((key) => [key, values[key]])),
  );
  if (!parsed.success) return { ok: false, message: parsed.error.issues[0]?.message ?? "填写有误" };
  const { devices = row.max_devices, label = row.label, note = before.note } = parsed.data;
  const input: CodeEdit = {
    ...(devices === row.max_devices ? {} : { devices }),
    ...(label === row.label ? {} : { label }),
    ...(note === before.note ? {} : { note }),
  };
  return Object.keys(input).length === 0 ? { ok: false, message: "没有改动" } : { ok: true, input };
}
