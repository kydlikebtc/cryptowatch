import { defineConfig } from "eslint/config";
import globals from "globals";

import shared from "../eslint.config.js";

// 规则与主站完全一致；放在这里是为了让 `src/**` 这类匹配以 web/admin/ 为基准生效。
export default defineConfig([
  ...shared,
  { files: ["*.config.ts", "e2e/**/*.ts"], languageOptions: { globals: globals.node } },
]);
