import type { ReactNode } from "react";

export interface ExtLinkProps {
  readonly href: string;
  readonly children: ReactNode;
  readonly className?: string;
  readonly title?: string;
}

/** 只允许 https 外链，防止服务端数据里混入 javascript: 之类的地址。 */
function safeHref(href: string): string | undefined {
  try {
    return new URL(href).protocol === "https:" ? href : undefined;
  } catch {
    return undefined;
  }
}

/** 外链：新标签页打开，不带 opener 与 referrer。 */
export function ExtLink({ href, children, className, title }: ExtLinkProps) {
  return (
    <a
      className={className ? `ext ${className}` : "ext"}
      href={safeHref(href)}
      target="_blank"
      rel="noopener noreferrer"
      title={title}
    >
      {children}
    </a>
  );
}
