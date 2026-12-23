import { APP_CONFIG } from "../config.ts";

/** 页脚：固定在视口底部，始终可见。 */
export function Footer() {
  return (
    <footer className="footer">
      <strong className="footer__disclaimer">{APP_CONFIG.disclaimer}</strong>
      <span className="footer__note">数据来自交易所公开接口，可能延迟或有误 · 时间为本地时区</span>
    </footer>
  );
}
