import "../price-alerts/price-alerts.css";

import { useId, useState } from "react";

import { StageBadge } from "../../components/badges.tsx";
import { Drawer } from "../../components/Drawer.tsx";
import { exchangeName } from "../../components/exchange.ts";
import type { SqueezeBlock } from "../../contract/index.ts";
import { useAlertOutput } from "../alerts/alertOutputContext.ts";
import { AlertSwitches } from "../alerts/AlertSwitches.tsx";
import { currentSym } from "../squeeze/renamedSyms.ts";
import { stageLabel } from "../squeeze/stageLabel.ts";
import { SQUEEZE_ALERTS_CONFIG } from "./config.ts";
import { useSqueezeAlerts } from "./squeezeAlertsContext.ts";
import type { WatchReject } from "./squeezeAlertSettings.ts";
import { NO_OUTLET_TEXT, PAGE_ONLY_TEXT, REJECT_TEXT } from "./squeezeAlertText.ts";

const { stages: STAGES, watchMax, lateMaxMs } = SQUEEZE_ALERTS_CONFIG;
const HOUR_MS = 3_600_000;

type BlockProps = Readonly<Record<"block", SqueezeBlock>>;

/** 总开关与怎么通知。两个输出开关全站共用，都关着时说清楚不会提醒。 */
function Switches() {
  const { settings, setOn } = useSqueezeAlerts();
  const { sound, notify, message } = useAlertOutput();
  return (
    <section className="palert__sec">
      <div className="palert__row">
        <button
          type="button"
          className="swt"
          role="switch"
          aria-checked={settings.on}
          onClick={() => {
            setOn(!settings.on);
          }}
        >
          <span className="swt__knob" aria-hidden="true" />
          妖币提醒
        </button>
      </div>
      <AlertSwitches
        label="妖币提醒怎么提醒"
        soundTitle="有新变化时响一声；开着几个标签页时只有一个响。哨兵提醒、到价提醒也用这个开关。"
        notifyTitle="有新变化时弹系统通知。打开时浏览器会询问是否允许，并弹一条样例。哨兵提醒、到价提醒也用这个开关。"
      />
      {message === null ? null : (
        <p className="sfeed__msg" role="note">
          {message}
        </p>
      )}
      {settings.on && !sound.on && !notify.on ? (
        <p className="sfeed__msg" role="note">
          {NO_OUTLET_TEXT}
        </p>
      ) : null}
      <p className="palert__sub">提示音与浏览器通知和哨兵提醒、到价提醒共用：在这里打开，那两种也会响。</p>
    </section>
  );
}

function StagePicker({ block }: BlockProps) {
  const { settings, toggleStage } = useSqueezeAlerts();
  const cooldown = block.rules.signals.cooldown_h;
  return (
    <section className="palert__sec">
      <h3 className="palert__title">进入这些阶段时提醒</h3>
      <fieldset className="stagepick">
        <legend className="sr-only">进入哪些阶段时提醒</legend>
        {STAGES.map((code) => (
          <label key={code} className="stagepick__item">
            <input
              type="checkbox"
              className="sr-only"
              checked={settings.stages.includes(code)}
              onChange={() => {
                toggleStage(code);
              }}
            />
            <StageBadge code={code} label={stageLabel(block.rules, code)} />
          </label>
        ))}
      </fieldset>
      <p className="palert__sub">
        不分标的，与「信号归因」的清单一致：同一个标的 {cooldown} 小时内再次进入同一阶段不重复提醒。
      </p>
    </section>
  );
}

/** 这个标的现在处于哪个阶段：顺便让人看出代号有没有填对。 */
function nowText(block: SqueezeBlock, sym: string): string {
  const rows = block.candidates.filter((row) => currentSym(row.sym) === sym);
  if (rows.length === 0) return "这一轮不在榜上";
  return rows.map((row) => `${exchangeName(row.exchange)} ${stageLabel(block.rules, row.stage_code)}`).join(" · ");
}

function WatchForm() {
  const { watch } = useSqueezeAlerts();
  const [raw, setRaw] = useState("");
  const [reject, setReject] = useState<WatchReject | null>(null);
  const hintId = useId();
  return (
    <form
      className="palert__form"
      onSubmit={(event) => {
        event.preventDefault();
        const outcome = watch(raw);
        setReject(outcome);
        if (outcome === null) setRaw("");
      }}
    >
      <div className="palert__row">
        <label className="field">
          <span className="field__label">标的代号</span>
          <input
            className="field__input"
            type="text"
            autoComplete="off"
            autoCapitalize="characters"
            spellCheck={false}
            aria-describedby={hintId}
            value={raw}
            onChange={(event) => {
              setRaw(event.target.value);
              setReject(null);
            }}
          />
        </label>
        <button type="submit" className="btn">
          关注
        </button>
      </div>
      <p className="palert__hint" id={hintId} role="status">
        {reject === null ? null : REJECT_TEXT[reject]}
      </p>
    </form>
  );
}

function WatchList({ block }: BlockProps) {
  const { settings, unwatch } = useSqueezeAlerts();
  return (
    <section className="palert__sec">
      <h3 className="palert__title">
        关注的标的 <span className="num">{`${settings.watch.length} / ${watchMax}`}</span>
      </h3>
      <p className="palert__sub">换到任何一个阶段都提醒，包括退回观察；两所都算。掉出榜单不提醒。</p>
      <WatchForm />
      {settings.watch.length === 0 ? null : (
        <ul aria-label="关注的标的">
          {settings.watch.map((sym) => (
            <li key={sym} className="palert__item">
              <span className="palert__what">
                <strong>{sym}</strong>
                <span className="palert__sub">{nowText(block, sym)}</span>
              </span>
              <button
                type="button"
                className="btn btn--mini"
                aria-label={`不再关注 ${sym}`}
                onClick={() => {
                  unwatch(sym);
                }}
              >
                删除
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

/** 妖币提醒的管理抽屉：总开关、怎么通知、哪些阶段、关注哪些标的。 */
export function SqueezeAlertDrawer({ block, onClose }: BlockProps & { readonly onClose: () => void }) {
  const { saved } = useSqueezeAlerts();
  return (
    <Drawer title="妖币提醒" onClose={onClose}>
      <div className="palert">
        <p>
          扫描发现标的进入你选的阶段、或关注的标的换了阶段时提醒。<strong>{PAGE_ONLY_TEXT}</strong>
          ：关掉页面、退出登录、手机锁屏后，以及历史回放时，都不会提醒。
        </p>
        <Switches />
        {saved ? null : <p className="sfeed__msg">浏览器没让保存，关掉页面后这些设置就没了。</p>}
        <StagePicker block={block} />
        <WatchList block={block} />
        <p className="palert__sub">
          扫描有固定节奏，提醒会比实际变化晚几分钟到十几分钟，通知里写的是哪一轮发现的。断线或电脑休眠期间错过的，恢复后补上最近{" "}
          {lateMaxMs / HOUR_MS} 小时内的。服务端说不清什么时候进入的（刚启动、数据断档）不提醒。设置只存在这个浏览器里。
        </p>
      </div>
    </Drawer>
  );
}
