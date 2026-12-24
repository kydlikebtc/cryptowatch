import "../../../styles/index.css";

import cexPositions from "../../../../../tests/fixtures/contract/cex_positions.envelope.json";
import chainLadder from "../../../../../tests/fixtures/contract/chain_ladder.envelope.json";
import hlPositions from "../../../../../tests/fixtures/contract/hl_positions.envelope.json";
import ladder from "../../../../../tests/fixtures/contract/ladder.envelope.json";
import liqEst from "../../../../../tests/fixtures/contract/liq_est.envelope.json";
import range from "../../../../../tests/fixtures/contract/range.envelope.json";
import panorama from "../../../../../tests/fixtures/contract/panorama.envelope.json";
import { applyPrefs, loadPrefs } from "../../../lib/prefs.ts";
import { mountPerfPage } from "./mount.tsx";

/** 性能测量页的入口，只由 perf/vite.perf.config.ts 构建，不会进入正式产物。 */
const container = document.getElementById("root");
if (container === null) throw new Error("找不到 #root 挂载点");

applyPrefs(document.documentElement, loadPrefs(window.localStorage));

await mountPerfPage({
  container,
  storage: window.localStorage,
  raw: {
    panorama,
    hl_positions: hlPositions,
    liq_est: liqEst,
    cex_positions: cexPositions,
    ladder,
    chain_ladder: chainLadder,
    range,
  },
});
