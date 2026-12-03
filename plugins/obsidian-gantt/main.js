const { getLanguage, ItemView, Notice, Plugin, PluginSettingTab, Setting, TFile, resolveSubpath } = require('obsidian');
const { shell } = require('electron');
const path = require('path');
const { createHash } = require('crypto');

function ui(russian, english) {
  const locale = getLanguage?.() || globalThis.document?.documentElement?.lang || 'ru';
  return locale.toLowerCase().split('-')[0] === 'en' ? english : russian;
}

const VIEW = 'second-brain-gantt'; // Preserve existing workspace layouts and hotkeys.
const DEFAULT_PORT = 8766;
const OVERVIEW = '/#overview';
const OPEN_BROWSER = ui('Открыть в браузере', "Open in browser");

function validPort(value) {
  return /^\d{1,5}$/.test(String(value)) && Number(value) >= 1 && Number(value) <= 65535;
}

function browserRoute(route, origin) {
  if (typeof route !== 'string' || !route.startsWith('/') || route.startsWith('//')) return null;
  try {
    const url = new URL(route, origin);
    if (url.origin !== origin || !/^\/(?:about\.html|guide|(?:source|report-source)\/[^/]+|evidence\/[^/]+\/[^/]+|original\/[a-f0-9]{64})?$/.test(url.pathname)) return null;
    url.searchParams.delete('embed');
    url.searchParams.delete('binding');
    return url.pathname + url.search + url.hash;
  } catch {
    return null;
  }
}

async function openVaultSource(app, { path, line, subpath, snapshot }, original = false) {
  if (typeof path !== 'string' || path.includes('\\') ||
      path.split('/').some(part => !part || part.startsWith('.'))) return;
  let file = app.vault.getAbstractFileByPath(path);
  if (!original && !snapshot && line == null && /\.(?:pdf|png|jpe?g|gif|bmp|webp|avif|svg|tiff?|heic|mp[34]|m4[av]|mov|ogg|ogv|webm|wav|flac)$/i.test(path)) {
    if (!file && !path.includes('/')) file = app.metadataCache.getFirstLinkpathDest(path, '');
    if (file instanceof TFile && file.extension.toLowerCase() !== 'md') {
      await app.workspace.getLeaf('tab').openFile(file);
      return;
    }
  }
  if (!(file instanceof TFile) || !(file.extension.toLowerCase() === 'md' || (original && file.extension.toLowerCase() === 'txt'))) {
    new Notice(ui('Исходная запись больше не доступна по этому пути.', "The source record is no longer available at this path."));
    return;
  }
  let target = Number.isSafeInteger(line) && line >= 1 ? line - 1 : null;
  if (subpath) {
    if (typeof subpath !== 'string' || !/^#[^\u0000-\u001f\u007f]+$/.test(subpath)) return;
    const cache = app.metadataCache.getFileCache(file);
    const section = cache && resolveSubpath(cache, subpath);
    if (section) target = section.start.line;
    else new Notice(ui('Раздел больше не доступен. Открыта карточка.', "This section is no longer available. Opened the card instead."));
  }
  const state = target == null ? {} : { eState: { line: target } };
  const { workspace } = app;
  // Live Preview reformats Markdown tables when the cursor enters a cell.
  // Keep closed snapshots byte-for-byte intact and leave an existing editing tab alone.
  const raw = (snapshot === true || original) && target !== null;
  const existing = workspace.getLeavesOfType('markdown').find(leaf => {
    const view = leaf.getViewState().state;
    return view?.file === path && (!raw || (view.mode === 'source' && view.source === true));
  });
  const leaf = existing || workspace.getLeaf('tab');
  if (existing?.isDeferred) await existing.loadIfDeferred();
  if (raw && !existing) {
    await leaf.setViewState({type:'markdown', state:{file:path, mode:'source', source:true}});
  } else if (!existing || (!raw && target !== null && existing.view.getMode?.() !== 'source')) {
    await leaf.openFile(file, state);
  }
  await workspace.revealLeaf(leaf);
  workspace.setActiveLeaf(leaf, { focus: true });
  if (target !== null && leaf.view.getMode?.() === 'source') {
    const cursor = {line:target, ch:0};
    leaf.view.editor.setCursor(cursor);
    leaf.view.editor.scrollIntoView({from:cursor, to:cursor});
  }
}

function bindPersonSources(app, element, sourcePath) {
  if (!sourcePath?.startsWith('People/')) return;
  for (const link of element.querySelectorAll('a[href]')) {
    const label = /^(?:Источник, строка |Source, line )([1-9]\d*)$/.exec(link.textContent.trim());
    if (!label) continue;
    const href = link.getAttribute('data-href') || link.getAttribute('href');
    if (!href) continue;
    const relative = path.posix.join(path.posix.dirname(sourcePath), href);
    const file = app.vault.getAbstractFileByPath(relative) || app.metadataCache.getFirstLinkpathDest(href, sourcePath);
    const original = file && /^Sources\/Originals\/([0-9a-f]{64})\.(?:md|txt)$/i.exec(file.path);
    if (!original) continue;
    link.onclick = async event => {
      event.preventDefault();
      event.stopPropagation();
      try {
        const bytes = Buffer.from(await app.vault.readBinary(file));
        if (createHash('sha256').update(bytes).digest('hex') !== original[1]) {
          new Notice(ui('Содержимое оригинала изменилось. Сверьте сохранённую цитату.', "The original has changed. Check the saved quotation."));
          return;
        }
        await openVaultSource(app, {path:file.path, line:Number(label[1])}, true);
      } catch {
        new Notice(ui('Не удалось открыть источник факта.', "Could not open the source of this fact."));
      }
    };
  }
}

class AdminView extends ItemView {
  constructor(leaf, plugin) {
    super(leaf);
    this.plugin = plugin;
    this.generation = 0;
    this.frame = null;
    this.route = OVERVIEW;
  }

  getViewType() { return VIEW; }
  getDisplayText() { return ui('Второй мозг', "Second Brain"); }
  getIcon() { return 'brain'; }

  async onOpen() {
    this.contentEl.addClass('second-brain-gantt');
    this.browserAction = this.addAction('external-link', OPEN_BROWSER, () => this.openBrowser());
    this.browserAction.empty();
    this.browserAction.addClass('second-brain-open-browser');
    this.browserAction.createSpan({ text: OPEN_BROWSER });
    this.browserAction.hidden = true;
    this.registerDomEvent(this.contentEl.ownerDocument.defaultView, 'message', event => {
      if (!this.frame || event.source !== this.frame.contentWindow || event.origin !== this.origin) return;
      if (event.data?.type === 'second-brain-location') {
        const route = browserRoute(event.data.route, this.origin);
        if (route) {
          this.route = route;
          const language = new URL(route, this.origin).searchParams.get('lang');
          if (language === 'ru' || language === 'en') this.plugin.rememberLanguage(language);
        }
      } else if (event.data?.type === 'second-brain-open-source') {
        this.openSource(event.data).catch(() => new Notice(ui('Не удалось открыть запись.', "Could not open the record.")));
      } else if (event.data?.type === 'second-brain-open-web-link') {
        this.openWebLink(event.data.href).catch(() => new Notice(ui('Не удалось открыть ссылку.', "Could not open the link.")));
      }
    });
    // Restoring an Obsidian layout should leave a stopped server idle.
    await this.connect();
  }

  onPaneMenu(menu, source) {
    super.onPaneMenu(menu, source);
    if (!this.frame) return;
    menu.addItem(item => item.setTitle(OPEN_BROWSER).setIcon('external-link').onClick(() => this.openBrowser()));
    menu.addItem(item => item.setTitle(ui('Остановить админку', "Stop dashboard")).setIcon('square').onClick(() => this.plugin.stop()));
  }

  async openWebLink(href) {
    if (typeof href !== 'string') return;
    let target;
    try { target = new URL(href); } catch { return; }
    if (!['https:', 'http:'].includes(target.protocol) || target.origin === this.origin) return;
    await shell.openExternal(target.href);
  }

  openSource(data) { return openVaultSource(this.app, data); }

  status(text, action) {
    this.contentEl.empty();
    this.frame = null;
    this.browserAction.hidden = true;
    const panel = this.contentEl.createDiv({ cls: 'second-brain-gantt-status' });
    panel.createEl('p', { text, attr: { role: 'status' } });
    if (action) panel.createEl('button', { text: action, cls: 'mod-cta' })
      .addEventListener('click', () => this.connect(true));
  }

  show(result, route) {
    if (result.state !== 'running' && result.state !== 'external') {
      const stopped = result.state === 'stopped';
      this.status(result.message || (stopped ? ui('Админка выключена.', "The dashboard is stopped.") : ui('Проверьте порт в настройках плагина.', "Check the port in the plugin settings.")),
        stopped ? ui('Запустить админку', "Start dashboard") : ui('Проверить подключение', "Check connection"));
      return;
    }
    if (!result.workspaceEmbed) {
      const stop = result.state === 'running'
        ? ui('Выберите команду «Остановить админку» в палитре Obsidian.', "Choose Stop dashboard in the Obsidian command palette.")
        : ui('Остановите её в терминале, где запустили.', "Stop it in the terminal where you started it.");
      this.status(ui('На этом порту работает прежняя версия админки. ', "An older dashboard is running on this port. ") + stop +
        ui(' Укажите обновлённую папку программы в настройках плагина и запустите админку.', " Set the new program folder in the plugin settings and start the dashboard."), ui('Запустить админку', "Start dashboard"));
      return;
    }
    const origin = new URL(result.origin).origin;
    const reuse = this.frame && this.origin === origin && this.binding === result.binding &&
      this.instance === result.workControl;
    if (reuse && (!route || route === this.route)) return;
    this.origin = origin;
    this.instance = result.workControl;
    this.binding = result.binding;
    this.route = route || this.route;
    const url = new URL(this.route, this.origin);
    if (this.plugin.options.language && !url.searchParams.has('lang')) {
      url.searchParams.set('lang', this.plugin.options.language);
      this.route = browserRoute(url.pathname + url.search + url.hash, this.origin);
    }
    url.searchParams.set('embed', 'workspace');
    url.searchParams.set('binding', this.binding);
    if (reuse) {
      this.frame.src = url.href;
      return;
    }
    this.contentEl.empty();
    this.browserAction.hidden = false;
    this.frame = this.contentEl.createEl('iframe', {
      cls: 'second-brain-gantt-frame',
      attr: {
        title: ui('Второй мозг', "Second Brain"), sandbox: 'allow-scripts allow-same-origin allow-forms allow-modals allow-downloads',
        referrerpolicy: 'no-referrer', src: url.href
      }
    });
  }

  async connect(start = false, route) {
    const request = ++this.generation;
    if (route && !this.frame) this.route = route;
    if (!this.frame) this.status(start ? ui('Запускаем админку…', "Starting dashboard…") : ui('Проверяем подключение…', "Checking connection…"));
    try {
      const server = this.plugin.server;
      const result = start ? await server.start() : await server.status();
      if (request === this.generation) this.show(result, route);
    } catch (error) {
      if (request === this.generation) this.status(error.message, ui('Повторить', "Retry"));
    }
  }

  async openBrowser() {
    const generation = this.generation;
    try {
      const result = await this.plugin.server.status();
      if (!this.frame || generation !== this.generation) return;
      if (new URL(result.origin).origin !== this.origin || result.binding !== this.binding ||
          (result.state !== 'running' && result.state !== 'external')) {
        this.show(result);
        return;
      }
      await shell.openExternal(new URL(this.route, this.origin).href);
    } catch (error) {
      new Notice(error.message);
    }
  }

  async onClose() {
    this.generation++;
    this.frame = null;
    this.contentEl.empty();
  }
}

class AdminSettings extends PluginSettingTab {
  constructor(app, plugin) {
    super(app, plugin);
    this.plugin = plugin;
  }

  display() {
    this.containerEl.empty();
    const options = { ...this.plugin.options };
    const field = (key, name, description, placeholder) => new Setting(this.containerEl)
      .setName(name).setDesc(description)
      .addText(input => input.setPlaceholder(placeholder).setValue(String(options[key]))
        .onChange(value => { options[key] = value.trim(); }));
    field('programDir', ui('Папка программы', "Program folder"), ui('Для запуска укажите полный путь к папке, в которой лежит каталог second_brain.', "Enter the full path to the folder containing the second_brain directory."), '/…/second-brain');
    field('python', 'Python', ui('Для своего интерпретатора укажите путь к исполняемому файлу Python 3.9 или новее.', "To choose an interpreter, enter the path to a Python 3.9 or later executable."), ui('Автоматически', "Automatic"));
    field('port', ui('Порт админки', "Dashboard port"), ui('Для одновременно открытых хранилищ выберите разные порты.', "Use a different port for each vault that runs at the same time."), '8766');
    new Setting(this.containerEl).addButton(button => button.setButtonText(ui('Применить', "Apply")).onClick(async () => {
      if (!validPort(options.port)) return new Notice(ui('Введите номер порта от 1 до 65535.', "Enter a port number between 1 and 65535."));
      if (options.programDir && !path.isAbsolute(options.programDir)) return new Notice(ui('Укажите полный путь к папке программы.', "Enter the full path to the program folder."));
      options.port = Number(options.port);
      try {
        await this.plugin.configure(options);
        new Notice(ui('Настройки админки сохранены.', "Dashboard settings saved."));
      } catch (error) {
        new Notice(error.message);
      }
    }));
  }
}

module.exports = class SecondBrainPlugin extends Plugin {
  async onload() {
    const saved = await this.loadData();
    this.options = {
      port: validPort(saved?.port) ? Number(saved.port) : DEFAULT_PORT,
      programDir: saved?.programDir || '',
      python: saved?.python || ''
    };
    if (saved?.language === 'en' || saved?.language === 'ru') this.options.language = saved.language;
    this.intent = 0;
    this.root = this.app.vault.adapter.getBasePath();
    const pluginDir = path.resolve(this.root, this.manifest.dir);
    this.AdminServer = require(path.join(pluginDir, 'server.js')).AdminServer;
    this.server = new this.AdminServer({ ...this.options, root: this.root, ui });
    this.registerView(VIEW, leaf => new AdminView(leaf, this));
    this.registerObsidianProtocolHandler('second-brain-snapshot', params => this.openSnapshot(params));
    this.registerMarkdownPostProcessor((element, context) => {
      bindPersonSources(this.app, element, context?.sourcePath);
      // A copied or renamed vault can contain an issue saved under its old name.
      for (const link of element.querySelectorAll('a[href^="obsidian://second-brain-snapshot?"]')) {
        const url = new URL(link.href);
        url.searchParams.set('vault', this.app.vault.getName());
        link.href = url.href;
        link.onclick = event => {
          event.preventDefault();
          event.stopPropagation();
          this.openSnapshot(Object.fromEntries(url.searchParams));
        };
      }
    });
    this.addRibbonIcon('brain', ui('Второй мозг', "Second Brain"), () => this.activate());
    this.addCommand({ id: 'open-admin', name: ui('Открыть админку', "Open dashboard"), callback: () => this.activate() });
    this.addCommand({ id: 'open', name: ui('Открыть Гант', "Open Gantt chart"), callback: () => this.activate('/#activity?view=plans') });
    this.addCommand({ id: 'stop-admin', name: ui('Остановить админку', "Stop dashboard"), callback: () => this.stop() });
    this.addSettingTab(new AdminSettings(this.app, this));
  }

  views() {
    return this.app.workspace.getLeavesOfType(VIEW).map(leaf => leaf.view).filter(view => view instanceof AdminView);
  }

  rememberLanguage(language) {
    if (this.options.language === language) return;
    this.options.language = language;
    this.saveData(this.options).catch(error => new Notice(error.message));
  }

  async configure(options) {
    if (Object.keys(options).every(key => options[key] === this.options[key])) return;
    const old = await this.server.status();
    if (old.state === 'running') await this.server.stop();
    await this.saveData(options);
    this.server.dispose();
    this.options = { ...options };
    this.server = new this.AdminServer({ ...this.options, root: this.root, ui });
    await Promise.all(this.views().map(view => view.connect()));
  }

  async openSnapshot({plan, task}) {
    if (typeof plan !== 'string' || !plan || typeof task !== 'string' || !task) return;
    try {
      const source = await this.server.snapshotSource(plan, task);
      await openVaultSource(this.app, {path: source.path, line: source.start, snapshot: true});
    } catch (error) { new Notice(error.message); }
  }

  async activate(route) {
    const intent = ++this.intent;
    try {
      const { workspace } = this.app;
      let [leaf] = workspace.getLeavesOfType(VIEW);
      if (!leaf) {
        leaf = workspace.getLeaf('tab');
        await leaf.setViewState({ type: VIEW, active: true });
      }
      await workspace.revealLeaf(leaf);
      workspace.setActiveLeaf(leaf, { focus: true });
      if (intent === this.intent && leaf.view instanceof AdminView) await leaf.view.connect(true, route);
    } catch (error) {
      new Notice(error.message);
    }
  }

  async stop() {
    const intent = ++this.intent;
    for (const view of this.views()) {
      view.generation++;
      view.status(ui('Останавливаем админку…', "Stopping dashboard…"));
    }
    try {
      const result = await this.server.stop();
      if (intent !== this.intent) return;
      for (const view of this.views()) view.show(result);
      new Notice(result.message || (result.state === 'stopped' ? ui('Админка выключена.', "The dashboard is stopped.") : ui('Проверьте подключение к админке.', "Check the dashboard connection.")));
    } catch (error) {
      if (intent !== this.intent) return;
      await Promise.all(this.views().map(view => view.connect()));
      new Notice(error.message);
    }
  }

  onunload() {
    this.intent++;
    this.server?.dispose();
  }
};
