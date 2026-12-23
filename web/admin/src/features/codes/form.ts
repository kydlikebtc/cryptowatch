import { z } from "zod";

import type { NewCodes } from "../../api/client.ts";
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

const FormSchema = z.object({
  label: z.string().trim().min(1, "请填写标签").max(max.label, `标签最多 ${max.label} 字`),
  days: intField("有效天数", max.days),
  devices: intField("设备上限", max.devices),
  count: intField("数量", max.count),
  note: z
    .string()
    .trim()
    .max(max.note, `备注最多 ${max.note} 字`)
    .transform((note) => (note === "" ? null : note)),
});

export type ParsedForm =
  | { readonly ok: true; readonly input: NewCodes }
  | { readonly ok: false; readonly message: string };

export function parseForm(values: CodeFormValues): ParsedForm {
  const parsed = FormSchema.safeParse(values);
  if (parsed.success) return { ok: true, input: parsed.data };
  return { ok: false, message: parsed.error.issues[0]?.message ?? "填写有误" };
}
