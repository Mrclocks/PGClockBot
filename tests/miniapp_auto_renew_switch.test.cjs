"use strict";
// The service screen offers «تمدید خودکار» only while the shop has automatic renewal on.
const assert = require("node:assert/strict");
const { loadMiniApp, settle } = require("./miniapp_env.cjs");

const ME = {
  persona: "user", commerce_allowed: true, currency: "تومان", panel_base: "https://panel.example.com",
  nav: [{ id: "home", label: "خانه", icon: "home" }, { id: "services", label: "سرویس‌ها", icon: "svc" }],
  user: { id: 1, name: "u", role: "user" },
  customer: { wallet: 0, wallet_pay_enabled: true, qr_enabled: true, commerce_allowed: true,
    home: { service_count: 1, attention: [], recent: [] } },
};

function service(autoRenewAllowed) {
  return { id: 7, username: "svc", status: "active", status_fa: "فعال", traffic_pct: 10, addons_allowed: false,
    subscription_url: "https://sub.example.com/sub/token", is_cancelled: false, cancellation_pending: false,
    auto_renew_allowed: autoRenewAllowed };
}

async function serviceScreen(autoRenewAllowed) {
  const routes = async (_method, url) => {
    if (url === "/api/mini/me") return { status: 200, body: ME };
    if (url === "/api/mini/service/7") return { status: 200, body: { service: service(autoRenewAllowed) } };
    return { status: 404, body: { detail: "not found" } };
  };
  const env = loadMiniApp({ routes });
  env.mini.app.start();
  await settle();
  env.mini.app.go("service", { serviceId: 7 });
  await settle();
  return env.element("root").innerHTML;
}

(async () => {
  assert.ok((await serviceScreen(true)).includes('data-action="automation"'), "shown while the shop offers it");
  const off = await serviceScreen(false);
  assert.ok(!off.includes('data-action="automation"'), "hidden while the shop has it off");
  assert.ok(off.includes('data-action="cancellation"'), "the other actions stay");
  console.log("miniapp_auto_renew_switch ok");
})().catch((err) => { console.error(err); process.exit(1); });
