import { z } from "zod";

import { LiqProfileIdSchema, PanoramaViewIdSchema } from "../../contract/index.ts";
import { createLogger } from "../../lib/logger.ts";
import type { PrefsStorage } from "../../lib/prefs.ts";
import { PANORAMA_CONFIG } from "./config.ts";
import { RANGE_BOX_MODES } from "./model/rangeBox.ts";

const log = createLogger("panorama.prefs");

/** 图层开关。热图四选一（可关），其余各自独立开关。 */
export const LAYER_KEYS = ["candles", "lines", "markers", "price", "entry", "liq", "pos", "lanes"] as const;
export type LayerKey = (typeof LAYER_KEYS)[number];

const Layers = z.object({
  candles: z.boolean().catch(true),
  lines: z.boolean().catch(true),
  markers: z.boolean().catch(true),
  price: z.boolean().catch(true),
  entry: z.boolean().catch(true),
  liq: z.boolean().catch(true),
  pos: z.boolean().catch(true),
  lanes: z.boolean().catch(true),
});

/** 逐字段容错：某一项不合法只回退那一项，不丢掉其余偏好。 */
const PanoramaPrefsSchema = z.object({
  viewId: PanoramaViewIdSchema.catch(PANORAMA_CONFIG.defaultViewId),
  heat: z.enum(["net", "quad", "hl", "big"]).nullable().catch("net"),
  layers: Layers.catch(Layers.parse({})),
  /** 关掉的梯度类别 id。 */
  offCats: z.array(z.string()).catch([]),
  /** 右侧斜纹条画哪一档清算估算参数。 */
  liqProfile: LiqProfileIdSchema.catch("major"),
  /** 动态箱体框画哪个周期。 */
  rangeBox: z.enum(RANGE_BOX_MODES).catch("off"),
});
export type PanoramaPrefs = Readonly<z.infer<typeof PanoramaPrefsSchema>>;

export const DEFAULT_PANORAMA_PREFS: PanoramaPrefs = PanoramaPrefsSchema.parse({});

export function loadPanoramaPrefs(storage: PrefsStorage): PanoramaPrefs {
  try {
    const raw = storage.getItem(PANORAMA_CONFIG.storageKey);
    if (raw === null) return DEFAULT_PANORAMA_PREFS;
    const parsed = PanoramaPrefsSchema.safeParse(JSON.parse(raw));
    if (parsed.success) return parsed.data;
    log.warn("prefs.invalid", { raw });
  } catch (error) {
    log.warn("prefs.load_failed", { error });
  }
  return DEFAULT_PANORAMA_PREFS;
}

export function savePanoramaPrefs(storage: PrefsStorage, prefs: PanoramaPrefs): void {
  try {
    storage.setItem(PANORAMA_CONFIG.storageKey, JSON.stringify(prefs));
  } catch (error) {
    log.warn("prefs.save_failed", { error });
  }
}

export function toggleLayer(prefs: PanoramaPrefs, key: LayerKey): PanoramaPrefs {
  return { ...prefs, layers: { ...prefs.layers, [key]: !prefs.layers[key] } };
}

export function toggleCategory(prefs: PanoramaPrefs, id: string): PanoramaPrefs {
  const offCats = prefs.offCats.includes(id) ? prefs.offCats.filter((cat) => cat !== id) : [...prefs.offCats, id];
  return { ...prefs, offCats };
}
