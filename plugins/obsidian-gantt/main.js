const { ItemView, Notice, Plugin, PluginSettingTab, Setting, TFile, resolveSubpath } = require('obsidian');
const { shell } = require('electron');
const path = require('path');
const { createHash } = require('crypto');

const VIEW = 'second-brain-gantt'; // Preserve existing workspace layouts and hotkeys.
const DEFAULT_PORT = 8766;
const OVERVIEW = '/#overview';
const OPEN_BROWSER = 'Открыть в браузере';

function validPort(value) {
  return /^\d{1,5}$/.test(String(value)) && Number(value) >= 1 && Number(value) <= 65535;
}

function browserRoute(route, origin) {
  if (typeof route !== 'string' || !route.startsWith('/') || route.startsWith('//')) return null;
  try {
    const url = new URL(route, origin);
    if (url.origin !== origin || !/^\/(?:about\.html|(?:source|report-source)\/[^/]+|evidence\/[^/]+\/[^/]+|original\/[a-f0-9]{64})?$/.test(url.pathname)) return null;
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
    new Notice('Исходная запись больше не доступна по этому пути.');
    return;
  }
  let target = Number.isSafeInteger(line) && line >= 1 ? line - 1 : null;
  if (subpath) {
    if (typeof subpath !== 'string' || !/^#[^\u0000-\u001f\u007f]+$/.test(subpath)) return;
    const cache = app.metadataCache.getFileCache(file);
    const section = cache && resolveSubpath(cache, subpath);
    if (section) target = section.start.line;
    else new Notice('Раздел больше не доступен. Открыта карточка.');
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
    const label = /^Источник, строка ([1-9]\d*)$/.exec(link.textContent.trim());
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
          new Notice('Содержимое оригинала изменилось. Сверьте сохранённую цитату.');
          return;
        }
        await openVaultSource(app, {path:file.path, line:Number(label[1])}, true);
      } catch {
        new Notice('Не удалось открыть источник факта.');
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
  getDisplayText() { return 'Второй мозг'; }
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
        if (route) this.route = route;
      } else if (event.data?.type === 'second-brain-open-source') {
        this.openSource(event.data).catch(() => new Notice('Не удалось открыть запись.'));
      } else if (event.data?.type === 'second-brain-open-web-link') {
        this.openWebLink(event.data.href).catch(() => new Notice('Не удалось открыть ссылку.'));
      }
    });
    // Restoring an Obsidian layout should leave a stopped server idle.
    await this.connect();
  }

  onPaneMenu(menu, source) {
    super.onPaneMenu(menu, source);
    if (!this.frame) return;
    menu.addItem(item => item.setTitle(OPEN_BROWSER).setIcon('external-link').onClick(() => this.openBrowser()));
    menu.addItem(item => item.setTitle('Остановить админку').setIcon('square').onClick(() => this.plugin.stop()));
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
      this.status(result.message || (stopped ? 'Админка выключена.' : 'Проверьте порт в настройках плагина.'),
        stopped ? 'Запустить админку' : 'Проверить подключение');
      return;
    }
    if (!result.workspaceEmbed) {
      const stop = result.state === 'running'
        ? 'Выберите команду «Остановить админку» в палитре Obsidian.'
        : 'Остановите её в терминале, где запустили.';
      this.status('На этом порту работает прежняя версия админки. ' + stop +
        ' Укажите обновлённую папку программы в настройках плагина и запустите админку.', 'Запустить админку');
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
        title: 'Второй мозг', sandbox: 'allow-scripts allow-same-origin allow-forms allow-modals allow-downloads',
        referrerpolicy: 'no-referrer', src: url.href
      }
    });
  }

  async connect(start = false, route) {
    const request = ++this.generation;
    if (route && !this.frame) this.route = route;
    if (!this.frame) this.status(start ? 'Запускаем админку…' : 'Проверяем подключение…');
    try {
      const server = this.plugin.server;
      const result = start ? await server.start() : await server.status();
      if (request === this.generation) this.show(result, route);
    } catch (error) {
      if (request === this.generation) this.status(error.message, 'Повторить');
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
    field('programDir', 'Папка программы', 'Для запуска укажите полный путь к папке, в которой лежит каталог second_brain.', '/…/second-brain');
    field('python', 'Python', 'Для своего интерпретатора укажите путь к исполняемому файлу Python 3.9 или новее.', 'Автоматически');
    field('port', 'Порт админки', 'Для одновременно открытых хранилищ выберите разные порты.', '8766');
    new Setting(this.containerEl).addButton(button => button.setButtonText('Применить').onClick(async () => {
      if (!validPort(options.port)) return new Notice('Введите номер порта от 1 до 65535.');
      if (options.programDir && !path.isAbsolute(options.programDir)) return new Notice('Укажите полный путь к папке программы.');
      options.port = Number(options.port);
      try {
        await this.plugin.configure(options);
        new Notice('Настройки админки сохранены.');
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
    this.intent = 0;
    this.root = this.app.vault.adapter.getBasePath();
    const pluginDir = path.resolve(this.root, this.manifest.dir);
    this.AdminServer = require(path.join(pluginDir, 'server.js')).AdminServer;
    this.server = new this.AdminServer({ ...this.options, root: this.root });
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
    this.addRibbonIcon('brain', 'Второй мозг', () => this.activate());
    this.addCommand({ id: 'open-admin', name: 'Открыть админку', callback: () => this.activate() });
    this.addCommand({ id: 'open', name: 'Открыть Гант', callback: () => this.activate('/#activity?view=plans') });
    this.addCommand({ id: 'stop-admin', name: 'Остановить админку', callback: () => this.stop() });
    this.addSettingTab(new AdminSettings(this.app, this));
  }

  views() {
    return this.app.workspace.getLeavesOfType(VIEW).map(leaf => leaf.view).filter(view => view instanceof AdminView);
  }

  async configure(options) {
    if (Object.keys(options).every(key => options[key] === this.options[key])) return;
    const old = await this.server.status();
    if (old.state === 'running') await this.server.stop();
    await this.saveData(options);
    this.server.dispose();
    this.options = { ...options };
    this.server = new this.AdminServer({ ...this.options, root: this.root });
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
      view.status('Останавливаем админку…');
    }
    try {
      const result = await this.server.stop();
      if (intent !== this.intent) return;
      for (const view of this.views()) view.show(result);
      new Notice(result.message || (result.state === 'stopped' ? 'Админка выключена.' : 'Проверьте подключение к админке.'));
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
