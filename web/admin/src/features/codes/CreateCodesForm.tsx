import { useState } from "react";
import type { SyntheticEvent } from "react";

import { Panel } from "../../../../src/components/Panel.tsx";
import { createCodes } from "../../api/client.ts";
import type { IssuedCode } from "../../api/schemas.ts";
import { Notice } from "../../components/Notice.tsx";
import { useAction } from "../../lib/useAction.ts";
import { INITIAL_VALUES, parseForm } from "./form.ts";
import type { CodeFormValues } from "./form.ts";

interface FieldSpec {
  readonly name: keyof CodeFormValues;
  readonly label: string;
  readonly numeric: boolean;
}

const FIELDS: readonly FieldSpec[] = [
  { name: "label", label: "标签", numeric: false },
  { name: "days", label: "有效天数", numeric: true },
  { name: "devices", label: "设备上限", numeric: true },
  { name: "count", label: "数量", numeric: true },
  { name: "note", label: "备注", numeric: false },
];

export interface CreateCodesFormProps {
  readonly onCreated: (codes: readonly IssuedCode[]) => void;
}

export function CreateCodesForm({ onCreated }: CreateCodesFormProps) {
  const [values, setValues] = useState(INITIAL_VALUES);
  const [problem, setProblem] = useState<string | null>(null);
  const { busy, notice, run } = useAction();

  const submit = (event: SyntheticEvent): void => {
    event.preventDefault();
    if (busy) return;
    const parsed = parseForm(values);
    setProblem(parsed.ok ? null : parsed.message);
    if (!parsed.ok) return;
    void run(async () => {
      const codes = await createCodes(parsed.input);
      onCreated(codes);
      setValues(INITIAL_VALUES);
      return `已生成 ${codes.length} 个订阅码`;
    });
  };

  return (
    <Panel title="发码">
      <form className="adminform" onSubmit={submit} noValidate>
        {FIELDS.map(({ name, label, numeric }) => (
          <label key={name} className={numeric ? "field" : "field field--grow"}>
            <span className="field__label">{label}</span>
            <input
              className={numeric ? "field__input field__input--num num" : "field__input"}
              name={name}
              inputMode={numeric ? "numeric" : "text"}
              autoComplete="off"
              value={values[name]}
              onChange={(event) => {
                setValues({ ...values, [name]: event.target.value });
              }}
            />
          </label>
        ))}
        <button type="submit" className="btn btn--primary" disabled={busy}>
          {busy ? "生成中…" : "生成订阅码"}
        </button>
      </form>
      <Notice notice={problem === null ? notice : { tone: "error", text: problem }} />
    </Panel>
  );
}
