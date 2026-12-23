import { useId, useState } from "react";
import type { SyntheticEvent } from "react";

import { login } from "../api/client.ts";
import { ADMIN_CONFIG } from "../config.ts";
import { useAction } from "../lib/useAction.ts";

export interface LoginPageProps {
  readonly notice: string | null;
  readonly onSignedIn: () => void;
}

function LoginForm({ onSignedIn }: Pick<LoginPageProps, "onSignedIn">) {
  const inputId = useId();
  const [token, setToken] = useState("");
  const { busy, notice, run } = useAction();
  const failed = notice?.tone === "error";
  const blocked = busy || token.trim() === "";

  const submit = (event: SyntheticEvent): void => {
    event.preventDefault();
    if (blocked) return;
    void run(async () => {
      await login(token);
      return "";
    }).then((ok) => {
      if (ok) onSignedIn();
    });
  };

  return (
    <form className="login__form" onSubmit={submit} noValidate>
      <label className="login__label" htmlFor={inputId}>
        管理口令
      </label>
      <div className="login__inputrow">
        <input
          id={inputId}
          className="field__input login__input num"
          type="password"
          name="admin-token"
          autoComplete="current-password"
          spellCheck={false}
          value={token}
          aria-invalid={failed}
          onChange={(event) => {
            setToken(event.target.value);
          }}
        />
      </div>
      {failed ? (
        <p className="login__error" role="alert">
          {notice.text}
        </p>
      ) : null}
      <button type="submit" className="btn btn--primary login__submit" disabled={blocked}>
        {busy ? "登录中…" : "登录"}
      </button>
    </form>
  );
}

export function LoginPage({ notice, onSignedIn }: LoginPageProps) {
  return (
    <div className="app">
      <main className="login">
        <section className="login__card">
          <h1 className="login__title">{ADMIN_CONFIG.title}</h1>
          {notice ? (
            <p className="login__notice" role="status">
              {notice}
            </p>
          ) : null}
          <LoginForm onSignedIn={onSignedIn} />
          <ul className="login__tips">
            <li>口令是部署时设置的管理口令，不是订阅码。</li>
            <li>服务重启后需要重新登录。</li>
          </ul>
        </section>
      </main>
    </div>
  );
}
