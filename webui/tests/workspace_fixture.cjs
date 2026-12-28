// Shared offline Playwright harness. All UI code is served from this tree.
// The only state the sandbox sees is the caller's synthetic session fixtures.
'use strict';

const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');

const webui = path.resolve(__dirname, '..');
const origin = 'http://memomics.invalid';
const out = process.env.MEMOMICS_SCREENSHOTS;

async function withWorkspace({ sessions, chats, projects = [], api }, test) {
  const browser = await chromium.launch(process.env.CHROME_PATH
    ? { executablePath: process.env.CHROME_PATH } : { channel: 'chrome' });
  try {
    const context = await browser.newContext({
      viewport: { width: 1440, height: 900 }, locale: 'zh-CN', serviceWorkers: 'block',
    });
    const errors = [], sent = [];
    await context.exposeFunction('recordFrame', data => sent.push(JSON.parse(data)));
    await context.addInitScript(records => {
      // The application boots through its normal onopen + session list flow.
      window.WebSocket = class {
        static OPEN = 1;
        readyState = 1;
        constructor() { window.addEventListener('load', () => this.onopen?.(), { once: true }); }
        send(data) {
          window.recordFrame(data);
          const frame = JSON.parse(data);
          const chat = records.find(s => s.id === frame.session_id);
          if (frame.type === 'switch_session' && chat) queueMicrotask(() => {
            this.onmessage({ data: JSON.stringify({ type: 'session_title', session_id: chat.id, title: chat.title }) });
          });
        }
        close() {}
      };
      localStorage.setItem('memomics_welcome_shown', '1');
    }, sessions);
    await context.route('**/*', async route => {
      const request = route.request(), url = new URL(request.url()), p = url.pathname;
      if (url.origin !== origin) return route.abort();
      if (p === '/') return route.fulfill({ path: path.join(webui, 'index.html') });
      if (p.startsWith('/assets/')) {
        const file = path.resolve(webui, '.' + p);
        if (!file.startsWith(path.join(webui, 'assets') + path.sep) || !fs.existsSync(file))
          return route.fulfill({ status: 404 });
        return route.fulfill({ path: file });
      }
      const method = request.method();
      const json = value => route.fulfill({ json: value });
      const reply = await api({ request, url, p, method, errors });
      if (reply !== undefined) return typeof reply === 'number' ? route.fulfill({status: reply}) : json(reply);
      if (p === '/api/sessions') return json({ sessions });
      const history = p.match(/^\/api\/sessions\/([^/]+)\/messages$/);
      if (history) {
        const messages = chats[history[1]] || [];
        return json({ messages, total: messages.length, shown_offset: 0 });
      }
      if (p === '/api/projects') return json({ projects });
      if (p === '/api/setup/status') return json({ welcome_shown: true });
      if (p === '/api/version') return json({ version: 'v2026-12-10' });
      if (p.includes('/models')) return json({ current: { model: 'demo', name: '演示模型' },
        models: [{ id: 'demo', name: '演示模型', is_current: true }] });
      return json({});
    });
    const page = await context.newPage();
    page.on('pageerror', error => { errors.push(error.message); console.error(error.stack); });
    page.setDefaultTimeout(5000);
    const screenshot = async name => {
      if (!out) return;
      fs.mkdirSync(out, { recursive: true });
      await page.screenshot({ path: path.join(out, name + '.png'), animations: 'disabled' });
    };
    await test({ page, screenshot, errors, sent, origin });
  } finally { await browser.close(); }
}
module.exports = { withWorkspace };
