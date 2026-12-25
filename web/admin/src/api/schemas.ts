import { z } from "zod";

/** 管理接口的响应结构；字段含义见 P4 规格第 10 节、P5 规格第 5.3 节。时刻一律毫秒。 */

const ms = z.number();
const msOrNull = z.number().nullable();

export const CodeStateSchema = z.enum(["active", "expired", "revoked"]);
export type CodeState = z.infer<typeof CodeStateSchema>;

const CodeRowSchema = z.object({
  id: z.number(),
  label: z.string(),
  state: CodeStateSchema,
  created_ms: ms,
  expires_ms: ms,
  max_devices: z.number(),
  active_devices: z.number(),
  note: z.string().nullable(),
});
export type CodeRow = z.infer<typeof CodeRowSchema>;

export const CodesSchema = z.object({ now_ms: ms, codes: z.array(CodeRowSchema) });
export type Codes = z.infer<typeof CodesSchema>;

const IssuedCodeSchema = z.object({
  id: z.number(),
  /** 订阅码明文：只在发码响应里出现这一次。 */
  code: z.string(),
  label: z.string(),
  expires_ms: ms,
  max_devices: z.number(),
});
export type IssuedCode = z.infer<typeof IssuedCodeSchema>;
export const IssuedCodesSchema = z.object({ codes: z.array(IssuedCodeSchema) });

export const RevokedSchema = z.object({ ok: z.literal(true), sessions_kicked: z.number() });
export const ExtendedSchema = z.object({ ok: z.literal(true), expires_ms: ms });
/** 恢复后的状态：吊销期间过期了的是 expired，还要延期。 */
export const RestoredSchema = z.object({
  ok: z.literal(true),
  state: CodeStateSchema,
  expires_ms: ms,
});
export type Restored = z.infer<typeof RestoredSchema>;
/** 修改后的取值；`active_devices` 可能多于新上限，下次登录时才踢。 */
export const EditedSchema = z.object({
  ok: z.literal(true),
  label: z.string(),
  note: z.string().nullable(),
  max_devices: z.number(),
  active_devices: z.number(),
});
export type Edited = z.infer<typeof EditedSchema>;
export const KickedSchema = z.object({ ok: z.literal(true) });

const SessionRowSchema = z.object({
  id: z.number(),
  code_id: z.number(),
  label: z.string().nullable(),
  created_ms: ms,
  last_seen_ms: ms,
  user_agent: z.string(),
  ip: z.string(),
  online: z.boolean(),
});
export type SessionRow = z.infer<typeof SessionRowSchema>;
export const SessionsSchema = z.object({ now_ms: ms, sessions: z.array(SessionRowSchema) });
export type Sessions = z.infer<typeof SessionsSchema>;

const LoginEntrySchema = z.object({
  id: z.number(),
  at_ms: ms,
  code_id: z.number().nullable(),
  label: z.string().nullable(),
  ip: z.string(),
  user_agent: z.string(),
  result: z.string(),
  session_id: z.number().nullable(),
  /** 这次登录挤下线的设备数。 */
  evicted: z.number(),
});
export type LoginEntry = z.infer<typeof LoginEntrySchema>;

const SharingRowSchema = z.object({
  code_id: z.number(),
  label: z.string(),
  max_devices: z.number(),
  distinct_ips: z.number(),
  distinct_nets: z.number(),
  /** 换网段的相邻两次登录最短隔几分钟；只有一个网段时为 null。 */
  min_gap_min: z.number().nullable(),
  evictions: z.number(),
  reasons: z.array(z.string()),
  suspected: z.boolean(),
});
export type SharingRow = z.infer<typeof SharingRowSchema>;

export const LoginAuditSchema = z.object({
  now_ms: ms,
  hours: z.number(),
  since_ms: ms,
  total: z.number(),
  truncated: z.boolean(),
  entries: z.array(LoginEntrySchema),
  sharing: z.object({
    rule_version: z.string(),
    window_h: z.number(),
    codes: z.array(SharingRowSchema),
  }),
});
export type LoginAudit = z.infer<typeof LoginAuditSchema>;

const AdminEntrySchema = z.object({
  id: z.number(),
  at_ms: ms,
  action: z.string(),
  target: z.string(),
  detail: z.record(z.string(), z.unknown()),
  ip: z.string(),
});
export type AdminEntry = z.infer<typeof AdminEntrySchema>;
export const AdminAuditSchema = z.object({ now_ms: ms, entries: z.array(AdminEntrySchema) });
export type AdminAudit = z.infer<typeof AdminAuditSchema>;

const HealthBlockSchema = z.object({
  name: z.string(),
  present: z.boolean(),
  schema_version: z.string().nullable(),
  generated_ms: msOrNull,
  received_ms: msOrNull,
  cadence_s: z.number(),
  age_ms: msOrNull,
  lag_ratio: z.number().nullable(),
  content_hash: z.string().nullable(),
  bytes: z.number().nullable(),
});
export type HealthBlock = z.infer<typeof HealthBlockSchema>;

const HealthSourceSchema = z.object({
  block: z.string(),
  source: z.string(),
  ok: z.boolean(),
  last_ok_ms: msOrNull,
  latency_ms: z.number().nullable(),
  error: z.string().nullable(),
});
export type HealthSource = z.infer<typeof HealthSourceSchema>;

export const ArchiveStateSchema = z.enum(["ok", "disabled", "missing", "unsupported", "error"]);
export type ArchiveState = z.infer<typeof ArchiveStateSchema>;

const ArchiveSchema = z.object({
  state: ArchiveStateSchema,
  checked_ms: ms,
  rows: z.number().nullable(),
  bytes: z.number().nullable(),
  blocks: z.array(
    z.object({ name: z.string(), rows: z.number(), oldest_ms: ms, newest_ms: ms }),
  ),
});
export type Archive = z.infer<typeof ArchiveSchema>;

const OpsAlertSchema = z.object({
  /** 与 `opened_ms` 合起来唯一。 */
  key: z.string(),
  rule_id: z.string(),
  severity: z.enum(["info", "warn", "alert"]),
  title: z.string(),
  lines: z.array(z.string()),
  opened_ms: ms,
  resolved_ms: msOrNull,
});
export type OpsAlert = z.infer<typeof OpsAlertSchema>;

/** 运维告警（P5 规格第 5.2 节）。渠道与心跳只有通不通，没有令牌与地址。 */
const OpsSchema = z.object({
  state: z.enum(["running", "stalled", "stopped", "off"]),
  round_ms: msOrNull,
  channels: z.array(z.object({ name: z.string(), failing: z.boolean() })),
  heartbeat: z.enum(["off", "pending", "ok", "failing"]),
  open: z.array(OpsAlertSchema),
  /** 最近恢复的，后发生的在前；读不出来时是 null。 */
  recent: z.array(OpsAlertSchema).nullable(),
  backup: z.object({
    state: z.enum(["off", "missing", "unreadable", "present"]),
    finished_ms: msOrNull,
    ok: z.boolean(),
    failures: z.number(),
    /** 比上一份明显变小、保留了旧备份的库。 */
    shrunk: z.array(z.string()),
    last_ok_ms: msOrNull,
  }),
  disks: z
    .array(z.object({ name: z.string(), free_bytes: z.number(), total_bytes: z.number() }))
    .nullable(),
});
export type Ops = z.infer<typeof OpsSchema>;

export const HealthSchema = z.object({
  now_ms: ms,
  blocks: z.array(HealthBlockSchema),
  sources: z.array(HealthSourceSchema),
  sse: z.object({ streams: z.number(), max_streams: z.number() }),
  ingest: z.object({
    window_min: z.number(),
    /** 从何时算起；不会早于服务启动。 */
    since_ms: ms,
    accepted: z.array(z.object({ block: z.string(), count: z.number() })),
    rejected: z.array(z.object({ status: z.number(), error: z.string(), count: z.number() })),
  }),
  requests: z.object({
    window_min: z.number(),
    /** 从何时算起；不会早于服务启动。 */
    since_ms: ms,
    rows: z.array(z.object({ route: z.string(), status: z.string(), count: z.number() })),
  }),
  archive: ArchiveSchema,
  ops: OpsSchema,
});
export type Health = z.infer<typeof HealthSchema>;

const ScorerSchema = z.object({
  scorer_version: z.string(),
  config_hash: z.string(),
  status: z.string(),
  first_seen_ms: msOrNull,
});
export type Scorer = z.infer<typeof ScorerSchema>;

const HistoryRowSchema = z.object({
  block: z.string(),
  key: z.string(),
  version: z.string(),
  first_seen_ms: ms,
  last_seen_ms: ms,
});
export type HistoryRow = z.infer<typeof HistoryRowSchema>;

export const VersionsSchema = z.object({
  now_ms: ms,
  blocks: z.array(
    z.object({
      block: z.string(),
      versions: z.array(
        z.object({
          key: z.string(),
          version: z.string(),
          first_seen_ms: msOrNull,
          last_seen_ms: ms,
        }),
      ),
    }),
  ),
  scorer: z.object({
    factor_set_version: z.string().nullable(),
    live: ScorerSchema.nullable(),
    shadow: ScorerSchema.nullable(),
  }),
  history: z.array(HistoryRowSchema),
});
export type Versions = z.infer<typeof VersionsSchema>;
