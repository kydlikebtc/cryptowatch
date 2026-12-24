import { IsolatedCards } from "../../components/IsolatedCards.tsx";
import { APP_CONFIG } from "../../config.ts";
import { ChainSection } from "../chain/index.ts";
import { PanoramaCard } from "../panorama/index.ts";
import { ReplayEntry } from "../replay/ReplayEntry.tsx";
import { BasisCard } from "./BasisCard.tsx";
import { FundingCard } from "./FundingCard.tsx";
import { KpiBar } from "./KpiBar.tsx";
import { LadderCard } from "./ladder/LadderCard.tsx";
import { MacroCard } from "./MacroCard.tsx";
import { OiCard } from "./OiCard.tsx";
import { OptionsCard } from "./OptionsCard.tsx";
import { PivotsCard } from "./pivots/PivotsCard.tsx";
import { RangeCard } from "./range/RangeCard.tsx";
import { SentinelFeed } from "./sentinels/SentinelFeed.tsx";
import { SourceHealth } from "./SourceHealth.tsx";
import { SpotCard } from "./SpotCard.tsx";
import { StructureCard } from "./StructureCard.tsx";
import { WaveCard } from "./wave/WaveCard.tsx";

function PageHead() {
  return (
    <div className="pagehead">
      <div>
        <h1 className="pagehead__title">{APP_CONFIG.terminal.symbol} 终端</h1>
        <p className="pagehead__sub">行情 · 衍生品 · 结构 · 期权，一屏看清关键价位</p>
      </div>
      <dl className="pagehead__meta">
        <div>
          <dt>数据源</dt>
          <IsolatedCards fallback={() => <dd className="tone-na">读取出错</dd>}>
            <SourceHealth />
          </IsolatedCards>
        </div>
      </dl>
      <ReplayEntry />
    </div>
  );
}

/** BTC 终端页的全部分区。每张卡自己订阅自己的块，这里只管排版；IsolatedCards 让一张卡出错只影响它自己。 */
export function TerminalView() {
  return (
    <div className="page term">
      <PageHead />
      <IsolatedCards>
        <KpiBar />
        <PanoramaCard />
      </IsolatedCards>
      <div className="term__struct">
        <IsolatedCards>
          <WaveCard />
          <RangeCard frame="4h" />
          <RangeCard frame="1h" />
        </IsolatedCards>
      </div>
      <div className="term__grid">
        <div className="term__main">
          <IsolatedCards>
            <LadderCard />
            <PivotsCard />
          </IsolatedCards>
        </div>
        <div className="term__side">
          <IsolatedCards>
            <SentinelFeed />
            <FundingCard />
            <OiCard />
            <BasisCard />
            <SpotCard />
          </IsolatedCards>
        </div>
      </div>
      <IsolatedCards>
        <ChainSection />
      </IsolatedCards>
      <div className="term__wide">
        <IsolatedCards>
          <StructureCard />
          <OptionsCard />
        </IsolatedCards>
      </div>
      <IsolatedCards>
        <MacroCard />
      </IsolatedCards>
    </div>
  );
}
