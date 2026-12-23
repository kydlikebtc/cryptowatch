import { useState } from "react";

export interface ConfirmButtonProps {
  /** 动作名，如「吊销」；确认按钮自动加「确认」二字。 */
  readonly action: string;
  /** 作用对象，如「#3」；只进按钮的可访问名称，便于在一列按钮里分清。 */
  readonly subject?: string;
  readonly label?: string;
  readonly disabled?: boolean;
  readonly onConfirm: () => void;
}

/** 不可撤销的操作要点两次：第一次只展开「确认 / 取消」。 */
export function ConfirmButton({ action, subject, label, disabled = false, onConfirm }: ConfirmButtonProps) {
  const [asking, setAsking] = useState(false);
  const suffix = subject ? ` ${subject}` : "";
  if (!asking) {
    return (
      <button
        type="button"
        className="btn btn--mini"
        aria-label={`${label ?? action}${suffix}`}
        disabled={disabled}
        onClick={() => {
          setAsking(true);
        }}
      >
        {label ?? action}
      </button>
    );
  }
  return (
    <span className="confirm">
      <button
        type="button"
        className="btn btn--mini btn--danger"
        aria-label={`确认${action}${suffix}`}
        disabled={disabled}
        onClick={() => {
          setAsking(false);
          onConfirm();
        }}
      >
        确认{action}
      </button>
      <button
        type="button"
        className="btn btn--mini btn--ghost"
        onClick={() => {
          setAsking(false);
        }}
      >
        取消
      </button>
    </span>
  );
}
