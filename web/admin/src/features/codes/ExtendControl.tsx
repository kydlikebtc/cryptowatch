import { useState } from "react";
import type { SyntheticEvent } from "react";

import { ADMIN_CONFIG } from "../../config.ts";
import { intField } from "../../lib/intField.ts";

const DaysSchema = intField("延期天数", ADMIN_CONFIG.codeForm.max.days);

export interface ExtendControlProps {
  readonly codeId: number;
  readonly disabled: boolean;
  readonly onExtend: (days: number) => void;
}

interface ExtendFormProps extends ExtendControlProps {
  readonly onClose: () => void;
}

function ExtendForm({ codeId, disabled, onExtend, onClose }: ExtendFormProps) {
  const [days, setDays] = useState(String(ADMIN_CONFIG.extendDefaultDays));
  const [problem, setProblem] = useState<string | null>(null);
  const submit = (event: SyntheticEvent): void => {
    event.preventDefault();
    const parsed = DaysSchema.safeParse(days);
    if (!parsed.success) {
      setProblem(parsed.error.issues[0]?.message ?? "填写有误");
      return;
    }
    onClose();
    onExtend(parsed.data);
  };
  return (
    <form className="confirm" onSubmit={submit} noValidate>
      <input
        className="field__input field__input--num field__input--mini num"
        aria-label="延期天数"
        inputMode="numeric"
        value={days}
        onChange={(event) => {
          setDays(event.target.value);
        }}
      />
      <span className="unit">天</span>
      <button
        type="submit"
        className="btn btn--mini btn--primary"
        aria-label={`确认延期 #${codeId}`}
        disabled={disabled}
      >
        确认延期
      </button>
      <button type="button" className="btn btn--mini btn--ghost" onClick={onClose}>
        取消
      </button>
      {problem === null ? null : (
        <span className="notice--error" role="alert">
          {problem}
        </span>
      )}
    </form>
  );
}

/** 「延期」按钮；点开后填天数再确认。 */
export function ExtendControl(props: ExtendControlProps) {
  const [open, setOpen] = useState(false);
  if (open) {
    return (
      <ExtendForm
        {...props}
        onClose={() => {
          setOpen(false);
        }}
      />
    );
  }
  return (
    <button
      type="button"
      className="btn btn--mini"
      aria-label={`延期 #${props.codeId}`}
      disabled={props.disabled}
      onClick={() => {
        setOpen(true);
      }}
    >
      延期
    </button>
  );
}
