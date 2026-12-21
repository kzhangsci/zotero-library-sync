"use strict";
// beta.15 UI acceptance: per-paper diagnosis, token-bound remedies, legacy
// recovery with model choice, and the journal-acronym quick save. Synthetic
// fixtures only; production services are never contacted.
const test = require("node:test");
const assert = require("node:assert/strict");
const { OP, RUN, fixture, ui: baseUI } = require("./helpers.cjs");

const BETA15_CAPS = ["keys-v1", "page-reader-v1", "translation-policy-v1", "credential-reveal-v1",
  "model-profiles-v2", "model-test-role-v1", "pause-resume-v1", "pause-recovery-v1",
  "resume-model-choice-v1", "diagnosis-v1", "remedy-v1", "issues-ledger-v1", "acronyms-v1",
  "history-v1", "item-selection-v1"];

function ui(f) { return baseUI(f); }

test("paper review opens without submitting, sends explicit feedback, and displays a separate candidate", async () => {
  const f = diagnosisFixture(BLOCKED_VIEW(), {capabilities: [...BETA15_CAPS, "paper-review-v1"]});
  const ordinary = f.override;
  let sent;
  f.override = request => {
    if (new URL(request.url).pathname !== "/v1/paper-review") return ordinary(request);
    const body = JSON.parse(request.body);
    if (body.kind === "turn") { sent = body; return {status:200, data:{operation:OP}}; }
    const revision = sent ? 1 : 0;
    return {status:200, data:{run_id: RUN, key:"ABCDEFG2", revision, latest:revision,
      sha256:"a".repeat(64), path:"example_ZH.md", total:2, start:1, end:2,
      full_text:sent ? "修订后的全文" : "原稿", excerpt:"所选段落", diff:sent ? "+修订" : "",
      qa:{ok:true, errors:[]}, turns:sent ? [{revision, instruction:sent.instruction, reply:"依据原文", model:"qc-test"}] : []}};
  };
  const u = ui(f); await u.controller.init(); await openDiagnosis(u);
  assert.equal(u.el("review-open").hidden, false);
  await u.el("review-open").emit("click");
  assert.equal(sent, undefined);
  assert.equal(u.el("review-full").textContent, "原稿");
  u.el("review-qc").checked = true;
  u.el("review-prompt").value = "对照原文修改这一句";
  await u.el("review-send").emit("click");
  assert.equal(sent.instruction, "对照原文修改这一句");
  assert.equal(sent.role, "qc");
  assert.equal(u.el("review-full").textContent, "修订后的全文");
  assert.match(u.el("review-history").textContent, /依据原文/);
  assert.match(u.el("review-diff").textContent, /修订/);
  assert.equal(f.remedyBodies.length, 0);
  u.controller.close();
});

test("assistant sends natural instructions, shows cited lines and receipts, and only sends a suggested reply on confirmation", async () => {
  const f = diagnosisFixture(BLOCKED_VIEW(), {capabilities: [...BETA15_CAPS, "paper-review-v1", "paper-assistant-v1"]});
  const normal = f.override, sent = [];
  f.override = request => {
    if (new URL(request.url).pathname !== "/v1/paper-review") return normal(request);
    const body = JSON.parse(request.body);
    if (body.kind !== "view") { sent.push(body); return {status:200, data:{operation:OP}}; }
    const n = sent.length;
    return {status:200, data:{run_id:RUN, key:"ABCDEFG2", revision:n, latest:n, total:3, start:1, end:3,
      sha256:"a".repeat(64), path:"sample.md", excerpt:"节选", full_text:"全文", diff:"", qa:{ok:true, errors:[]},
      turns:!n ? [] : [{revision:n, instruction:sent[n-1].instruction, reply:"原译与原文一致。", model:"示例模型",
        task:{options:n === 1 ? ["保留原译并登记建索引"] : [], pdf_quote:{page:3,text:"We later present"},
          evidence:[{unit:60, en:"We later present", zh:"我们将在下文给出", zh_line:286,
            neighbors:[{unit:59,en:"Previous paragraph"}]}]},
        receipt:{steps:[n === 1 ? "已核验" : "已登记，索引已刷新"]}}]}};
  };
  const u = ui(f); await u.controller.init(); await openDiagnosis(u);
  await u.el("review-open").emit("click");
  u.el("review-start").value = "999";
  u.el("review-discuss").checked = true;
  u.el("review-prompt").value = "先把原句给我核验";
  await u.el("review-send").emit("click");
  assert.equal(sent[0].kind, "discuss");
  assert.match(u.el("review-evidence").textContent, /286.*我们将在下文给出/);
  assert.match(u.el("review-evidence").textContent, /PDF 第 3 页.*We later present/);
  assert.match(u.el("review-evidence").textContent, /相邻单元 59.*Previous paragraph/);
  await u.el("review-options").children[0].emit("click");
  assert.equal(sent.length, 1);
  assert.equal(u.el("review-prompt").value, "保留原译并登记建索引");
  await u.el("review-send").emit("click");
  assert.equal(sent[1].kind, "task");
  assert.equal(sent[1].instruction, "保留原译并登记建索引");
  assert.match(u.el("review-history").textContent, /已登记，索引已刷新/);
  assert.equal(u.el("review-apply").hidden, true);
  assert.equal(u.window.confirms.length, 0);
  u.controller.close();
});

function diagnosisFixture(view, { active = false, capabilities = BETA15_CAPS } = {}) {
  const f = fixture();
  f.state = { active, text: "synthetic current", view: structuredClone(view) };
  f.diagnosis = {
    run_id: view.id, key: "ABCDEFG2", citekey: "Sample2026", title: "示例",
    accepted: false, exit_code: 0, classification: [
      { category: "translation", label: "译文对照/内容问题",
        evidence: [{ code: "quote_source", message: "英文对照与原文不一致", file: "Sample2026_ZH.md", unit: 2 }] }],
    qa: { ok: false, errors: [{ code: "quote_source", message: "m" }] },
    artifacts: { files: ["EN", "ZH", "Note"], qc_marked: true }, log_tail: "tail",
    latest_attempt: { run_id: view.id, exit_code: 0 },
    paths: { report: "r.md", paper_folder: "papers/Sample2026" },
    ledger: { status: "needs_repair", reasons: ["产物验收未通过"], updated: "t", dispositions: 0 },
    remedies: [
      { id: "repair_zh", label: "定向修复译文", kind: "worker", available: true, reason: "" },
      { id: "retranslate_zh", label: "仅重新翻译中文", kind: "worker", available: true, reason: "" },
      { id: "retry_qc", label: "重跑质检", kind: "worker", available: false, reason: "不需要" },
      { id: "adopt_existing", label: "采纳现有产物", kind: "local", available: false, reason: "产物不齐" },
      { id: "fix_missing_pdf", label: "缺少正本：请到 Zotero 修复后复查", kind: "instruction", available: true },
      { id: "recheck", label: "复查此条目", kind: "ledger", available: true, reason: "" }]
  };
  f.remedyPreview = { preview: true, action: "repair_zh", steps: ["zh"], token: "synthetic-one-time-token",
    will_backup: ["Sample2026_ZH.md"], model_settings: "glm-5.3-flash", user_edit_conflicts: [], notes: [] };
  f.remedyApplied = { ok: true, action: "repair_zh", message: "处置完成", published: ["x"] };
  f.remedyBodies = [];
  f.operationStatus = "completed";
  let opCount = 0;
  Object.defineProperty(f, "operationResult", {
    get() { opCount += 1; return opCount === 1 ? f.remedyPreview : f.remedyApplied; },
    set(value) { opCount = -1; f.remedyApplied = value; f.remedyPreview = value; },
    configurable: true });
  f.override = r => {
    const path = new URL(r.url).pathname;
    if (path === "/v1/status") return { status: 200, data: { capabilities, ...structuredClone(f.state) } };
    if (path === "/v1/history") return { status: 200, data: { runs: [], active: f.state.active, capabilities: [] } };
    if (path === `/v1/diagnosis/${view.id}/ABCDEFG2`) return { status: 200, data: structuredClone(f.diagnosis) };
    if (path === "/v1/remedy") {
      const body = JSON.parse(r.body);
      f.remedyBodies.push(body);
      return { status: 200, data: { operation: OP } };
    }
    return undefined;
  };
  return f;
}

const BLOCKED_VIEW = papers => ({ id: RUN, status: "blocked", terminal: true, monitor_done: true,
  papers: papers ?? [{ key: "ABCDEFG2", citekey: "Sample2026", title: "示例", phase: "attention",
    phase_label: "需要处理", accepted: false, note: "已转入待处理" }] });

async function openDiagnosis(u) {
  await u.el("nav-task").emit("click");
  const row = u.el("status-rows").children[0];
  await row.children[row.children.length - 1].children[0].emit("click");
}

test("failed translation shows real paths and excerpts before any model call, with a direct review entry", async t => {
  const f = diagnosisFixture(BLOCKED_VIEW(), {capabilities: [...BETA15_CAPS, "paper-review-v1"]});
  const path = "C:/Fixture/Library/papers/Sample2026/Sample2026_ZH.md";
  Object.assign(f.diagnosis, {next_action: "review", can_review: true, documents: [{kind: "ZH", path}],
    evidence: [{code: "translation_placeholder", message: "译文有占位符", path,
      snippets: [{label: "译文", path, line: 42, text: "TODO"}]}]});
  const u = ui(f); t.after(() => u.controller.close());
  const opened = []; u.host.openPaperFile = (...args) => opened.push(args);
  await u.controller.init(); await openDiagnosis(u);
  assert.equal(u.el("review-open").hidden, false);
  assert.equal(u.el("review-open").className, "primary");
  assert.ok(u.el("diagnosis-text").textContent.includes(path));
  assert.match(u.el("diagnosis-text").textContent, /42 行\nTODO/);
  await u.el("diagnosis-primary").children.find(b => b.remedyAction === "__open_file").emit("click");
  assert.deepEqual(opened, [["Sample2026", "ZH", path]]);
  assert.equal(f.posts("/v1/paper-review").length, 0);
  assert.equal(f.remedyBodies.length, 0);
});

test("per-paper detail button opens a bounded diagnosis with executable actions", async () => {
  const f = diagnosisFixture(BLOCKED_VIEW());
  const u = ui(f); await u.controller.init();
  await openDiagnosis(u);
  assert.equal(u.el("diagnosis-section").hidden, false);
  assert.match(u.el("diagnosis-text").textContent, /译文对照\/内容问题/);
  assert.match(u.el("diagnosis-text").textContent, /quote_source/);
  const buttons = [...u.el("diagnosis-remedies").children];
  assert.ok(buttons.some(b => b.textContent === "定向修复译文" && !b.disabled));
  assert.ok(!buttons.some(b => b.textContent === "重跑质检"));
  assert.ok(buttons.some(b => b.textContent === "仅重新翻译中文" && !b.disabled));
  // Instruction remedies render as guidance, never as fake retry buttons.
  assert.ok(!buttons.some(b => b.textContent.includes("缺少正本")));
  assert.match(u.el("diagnosis-text").textContent, /缺少正本/);
  u.controller.close();
});

test("manual maintenance sends explicit consent and renders content separately from indexing", async () => {
  const f = diagnosisFixture(BLOCKED_VIEW());
  f.diagnosis.content_status = "人工维护（保留当前版本，非自动验收）";
  f.diagnosis.sync_status = "待登记/索引收尾";
  f.diagnosis.remedies.push({id:"manual_maintain", label:"保留当前版本", kind:"local", available:true});
  f.remedyPreview.action = "manual_maintain";
  f.remedyPreview.notes = ["人工维护不代表自动 QA 通过"];
  const u = ui(f); await u.controller.init(); await openDiagnosis(u);
  assert.match(u.el("diagnosis-text").textContent, /人工维护/);
  assert.match(u.el("diagnosis-text").textContent, /待登记/);
  let shown;
  u.controller.confirmAction = async spec => { shown = spec; return true; };
  await u.controller.remedyAction("manual_maintain", {});
  assert.equal(shown.acknowledge, true);
  assert.match(shown.acknowledgeText, /不代表自动 QA/);
  assert.equal(f.remedyBodies.at(-1).params.accept_manual, true);
  assert.equal(f.remedyBodies.at(-1).params.overwrite, undefined);
  u.controller.close();
});

test("old bridge explains missing diagnosis support instead of failing silently", async () => {
  const f = diagnosisFixture(BLOCKED_VIEW(), { capabilities: BETA15_CAPS.filter(c => c !== "diagnosis-v1") });
  const u = ui(f); await u.controller.init();
  await openDiagnosis(u);
  assert.equal(u.el("diagnosis-section").hidden, false);
  assert.match(u.el('diagnosis-text').textContent, /重启空闲后台/);
  assert.equal(u.el('diagnosis-section').scrollOptions.block, 'start');
  assert.match(u.el("message").textContent, /不支持单篇诊断/);
  assert.equal(f.requests.filter(r => r.url.includes("/v1/diagnosis")).length, 0);
  u.controller.close();
});

test('long task tables scroll a successful diagnosis into view', async () => {
  const f=diagnosisFixture(BLOCKED_VIEW(Array.from({length:30},(_,i)=>({key:'ABCDEFG2',citekey:'Sample'+i,accepted:false}))));
  const u=ui(f);await u.controller.init();await openDiagnosis(u);
  assert.equal(u.el('diagnosis-section').hidden,false);
  assert.equal(u.el('diagnosis-section').scrollOptions.block,'start');
  u.controller.close();
});

test('idle old backend is replaced and active backend cannot be restarted', async () => {
  const f=diagnosisFixture(BLOCKED_VIEW(),{capabilities:['history-v1']});
  const u=ui(f);let restarts=0;
  u.host.restartBackend=async pid=>{assert.equal(pid, f.manifest.pid);restarts++;f.state.backend={pid:9876,version:'0.2.0-beta.26'};};
  await u.controller.init();
  await u.el('restart-backend').emit('click');
  assert.equal(restarts,1);
  assert.match(u.el('backend-status').textContent,/0.2.0-beta.26/);
  f.state.active=true;await u.controller.tick();
  assert.equal(u.el('restart-backend').disabled,true);
  await u.controller.restartBackend();assert.equal(restarts,1);
  u.controller.close();
});

test("status refresh keeps the mounted diagnosis section", async () => {
  const f = diagnosisFixture(BLOCKED_VIEW());
  const u = ui(f); await u.controller.init();
  await openDiagnosis(u);
  await u.controller.tick();
  assert.equal(u.el("diagnosis-section").hidden, false);
  assert.match(u.el("diagnosis-text").textContent, /Sample2026/);
  u.controller.close();
});

test("remedy executes only after a token-bound preview and explicit confirmation", async () => {
  const f = diagnosisFixture(BLOCKED_VIEW());
  const u = ui(f); await u.controller.init();
  await openDiagnosis(u);
  const repair = [...u.el("diagnosis-remedies").children].find(b => b.textContent === "定向修复译文");
  await repair.emit("click");
  assert.equal(u.window.confirms.length, 1);
  assert.equal(f.remedyBodies.length, 2);
  assert.equal(f.remedyBodies[0].preview, true);
  assert.equal(f.remedyBodies[0].token, undefined);
  assert.equal(f.remedyBodies[1].confirm, true);
  assert.equal(f.remedyBodies[1].token, "synthetic-one-time-token");
  assert.match(u.el("diagnosis-result").textContent, /处置完成/);
  // The one-time token never reaches the DOM.
  assert.ok(!u.el("diagnosis-result").textContent.includes("synthetic-one-time-token"));
  u.controller.close();
});

test('a remedy lasting over ten minutes remains attached until its result', async () => {
  const f=diagnosisFixture(BLOCKED_VIEW());const u=ui(f);await u.controller.init();await openDiagnosis(u);
  const original=u.controller.awaitOperation.bind(u.controller);
  u.controller.awaitOperation=async(id,label,limit)=>{
    if(label!=='处置执行')return original(id,label,limit);
    const operation=u.controller.client.operation, now=Date.now, timer=u.window.setTimeout;
    let calls=0, time=0;
    u.controller.client.operation=async()=>calls++===0 ? {status:'running'} : {status:'completed',result:f.remedyApplied};
    Date.now=()=>{time+=11*60000;return time;};u.window.setTimeout=fn=>queueMicrotask(fn);
    try{return await original(id,label,limit);}
    finally{Date.now=now;u.window.setTimeout=timer;u.controller.client.operation=operation;}
  };
  await u.el('diagnosis-remedies').children.find(b=>b.remedyAction==='repair_zh').emit('click');
  assert.match(u.el('message').textContent,/处置完成/);
  u.controller.close();
});

test('completed operation with failed candidate is reported as unsuccessful', async () => {
  const f=diagnosisFixture(BLOCKED_VIEW());f.remedyApplied={ok:false,message:'候选未通过；未发布'};
  const u=ui(f);await u.controller.init();await openDiagnosis(u);
  await u.el('diagnosis-remedies').children.find(b=>b.remedyAction==='repair_zh').emit('click');
  assert.match(u.el('message').textContent,/处置未通过/);
  assert.equal(u.el('message').getAttribute('data-error'),'true');
  u.controller.close();
});

test("declining the remedy confirmation executes nothing", async () => {
  const f = diagnosisFixture(BLOCKED_VIEW());
  const u = ui(f); await u.controller.init();
  u.window.confirmResult = false;
  await openDiagnosis(u);
  const repair = [...u.el("diagnosis-remedies").children].find(b => b.textContent === "定向修复译文");
  await repair.emit("click");
  assert.equal(f.remedyBodies.length, 1);  // preview only
  assert.equal(f.remedyBodies[0].preview, true);
  u.controller.close();
});

test("legacy recovery button appears, previews the model choice, then dispatches", async () => {
  const view = { ...BLOCKED_VIEW(), can_recover_pause: true, pause_requested: true };
  const f = diagnosisFixture(view);
  let resumePreviewBody = null, recoveryBody = null;
  f.override = r => {
    const path = new URL(r.url).pathname;
    if (path === "/v1/status") return { status: 200, data: { capabilities: BETA15_CAPS, ...structuredClone(f.state) } };
    if (path.startsWith("/v1/status/")) return { status: 200, data: { active: f.state.active,
      view: structuredClone(f.state.view ?? view), text: "synthetic detail" } };
    if (path === "/v1/history") return { status: 200, data: { runs: [], active: f.state.active, capabilities: [] } };
    if (path === "/v1/resume/preview") { resumePreviewBody = JSON.parse(r.body); return { status: 200, data: { operation: OP } }; }
    if (path === "/v1/recovery") { recoveryBody = JSON.parse(r.body); return { status: 200, data: { run_id: RUN + "_rec", started: true } }; }
    return undefined;
  };
  f.operationResult = { run_id: RUN, steps: { ABCDEFG2: ["qc", "zh"] }, needs_action: {},
    frozen_model_config: null, saved_model_config: { qc: { provider: "glm", model: "glm-5.3", reasoning_effort: "high" } },
    saved_model_ok: true, recovery: true, dry_run: true };
  const u = ui(f); await u.controller.init();
  await u.el("nav-task").emit("click");
  assert.equal(u.el("recover-pause").hidden, false);
  await u.el("recover-pause").emit("click");
  assert.deepEqual(resumePreviewBody, { run_id: RUN, recovery: true });
  // Both dialogs accepted: the recovery dispatch, then the saved-model choice.
  assert.equal(u.window.confirms.length, 2);
  assert.equal(recoveryBody.run_id, RUN);
  assert.equal(recoveryBody.confirm, true);
  assert.equal(recoveryBody.use_saved_model, true);
  u.controller.close();
});

test("resume with model-choice capability previews frozen vs saved config first", async () => {
  const view = { id: RUN, status: "paused", terminal: true, monitor_done: true, can_resume: true };
  const f = diagnosisFixture(view);
  let previewBody = null, resumeBody = null;
  f.override = r => {
    const path = new URL(r.url).pathname;
    if (path === "/v1/status") return { status: 200, data: { capabilities: BETA15_CAPS, ...structuredClone(f.state) } };
    if (path.startsWith("/v1/status/")) return { status: 200, data: { active: f.state.active,
      view: structuredClone(f.state.view ?? view), text: "synthetic detail" } };
    if (path === "/v1/history") return { status: 200, data: { runs: [], active: f.state.active, capabilities: [] } };
    if (path === "/v1/resume/preview") { previewBody = JSON.parse(r.body); return { status: 200, data: { operation: OP } }; }
    if (path === "/v1/resume") { resumeBody = JSON.parse(r.body); return { status: 200, data: { run_id: RUN + "_resume", started: true, resume_of: RUN } }; }
    return undefined;
  };
  f.operationResult = { run_id: RUN, steps: { ABCDEFG2: ["zh"] }, needs_action: {},
    frozen_model_config: { qc: { provider: "glm", model: "glm-5.3-flash", reasoning_effort: "default" } },
    saved_model_config: { qc: { provider: "glm", model: "glm-5.3", reasoning_effort: "high" } },
    saved_model_ok: true, dry_run: true };
  const u = ui(f); await u.controller.init();
  await u.el("nav-task").emit("click");
  await u.el("resume").emit("click");
  assert.deepEqual(previewBody, { run_id: RUN, recovery: false });
  assert.equal(u.window.confirms.length, 2);
  assert.match(u.window.confirms[0], /原任务冻结模型/);
  assert.match(u.window.confirms[1], /已保存/);
  assert.equal(resumeBody.run_id, RUN);
  assert.equal(resumeBody.use_saved_model, true);
  u.controller.close();
});

test("paused run resume defaults to the frozen config when the choice is declined", async () => {
  const view = { id: RUN, status: "paused", terminal: true, monitor_done: true, can_resume: true };
  const f = diagnosisFixture(view);
  let resumeBody = null;
  f.override = r => {
    const path = new URL(r.url).pathname;
    if (path === "/v1/status") return { status: 200, data: { capabilities: BETA15_CAPS, ...structuredClone(f.state) } };
    if (path.startsWith("/v1/status/")) return { status: 200, data: { active: f.state.active,
      view: structuredClone(f.state.view ?? view), text: "synthetic detail" } };
    if (path === "/v1/history") return { status: 200, data: { runs: [], active: f.state.active, capabilities: [] } };
    if (path === "/v1/resume/preview") return { status: 200, data: { operation: OP } };
    if (path === "/v1/resume") { resumeBody = JSON.parse(r.body); return { status: 200, data: { run_id: RUN + "_resume", started: true, resume_of: RUN } }; }
    return undefined;
  };
  f.operationResult = { run_id: RUN, steps: { ABCDEFG2: ["zh"] }, needs_action: {},
    frozen_model_config: { qc: { provider: "glm", model: "glm-5.3-flash", reasoning_effort: "default" } },
    saved_model_config: { qc: { provider: "glm", model: "glm-5.3", reasoning_effort: "high" } },
    saved_model_ok: true, dry_run: true };
  const u = ui(f); await u.controller.init();
  u.window.confirmResult = true;
  u.window.confirm = value => { u.window.confirms.push(value); return u.window.confirms.length < 2; };
  await u.el("nav-task").emit("click");
  await u.el("resume").emit("click");
  assert.equal(resumeBody.use_saved_model, undefined);  // omitted = frozen config
  u.controller.close();
});

test("unknown journal preview offers a journal-specific acronym save", async () => {
  const f = fixture();
  f.preview = { preview_id: RUN, text: "p", items: [], deferred: [
    { key: "ABCDEFG2", citekey: "New2026JPO-Paper", title: "新文献",
      unmapped_publication_title: "Synthetic Journal, Ocean Research",
      blocked: ["IntakeBlocked: missing/unmapped publicationTitle: 'Synthetic Journal, Ocean Research'"] }] };
  let acronymBody = null;
  f.override = r => {
    const path = new URL(r.url).pathname;
    if (path === "/v1/status") return { status: 200, data: { capabilities: BETA15_CAPS, ...f.state } };
    if (path === "/v1/acronyms") { acronymBody = JSON.parse(r.body); return { status: 200,
      data: { title: "Synthetic Journal, Ocean Research", proposed: "SJOR", changed: true, message: "已保存；重新预演后生效。" } }; }
    return undefined;
  };
  const u = ui(f); await u.controller.init();
  await u.controller.previewScope([]);
  await u.controller.tick();  // the preview operation completes with the payload
  assert.equal(u.el("acronym-section").hidden, false);
  assert.equal(u.el("acronym-title").value, "Synthetic Journal, Ocean Research");
  u.el("acronym-proposed").value = "SJOR";
  await u.el("acronym-save").emit("click");
  assert.deepEqual(acronymBody, { title: "Synthetic Journal, Ocean Research", proposed: "SJOR", confirm: true });
  assert.match(u.el("message").textContent, /重新预演/);
  u.controller.close();
});

test("acronym save is disabled without the acronyms-v1 capability", async () => {
  const f = fixture();
  f.preview = { preview_id: RUN, text: "p", items: [], deferred: [
    { key: "ABCDEFG2", citekey: "New2026JPO-Paper", title: "新文献",
      unmapped_publication_title: "Synthetic Journal",
      blocked: ["IntakeBlocked: missing/unmapped publicationTitle: 'Synthetic Journal'"] }] };
  const caps = BETA15_CAPS.filter(c => c !== "acronyms-v1");
  f.override = r => {
    const path = new URL(r.url).pathname;
    if (path === "/v1/status") return { status: 200, data: { capabilities: caps, ...f.state } };
    return undefined;
  };
  const u = ui(f); await u.controller.init();
  await u.controller.previewScope([]);
  await u.controller.tick();
  assert.equal(u.el("acronym-section").hidden, true);  // not even offered on old bridges
  u.controller.close();
});
const { Panel } = require('./helpers.cjs');
const flush = () => new Promise(resolve => setImmediate(resolve));
test('large remedy preview stays in a scrollable dialog; Enter never submits and cancel preserves files', async () => {
  const f=diagnosisFixture(BLOCKED_VIEW());
  f.remedyPreview.will_backup=Array.from({length:300},(_,i)=>`assets/${i}.jpg`);
  const u=ui(f);u.controller.confirmAction=Panel.Controller.prototype.confirmAction;
  await u.controller.init();await openDiagnosis(u);
  const pending=u.el('diagnosis-remedies').children.find(b=>b.remedyAction==='repair_zh').emit('click');
  await flush();
  assert.equal(u.el('action-confirm').hidden,false);
  assert.equal(u.doc.activeElement,u.el('action-confirm-cancel'));
  assert.match(u.el('action-confirm-title').textContent,/定向修复译文/);
  assert.ok(!u.el('action-confirm-summary').textContent.includes('assets/'));
  assert.ok(!u.el('action-confirm-files').textContent.includes('synthetic-one-time-token'));
  assert.match(u.el('action-confirm-files').textContent,/300 个文件/);
  const enter=await u.window.emit('keydown',{key:'Enter'});assert.equal(enter.defaultPrevented,true);
  assert.equal(f.remedyBodies.length,1);assert.equal(u.window.confirms.length,0);
  await u.el('action-confirm-cancel').emit('click');await pending;
  assert.equal(f.remedyBodies.length,1);assert.equal(u.el('panel-scroll').inert,false);
  u.controller.close();
});
test('reparse has an explicit named button and unchecked replacement acknowledgement', async()=>{
  const f=diagnosisFixture(BLOCKED_VIEW());f.remedyPreview.action='reparse_source';
  f.remedyPreview.steps=['folders','md','qc','zh'];f.remedyPreview.user_edit_conflicts=['中文含我的批注，默认保留'];
  const u=ui(f);u.controller.confirmAction=Panel.Controller.prototype.confirmAction;
  await u.controller.init();await openDiagnosis(u);
  const pending=u.controller.remedyAction('reparse_source',{});await flush();
  assert.equal(u.el('action-confirm-run').disabled,true);
  assert.match(u.el('action-confirm-run').textContent,/重新解析 PDF/);
  assert.match(u.el('action-confirm-summary').textContent,/我的批注/);
  await u.el('action-confirm-run').emit('click');assert.equal(f.remedyBodies.length,1);
  u.el('action-confirm-ack').checked=true;await u.el('action-confirm-ack').emit('change');
  await u.el('action-confirm-run').emit('click');await pending;
  assert.equal(f.remedyBodies[1].action,'reparse_source');
  assert.deepEqual(f.remedyBodies[1].params,{overwrite:'user_edited_confirmed',explicit_fresh_parse:true,pdf_mode:"local"});
  assert.equal(u.window.confirms.length,0);u.controller.close();
});
test('closing a pending confirmation never dispatches a remedy',async()=>{
  const f=diagnosisFixture(BLOCKED_VIEW());const u=ui(f);
  u.controller.confirmAction=Panel.Controller.prototype.confirmAction;
  await u.controller.init();await openDiagnosis(u);
  const pending=u.controller.remedyAction('repair_zh',{});await flush();
  u.controller.close();await pending;assert.equal(f.remedyBodies.length,1);
  assert.equal(u.el('action-confirm').hidden,true);
});
test('discovery uses bounded grouped summary and links the original task for attention rows',async()=>{
  const f=diagnosisFixture(BLOCKED_VIEW());const u=ui(f);await u.controller.init();
  const deferred=['backlog','closeout','user_modified','attention'].map((status,i)=>({key:`DEFER00${i}`,citekey:'Paper'+i,
    title:'title',discovery_status:status,run_id:RUN,blocked:['reason']}));
  u.controller.renderPreview({preview_id:RUN,text:'preview',items:[],deferred});
  assert.match(u.el('deferred-notice').textContent,/待下批 1 篇、待收尾 1 篇、已修改待确认 1 篇、缺全文 0 篇、需处理 1 篇/);
  assert.equal(u.el('deferred-notice').textContent.split('\n').length,2);
  assert.equal(u.el('preview-rows').children.length,4);
  const row=u.el('preview-rows').children[1],button=row.children.at(-1).children[0];
  assert.equal(button.diagnosisRun,RUN);assert.equal(button.diagnosisKey,'DEFER001');
  u.controller.close();
});

test("name preview shows the real target, distinguishes pending BBT, and never promises a deferred rename", () => {
  const u = ui(diagnosisFixture(BLOCKED_VIEW(), {capabilities: BETA15_CAPS}));
  const p = {key:"ART00001", metadata:{refresh:true, changes:{citationKey:"Zhangkun2026JPO-Ocean"}}};
  assert.match(u.controller.rowDescription(p, false), /确认后改为 Zhangkun2026JPO-Ocean/);
  assert.doesNotMatch(u.controller.rowDescription(p, true), /确认后改为/);
  p.metadata.changes.citationKey = "";
  assert.match(u.controller.rowDescription(p, false), /Better BibTeX/);
});
