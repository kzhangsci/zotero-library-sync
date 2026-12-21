"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { Bridge, fixture, ui, RUN } = require("./helpers.cjs");

// beta.14 final acceptance: the ZCode login provider has NO callable CLI
// route. The new backend reports both plans truthfully unsupported with
// fixed reason codes (no glm_client routing, no v2 credential copies, no
// private OAuth adapter, no silent rerouting to a paid provider). Saved
// zcode profiles still parse, display and can be migrated away from; an
// old (pre-zcode-plans-v1) bridge FAILS CLOSED too — the beta.13 route
// copied this machine's full ZCode credentials, so no legacy zcode request
// is ever sent; users must upgrade the bridge or migrate to API keys.
const BASE_CAPS = ["keys-v1", "page-reader-v1", "translation-policy-v1", "model-choices-v1",
  "credential-reveal-v1", "model-profiles-v2", "model-test-role-v1"];
const PLANS = {
  coding: { supported: false, reason: "login_route_unavailable", provider_id: "bigmodel",
            models: ["glm-5.3", "glm-5.3-flash"] },
  start: { supported: false, reason: "start_route_not_implemented",
           provider_id: "builtin:bigmodel-start-plan", models: [] }
};
function plansUI({ startSupported = false, startModels = [], newBridge = true } = {}) {
  const f = fixture();
  if (newBridge) f.state = { ...f.state, capabilities: [...BASE_CAPS, "zcode-plans-v1"] };
  f.publicConfig.credentials.zcode = true;
  f.publicConfig.zcodePlans = { coding: PLANS.coding,
    start: { ...PLANS.start, supported: startSupported, models: startModels } };
  return ui(f);
}
test("retired login is absent from both pickers even if an older server advertises it", async t => {
  const u = plansUI({startSupported: true}); t.after(() => u.controller.close());
  await u.controller.init(true);
  for (const phase of ["qc", "zh"]) {
    await u.el(phase + "-provider-toggle").emit("click");
    const rows = u.el(phase + "-provider-options").children;
    assert.equal(rows.length, 3);
    assert.ok(rows.every(row => !/ZCode/i.test(row.textContent)));
  }
});

function savedZcodeUI({ newBridge = true } = {}) {
  const u = plansUI({ newBridge });
  u.f.publicConfig = { ...u.f.publicConfig, configured: true,
    config: { schema: 1,
      qc: { provider: "zcode", model: "glm-5.3", reasoning_effort: "max", timeout: 1500, max_tokens: 128000 },
      zh: { ...Bridge.profileDefaults("deepseek"), model: "deepseek-flash" } },
    credentials: { ...u.f.publicConfig.credentials, zcode: true } };
  return u;
}

test("saved required zcode roles fail closed: preview and start never POST on the new bridge", async t => {
  const u = savedZcodeUI(); t.after(() => u.controller.close());
  await u.controller.init(true);
  assert.equal(u.controller.configurationReady(), false);
  assert.equal(u.el("preview").disabled, true);
  assert.match(u.el("preview-reason").textContent, /改选服务商/);
  assert.match(u.el("preview-reason").textContent, /改选服务商/);
  await u.controller.previewScope(u.controller.keys);
  assert.equal(u.f.posts("/v1/preview").length, 0);
  // Even a stale preview bound to that config cannot confirm a start.
  u.controller.preview = { preview_id: RUN, items: structuredClone(u.f.preview.items), deferred: [] };
  await u.controller.start();
  assert.equal(u.f.posts("/v1/start").length, 0);
});

test("saved required zcode roles fail closed on the OLD bridge: the retired beta.13 login route is never reached", async t => {
  const u = savedZcodeUI({ newBridge: false }); t.after(() => u.controller.close());
  await u.controller.init(true);
  assert.equal(u.controller.configurationReady(), false);
  assert.equal(u.el("preview").disabled, true);
  assert.match(u.el("preview-reason").textContent, /改选服务商/);
  await u.controller.previewScope(u.controller.keys);
  assert.equal(u.f.posts("/v1/preview").length, 0);
  u.controller.preview = { preview_id: RUN, items: structuredClone(u.f.preview.items), deferred: [] };
  await u.controller.start();
  assert.equal(u.f.posts("/v1/start").length, 0);
});

test("an unused zh zcode route with translate=false does not block the QC API path", async t => {
  const u = plansUI(); t.after(() => u.controller.close());
  u.f.publicConfig = { ...u.f.publicConfig, configured: true,
    config: { schema: 1,
      qc: u.f.publicConfig.config.qc,
      zh: { provider: "zcode", model: "glm-5.3", reasoning_effort: "max", timeout: 1500, max_tokens: 128000 } },
    credentials: { ...u.f.publicConfig.credentials, zcode: true } };
  await u.controller.init(true);
  // Translation on (the default): zh is required and its zcode route blocks.
  assert.equal(u.controller.configurationReady(), false);
  u.el("translate").checked = false;
  await u.el("translate").emit("change");
  assert.equal(u.controller.configurationReady(), true);
  assert.equal(u.el("preview").disabled, false);
  await u.controller.previewScope(u.controller.keys);
  await u.controller.tick();
  assert.equal(u.f.posts("/v1/preview").length, 1);
  assert.equal(JSON.parse(u.f.posts("/v1/preview")[0].body).translate, false);
  // Flipping translation back on re-blocks the same saved config.
  u.el("translate").checked = true;
  await u.el("translate").emit("change");
  assert.equal(u.controller.configurationReady(), false);
  assert.equal(u.el("preview").disabled, true);
});
