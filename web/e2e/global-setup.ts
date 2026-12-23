import { ENV_KEYS, startStack } from "./stack.ts";

/** 拉起本地栈，把订阅码与栈环境经环境变量交给测试进程；返回值是全局清理函数。 */
export default async function globalSetup(): Promise<() => Promise<void>> {
  const stack = await startStack();
  process.env[ENV_KEYS.code] = stack.code;
  process.env[ENV_KEYS.stackEnv] = JSON.stringify(stack.env);
  return stack.stop;
}
