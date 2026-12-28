// Run offline with the same Playwright/Chrome harness as chat_annotations.browser.cjs.
'use strict';
const assert = require('node:assert/strict');
const { withWorkspace } = require('./workspace_fixture.cjs');

async function main() {
  const id = 'demo-rail';
  const chats = {[id]:Array.from({length:72}, (_, i) =>
    ({role:'user',turn:i + 1,content:'Question ' + (i + 1)}))};
  const sessions = [{id,title:'History',msg_count:72,is_running:false}];
  await withWorkspace({sessions,chats,api:async ({p}) => {
    if (p.endsWith('/annotations')) return {items:[]};
  }}, async ({page,origin,errors,screenshot}) => {
    await page.goto(origin + '/');
    const rail = page.locator('#turn-nav-rail'), ticks = page.locator('.turn-nav-tick');
    await page.locator('.turn-nav-tick[data-turn="72"]').waitFor();
    assert.equal(await ticks.count(),10);
    assert.equal(await ticks.first().getAttribute('data-turn'),'63');
    assert.ok((await rail.boundingBox()).height <= 168);
    assert.ok(await page.locator('#messages').evaluate(el => el.scrollHeight > el.clientHeight));
    await page.locator('#turn-nav-menu-toggle').click();
    const rows = page.locator('.turn-nav-popover-item');
    await rows.first().waitFor();
    assert.equal(await rows.count(),72);
    assert.equal(await rows.first().getAttribute('data-turn'),'1');
    await screenshot('history-menu');
    await page.setViewportSize({width:1280,height:540});
    await page.waitForFunction(() => {
      const box = document.querySelector('.chat-history-shell').getBoundingClientRect();
      const menu = document.querySelector('#turn-nav-popover').getBoundingClientRect();
      return menu.bottom <= box.bottom && menu.top >= box.top;
    });
    const list = page.locator('#turn-nav-popover-list');
    assert.ok(await list.evaluate(el => {el.scrollTop = el.scrollHeight; return el.scrollTop > 0;}));
    await screenshot('history-scrolled');
    await rows.nth(2).click();
    await page.locator('#turn-nav-popover').waitFor({state:'hidden'});
    assert.equal(await page.evaluate(() => _activeTurn),3);
    assert.equal(await ticks.count(),10);
    assert.deepEqual(errors,[]);
  });
  console.log('conversation_rail.browser.cjs: PASS');
}
main().catch(error => {console.error(error); process.exitCode = 1;});
