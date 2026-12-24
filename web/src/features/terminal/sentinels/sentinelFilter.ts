import { z } from "zod";

import { SentinelCatSchema } from "../../../contract/index.ts";
import type { SentinelCat } from "../../../contract/index.ts";
import { DIR_FILTERS } from "./sentinelModel.ts";

/** 哨兵卡的筛选：存在本地、刷新后还在。藏了东西一定要能说出来，并能一键放开。 */

/** 看哪个列表：最近的事件，或近 24 小时的重要事件。 */
export type FeedView = "recent" | "important";

export const FeedFilterSchema = z.object({
  view: z.enum(["recent", "important"]),
  /** 关掉的类别。 */
  offCats: z.array(SentinelCatSchema),
  dir: z.enum(["all", "up", "down", "none"]),
});
export type FeedFilter = Readonly<z.infer<typeof FeedFilterSchema>>;

export const FILTER_KEY = "cd.sentinels.v1";
export const DEFAULT_FILTER: FeedFilter = { view: "recent", offCats: [], dir: "all" };

export function toggleCat(filter: FeedFilter, cat: SentinelCat): FeedFilter {
  const off = filter.offCats.includes(cat);
  return { ...filter, offCats: off ? filter.offCats.filter((other) => other !== cat) : [...filter.offCats, cat] };
}

/** 类别与方向全部放开；看哪个列表不变。 */
export function clearHidden(filter: FeedFilter): FeedFilter {
  return { ...DEFAULT_FILTER, view: filter.view };
}

/** 现在藏了什么；什么都没藏为 null。 */
export function hiddenText({ offCats, dir }: FeedFilter): string | null {
  const parts = [
    ...(offCats.length === 0 ? [] : [`已隐藏 ${offCats.length} 类`]),
    ...(dir === "all" ? [] : [`只看${DIR_FILTERS.find((option) => option.id === dir)?.label ?? dir}`]),
  ];
  return parts.length === 0 ? null : parts.join("，");
}
