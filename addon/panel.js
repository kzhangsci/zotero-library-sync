/* All variable document content is plain text; no markup interpolation. */
var LibrarySyncPanel = (() => {
  "use strict";
  const htmlNS = "http://www.w3.org/1999/xhtml";
  const Bridge = typeof module !== "undefined" ? require("./bridge-client.js") : LibrarySyncBridge;
  function duration(seconds) {
    if (typeof seconds !== "number" || !Number.isFinite(seconds) || seconds < 0) return "—";
    const n = Math.floor(seconds);
    return `${Math.floor(n / 3600)}时${String(Math.floor(n / 60) % 60).padStart(2, "0")}分${String(n % 60).padStart(2, "0")}秒`;
  }
  class Controller {
    constructor(window, host, client) {
      this.window = window; this.doc = window.document; this.host = host; this.client = client;
      this.closed = false; this.busy = false; this.ticking = false; this.connected = false;
      this.configured = false; this.credentials = { glm: false, deepseek: false };
      this.savedConfig = null; this.capabilities = [];
      this.credentialsVerified = false; this.mineruConfigured = null;
      this.modelOptions = { qc: null, zh: null };
      this.revealTimer = null; this.revealEpoch = 0;
      this.configDirty = false; this.pathsDirty = false; this.active = false; this.statusKnown = false;
      this.keys = null; this.preview = null; this.pending = null; this.startResult = null; this.startAttempted = false;
      this.timer = null; this.report = ""; this.handlers = []; this.epoch = 0;
    }
    el(id) { return this.doc.getElementById(id); }
    text(id, value) { if (!this.closed) this.el(id).textContent = this.client.redact(value); }
    message(value, error = false) {
      this.text("message", value);
      this.el("message").setAttribute("data-error", String(error));
    }
    reportHint() { return this.report ? `报告保存路径：${this.report}` : `报告目录：${this.host.getPaths().repo}\\reports（具体文件尚未由服务报告）`; }
    error(error) {
      const safe = error instanceof Bridge.SafeError || error?.name === "SafeError"
        ? error.message : "操作失败。请检查连接、配置和报告。";
      // A model form error is not an error from the last historical paper run.
      this.message(["INPUT", "CONFIG", "CONNECT", "CAPABILITY", "MODEL", "CREDENTIAL"].includes(error?.code)
        ? safe : `${safe}\n${this.reportHint()}`, true);
    }
    listen(id, event, handler) {
      this.listenTarget(this.el(id), event, handler);
    }
    listenTarget(target, event, handler) {
      target.addEventListener(event, handler);
      this.handlers.push([target, event, handler]);
    }
    async init(selected = false) {
      const paths = this.host.getPaths();
      this.el("repo").value = paths.repo; this.el("pythonw").value = paths.pythonw;
      this.fillConfig({ configured: false, config: Bridge.defaults(), credentials: this.credentials }, false);
      this.listen("close-panel", "click", () => this.window.close());
      this.listen("jump-models", "click", () => {
        this.el("models-title").scrollIntoView({ block: "start", behavior: "smooth" });
        this.el("models-title").focus({ preventScroll: true });
      });
      this.listen("connect", "click", () => this.connect(true));
      this.listen("save-paths", "click", () => this.savePaths());
      this.listen("select-items", "click", () => this.captureSelection());
      this.listen("discover", "click", () => this.previewScope([]));
      this.listen("preview", "click", () => this.previewScope(this.keys));
      this.listen("start", "click", () => this.start());
      this.listen("refresh", "click", () => this.tick());
      this.listen("save-config", "click", () => this.saveConfig());
      this.listen("save-keys", "click", () => this.saveConfig(true));
      this.listen("reload-config", "click", () => this.reloadConfig());
      this.listen("save-mineru", "click", () => this.saveMineru());
      this.listen("reload-mineru", "click", () => this.action(async () => {
        this.hideSecrets(); this.fillMineru(await this.client.getMineru());
      }));
      this.listenTarget(this.window, "blur", () => this.hideSecrets());
      this.listenTarget(this.doc, "visibilitychange", () => { if (this.doc.hidden) this.hideSecrets(); });
      for (const provider of ["glm", "deepseek", "mineru"]) {
        this.listen(provider + "-reveal", "click", () => this.revealSecret(provider));
        this.listen(provider + "-key", "input", () => this.hideSecrets());
      }
      for (const phase of ["qc", "zh"]) {
        this.clearModelOptions(phase);
        this.el(`${phase}-max-tokens`).max = this.el(`${phase}-provider`).value === "glm" ? "131072" : "393216";
        this.listen(phase + "-test", "click", () => this.modelAction(phase, "test"));
        this.listen(phase + "-models", "click", () => this.modelAction(phase, "models"));
        this.listen(phase + "-model-choice", "change", () => this.selectModelOption(phase));
        this.listen(phase + "-provider", "change", () => {
          this.clearModelOptions(phase); this.configDirty = true; this.invalidate(); this.update();
        });
        for (const field of ["provider", "model", "effort", "timeout", "max-tokens"]) {
          this.listen(`${phase}-${field}`, "input", () => {
            if (field === "provider") this.clearModelOptions(phase);
            if (field === "model") this.matchModelOption(phase);
            this.configDirty = true; this.invalidate(); this.update();
          });
        }
      }
      for (const id of ["glm-key", "deepseek-key"]) this.listen(id, "input", () => {
        this.configDirty = true; this.invalidate(); this.update();
      });
      for (const id of ["repo", "pythonw"]) this.listen(id, "input", () => {
        this.hideSecrets(); this.pathsDirty = true; this.invalidate(); this.update();
      });
      for (const id of ["workers", "chunk-parallel", "limit"]) this.listen(id, "input", () => { this.invalidate(); this.update(); });
      this.listen("translate", "change", () => { this.invalidate(); this.update(); });
      this.listen("mineru-key", "input", () => { this.invalidate(); this.update(); });
      if (selected) this.captureSelection();
      this.update();
      // Initial open is read-only. Only the explicit connect button can launch a service.
      await this.connect(false);
      if (!this.closed) this.timer = this.window.setInterval(() => { void this.tick(); }, 3000);
    }
    invalidate() {
      this.preview = null; this.startResult = null; this.startAttempted = false;
      this.text("operation", "范围或配置已改变，请重新预演");
      this.text("preview-text", "尚无有效预演。请先预演再确认开始。");
      this.el("preview-rows").replaceChildren();
    }
    update() {
      if (this.closed) return;
      const locked = this.busy || !!this.pending;
      const usable = this.connected && !this.pathsDirty;
      const ready = usable && this.configurationReady() && !this.configDirty && this.capabilities.includes("translation-policy-v1");
      for (const id of ["connect", "save-paths", "select-items", "reload-config"]) this.el(id).disabled = locked;
      this.el("connect").disabled = this.busy || this.pathsDirty;
      this.el("save-config").disabled = locked || !usable || this.active;
      this.el("save-keys").disabled = locked || !usable || this.active || !this.capabilities.includes("keys-v1");
      this.el("save-mineru").disabled = locked || !usable || this.active || !this.capabilities.includes("mineru-v1");
      this.el("reload-mineru").disabled = locked || !usable || !this.capabilities.includes("mineru-v1");
      this.el("reload-config").disabled = locked || !usable;
      this.el("preview").disabled = locked || !ready || !this.statusKnown || this.active || !this.keys?.length;
      this.el("discover").disabled = locked || !ready || !this.statusKnown || this.active;
      this.el("start").disabled = locked || !ready || !this.preview || !this.statusKnown || (this.active && !this.startAttempted);
      this.el("start").textContent = this.startResult ? "已提交（同一任务）" : "确认开始";
      for (const phase of ["qc", "zh"]) {
        for (const action of ["test", "models"]) this.el(`${phase}-${action}`).disabled = locked || !usable || this.active || !this.credentials[this.el(`${phase}-provider`).value];
        this.el(`${phase}-models`).disabled ||= !this.capabilities.includes("model-choices-v1");
        const options = this.modelOptions[phase];
        this.el(`${phase}-model-choice`).disabled = locked || !options?.models.length || options.provider !== this.el(`${phase}-provider`).value;
        this.el(`${phase}-max-tokens`).max = this.el(`${phase}-provider`).value === "glm" ? "131072" : "393216";
      }
      for (const id of ["repo", "pythonw", "workers", "chunk-parallel", "limit", "translate", "glm-key", "deepseek-key", "mineru-key",
        ...["qc", "zh"].flatMap(p => ["provider", "model", "effort", "timeout", "max-tokens"].map(f => `${p}-${f}`))]) {
        this.el(id).disabled = locked;
      }
      this.updateKeyDisplays();
    }
    async action(fn, allowPending = false) {
      if (this.closed || this.busy || (this.pending && !allowPending)) return;
      this.busy = true; this.update();
      try { await fn(); } catch (e) { if (!this.closed) this.error(e); }
      finally { this.busy = false; this.update(); }
    }
    async connect(launch) {
      return this.action(async () => {
        this.hideSecrets();
        if (this.pathsDirty) throw new Bridge.SafeError("PATH", "请先保存修改后的路径。");
        const keepDraft = this.configDirty;
        this.connected = false; this.statusKnown = false; this.configured = false;
        this.message(launch ? "正在连接 bridge；仅在未连接时请求启动服务…" : "正在只读检查已有 bridge…");
        try {
          const status = await this.client.connect(launch);
          if (this.closed) return;
          this.connected = true; this.renderStatus(status);
          this.text("connection", "已连接 127.0.0.1");
          // A config failure must not suppress the status panel or its polling.
          this.fillConfig(await this.client.getConfig(), true, keepDraft);
          if (this.capabilities.includes("mineru-v1")) this.fillMineru(await this.client.getMineru());
          else this.text("mineru-state", "本机服务仍是旧版，尚不能核实或更新 MinerU Key。");
          const currentSettings = ["translation-policy-v1", "model-choices-v1", "credential-reveal-v1"].every(c => this.capabilities.includes(c));
          this.message(currentSettings
            ? "bridge 已连接；可先保存 API Keys / MinerU Key，再填写模型并预演。"
            : "已连接旧版 bridge；新设置暂禁用。请先更新并重启空闲的本机服务，再重新连接。", !currentSettings);
        } catch (e) {
          if (!this.connected) this.text("connection", "未连接；状态暂不可用");
          throw e;
        }
      }, true);
    }
    savePaths() {
      return this.action(async () => {
        this.hideSecrets(); this.mineruConfigured = null;
        const value = this.host.setPaths({ repo: this.el("repo").value, pythonw: this.el("pythonw").value });
        this.epoch++;
        this.client.close(); this.client = this.host.createClient();
        this.pathsDirty = false; this.connected = false; this.configured = false; this.configDirty = false;
        this.statusKnown = false; this.report = "";
        this.el("repo").value = value.repo; this.el("pythonw").value = value.pythonw;
        this.el("glm-key").value = ""; this.el("deepseek-key").value = ""; this.el("mineru-key").value = "";
        this.capabilities = []; this.text("mineru-state", "尚未核实新目录的 MinerU 保存状态。");
        this.invalidate(); this.fillConfig({ configured: false, config: Bridge.defaults(), credentials: { glm: false, deepseek: false } }, false);
        this.text("connection", "路径已保存，请连接服务"); this.text("status-text", "尚未读取新目录的状态。");
        this.text("summary", "尚未读取状态"); this.text("report-path", this.reportHint());
        this.el("status-rows").replaceChildren(); this.message("已保存 Repo 与 Pythonw 两个路径。");
      });
    }
    captureSelection() {
      if (this.closed || this.busy || this.pending) return;
      try {
        const selected = this.host.getSelection();
        this.keys = selected.items.map(x => x.key);
        this.invalidate();
        this.text("selection", selected.items.map(x => `${x.key}  ${x.title}`).join("\n") || "未选中可同步的文献。空选择不会触发新增发现。");
        this.text("scope", `所选文献 ${this.keys.length} 篇${selected.ignored ? `；忽略 ${selected.ignored} 个无父文献条目` : ""}`);
      } catch (e) { this.keys = null; this.invalidate(); this.error(e); }
      this.update();
    }
    requireReady() {
      if (!this.connected || this.pathsDirty) throw new Bridge.SafeError("CONNECT", "请先保存路径并连接 bridge。");
      if (!this.capabilities.includes("translation-policy-v1")) throw new Bridge.SafeError("CAPABILITY", "本机 bridge 仍是旧版；请更新服务再预演，不能忽略本次翻译选项。");
      if (!this.configurationReady() || this.configDirty) throw new Bridge.SafeError("CONFIG", "请先保存所需模型配置与 Key；运行状态仍可查看。");
    }
    configurationReady(value = null) {
      const config = value ? value.config : this.savedConfig, credentials = value ? value.credentials : this.credentials;
      return !!config && ["qc", ...(this.el("translate").checked ? ["zh"] : [])].every(
        role => !!config[role]?.model && !!credentials[config[role]?.provider]);
    }
    previewScope(keys) {
      return this.action(async () => {
        this.requireReady();
        if (!Array.isArray(keys)) throw new Bridge.SafeError("SELECTION", "请先选择文献或点击检测新增。");
        this.renderStatus(await this.client.getStatus());
        if (this.closed) return;
        if (this.active) throw new Bridge.SafeError("ACTIVE", "已有任务运行，请查看当前进度。");
        const body = Bridge.previewBody({ keys, workers: Number(this.el("workers").value),
          chunk_parallel: Number(this.el("chunk-parallel").value), limit: Number(this.el("limit").value),
          translate: this.el("translate").checked });
        this.invalidate(); this.keys = [...body.keys];
        this.text("scope", keys.length ? `所选文献 ${keys.length} 篇` : "任意分类新增发现（由控制器基线确定）");
        if (!keys.length) this.text("selection", "扫描任意分类的新增文献；无有效发现基线时由控制器报告阻碍。");
        const id = await this.client.preview(body);
        if (this.closed) return;
        this.pending = { id, kind: "preview" };
        this.text("operation", `预演进行中 · ${id}`); this.message("正在预演，尚未启动同步。");
      });
    }
    async tick() {
      if (this.closed || this.ticking || this.busy || !this.connected || this.pathsDirty) return;
      this.ticking = true;
      const epoch = this.epoch;
      let readingOperation = false;
      try {
        this.renderStatus(await this.client.getStatus(), epoch);
        if (this.closed || epoch !== this.epoch) return;
        if (this.pending) {
          const pending = this.pending;
          readingOperation = true;
          const result = await this.client.operation(pending.id);
          if (this.closed || epoch !== this.epoch || pending !== this.pending) return;
          if (result.status !== "running") {
            this.pending = null;
            if (result.status === "failed") {
              if (pending.kind === "preview") {
                this.preview = null;
                this.text("operation", `操作失败 · ${pending.id}`);
                this.message(`操作失败：${this.client.redact(result.error || "请查看报告")}\n${this.reportHint()}`, true);
              } else {
                const detail = result.error === "model_listing_not_supported"
                  ? "当前服务不支持模型列表查询；请更新到新版候选列表，或手填模型 ID。Key 保存状态未改变。"
                  : `模型操作失败：${this.client.redact(result.error || "请检查所选服务商、模型及权限")}`;
                this.text("model-result", detail); this.message(detail, true);
              }
            } else if (pending.kind === "preview") this.renderPreview(result.result);
            else this.renderModelResult(pending, result.result);
          }
        }
      } catch (e) {
        if (!this.closed && epoch === this.epoch) {
          this.error(e);
          if (readingOperation && e.code === "HTTP") {
            // Expired operations must release the UI so the user can preview again.
            this.pending = null; this.preview = null;
            this.text("operation", "操作已失效，请重新预演或测试");
          } else {
            this.hideSecrets();
            this.statusKnown = false;
            // Bounded failure: explicit reconnect is required, no endless auth retries.
            this.connected = false; this.text("connection", "连接中断，请手动重新连接");
          }
        }
      } finally { this.ticking = false; this.update(); }
    }
    renderStatus(status, epoch = this.epoch) {
      if (this.closed || epoch !== this.epoch) return;
      this.active = status.active; this.statusKnown = true;
      this.capabilities = Array.isArray(status.capabilities) ? status.capabilities : [];
      this.text("status-text", status.text);
      const v = status.view;
      if (!v) {
        this.text("summary", status.active ? "已有后台任务；详细进度尚未提供" : "当前无运行详情");
        this.report = ""; this.el("status-rows").replaceChildren();
      } else {
        this.report = typeof v.report === "string" ? v.report : "";
        this.text("summary", `${v.status_text || v.status || "状态未知"} · 任务 ${v.id || "—"} · ${v.phase_label || v.phase || "—"}` +
          ` · 总耗时 ${duration(v.elapsed_seconds)} · 阶段 ${duration(v.phase_elapsed_seconds)} · 验收 ${v.accepted ?? "—"}/${v.total ?? "—"}` +
          ` · 索引 ${v.index_status || "—"} · Git ${v.git_status || "—"}`);
        this.rows("status-rows", (Array.isArray(v.papers) ? v.papers : []).map(p => [
          p.citekey || p.key, p.title, p.phase_label || p.phase, duration(p.phase_elapsed_seconds ?? p.elapsed_seconds),
          `${p.accepted === true ? "已验收" : "未验收"}${p.note ? " · " + p.note : ""}`
        ]));
        if (["failed", "partial", "interrupted", "blocked"].includes(v.status)) {
          this.message(`任务需要处理：${v.status_text || v.status}\n${this.reportHint()}`, true);
        }
      }
      this.text("report-path", this.reportHint()); this.update();
    }
    rows(id, rows) {
      const target = this.el(id); target.replaceChildren();
      for (const values of rows) {
        const tr = this.doc.createElementNS(htmlNS, "tr");
        for (const value of values) {
          const td = this.doc.createElementNS(htmlNS, "td");
          td.textContent = this.client.redact(value ?? "—"); tr.appendChild(td);
        }
        target.appendChild(tr);
      }
    }
    renderPreview(result) {
      if (!result || !Bridge.RUN_ID.test(result.preview_id) || typeof result.text !== "string" ||
          !Array.isArray(result.items) || !Array.isArray(result.deferred)) {
        throw new Bridge.SafeError("PROTOCOL", "预演响应不完整，请检查 bridge 合同。");
      }
      this.preview = result; this.startResult = null;
      this.text("preview-text", result.text);
      const row = (p, kind) => [kind, p.citekey || p.key, p.title, Array.isArray(p.blocked) ? p.blocked.join("；") : p.reason || p.note || "—"];
      this.rows("preview-rows", [...result.items.map(p => row(p, "计划条目")), ...result.deferred.map(p => row(p, "暂缓"))]);
      this.text("operation", `预演完成 · ${result.preview_id} · 计划 ${result.items.length} / 暂缓 ${result.deferred.length}`);
      if (!result.items.length) { this.preview = null; this.message("预演完成，但没有可执行条目；请查看暂缓原因。"); }
      else this.message("预演已完成。核对计划和暂缓条目后，可点击“确认开始”。");
    }
    start() {
      return this.action(async () => {
        this.requireReady();
        if (!this.preview) throw new Bridge.SafeError("PREVIEW", "请先完成预演。");
        if (this.startResult) {
          this.message(`同一预演已提交，任务 ${this.startResult.run_id}；不会重复启动。`); return;
        }
        const id = this.preview.preview_id;
        // Refresh both server gates immediately before the irreversible confirmation.
        this.renderStatus(await this.client.getStatus());
        const current = await this.client.getConfig();
        if (this.closed) return;
        if (!this.configurationReady(current)) { this.fillConfig(current); throw new Bridge.SafeError("CONFIG", "服务尚未完整配置，不能开始同步。"); }
        if (this.active && !this.startAttempted) throw new Bridge.SafeError("ACTIVE", "已有任务运行，请查看状态。");
        const yes = this.window.confirm(`确认执行预演 ${id}？\n计划条目 ${this.preview.items.length}，暂缓 ${this.preview.deferred.length}。\n` +
          (this.el("translate").checked ? "本次：原文、QC、翻译（中文自动跳过）及收尾。" : "本次：原文、QC 及收尾，不新增译文。") +
          "关闭本面板不会停止任务，请保持 Zotero 运行。\n是否开始？");
        if (!yes || this.closed) return;
        this.startAttempted = true;
        this.startResult = await this.client.start(id);
        if (this.closed) return;
        this.message(`${this.startResult.started ? "已提交后台启动" : "已关联既有任务"}：${this.startResult.run_id}。这不表示完整成功，请查看验收与报告。`);
        this.renderStatus(await this.client.getStatus());
      });
    }
    readModel(phase) {
      return { provider: this.el(`${phase}-provider`).value, model: this.el(`${phase}-model`).value,
        reasoning_effort: this.el(`${phase}-effort`).value,
        timeout: Number(this.el(`${phase}-timeout`).value), max_tokens: Number(this.el(`${phase}-max-tokens`).value) };
    }
    fillConfig(value, verified = true, preserveDraft = false) {
      if (this.closed) return;
      this.configured = value.configured; this.credentials = value.credentials; this.configDirty = preserveDraft;
      this.credentialsVerified = verified;
      this.savedConfig = value.config;
      for (const phase of preserveDraft ? [] : ["qc", "zh"]) {
        for (const [field, key] of [["provider", "provider"], ["model", "model"], ["effort", "reasoning_effort"],
          ["timeout", "timeout"], ["max-tokens", "max_tokens"]]) this.el(`${phase}-${field}`).value = value.config[phase][key];
        if (this.modelOptions[phase]?.provider !== value.config[phase].provider) this.clearModelOptions(phase);
        this.matchModelOption(phase);
      }
      this.text("config-state", !verified ? "请先点击顶部“连接 / 启动服务”；连接后才能保存模型配置。"
        : preserveDraft ? "已连接；保留尚未保存的输入，请点击“保存模型配置”。"
        : value.configured ? "配置已保存。QC 与 ZH 独立选择；保存不等于已验证模型可用。" : "尚未完整配置；可先仅保存 Key，再填 QC 与 ZH 的模型 ID。运行状态仍可查看。");
      this.text("credentials", verified
        ? `GLM：${value.credentials.glm ? "已保存" : "未保存"}；DeepSeek：${value.credentials.deepseek ? "已保存" : "未保存"}（本机服务已核实）`
        : "尚未连接本机服务，无法核实密钥是否保存；输入框有内容不代表已保存。");
      this.update();
    }
    saveConfig(keysOnly = false) {
      return this.action(async () => {
        this.hideSecrets();
        if (!this.connected || this.pathsDirty) throw new Bridge.SafeError("CONNECT", "请先连接 bridge；尚未发送，输入保留。");
        // All local checks precede clearing passwords or any network request.
        const normalized = keysOnly ? null : Bridge.config({ schema: 1, qc: this.readModel("qc"), zh: this.readModel("zh") });
        const keys = Bridge.keyUpdates({ glm: this.el("glm-key").value, deepseek: this.el("deepseek-key").value });
        if (keysOnly && !Object.keys(keys).length) { this.message("未填写新 Key，已有值保持不变。"); return; }
        this.el("glm-key").value = ""; this.el("deepseek-key").value = "";
        const keepModelDraft = keysOnly && (this.readModel("qc").model !== this.savedConfig?.qc?.model ||
          JSON.stringify(this.readModel("qc")) !== JSON.stringify(this.savedConfig?.qc) ||
          JSON.stringify(this.readModel("zh")) !== JSON.stringify(this.savedConfig?.zh));
        try {
          this.invalidate();
          const value = keysOnly ? await this.client.saveKeys(keys) : await this.client.saveConfig(normalized, keys);
          if (this.closed) return;
          this.fillConfig(value, true, keepModelDraft);
          this.message(`${keysOnly ? "API Keys" : "模型配置"}已由本机服务确认保存；为安全清空密码框，留空保留原值。保存不验证有效期。`);
        } catch (e) {
          this.text("credentials", "本次保存未获确认；密码框清空不代表保存成功。请点击“重新读取配置”核实保存状态。");
          throw e;
        } finally { keys.glm = ""; keys.deepseek = ""; }
      });
    }
    fillMineru(value) {
      this.mineruConfigured = value.configured;
      const labels = { environment: "环境变量（优先于已保存 Key）", encrypted: "本机加密保存", legacy_file: "已有本机密钥文件", missing: "未配置" };
      this.text("mineru-state", `MinerU：${value.configured ? "已配置" : "未配置"}；当前来源：${labels[value.source]}。` +
        (value.source === "environment" ? "如需使用这里保存的新 Key，请先移除启动服务时的 MINERU_API_TOKEN 环境变量并重启服务。" : "") + "仅核实保存状态，未验证有效期。");
      this.updateKeyDisplays();
    }
    saveMineru() {
      return this.action(async () => {
        this.hideSecrets();
        if (!this.connected || this.pathsDirty) throw new Bridge.SafeError("CONNECT", "请先连接 bridge；尚未发送，输入保留。");
        let key = Bridge.keyUpdates({ mineru: this.el("mineru-key").value }, ["mineru"]).mineru;
        if (!key) { this.message("未填写新 MinerU Key，已有值保持不变。"); return; }
        this.el("mineru-key").value = ""; this.invalidate();
        try {
          this.fillMineru(await this.client.saveMineru(key));
          this.message("MinerU Key 已由本机服务确认加密保存；密码框已清空。仅用于后续解析，不会启动同步；未验证有效期。");
        } catch (e) {
          this.text("mineru-state", "本次保存未获确认；输入框清空不代表成功。请点击“核实保存状态”。");
          throw e;
        } finally { key = ""; }
      });
    }
    reloadConfig() {
      return this.action(async () => {
        this.hideSecrets();
        this.invalidate();
        this.el("glm-key").value = ""; this.el("deepseek-key").value = "";
        this.fillConfig(await this.client.getConfig());
        this.message("已重新读取模型配置。");
      });
    }
    modelAction(phase, kind) {
      return this.action(async () => {
        if (!this.connected || this.pathsDirty) throw new Bridge.SafeError("CONNECT", "请先连接 bridge。");
        if (kind === "models" && !this.capabilities.includes("model-choices-v1")) throw new Bridge.SafeError("CAPABILITY", "本机服务尚未支持下拉选项；请更新空闲的 bridge 后重新连接，或手填模型 ID。");
        const model = this.readModel(phase);
        if (!this.credentials[model.provider]) throw new Bridge.SafeError("CONFIG", "请先保存所选 provider 的密钥。");
        const id = kind === "models" ? await this.client.models(model.provider) : await this.client.test(model);
        if (this.closed) return;
        this.pending = { id, kind, phase, provider: model.provider }; this.message("模型请求已提交，等待结果…");
        this.text("model-result", `操作 ${id} · ${kind === "models" ? "读取模型列表" : "测试模型"}`);
      });
    }
    renderModelResult(pending, result) {
      if (pending.kind === "models") {
        const choices = Bridge.modelChoices(result, pending.provider);
        if (this.el(pending.phase + "-provider").value !== pending.provider) {
          this.message("服务商已改变，丢弃旧模型列表；当前模型未改动。"); return;
        }
        this.modelOptions[pending.phase] = choices;
        const select = this.el(pending.phase + "-model-choice"); select.replaceChildren();
        this.appendOption(select, "", "请选择；也可保留下方手填模型");
        for (const id of choices.models) this.appendOption(select, id, id);
        this.matchModelOption(pending.phase);
        const source = choices.source === "bundled_catalog" ? "内置官方文档候选（不是账号可用清单）" : "服务商 API 返回的模型列表";
        const note = `${source}；${choices.models.length} 项。${choices.notice}`;
        this.text(pending.phase + "-model-notice", note);
        this.text("model-result", `${pending.phase.toUpperCase()}：${note}\n请在该角色的“模型选项”下拉框中选择，然后保存模型配置。`);
        this.message("模型选项已载入下拉框；未自动改模型或启动同步。"); this.update(); return;
      }
      // Drop credential-shaped fields even if a faulty bridge returns them.
      const filtered = JSON.stringify(result, (key, value) =>
        /token|secret|password|authorization|api.?key|credential|headers|request|raw/i.test(key) ? "[已隐藏]" : value, 2);
      this.text("model-result", `${pending.phase.toUpperCase()} ${pending.kind === "models" ? "模型列表" : "测试结果"}\n${filtered ?? "（空结果）"}`);
      this.message("模型操作完成；结果仅说明本次模型请求，不代表文献同步完成。");
    }
    appendOption(select, value, label) {
      const option = this.doc.createElementNS(htmlNS, "option"); option.value = value;
      option.textContent = this.client.redact(label); select.appendChild(option);
    }
    clearModelOptions(phase) {
      this.modelOptions[phase] = null;
      const select = this.el(phase + "-model-choice"); select.replaceChildren();
      this.appendOption(select, "", "请先获取模型选项"); select.value = "";
      this.text(phase + "-model-notice", "下拉选项尚未获取；可手填模型 ID。切换服务商后请重新核对模型。");
    }
    matchModelOption(phase) {
      const choices = this.modelOptions[phase], input = this.el(phase + "-model").value;
      this.el(phase + "-model-choice").value = choices?.models.includes(input) ? input : "";
    }
    selectModelOption(phase) {
      const choices = this.modelOptions[phase], value = this.el(phase + "-model-choice").value;
      if (!value || !choices || choices.provider !== this.el(phase + "-provider").value || !choices.models.includes(value)) return;
      this.el(phase + "-model").value = value; this.configDirty = true; this.invalidate(); this.update();
      this.message(`已选择 ${phase.toUpperCase()} 模型；请保存模型配置。未调用或测试该模型。`);
    }
    updateKeyDisplays() {
      if (this.closed) return;
      for (const p of ["glm", "deepseek", "mineru"]) {
        const known = this.connected && !this.pathsDirty && (p === "mineru" ? this.mineruConfigured !== null : this.credentialsVerified);
        const saved = known && (p === "mineru" ? this.mineruConfigured : this.credentials[p]);
        this.el(p + "-key").placeholder = !known ? "保存状态尚未核实" : saved ? "••••••••（已保存；留空保留）" : "尚未保存，请粘贴新 Key";
        const shown = !this.el(p + "-revealed").hidden;
        this.el(p + "-reveal").disabled = shown ? false : this.busy || !!this.pending || !saved || !this.capabilities.includes("credential-reveal-v1");
        this.el(p + "-reveal").textContent = shown ? "隐藏 Key" : p === "mineru" ? "显示当前生效 Key" : "显示已存 Key";
        this.el(p + "-reveal").setAttribute("aria-expanded", String(shown));
      }
    }
    hideSecrets() {
      this.revealEpoch++;
      if (this.revealTimer !== null) this.window.clearTimeout(this.revealTimer);
      this.revealTimer = null;
      for (const p of ["glm", "deepseek", "mineru"]) {
        this.el(p + "-revealed").value = ""; this.el(p + "-revealed").hidden = true;
        this.client.forgetRevealed(p);
      }
      this.updateKeyDisplays();
    }
    revealSecret(provider) {
      if (!this.el(provider + "-revealed").hidden) { this.hideSecrets(); return; }
      return this.action(async () => {
        if (!this.connected || this.pathsDirty || !this.capabilities.includes("credential-reveal-v1")) throw new Bridge.SafeError("CREDENTIAL", "请连接支持密钥显示的新版本机服务。");
        this.hideSecrets();
        if (!this.window.confirm(`临时显示 ${provider.toUpperCase()} 已保存 / 当前生效的 Key？\n请确认没有截图、录屏或共享屏幕。30 秒后或切换窗口时隐藏；不保存任何改动。`)) return;
        const epoch = this.revealEpoch;
        let value;
        try {
          value = await this.client.revealKey(provider);
          if (this.closed || epoch !== this.revealEpoch || this.doc.hidden || (this.doc.hasFocus && !this.doc.hasFocus())) return;
          this.el(provider + "-revealed").value = value.key;
          this.el(provider + "-revealed").hidden = false;
          this.revealTimer = this.window.setTimeout(() => this.hideSecrets(), 30000);
          this.message("已临时显示所选 Key；30 秒后或切换窗口自动隐藏。输入新 Key 的框未改动。");
        } finally {
          if (value) value.key = "";
          if (this.el(provider + "-revealed").hidden) this.client.forgetRevealed(provider);
        }
      });
    }
    close() {
      if (this.closed) return;
      this.hideSecrets();
      this.closed = true; this.epoch++;
      if (this.timer !== null) this.window.clearInterval(this.timer);
      for (const [el, event, handler] of this.handlers) el.removeEventListener(event, handler);
      this.handlers = []; this.pending = null;
      this.el("glm-key").value = ""; this.el("deepseek-key").value = ""; this.el("mineru-key").value = "";
      this.client.close(); this.host.panelClosed?.(this.window);
      // No HTTP request, no process termination. Worker ownership belongs to bridge.
    }
  }
  return { Controller, duration };
})();
if (typeof module !== "undefined") module.exports = LibrarySyncPanel;
else {
  window.addEventListener("DOMContentLoaded", async () => {
    const { host, selected } = window.arguments[0];
    const controller = new LibrarySyncPanel.Controller(window, host, host.createClient());
    window.librarySyncController = controller;
    window.addEventListener("unload", () => controller.close(), { once: true });
    await controller.init(selected);
  }, { once: true });
}
