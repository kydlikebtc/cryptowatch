import { z } from "zod";

/** 表单里的正整数：输入框给的是字符串，提示里要说清是哪一项。 */
export function intField(name: string, max: number) {
  return z
    .string()
    .trim()
    .regex(/^\d+$/, `${name}要填正整数`)
    .transform(Number)
    .refine((value) => value >= 1 && value <= max, `${name}要在 1 到 ${max} 之间`);
}
