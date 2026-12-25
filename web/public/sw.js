/*
 * 只为系统通知服务：手机浏览器不允许页面自己弹通知，必须由 service worker 来弹；用户点通知时把页面叫回前台。
 *
 * 这里不注册 fetch 事件，也不碰缓存接口：页面、脚本与数据照旧每次向服务器要，
 * 发版、退出登录、数据新旧都不受它影响。features/alerts/serviceWorker.test.ts 守着这两点。
 * 它是普通脚本，不经过构建；中继与 Caddy 都给它「每次重新校验」的响应头。
 */

/** 已经打开的页面里挑一个：正在看的优先，其次露着的，再其次任意一个。 */
function pickPage(pages) {
  return pages.find((page) => page.focused) ?? pages.find((page) => page.visibilityState === "visible") ?? pages[0];
}

/** 把页面叫到前台；一个都没开着、或浏览器不许切过去时，新开一个。 */
async function showPage() {
  // 第一次注册之前就打开的页面不归它管，也要算进来，否则会多开一个窗口。
  const pages = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
  const page = pickPage(pages);
  if (page !== undefined) {
    try {
      await page.focus();
      return;
    } catch {
      // 少数浏览器不许切换到已有的窗口，下面改为新开。
    }
  }
  await self.clients.openWindow("/");
}

// 换了新版本就直接用，不等所有标签页关掉：它不管页面内容，换手没有前后不一致的问题。
self.addEventListener("install", () => {
  self.skipWaiting();
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  event.waitUntil(showPage());
});
