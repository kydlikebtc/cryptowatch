import { Drawer } from "../../components/Drawer.tsx";
import { APP_CONFIG } from "../../config.ts";
import { useAlertOutput } from "../alerts/alertOutputContext.ts";
import { AlertSwitches } from "../alerts/AlertSwitches.tsx";
import { PriceAlertForm } from "./PriceAlertForm.tsx";
import { PriceAlertList } from "./PriceAlertList.tsx";
import { usePriceAlerts } from "./priceAlertsContext.ts";
import { PAGE_ONLY_TEXT, QUIET_TEXT } from "./priceAlertText.ts";

const { max } = APP_CONFIG.priceAlerts;

/** 怎么通知：与哨兵提醒共用的两个开关，都关着时说清楚只剩页面上的提示。 */
function Outlets() {
  const { sound, notify, message } = useAlertOutput();
  return (
    <section className="palert__sec">
      <AlertSwitches
        label="到价时怎么提醒"
        soundTitle="到价时响一声；开着几个标签页时只有一个响。哨兵提醒也用这个开关。"
        notifyTitle="到价时弹系统通知。打开时浏览器会询问是否允许，并弹一条样例。哨兵提醒也用这个开关。"
      />
      {message === null ? null : (
        <p className="sfeed__msg" role="note">
          {message}
        </p>
      )}
      <p className="palert__sub">
        {sound.on || notify.on ? "" : QUIET_TEXT}
        这两个开关和哨兵提醒共用。
      </p>
    </section>
  );
}

/** 到价提醒的管理抽屉：设价位、选怎么通知、看等着的和触发过的。 */
export function PriceAlertDrawer({ onClose }: { readonly onClose: () => void }) {
  const { alerts, saved } = usePriceAlerts();
  return (
    <Drawer title="到价提醒" meta={`${alerts.length} / ${max} 条`} onClose={onClose}>
      <div className="palert">
        <p>
          价格碰到或越过你设的价位时提醒一次，然后自动停用。<strong>{PAGE_ONLY_TEXT}</strong>
          ：关掉页面、退出登录、电脑休眠或手机锁屏后，以及历史回放时，都不会提醒。
        </p>
        <PriceAlertForm />
        <Outlets />
        {saved ? null : <p className="sfeed__msg">浏览器没让保存，关掉页面后这些提醒就没了。</p>}
        <PriceAlertList />
        <p className="palert__sub">
          价格是币安 U 本位永续的最新成交价，约每秒更新一次：不到一秒的插针可能看不到。断线期间越过的价位，恢复后的第一个价格会补上并注明；越过又回来的发现不了。提醒只存在这个浏览器里，最多{" "}
          {max} 条，触发过的也算。
        </p>
      </div>
    </Drawer>
  );
}
