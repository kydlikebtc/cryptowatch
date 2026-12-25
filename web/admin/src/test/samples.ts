import type {
  AdminAudit,
  Codes,
  Health,
  HealthBlock,
  LoginAudit,
  Ops,
  Sessions,
  Versions,
} from "../api/schemas.ts";

export const NOW = Date.UTC(2026, 6, 21, 4, 0, 0);
const MIN = 60_000;
const DAY = 86_400_000;

export function codes(): Codes {
  return {
    now_ms: NOW,
    codes: [
      {
        id: 1,
        label: "甲组",
        state: "active",
        created_ms: NOW - 3 * DAY,
        expires_ms: NOW + 27 * DAY,
        max_devices: 3,
        active_devices: 2,
        note: "首批",
      },
      {
        id: 2,
        label: "乙组",
        state: "expired",
        created_ms: NOW - 40 * DAY,
        expires_ms: NOW - 10 * DAY,
        max_devices: 1,
        active_devices: 0,
        note: null,
      },
      {
        id: 3,
        label: "丙组",
        state: "revoked",
        created_ms: NOW - 5 * DAY,
        expires_ms: NOW + 25 * DAY,
        max_devices: 1,
        active_devices: 0,
        note: null,
      },
    ],
  };
}

export function sessions(): Sessions {
  return {
    now_ms: NOW,
    sessions: [
      {
        id: 11,
        code_id: 1,
        label: "甲组",
        created_ms: NOW - DAY,
        last_seen_ms: NOW - MIN,
        user_agent: "browser-a",
        ip: "203.0.113.7",
        online: true,
      },
      {
        id: 12,
        code_id: 1,
        label: "甲组",
        created_ms: NOW - 2 * DAY,
        last_seen_ms: NOW - 5 * 60 * MIN,
        user_agent: "browser-b",
        ip: "198.51.100.4",
        online: false,
      },
    ],
  };
}

export function loginAudit(): LoginAudit {
  return {
    now_ms: NOW,
    hours: 24,
    since_ms: NOW - DAY,
    total: 2,
    truncated: false,
    entries: [
      {
        id: 91,
        at_ms: NOW - MIN,
        code_id: 1,
        label: "甲组",
        ip: "203.0.113.7",
        user_agent: "browser-a",
        result: "success",
        session_id: 11,
        evicted: 2,
      },
      {
        id: 90,
        at_ms: NOW - 2 * MIN,
        code_id: null,
        label: null,
        ip: "192.0.2.9",
        user_agent: "browser-c",
        result: "invalid_code",
        session_id: null,
        evicted: 0,
      },
    ],
    sharing: {
      rule_version: "sharing-v1",
      window_h: 24,
      codes: [
        {
          code_id: 1,
          label: "甲组",
          max_devices: 3,
          distinct_ips: 5,
          distinct_nets: 4,
          min_gap_min: 1.5,
          evictions: 6,
          reasons: ["too_many_sources", "fast_network_switch", "frequent_evictions"],
          suspected: true,
        },
        {
          code_id: 2,
          label: "乙组",
          max_devices: 3,
          distinct_ips: 2,
          distinct_nets: 1,
          min_gap_min: null,
          evictions: 0,
          reasons: [],
          suspected: false,
        },
      ],
    },
  };
}

export function adminAudit(): AdminAudit {
  return {
    now_ms: NOW,
    entries: [
      {
        id: 7,
        at_ms: NOW - MIN,
        action: "codes.extend",
        target: "code:1",
        detail: { days: 30, expires_ms: NOW + 27 * DAY, outcome: "ok" },
        ip: "127.0.0.1",
      },
      {
        id: 6,
        at_ms: NOW - 2 * MIN,
        action: "codes.revoke",
        target: "code:3",
        detail: { outcome: "started" },
        ip: "127.0.0.1",
      },
      {
        id: 5,
        at_ms: NOW - 3 * MIN,
        action: "codes.edit",
        target: "code:2",
        detail: { devices: 1, devices_before: 3, outcome: "ok" },
        ip: "cli",
      },
      {
        id: 4,
        at_ms: NOW - 4 * MIN,
        action: "codes.restore",
        target: "code:2",
        detail: { state: "active", outcome: "unchanged" },
        ip: "127.0.0.1",
      },
    ],
  };
}

function healthBlock(name: string, ageMin: number | null, cadenceS = 300): HealthBlock {
  const present = ageMin !== null;
  const ageMs = present ? ageMin * MIN : null;
  return {
    name,
    present,
    schema_version: `${name}/1.0.0`,
    generated_ms: ageMs === null ? null : NOW - ageMs,
    received_ms: ageMs === null ? null : NOW - ageMs + 1000,
    cadence_s: cadenceS,
    age_ms: ageMs,
    lag_ratio: ageMs === null ? null : ageMs / (cadenceS * 1000),
    content_hash: present ? "0123456789abcdef0123" : null,
    bytes: present ? 2048 : null,
  };
}

const GB = 1024 ** 3;

export function ops(): Ops {
  return {
    state: "running",
    round_ms: NOW - 10_000,
    channels: [
      { name: "telegram", failing: false },
      { name: "feishu", failing: false },
    ],
    heartbeat: "ok",
    open: [
      {
        key: "ops_block_stale:market",
        rule_id: "ops_block_stale",
        severity: "alert",
        title: "数据块停更：行情服务",
        lines: ["行情服务（market）：market、options，最久 12 分钟没有更新"],
        opened_ms: NOW - 9 * MIN,
        resolved_ms: null,
      },
    ],
    recent: [
      {
        key: "ops_login_bruteforce",
        rule_id: "ops_login_bruteforce",
        severity: "warn",
        title: "有人在试订阅码",
        lines: ["最近 10 分钟无效订阅码 42 次，来自 203.0.113.0/24（42 次）"],
        opened_ms: NOW - 5 * 60 * MIN,
        resolved_ms: NOW - 5 * 60 * MIN + 25 * MIN,
      },
    ],
    backup: {
      state: "present",
      finished_ms: NOW - 3 * 60 * MIN,
      ok: true,
      failures: 0,
      shrunk: [],
      last_ok_ms: NOW - 3 * 60 * MIN,
    },
    disks: [{ name: "数据目录", free_bytes: 40 * GB, total_bytes: 100 * GB }],
  };
}

export function health(): Health {
  return {
    now_ms: NOW,
    blocks: [
      healthBlock("core", 1),
      healthBlock("market", 9),
      healthBlock("options", 60),
      healthBlock("score", null),
    ],
    sources: [
      { block: "core", source: "binance", ok: true, last_ok_ms: NOW - MIN, latency_ms: 85, error: null },
      { block: "macro", source: "calendar", ok: false, last_ok_ms: null, latency_ms: null, error: "http_403" },
    ],
    sse: { streams: 4, max_streams: 200 },
    ingest: {
      window_min: 60,
      since_ms: NOW - 20 * MIN,
      accepted: [{ block: "core", count: 12 }],
      rejected: [{ status: 401, error: "bad_signature", count: 3 }],
    },
    requests: {
      window_min: 60,
      since_ms: NOW - 20 * MIN,
      rows: [
        { route: "/api/blocks/{name}", status: "2xx", count: 1200 },
        { route: "/api/blocks/{name}", status: "3xx", count: 34 },
        { route: "/api/stream", status: "2xx", count: 5 },
        { route: "/api/stream", status: "5xx", count: 2 },
        { route: "static", status: "2xx", count: 40 },
        { route: "unmatched", status: "4xx", count: 7 },
      ],
    },
    archive: {
      state: "ok",
      checked_ms: NOW,
      rows: 120,
      bytes: 5_242_880,
      blocks: [{ name: "core", rows: 120, oldest_ms: NOW - 30 * DAY, newest_ms: NOW - MIN }],
    },
    ops: ops(),
  };
}

export function versions(): Versions {
  return {
    now_ms: NOW,
    blocks: [
      {
        block: "score",
        versions: [
          {
            key: "schema_version",
            version: "score/1.0.0",
            first_seen_ms: NOW - 2 * DAY,
            last_seen_ms: NOW - MIN,
          },
        ],
      },
    ],
    scorer: {
      factor_set_version: "fs-2",
      live: {
        scorer_version: "baseline-1",
        config_hash: "aaaabbbbccccdddd",
        status: "baseline",
        first_seen_ms: NOW - 2 * DAY,
      },
      shadow: null,
    },
    history: [
      {
        block: "score",
        key: "live",
        version: "baseline-0@ffff",
        first_seen_ms: NOW - 9 * DAY,
        last_seen_ms: NOW - 2 * DAY,
      },
    ],
  };
}
