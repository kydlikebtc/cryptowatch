import { useMemo } from "react";

import type { FactorRules, SqueezeCandidate } from "../../contract/index.ts";
import { describeHits } from "./ruleText.ts";

export interface HitFilterProps {
  /** 选中的触发代码；null 表示不限。 */
  readonly value: string | null;
  readonly onChange: (value: string | null) => void;
  readonly factors: FactorRules;
  readonly candidates: readonly SqueezeCandidate[];
  /** 这份数据带没带命中条件（旧快照没有）。 */
  readonly known: boolean;
}

interface OptionGroup {
  readonly label: string;
  readonly hits: readonly { readonly code: string; readonly text: string }[];
}

/** 页面认识的条件，加上数据里出现过、或正被选中的陌生代码：后者原样列出，选中了也看得见、取消得掉。 */
function optionGroups(
  factors: FactorRules,
  candidates: readonly SqueezeCandidate[],
  value: string | null,
): readonly OptionGroup[] {
  const groups = describeHits(factors);
  const familiar = new Set<string>(groups.flatMap((group) => group.hits.map((hit) => hit.code)));
  const present = candidates.flatMap((c) => c.trigger_hits.map((hit) => hit.code));
  const strange = [...new Set(value === null ? present : [...present, value])].filter((code) => !familiar.has(code));
  if (strange.length === 0) return groups;
  return [...groups, { label: "其它", hits: strange.map((code) => ({ code, text: code })) }];
}

/** 按命中条件筛选：只看命中了某一项的标的。选项与门槛都来自规则。 */
export function HitFilter({ value, onChange, factors, candidates, known }: HitFilterProps) {
  const groups = useMemo(() => optionGroups(factors, candidates, value), [factors, candidates, value]);
  return (
    <label className="field">
      <span className="field__label">命中条件</span>
      <select
        className="field__input"
        value={known ? (value ?? "") : ""}
        disabled={!known}
        onChange={(event) => {
          onChange(event.target.value === "" ? null : event.target.value);
        }}
      >
        <option value="">{known ? "不限" : "旧快照没有这一项"}</option>
        {groups.map((group) => (
          <optgroup key={group.label} label={group.label}>
            {group.hits.map((hit) => (
              <option key={hit.code} value={hit.code}>
                {hit.text}
              </option>
            ))}
          </optgroup>
        ))}
      </select>
    </label>
  );
}
