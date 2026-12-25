import { describe, expect, it } from "vitest";
import { z } from "zod";

import { jsonSchema, priceTickSchemaJson, rawFixture, rawPriceTick } from "../test/fixtures.ts";
import {
  ContractError,
  ENVELOPE_SCHEMAS,
  PriceTickSchema,
  TERMINAL_BLOCK_NAMES,
  SchemaVersionError,
  CoreEnvelopeSchema,
  SqueezeEnvelopeSchema,
  parseEnvelope,
} from "./index.ts";

type Json = Record<string, unknown>;

function clone<T>(value: T): T {
  return structuredClone(value);
}

describe("夹具校验", () => {
  it("squeeze 夹具通过 zod 校验且内容不丢失", () => {
    const raw = rawFixture("squeeze");
    const parsed = SqueezeEnvelopeSchema.parse(raw);
    expect(parsed).toEqual(raw);
    expect(parsed.payload.candidates).toHaveLength(16);
    expect(parsed.payload.dual).toHaveLength(5);
    expect(parsed.payload.signals).toHaveLength(16);
    expect(parsed.payload.stage_stats).toHaveLength(5);
  });

  it("core 夹具通过 zod 校验", () => {
    const raw = rawFixture("core");
    expect(CoreEnvelopeSchema.parse(raw)).toEqual(raw);
  });

  it("parseEnvelope 按块名分派并在失败时抛 ContractError", () => {
    expect(parseEnvelope("core", rawFixture("core")).block).toBe("core");
    expect(() => parseEnvelope("squeeze", rawFixture("core"))).toThrow(ContractError);
    expect(() => parseEnvelope("core", null)).toThrow(ContractError);
  });

  it("ContractError 带上出错路径，便于排查", () => {
    const raw = clone(rawFixture("core")) as { payload: { data_health: Json[] } };
    raw.payload.data_health[0]!["ok"] = "yes";
    try {
      parseEnvelope("core", raw);
      expect.unreachable();
    } catch (error) {
      expect(error).toBeInstanceOf(ContractError);
      const err = error as ContractError;
      expect(err.block).toBe("core");
      expect(err.issues.join("\n")).toContain("payload.data_health.0.ok");
    }
  });
});

describe("严格性", () => {
  it("容忍服务端新增的字段（同一主版本内加字段不该让旧页面整块报错），并把它们丢掉", () => {
    const raw = clone(rawFixture("squeeze")) as Json & { payload: Json & { candidates: Json[] } };
    raw["surprise"] = 1;
    raw.payload["surprise"] = { nested: true };
    raw.payload.candidates[0]!["surprise"] = 1;
    const parsed = parseEnvelope("squeeze", raw);
    expect(parsed).toEqual(rawFixture("squeeze"));
  });

  it("主版本不在支持列表里：抛 SchemaVersionError，说明服务端与页面各是什么版本", () => {
    const raw = { ...(clone(rawFixture("squeeze")) as Json), schema_version: "squeeze-2.0" };
    try {
      parseEnvelope("squeeze", raw);
      expect.unreachable();
    } catch (error) {
      expect(error).toBeInstanceOf(SchemaVersionError);
      expect(error).toBeInstanceOf(ContractError);
      const err = error as SchemaVersionError;
      expect(err.received).toBe("squeeze-2.0");
      expect(err.supportedMajors).toEqual([1]);
    }
  });

  it("同一主版本的次版本升级照常解析", () => {
    const raw = { ...(clone(rawFixture("core")) as Json), schema_version: "core-1.7" };
    expect(parseEnvelope("core", raw).schema_version).toBe("core-1.7");
  });

  it("schema_version 格式认不出来或块名前缀不对：同样按版本不兼容处理", () => {
    for (const version of ["v1", "core-1.0", "squeeze-1", ""]) {
      const raw = { ...(clone(rawFixture("squeeze")) as Json), schema_version: version };
      expect(() => parseEnvelope("squeeze", raw), version).toThrow(ContractError);
    }
    const raw = { ...(clone(rawFixture("squeeze")) as Json), schema_version: "weird" };
    expect(() => parseEnvelope("squeeze", raw)).toThrow(SchemaVersionError);
  });

  it("可空字段的键必须存在", () => {
    const raw = clone(rawFixture("squeeze")) as { payload: { candidates: Json[] } };
    delete raw.payload.candidates[0]!["oi_m"];
    expect(SqueezeEnvelopeSchema.safeParse(raw).success).toBe(false);
  });

  it("拒绝未知阶段、非整数分数与越界分数", () => {
    for (const [key, value] of [
      ["stage_code", "MOON"],
      ["squeeze_score", 55.5],
      ["squeeze_score", 101],
      ["exchange", "bybit"],
    ] as const) {
      const raw = clone(rawFixture("squeeze")) as { payload: { candidates: Json[] } };
      raw.payload.candidates[0]![key] = value;
      expect(SqueezeEnvelopeSchema.safeParse(raw).success, `${key}=${value}`).toBe(false);
    }
  });

  it("content_hash 必须是 64 位十六进制", () => {
    const raw = clone(rawFixture("core")) as Json;
    raw["content_hash"] = "abc";
    expect(CoreEnvelopeSchema.safeParse(raw).success).toBe(false);
  });

  it("待回填的 outcome 为 null，四个窗口键必须齐全", () => {
    const raw = clone(rawFixture("squeeze")) as { payload: { signals: { outcomes: Json }[] } };
    delete raw.payload.signals[0]!.outcomes["72h"];
    expect(SqueezeEnvelopeSchema.safeParse(raw).success).toBe(false);
  });
});

/* ---------- 防漂移：zod 的键集合必须与 JSON Schema 一致 ---------- */

interface Visit {
  readonly path: string;
  readonly zodKeys: readonly string[];
  readonly schemaKeys: readonly string[];
  readonly required: readonly string[];
}

function resolve(root: Json, node: Json): { node: Json; nullable: boolean } {
  if (typeof node["$ref"] === "string") {
    const name = node["$ref"].replace("#/$defs/", "");
    const defs = root["$defs"] as Record<string, Json>;
    return resolve(root, defs[name]!);
  }
  if (Array.isArray(node["anyOf"])) {
    const variants = node["anyOf"] as Json[];
    const rest = variants.filter((v) => v["type"] !== "null");
    expect(rest).toHaveLength(1);
    return { node: resolve(root, rest[0]!).node, nullable: rest.length !== variants.length };
  }
  return { node, nullable: false };
}

function walk(root: Json, schemaNode: Json, zodNode: z.ZodType, path: string, out: Visit[]): void {
  const resolved = resolve(root, schemaNode);
  let zodInner = zodNode;
  // 带默认值的键（小版本升级为兼容旧 payload 加的）：JSON Schema 里仍是必填，剥掉默认值再比。
  if (zodInner instanceof z.ZodDefault) zodInner = zodInner.unwrap() as z.ZodType;
  const zodNullable = zodInner instanceof z.ZodNullable;
  if (zodInner instanceof z.ZodNullable) zodInner = zodInner.unwrap() as z.ZodType;
  expect(zodNullable, `${path} 的可空性`).toBe(resolved.nullable);
  expect(zodInner instanceof z.ZodOptional, `${path} 不应是 optional`).toBe(false);

  const node = resolved.node;
  if (node["type"] === "array" && Array.isArray(node["prefixItems"])) {
    // 定长元组（如梯度图的 [键, 值]）：只核对长度，元素都是标量。
    expect(zodInner, `${path} 应为元组`).toBeInstanceOf(z.ZodTuple);
    const items = (zodInner as z.ZodTuple).def.items;
    expect(items, `${path} 的元组长度`).toHaveLength(node["prefixItems"].length);
    return;
  }
  if (node["type"] === "array") {
    expect(zodInner, `${path} 应为数组`).toBeInstanceOf(z.ZodArray);
    const element = (zodInner as z.ZodArray<z.ZodType>).element;
    walk(root, node["items"] as Json, element, `${path}[]`, out);
    return;
  }
  if (node["type"] === "object") {
    expect(zodInner, `${path} 应为对象`).toBeInstanceOf(z.ZodObject);
    expect(node["additionalProperties"], `${path} 应禁止多余字段`).toBe(false);
    const shape = (zodInner as z.ZodObject).shape as Record<string, z.ZodType>;
    const props = node["properties"] as Record<string, Json>;
    out.push({
      path,
      zodKeys: Object.keys(shape).sort(),
      schemaKeys: Object.keys(props).sort(),
      required: [...(node["required"] as string[])].sort(),
    });
    for (const key of Object.keys(props)) {
      if (shape[key]) walk(root, props[key]!, shape[key], `${path}.${key}`, out);
    }
    return;
  }
  expect(zodInner instanceof z.ZodObject || zodInner instanceof z.ZodArray, `${path} 应为标量`).toBe(
    false,
  );
}

describe.each([
  ["squeeze", SqueezeEnvelopeSchema, 33],
  ["core", CoreEnvelopeSchema, 3],
  ["market", ENVELOPE_SCHEMAS.market, 5],
  ["derivatives", ENVELOPE_SCHEMAS.derivatives, 12],
  ["structure", ENVELOPE_SCHEMAS.structure, 7],
  ["options", ENVELOPE_SCHEMAS.options, 5],
  ["ladder", ENVELOPE_SCHEMAS.ladder, 5],
  ["macro", ENVELOPE_SCHEMAS.macro, 4],
  ["range", ENVELOPE_SCHEMAS.range, 17],
  ["pivots", ENVELOPE_SCHEMAS.pivots, 10],
  ["sentinels", ENVELOPE_SCHEMAS.sentinels, 5],
  ["hl_positions", ENVELOPE_SCHEMAS.hl_positions, 13],
  ["cex_positions", ENVELOPE_SCHEMAS.cex_positions, 9],
  ["liq_est", ENVELOPE_SCHEMAS.liq_est, 9],
  ["panorama", ENVELOPE_SCHEMAS.panorama, 8],
  ["chain_ladder", ENVELOPE_SCHEMAS.chain_ladder, 5],
  ["chain_sentinels", ENVELOPE_SCHEMAS.chain_sentinels, 5],
  ["score", ENVELOPE_SCHEMAS.score, 14],
  ["sentinel_stats", ENVELOPE_SCHEMAS.sentinel_stats, 5],
  ["chain_sentinel_stats", ENVELOPE_SCHEMAS.chain_sentinel_stats, 5],
] as const)("%s 的键集合与 JSON Schema 一致", (block, zodSchema, minObjects) => {
  const root = jsonSchema(block) as Json;
  const visits: Visit[] = [];
  walk(root, root, zodSchema, "$", visits);

  it("确实遍历到了足够多的对象节点", () => {
    expect(visits.length).toBeGreaterThanOrEqual(minObjects);
  });

  it.each(visits.map((v) => [v.path, v] as const))("%s", (_path, visit) => {
    expect(visit.zodKeys).toEqual(visit.schemaKeys);
    // 契约规定所有键必填（可空字段也要带键）。
    expect(visit.required).toEqual(visit.schemaKeys);
  });
});

describe("终端各块与实时价", () => {
  it.each(TERMINAL_BLOCK_NAMES)("%s 夹具通过 zod 校验且内容不丢失", (block) => {
    const raw = rawFixture(block);
    expect(parseEnvelope(block, raw)).toEqual(raw);
  });

  it("关键内容与夹具一致", () => {
    expect(parseEnvelope("derivatives", rawFixture("derivatives")).payload.funding.map((r) => r.venue)).toEqual([
      "binance",
      "bybit",
      "okx",
      "hyperliquid",
    ]);
    expect(parseEnvelope("ladder", rawFixture("ladder")).payload.upcoming).toHaveLength(59);
    expect(parseEnvelope("ladder", rawFixture("ladder")).payload.past).toHaveLength(10);
    expect(parseEnvelope("options", rawFixture("options")).payload.gex_profile).toHaveLength(15);
    expect(parseEnvelope("macro", rawFixture("macro")).payload.items).toHaveLength(7);
  });

  it("可空字段的键必须存在；枚举与元组长度受约束", () => {
    const market = clone(rawFixture("market")) as { payload: Json };
    delete market.payload["atr_1h"];
    expect(ENVELOPE_SCHEMAS.market.safeParse(market).success).toBe(false);

    const deriv = clone(rawFixture("derivatives")) as { payload: { funding: Json[] } };
    deriv.payload.funding[0]!["tone"] = "moon";
    expect(ENVELOPE_SCHEMAS.derivatives.safeParse(deriv).success).toBe(false);

    const ladder = clone(rawFixture("ladder")) as { payload: { upcoming: Json[] } };
    ladder.payload.upcoming[0]!["kv"] = [["只有键"]];
    expect(ENVELOPE_SCHEMAS.ladder.safeParse(ladder).success).toBe(false);

    const structure = clone(rawFixture("structure")) as { payload: { vp: { day: Json } } };
    structure.payload.vp.day["cur"] = null;
    expect(ENVELOPE_SCHEMAS.structure.safeParse(structure).success).toBe(true);
  });

  it("新块同样做版本检查", () => {
    const raw = { ...(clone(rawFixture("ladder")) as Json), schema_version: "ladder-2.0" };
    expect(() => parseEnvelope("ladder", raw)).toThrow(SchemaVersionError);
  });

  it("实时价夹具通过校验，键集合与 JSON Schema 一致", () => {
    const raw = rawPriceTick();
    expect(PriceTickSchema.parse(raw)).toEqual(raw);
    const schema = priceTickSchemaJson() as { properties: Json; required: string[] };
    expect(Object.keys(PriceTickSchema.shape).sort()).toEqual(Object.keys(schema.properties).sort());
    expect([...schema.required].sort()).toEqual(Object.keys(schema.properties).sort());
  });

  it("实时价拒绝非正价格与小写代号", () => {
    expect(PriceTickSchema.safeParse({ symbol: "BTC", price: 0, ts_ms: 1 }).success).toBe(false);
    expect(PriceTickSchema.safeParse({ symbol: "btc", price: 1, ts_ms: 1 }).success).toBe(false);
  });
});
