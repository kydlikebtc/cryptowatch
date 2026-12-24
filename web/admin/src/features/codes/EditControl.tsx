import { useState } from "react";
import type { SyntheticEvent } from "react";

import type { CodeEdit } from "../../api/client.ts";
import type { CodeRow } from "../../api/schemas.ts";
import { editValues, parseEdit } from "./form.ts";
import type { EditValues } from "./form.ts";

export interface EditControlProps {
  readonly row: CodeRow;
  readonly disabled: boolean;
  readonly onEdit: (edit: CodeEdit) => void;
}

interface EditFormProps extends EditControlProps {
  readonly onClose: () => void;
}

const FIELDS = [
  { key: "devices", name: "设备上限", inputMode: "numeric", style: "field__input--num num" },
  { key: "label", name: "标签", inputMode: "text", style: "" },
  { key: "note", name: "备注", inputMode: "text", style: "" },
] as const;

interface EditFieldsProps {
  readonly id: number;
  readonly values: EditValues;
  readonly onChange: (values: EditValues) => void;
}

function EditFields({ id, values, onChange }: EditFieldsProps) {
  return FIELDS.map(({ key, name, inputMode, style }) => (
    <label key={key} className="confirm">
      <span className="unit">{name}</span>
      <input
        className={`field__input field__input--mini ${style}`}
        aria-label={`${name} #${id}`}
        inputMode={inputMode}
        value={values[key]}
        onChange={(event) => {
          onChange({ ...values, [key]: event.target.value });
        }}
      />
    </label>
  ));
}

function EditForm({ row, disabled, onEdit, onClose }: EditFormProps) {
  const [values, setValues] = useState<EditValues>(() => editValues(row));
  const [problem, setProblem] = useState<string | null>(null);
  const submit = (event: SyntheticEvent): void => {
    event.preventDefault();
    const parsed = parseEdit(row, values);
    if (!parsed.ok) {
      setProblem(parsed.message);
      return;
    }
    onClose();
    onEdit(parsed.input);
  };
  return (
    <form className="confirm" onSubmit={submit} noValidate>
      <EditFields id={row.id} values={values} onChange={setValues} />
      <button
        type="submit"
        className="btn btn--mini btn--primary"
        aria-label={`确认修改 #${row.id}`}
        disabled={disabled}
      >
        确认修改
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

/** 「修改」按钮；点开后改设备上限、标签、备注，只提交改过的几项。 */
export function EditControl(props: EditControlProps) {
  const [open, setOpen] = useState(false);
  if (open) {
    return (
      <EditForm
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
      aria-label={`修改 #${props.row.id}`}
      disabled={props.disabled}
      onClick={() => {
        setOpen(true);
      }}
    >
      修改
    </button>
  );
}
