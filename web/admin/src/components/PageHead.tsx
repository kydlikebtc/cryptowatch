export interface PageHeadProps {
  readonly title: string;
  readonly sub: string;
}

export function PageHead({ title, sub }: PageHeadProps) {
  return (
    <header className="pagehead">
      <div>
        <h1 className="pagehead__title">{title}</h1>
        <p className="pagehead__sub">{sub}</p>
      </div>
    </header>
  );
}
