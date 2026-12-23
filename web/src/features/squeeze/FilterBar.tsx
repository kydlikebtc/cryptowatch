import { StageBadge } from "../../components/badges.tsx";
import { exchangeName } from "../../components/exchange.ts";
import { APP_CONFIG } from "../../config.ts";
import { EXCHANGES } from "../../contract/index.ts";
import type { StageMeta } from "../../contract/index.ts";
import { toggleStage } from "./filters.ts";
import type { CandidateFilter } from "./filters.ts";

export interface FilterBarProps {
  readonly filter: CandidateFilter;
  readonly onChange: (filter: CandidateFilter) => void;
  /** 阶段元数据（来自 rules.stages），决定可选阶段与标签。 */
  readonly stages: readonly StageMeta[];
  readonly scoreCap: number;
}

const EXCHANGE_OPTIONS = [
  { value: "all", label: "全部" },
  ...EXCHANGES.map((exchange) => ({ value: exchange, label: exchangeName(exchange) })),
] as const;

function clampScore(raw: string, cap: number): number {
  const value = Number.parseInt(raw, 10);
  if (Number.isNaN(value)) return 0;
  return Math.min(cap, Math.max(0, value));
}

function ExchangeFilter({ filter, onChange }: Pick<FilterBarProps, "filter" | "onChange">) {
  return (
    <fieldset className="seg">
      <legend className="sr-only">交易所</legend>
      {EXCHANGE_OPTIONS.map((option) => (
        <label key={option.value} className="seg__item">
          <input
            type="radio"
            name="exchange"
            className="sr-only"
            checked={filter.exchange === option.value}
            onChange={() => {
              onChange({ ...filter, exchange: option.value });
            }}
          />
          <span className="seg__face">{option.label}</span>
        </label>
      ))}
    </fieldset>
  );
}

function StageFilter({ filter, onChange, stages }: Omit<FilterBarProps, "scoreCap">) {
  return (
    <fieldset className="stagepick">
      <legend className="sr-only">阶段</legend>
      {stages.map((stage) => (
        <label key={stage.code} className="stagepick__item" title={stage.description}>
          <input
            type="checkbox"
            className="sr-only"
            checked={filter.stages.includes(stage.code)}
            onChange={() => {
              onChange(toggleStage(filter, stage.code));
            }}
          />
          <StageBadge code={stage.code} label={stage.label} />
        </label>
      ))}
    </fieldset>
  );
}

/** 筛选总榜的筛选条：交易所、阶段、无现货、最低分、代码搜索。 */
export function FilterBar({ filter, onChange, stages, scoreCap }: FilterBarProps) {
  return (
    <form
      className="filters"
      onSubmit={(event) => {
        event.preventDefault();
      }}
    >
      <ExchangeFilter filter={filter} onChange={onChange} />
      <StageFilter filter={filter} onChange={onChange} stages={stages} />
      <label className="check">
        <input
          type="checkbox"
          checked={filter.noSpotOnly}
          onChange={(event) => {
            onChange({ ...filter, noSpotOnly: event.target.checked });
          }}
        />
        仅无现货
      </label>
      <label className="field">
        <span className="field__label">最低分</span>
        <input
          type="number"
          className="field__input field__input--num num"
          min={0}
          max={scoreCap}
          step={APP_CONFIG.squeeze.minScoreStep}
          value={filter.minScore}
          onChange={(event) => {
            onChange({ ...filter, minScore: clampScore(event.target.value, scoreCap) });
          }}
        />
      </label>
      <label className="field field--grow">
        <span className="sr-only">搜索代码</span>
        <input
          type="search"
          className="field__input"
          placeholder="搜索代码，如 BTC"
          value={filter.query}
          onChange={(event) => {
            onChange({ ...filter, query: event.target.value });
          }}
        />
      </label>
    </form>
  );
}
