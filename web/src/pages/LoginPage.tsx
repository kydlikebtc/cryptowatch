import { useId, useState } from "react";
import type { SyntheticEvent } from "react";

import { useSession } from "../app/sessionContext.ts";
import { APP_CONFIG } from "../config.ts";
import { LOGIN_MESSAGES } from "../data/auth.ts";
import type { LoginFailure } from "../data/auth.ts";

const NOTICE_TEXT = {
  expired: "会话已失效（可能已在其它设备登录或订阅到期），请重新登录。",
  signed_out: "已退出登录。",
} as const;

interface CodeInputProps {
  readonly id: string;
  readonly value: string;
  readonly invalid: boolean;
  readonly onChange: (value: string) => void;
}

/** 订阅码输入框：默认遮挡，可切换显示；用 password 类型便于密码管理器保存。 */
function CodeInput({ id, value, invalid, onChange }: CodeInputProps) {
  const [reveal, setReveal] = useState(false);
  return (
    <div className="login__inputrow">
      <input
        id={id}
        className="field__input login__input num"
        type={reveal ? "text" : "password"}
        name="code"
        autoComplete="current-password"
        autoCapitalize="characters"
        spellCheck={false}
        placeholder="XXXX-XXXX-XXXX"
        value={value}
        aria-invalid={invalid}
        onChange={(event) => {
          onChange(event.target.value);
        }}
      />
      <button
        type="button"
        className="btn btn--ghost"
        aria-pressed={reveal}
        onClick={() => {
          setReveal((v) => !v);
        }}
      >
        {reveal ? "隐藏" : "显示"}
      </button>
    </div>
  );
}

interface LoginFormProps {
  readonly initialError: LoginFailure | null;
  readonly onLogin: (code: string) => Promise<{ ok: true } | { ok: false; reason: LoginFailure }>;
}

function LoginForm({ initialError, onLogin }: LoginFormProps) {
  const inputId = useId();
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<LoginFailure | null>(initialError);

  const submit = (event: SyntheticEvent): void => {
    event.preventDefault();
    if (busy || code.trim() === "") return;
    setBusy(true);
    setFailure(null);
    void onLogin(code).then((result) => {
      // 成功后本页会被路由替换掉，这里只处理失败。
      if (!result.ok) {
        setFailure(result.reason);
        setBusy(false);
      }
    });
  };

  return (
    <form className="login__form" onSubmit={submit} noValidate>
      <label className="login__label" htmlFor={inputId}>
        订阅码
      </label>
      <CodeInput id={inputId} value={code} invalid={failure !== null} onChange={setCode} />
      {failure ? (
        <p className="login__error" role="alert">
          {LOGIN_MESSAGES[failure]}
        </p>
      ) : null}
      <button type="submit" className="btn btn--primary login__submit" disabled={busy || code.trim() === ""}>
        {busy ? "登录中…" : "登录"}
      </button>
    </form>
  );
}

/** 登录页：输入订阅码。带码链接的自动登录由 SessionProvider 处理。 */
export function LoginPage() {
  const { state, login } = useSession();
  const notice = state.status === "anon" ? state.notice : null;
  const loginError = state.status === "anon" ? state.loginError : null;
  return (
    <main className="login">
      <section className="login__card">
        <p className="login__brand">{APP_CONFIG.productName}</p>
        <h1 className="login__title">订阅登录</h1>
        <p className="login__lead">{APP_CONFIG.productTagline}</p>
        {notice ? (
          <p className="login__notice" role="status">
            {NOTICE_TEXT[notice]}
          </p>
        ) : null}
        <LoginForm initialError={loginError} onLogin={login} />
        <ul className="login__tips">
          <li>登录状态保存在本浏览器，关闭页面后无需重新输入。</li>
          <li>每个订阅码有设备数量上限，超出时较早的设备会被下线。</li>
          <li>请勿在公共电脑上登录，也不要把带码链接转发给他人。</li>
        </ul>
      </section>
    </main>
  );
}
