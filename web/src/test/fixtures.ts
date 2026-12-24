import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { PriceTickSchema, parseEnvelope } from "../contract/index.ts";
import type {
  BlockName,
  CoreEnvelope,
  EnvelopeByBlock,
  PriceTick,
  SqueezeEnvelope,
} from "../contract/index.ts";

/** vitest 的工作目录是 web/，仓库根在上一级。 */
const REPO_ROOT = resolve(process.cwd(), "..");

function readJson(relative: string): unknown {
  return JSON.parse(readFileSync(resolve(REPO_ROOT, relative), "utf8")) as unknown;
}

/** 原始夹具（未经 zod）。 */
export function rawFixture(block: BlockName): unknown {
  return readJson(`tests/fixtures/contract/${block}.envelope.json`);
}

/** 旧版本的原始夹具（`tests/fixtures/contract/legacy/`），用来验证向后兼容。 */
export function rawLegacyFixture(name: string): unknown {
  return readJson(`tests/fixtures/contract/legacy/${name}.envelope.json`);
}

/** 既有块的 P4 可用态原始夹具（`tests/fixtures/contract/p4/`）：疑似拐点可用、宏观已接入。 */
export function rawP4Fixture(block: "pivots" | "macro"): unknown {
  return readJson(`tests/fixtures/contract/p4/${block}.envelope.json`);
}

/** range 的另一份原始夹具（`tests/fixtures/contract/p6/`）：1H 新箱体已成立、上一次破位仍在跟踪。 */
export function rawP6Fixture(block: "range"): unknown {
  return readJson(`tests/fixtures/contract/p6/${block}.envelope.json`);
}

/** 契约包导出的 JSON Schema。 */
export function jsonSchema(block: BlockName): unknown {
  return readJson(`packages/contract/schema/${block}.envelope.schema.json`);
}

export function squeezeFixture(): SqueezeEnvelope {
  return parseEnvelope("squeeze", rawFixture("squeeze"));
}

export function coreFixture(): CoreEnvelope {
  return parseEnvelope("core", rawFixture("core"));
}

/** 任意块的夹具（已过 zod）。 */
export function blockFixture<N extends BlockName>(block: N): EnvelopeByBlock[N] {
  return parseEnvelope(block, rawFixture(block));
}

/** 既有块的 P4 可用态夹具（已过 zod）。 */
export function p4Fixture<N extends "pivots" | "macro">(block: N): EnvelopeByBlock[N] {
  return parseEnvelope(block, rawP4Fixture(block));
}

/** 同 `rawP6Fixture`，已过 zod。 */
export function p6Fixture<N extends "range">(block: N): EnvelopeByBlock[N] {
  return parseEnvelope(block, rawP6Fixture(block));
}

export function rawPriceTick(): unknown {
  return readJson("tests/fixtures/contract/price.tick.json");
}

export function priceTickSchemaJson(): unknown {
  return readJson("packages/contract/schema/price.tick.schema.json");
}

export function priceTickFixture(): PriceTick {
  return PriceTickSchema.parse(rawPriceTick());
}
