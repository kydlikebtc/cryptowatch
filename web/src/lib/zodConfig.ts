import { config } from "zod";

/**
 * 校验库默认会试一次能不能动态生成代码来加速。我们的内容安全策略不许（script-src 'self'），试了也用不上，
 * 还会在每次打开页面时留下一条违规记录，盖住真正的问题；所以直接告诉它别试。
 * 必须在任何校验发生之前执行：main.tsx 第一个导入它。
 */
config({ jitless: true });
