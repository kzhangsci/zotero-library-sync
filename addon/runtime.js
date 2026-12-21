/* Privileged Gecko adapter. It never uses Zotero.HTTP (which may debug-log bodies). */
LibrarySync = {
  panel: null,
  windows: new Map(),
  sourceWindow: null,
  init() { this.sourceWindow = null; },
  getPaths() {
    return {
      repo: Zotero.Prefs.get("extensions.library-sync.repo", true),
      pythonw: Zotero.Prefs.get("extensions.library-sync.pythonw", true)
    };
  },
  setPaths(value) {
    const p = LibrarySyncBridge.paths(value);
    Zotero.Prefs.set("extensions.library-sync.repo", p.repo, true);
    Zotero.Prefs.set("extensions.library-sync.pythonw", p.pythonw, true);
    return p;
  },
  createClient() {
    return new LibrarySyncBridge.Client({
      async readJSON(path) {
        if (!await IOUtils.exists(path)) throw { code: "MISSING" };
        const info = await IOUtils.stat(path);
        if (info.size > 8192) throw new Error("Descriptor size rejected");
        return JSON.parse(await IOUtils.readUTF8(path));
      },
      async request(url, options) {
        // A dedicated fetch avoids logging request bodies, keys and token headers.
        // Refuse redirects before a credential-bearing request can be forwarded.
        const controller = new Services.appShell.hiddenDOMWindow.AbortController();
        const timeout = setTimeout(() => controller.abort(), 10000);
        try {
          const response = await fetch(url, { ...options, signal: controller.signal, referrerPolicy: "no-referrer" });
          if (!response.ok && response.status !== 400) return { status: response.status, data: null };
          const text = await response.text();
          if (text.length > 4 * 1024 * 1024) throw new Error("Response size rejected");
          return { status: response.status, data: JSON.parse(text) };
        } finally { clearTimeout(timeout); }
      },
      launch(executable, args) {
        // nsIProcess.runwAsync uses an argument array, never cmd/PowerShell/a shell.
        const file = Cc["@mozilla.org/file/local;1"].createInstance(Ci.nsIFile);
        file.initWithPath(executable);
        if (!file.exists() || !file.isFile() || file.leafName.toLowerCase() !== "pythonw.exe") {
          throw new Error("Pythonw unavailable");
        }
        const script = Cc["@mozilla.org/file/local;1"].createInstance(Ci.nsIFile);
        script.initWithPath(args[0]);
        if (!script.exists() || !script.isFile()) throw new Error("Bridge unavailable");
        const process = Cc["@mozilla.org/process/util;1"].createInstance(Ci.nsIProcess);
        process.init(file);
        process.runwAsync(args, args.length, null, false);
      },
      sleep: ms => new Promise(resolve => setTimeout(resolve, ms))
    }, () => this.getPaths());
  },
  getSelection() {
    const win = this.sourceWindow && !this.sourceWindow.closed ? this.sourceWindow : Zotero.getMainWindow();
    const selected = win?.ZoteroPane?.getSelectedItems() || [];
    const result = [];
    let ignored = 0;
    for (let item of selected) {
      if (!item.isRegularItem() && item.parentItemID) item = Zotero.Items.get(item.parentItemID);
      if (!item?.isRegularItem() || item.deleted) { ignored++; continue; }
      // The bridge contract has keys, not library IDs. Never misroute a group key.
      if (item.libraryID !== Zotero.Libraries.userLibraryID) {
        throw new LibrarySyncBridge.SafeError("SELECTION", "当前协议仅支持“我的文库”条目；请取消群组文库的选择。");
      }
      if (!LibrarySyncBridge.ITEM_KEY.test(item.key)) {
        throw new LibrarySyncBridge.SafeError("SELECTION", "选中文献没有有效的 8 位 item key。");
      }
      if (!result.some(row => row.key === item.key)) result.push({ key: item.key, title: item.getField("title") || "（无题名）" });
    }
    return { items: result, ignored };
  },
  addToWindow(window) {
    if (!window.ZoteroPane || this.windows.has(window)) return;
    const doc = window.document;
    const entries = [];
    for (const [parentId, id, label, selected] of [
      ["menu_ToolsPopup", "library-sync-tools", "Library Sync 文献同步…", false],
      ["zotero-itemmenu", "library-sync-selected", "Library Sync：同步所选文献…", true]
    ]) {
      const parent = doc.getElementById(parentId);
      if (!parent) continue;
      const menu = doc.createXULElement("menuitem");
      menu.id = id;
      menu.setAttribute("label", label);
      const handler = () => this.openPanel(window, selected);
      menu.addEventListener("command", handler);
      parent.appendChild(menu);
      entries.push({ menu, handler });
    }
    this.windows.set(window, entries);
  },
  removeFromWindow(window) {
    for (const { menu, handler } of this.windows.get(window) || []) {
      menu.removeEventListener("command", handler);
      menu.remove();
    }
    this.windows.delete(window);
    if (this.sourceWindow === window) this.sourceWindow = null;
  },
  openPanel(window, selected) {
    this.sourceWindow = window;
    if (this.panel && !this.panel.closed) {
      this.panel.focus();
      if (selected) {
        if (this.panel.librarySyncController) this.panel.librarySyncController.captureSelection();
        else this.panel.arguments[0].selected = true;
      }
      return;
    }
    this.panel = window.openDialog("chrome://library-sync/content/panel.xhtml", "library-sync-panel",
      "chrome,centerscreen,resizable,dialog=no,width=1120,height=820", { host: this, selected });
  },
  panelClosed(window) { if (this.panel === window) this.panel = null; },
  shutdown() {
    for (const window of [...this.windows.keys()]) this.removeFromWindow(window);
    if (this.panel && !this.panel.closed) this.panel.close();
    this.panel = null;
    this.sourceWindow = null;
    // Deliberately no worker/bridge stop or cancel, including disable/uninstall.
  }
};
