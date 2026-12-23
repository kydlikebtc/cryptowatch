import { vi } from "vitest";

export interface FakeResponseInit {
  readonly status?: number;
  readonly headers?: Record<string, string>;
}

/** 构造一个 JSON 响应；body 传 undefined 表示空响应体。 */
export function jsonResponse(body: unknown, init: FakeResponseInit = {}): Response {
  const status = init.status ?? 200;
  const hasBody = body !== undefined && status !== 204 && status !== 304;
  return new Response(hasBody ? JSON.stringify(body) : null, {
    status,
    headers: { "Content-Type": "application/json", ...init.headers },
  });
}

export type FetchMock = ReturnType<typeof vi.fn<typeof fetch>>;

/** 按顺序返回给定响应（或抛出给定错误）的假 fetch。 */
export function queuedFetch(...responses: (Response | Error)[]): FetchMock {
  const mock = vi.fn<typeof fetch>();
  for (const item of responses) {
    if (item instanceof Error) mock.mockRejectedValueOnce(item);
    else mock.mockResolvedValueOnce(item);
  }
  return mock;
}

export function headerOf(mock: FetchMock, call: number, name: string): string | null {
  const init = mock.mock.calls[call]?.[1];
  return new Headers(init?.headers).get(name);
}
