/* Pure protocol layer. Transport and filesystem access are injected for offline tests. */
var LibrarySyncBridge = (() => {
  "use strict";
  const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
  const ITEM_KEY = /^[A-Z0-9]{8}$/;
  const RUN_ID = /^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$/;
  const PROVIDERS = ["glm", "deepseek"];
  const EFFORTS = ["default", "none", "low", "high", "max"];
  class SafeError extends Error {
    constructor(code, message) { super(message); this.name = "SafeError"; this.code = code; }
  }
  const fail = (code, message) => { throw new SafeError(code, message); };
  const object = x => x !== null && typeof x === "object" && !Array.isArray(x);
  function integer(x, min, max, label) {
    if (!Number.isInteger(x) || x < min || x > max) fail("INPUT", `${label}须为 ${min}–${max} 的整数。`);
    return x;
  }
  function paths(value) {
    const absolute = /^[A-Za-z]:\\/;
    const clean = p => typeof p === "string" && absolute.test(p) &&
      !/[\x00-\x1f"<>|?*]/.test(p) && !p.slice(2).includes(":") &&
      !p.split("\\").some(s => s === ".." || s === "." || /[. ]$/.test(s));
    const repo = String(value?.repo || "").trim().replaceAll("/", "\\").replace(/\\+$/, "");
    const pythonw = String(value?.pythonw || "").trim().replaceAll("/", "\\");
    if (!clean(repo) || !clean(pythonw) || !/\\pythonw\.exe$/i.test(pythonw)) {
      fail("PATH", "请输入 Windows 本地绝对路径；Python 路径必须指向 pythonw.exe。不要输入命令或引号。");
    }
    return { repo, pythonw };
  }
  function descriptor(value) {
    if (!object(value) || value.schema !== 1 || value.host !== "127.0.0.1" ||
        !Number.isInteger(value.port) || value.port < 1024 || value.port > 65535 ||
        !Number.isSafeInteger(value.pid) || value.pid < 1 ||
        typeof value.token !== "string" || !/^[\x21-\x7e]{16,512}$/.test(value.token)) {
      fail("DESCRIPTOR", "bridge 连接文件无效：须为 schema 1、127.0.0.1、合法端口、PID 和随机 token。");
    }
    // Never expose this object in UI, errors, prefs or logging.
    return { schema: 1, host: "127.0.0.1", port: value.port, token: value.token, pid: value.pid };
  }
  function model(value) {
    if (!object(value) || !PROVIDERS.includes(value.provider) ||
        !EFFORTS.includes(value.reasoning_effort) || typeof value.model !== "string" ||
        !/^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$/.test(value.model.trim())) {
      fail("INPUT", "请填写有效模型名称，并选择 provider 与 reasoning effort。");
    }
    return { provider: value.provider, model: value.model.trim(), reasoning_effort: value.reasoning_effort };
  }
  function config(value) {
    if (!object(value) || value.schema !== 1) fail("INPUT", "模型配置 schema 必须为 1。");
    const result = { schema: 1 };
    for (const phase of ["qc", "zh"]) {
      if (typeof value[phase]?.model !== "string" || !value[phase].model.trim()) {
        fail("INPUT", `请填写${phase === "qc" ? "质检 QC" : "翻译 ZH"}的模型 ID；若只想先存密钥，请点击“仅保存 API Keys”。本次尚未发送，输入框保留。`);
      }
      result[phase] = { ...model(value[phase]),
        timeout: integer(value[phase].timeout, 1, 1500, "timeout"),
        max_tokens: integer(value[phase].max_tokens, 1, value[phase].provider === "glm" ? 131072 : 393216, "max_tokens") };
    }
    return result;
  }
  function defaults() {
    const phase = () => ({ provider: "glm", model: "", reasoning_effort: "default", timeout: 1500, max_tokens: 32768 });
    return { schema: 1, qc: phase(), zh: phase() };
  }
  function publicConfig(value) {
    if (!object(value) || typeof value.configured !== "boolean" || !object(value.credentials) ||
        !PROVIDERS.every(p => typeof value.credentials[p] === "boolean") ||
        !(value.config === null && !value.configured || object(value.config) && value.config.schema === 1)) {
      fail("PROTOCOL", "bridge 配置响应格式不符。");
    }
    // Unconfigured servers may return empty model names. Only keep public fields.
    const result = defaults();
    for (const phase of ["qc", "zh"]) {
      if (value.config === null) break;
      const row = value.config[phase];
      if (!object(row) || !PROVIDERS.includes(row.provider) || !EFFORTS.includes(row.reasoning_effort) ||
          typeof row.model !== "string" || !Number.isInteger(row.timeout) || !Number.isInteger(row.max_tokens)) {
        fail("PROTOCOL", "bridge 模型配置响应格式不符。");
      }
      for (const k of Object.keys(result[phase])) result[phase][k] = row[k];
    }
    return { configured: value.configured, config: result,
      credentials: { glm: value.credentials.glm, deepseek: value.credentials.deepseek } };
  }
  function status(value) {
    if (!object(value) || typeof value.active !== "boolean" ||
        !(value.view === null || object(value.view)) || typeof value.text !== "string") {
      fail("PROTOCOL", "bridge 状态响应格式不符。");
    }
    return value;
  }
  function previewBody(value) {
    if (!object(value) || !Array.isArray(value.keys) || value.keys.length > 25 || !value.keys.every(k => typeof k === "string" && ITEM_KEY.test(k))) {
      fail("INPUT", "最多选择 25 篇文献；key 必须为 8 位大写字母/数字，空列表仅用于检测新增。");
    }
    const translate = value.translate === undefined ? true : value.translate;
    if (typeof translate !== "boolean") fail("INPUT", "翻译选项必须为布尔值。");
    return { keys: [...new Set(value.keys)], translate, workers: integer(value.workers, 1, 4, "workers"),
      chunk_parallel: integer(value.chunk_parallel, 1, 2, "chunk_parallel"), limit: integer(value.limit, 0, 25, "limit") };
  }
  function route(method, path) {
    const allowed = method === "GET"
      ? ["/v1/status", "/v1/config", "/v1/mineru"].includes(path) || (path.startsWith("/v1/operations/") && UUID.test(path.slice(15)))
      : method === "POST" && ["/v1/config", "/v1/keys", "/v1/mineru", "/v1/credentials/reveal", "/v1/test", "/v1/models", "/v1/preview", "/v1/start"].includes(path);
    if (!allowed) fail("ROUTE", "拒绝协议以外的 bridge 请求。");
  }
  function keyUpdates(keys, providers = PROVIDERS) {
    if (!object(keys) || Object.keys(keys).some(p => !providers.includes(p))) fail("INPUT", "密钥字段无效。");
    const sanitized = {};
    for (const p of providers) {
      if (keys[p] === undefined || keys[p] === "") continue;
      if (typeof keys[p] !== "string") fail("INPUT", "密钥格式无效；未发送。");
      const value = keys[p].trim();
      if (!value) continue;
      if (!/^[\x21-\x7e]{1,4096}$/.test(value)) fail("INPUT", "密钥格式无效：请只粘贴 Key，不要包含内部空格、换行或说明文字。未发送，输入保留。");
      sanitized[p] = value;
    }
    return sanitized;
  }
  function mineruStatus(value) {
    if (!object(value) || typeof value.configured !== "boolean" || typeof value.saved !== "boolean" ||
        !["environment", "encrypted", "legacy_file", "missing"].includes(value.source)) fail("PROTOCOL", "MinerU 保存状态响应格式不符。");
    return { configured: value.configured, saved: value.saved, source: value.source };
  }
  function modelChoices(value, provider) {
    if (!object(value) || value.provider !== provider || !PROVIDERS.includes(provider) ||
        !["provider_api", "bundled_catalog"].includes(value.source) || !Array.isArray(value.models) ||
        value.models.length > 512 || !value.models.every(m => typeof m === "string" && /^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$/.test(m)) ||
        typeof value.notice !== "string" || value.notice.length > 1000) fail("MODEL", "模型选项响应无效；当前模型未改动。");
    return { provider, models: [...new Set(value.models)], source: value.source, notice: value.notice };
  }
  class Client {
    constructor(io, getPaths) {
      this.io = io; this.getPaths = getPaths; this.session = null; this.connecting = null;
      this.closed = false; this.sensitive = new Set(); this.revealedSensitive = new Map();
    }
    redact(value) {
      let text = String(value ?? "");
      for (const secret of [...this.sensitive, ...this.revealedSensitive.values()]) text = text.split(secret).join("[已隐藏]");
      return text.replace(/\bsk-[A-Za-z0-9_-]+/g, "[已隐藏]")
        .replace(/((?:token|api[_ -]?key|authorization|X-Library-Sync-Token)\s*[=:]\s*)[^\s,;]+/gi, "$1[已隐藏]");
    }
    ensureOpen() { if (this.closed) fail("CLOSED", "面板已关闭。"); }
    async readDescriptor() {
      this.ensureOpen();
      const p = paths(this.getPaths());
      let data;
      try { data = await this.io.readJSON(p.repo + "\\.secrets\\plugin_bridge.json"); }
      catch (e) {
        this.ensureOpen();
        if (e?.code === "MISSING") fail("MISSING", "尚无 bridge 连接文件。请点击“连接 / 启动服务”。");
        fail("DESCRIPTOR", "无法读取 bridge 连接文件；请检查路径、权限与 JSON 格式。");
      }
      this.ensureOpen();
      const parsed = descriptor(data);
      this.sensitive.add(parsed.token);
      return parsed;
    }
    async request(method, path, body) {
      route(method, path);
      this.ensureOpen();
      if (!this.session) {
        const loaded = await this.readDescriptor();
        this.ensureOpen();
        this.session = loaded;
      }
      for (let attempt = 0; attempt < 2; attempt++) {
        this.ensureOpen();
        const current = this.session;
        if (!current) fail("CLOSED", "连接已释放，请重新连接。");
        let response;
        try {
          response = await this.io.request(`http://127.0.0.1:${current.port}${path}`, {
            method, headers: { "X-Library-Sync-Token": current.token, "Content-Type": "application/json" },
            body: body === undefined ? undefined : JSON.stringify(body),
            redirect: "error", credentials: "omit", cache: "no-store"
          });
        } catch (e) {
          // An adapter failure is not evidence that the server is down.
          if (e instanceof SafeError && ["TRANSPORT", "REDIRECT", "RESPONSE"].includes(e.code)) throw e;
          fail("NETWORK", "bridge 无响应或请求超时。请重新连接并查看状态；未自动重发写入请求。");
        }
        if (this.closed) fail("CLOSED", "面板已关闭。");
        if ([401, 403].includes(response.status)) {
          if (attempt === 0) {
            const refreshed = await this.readDescriptor();
            this.ensureOpen();
            this.session = refreshed;
            continue;
          }
          fail("AUTH", "bridge 授权已失效；重新读取后仍未通过，请检查服务后手动连接。");
        }
        // The bridge owns safe_error(); display only its short {error} field after redaction.
        if (response.status < 200 || response.status >= 300) {
          if (path === "/v1/credentials/reveal") fail("CREDENTIAL", "无法显示已存 Key；请核实保存状态及服务版本。未修改任何密钥。");
          const detail = response.status === 400 && typeof response.data?.error === "string"
            ? "：" + this.redact(response.data.error.slice(0, 1000)) : "；请查看状态与报告目录。";
          fail("HTTP", `bridge 请求失败（HTTP ${Number(response.status) || 0}）${detail}`);
        }
        if (!object(response.data)) fail("PROTOCOL", "bridge 返回了无效 JSON 对象。");
        return response.data;
      }
    }
    async connect(launch = false) {
      if (this.connecting) return this.connecting;
      this.connecting = this._connect(launch);
      try { return await this.connecting; } finally { this.connecting = null; }
    }
    async _connect(launch) {
      this.session = null;
      try { return await this.getStatus(); }
      catch (e) {
        if (!launch || !["MISSING", "NETWORK"].includes(e.code)) throw e;
      }
      if (this.closed) fail("CLOSED", "面板已关闭。");
      const p = paths(this.getPaths());
      try { await this.io.launch(p.pythonw, [p.repo + "\\tools\\library_plugin_bridge.py", "--serve", "--apply"]); }
      catch (_) { fail("LAUNCH", "无法启动 pythonw bridge。请核对 Pythonw、Repo 和 bridge 脚本是否存在。"); }
      // Launch is not success. Confirm a live, authenticated status endpoint.
      for (let attempt = 0; attempt < 8; attempt++) {
        if (this.closed) fail("CLOSED", "面板已关闭；已启动的服务仍独立运行。");
        await this.io.sleep(500);
        this.session = null;
        try { return await this.getStatus(); }
        catch (e) { if (!["MISSING", "NETWORK"].includes(e.code)) throw e; }
      }
      fail("LAUNCH", "已请求启动进程，但尚未确认 bridge 可用。请查看报告目录并手动重连；这不表示同步成功。");
    }
    async getStatus() { return status(await this.request("GET", "/v1/status")); }
    async getConfig() { return publicConfig(await this.request("GET", "/v1/config")); }
    async getMineru() { return mineruStatus(await this.request("GET", "/v1/mineru")); }
    async saveConfig(value, keys) {
      this.ensureOpen();
      const normalized = config(value), sanitized = keyUpdates(keys);
      for (const secret of Object.values(sanitized)) this.sensitive.add(secret);
      return publicConfig(await this.request("POST", "/v1/config", { config: normalized, keys: sanitized }));
    }
    async saveKeys(keys) {
      this.ensureOpen();
      const sanitized = keyUpdates(keys);
      for (const secret of Object.values(sanitized)) this.sensitive.add(secret);
      return publicConfig(await this.request("POST", "/v1/keys", { keys: sanitized }));
    }
    async saveMineru(value) {
      this.ensureOpen();
      const key = keyUpdates({ mineru: value }, ["mineru"]).mineru || "";
      if (key) this.sensitive.add(key);
      return mineruStatus(await this.request("POST", "/v1/mineru", { key }));
    }
    async revealKey(provider) {
      if (![...PROVIDERS, "mineru"].includes(provider)) fail("INPUT", "不支持的密钥类型。");
      try {
        const value = await this.request("POST", "/v1/credentials/reveal", { provider, confirm: true });
        this.ensureOpen();
        if (!object(value) || value.provider !== provider || typeof value.key !== "string" ||
            !/^[\x21-\x7e]{1,4096}$/.test(value.key) ||
            !["encrypted", "legacy_file", "environment"].includes(value.source)) {
          fail("CREDENTIAL", "已存 Key 响应无效；未显示，未修改任何密钥。");
        }
        this.revealedSensitive.set(provider, value.key);
        return { provider, key: value.key, source: value.source };
      } catch (_) {
        // Never render the response, exception detail, or a secret-shaped field.
        fail("CREDENTIAL", "无法显示已存 Key；请核实保存状态及服务版本。未修改任何密钥。");
      }
    }
    forgetRevealed(provider) { this.revealedSensitive.delete(provider); }
    async operationRequest(path, body) {
      const result = await this.request("POST", path, body);
      if (!UUID.test(result.operation)) fail("PROTOCOL", "bridge 未返回有效 operation UUID。");
      return result.operation;
    }
    preview(value) { return this.operationRequest("/v1/preview", previewBody(value)); }
    test(value) { return this.operationRequest("/v1/test", model(value)); }
    models(provider) {
      if (!PROVIDERS.includes(provider)) fail("INPUT", "请选择有效 provider。");
      return this.operationRequest("/v1/models", { provider });
    }
    async operation(id) {
      if (!UUID.test(id)) fail("INPUT", "无效 operation UUID。");
      const result = await this.request("GET", "/v1/operations/" + id);
      if (!["running", "completed", "failed"].includes(result.status)) fail("PROTOCOL", "bridge 操作状态无效。");
      return result;
    }
    async start(previewId) {
      if (!RUN_ID.test(previewId)) fail("INPUT", "缺少有效预演 ID，请先预演。");
      const result = await this.request("POST", "/v1/start", { preview_id: previewId, confirm: true });
      if (!RUN_ID.test(result.run_id) || typeof result.started !== "boolean") fail("PROTOCOL", "bridge 未返回有效 run_id 和 started。");
      return { run_id: result.run_id, started: result.started };
    }
    close() { this.closed = true; this.session = null; this.sensitive.clear(); this.revealedSensitive.clear(); }
  }
  return { Client, SafeError, paths, descriptor, config, defaults, previewBody, model, keyUpdates, modelChoices, UUID, ITEM_KEY, RUN_ID };
})();
if (typeof module !== "undefined") module.exports = LibrarySyncBridge;
