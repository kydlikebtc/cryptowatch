/** 画布用的颜色：直接读当前主题的设计令牌，不在这里另定色值。 */

export interface Palette {
  readonly up: string;
  readonly down: string;
  readonly text: string;
  readonly text3: string;
  readonly line: string;
  readonly surface: string;
  readonly info: string;
}

const TOKENS: Readonly<Record<keyof Palette, string>> = {
  up: "--up",
  down: "--down",
  text: "--text",
  text3: "--text-3",
  line: "--line-strong",
  surface: "--bg-raise",
  info: "--info",
};

/** 样式表还没加载（或测试环境没有样式）时的兜底，保证画得出来。 */
const FALLBACK = "#888888";

export function readPalette(style: Pick<CSSStyleDeclaration, "getPropertyValue">): Palette {
  const read = (key: keyof Palette): string => {
    const value = style.getPropertyValue(TOKENS[key]).trim();
    return value === "" ? FALLBACK : value;
  };
  return {
    up: read("up"),
    down: read("down"),
    text: read("text"),
    text3: read("text3"),
    line: read("line"),
    surface: read("surface"),
    info: read("info"),
  };
}
