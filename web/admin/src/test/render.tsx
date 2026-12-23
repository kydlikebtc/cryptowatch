import { render } from "@testing-library/react";
import type { RenderResult } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { UserEvent } from "@testing-library/user-event";
import { MemoryRouter } from "react-router";

import { AdminApp } from "../app/AdminApp.tsx";

/** 渲染整个后台（含登录闸门）；path 相对 /admin。 */
export function renderAdmin(path = "/codes"): RenderResult & { user: UserEvent } {
  const user = userEvent.setup();
  const view = render(
    <MemoryRouter initialEntries={[path]}>
      <AdminApp />
    </MemoryRouter>,
  );
  return { ...view, user };
}
