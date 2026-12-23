/** 管理后台的可调参数。接口路径相对本站，Cookie 只在 /admin 下有效。 */
export const ADMIN_CONFIG = {
  title: "管理后台",
  basename: "/admin",
  api: {
    login: "/admin/api/login",
    logout: "/admin/api/logout",
    codes: "/admin/api/codes",
    sessions: "/admin/api/sessions",
    loginAudit: "/admin/api/audit/logins",
    adminAudit: "/admin/api/audit/admin",
    health: "/admin/api/health",
    versions: "/admin/api/versions",
  },
  /** 数据健康页的刷新间隔。 */
  healthPollMs: 15_000,
  /** 登录审计可选的时间范围（小时）；服务端上限 720。 */
  auditHours: [24, 72, 168, 720],
  /** 发码表单的初值与上限，与服务端校验一致。 */
  codeForm: {
    defaults: { days: 30, devices: 3, count: 1 },
    max: { label: 200, days: 3650, devices: 100, count: 1000, note: 500 },
  },
  extendDefaultDays: 30,
} as const;
