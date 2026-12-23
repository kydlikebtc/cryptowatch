import { ApiError } from "../../../src/data/http.ts";
import { RateLimitedError } from "./client.ts";

const MESSAGES: Readonly<Record<string, string>> = {
  network: "无法连接管理应用，请检查网络或隧道。",
  invalid_token: "口令不正确。",
  unauthorized: "会话已失效，请重新登录。",
  rate_limited: "尝试过于频繁，请稍后再试。",
  ip_not_allowed: "当前来源不在白名单里，管理应用拒绝了请求。",
  bad_origin: "请求来源校验没有通过，请直接打开管理应用的地址。",
  bad_shape: "响应格式不对，页面与服务端版本可能不一致。",
  code_not_found: "订阅码不存在。",
  session_not_found: "会话不存在，可能已经下线。",
  audit_unavailable: "审计写不进去，操作没有执行。",
  storage_unavailable: "数据库暂时不可用，请稍后重试。",
};

const S_PER_MIN = 60;

/** 把接口错误翻成给管理员看的话；没有专门文案的原样带上错误码，方便对日志。 */
export function describeError(error: unknown): string {
  if (error instanceof RateLimitedError && error.retryAfterS !== null) {
    return `尝试过于频繁，请 ${Math.ceil(error.retryAfterS / S_PER_MIN)} 分钟后再试。`;
  }
  if (error instanceof ApiError) {
    return MESSAGES[error.code] ?? `请求失败（${error.status} ${error.code}）。`;
  }
  return "页面内部错误，请刷新后重试。";
}
