'use strict';
const assert = require('node:assert/strict');
const {withWorkspace} = require('./workspace_fixture.cjs');
const id = 'demo-style';
withWorkspace({sessions:[{id,title:'Reply style',msg_count:1,is_running:false}],
  chats:{[id]:[{role:'user',turn:1,content:'Example'}]},
  api:async ({p})=>{ if (p.endsWith('/annotations')) return {items:[]}; }},
  async ({page,origin,errors,sent,screenshot})=>{
    await page.goto(origin + '/');
    const style = page.locator('#reply-style');
    await page.locator('.turn-nav-tick').first().waitFor();
    assert.equal(await style.inputValue(),'plain');
    await style.selectOption('brief');
    await page.reload();
    await page.locator('.turn-nav-tick').first().waitFor();
    assert.equal(await style.inputValue(),'brief');
    await style.selectOption('technical');
    await page.locator('#input').fill('Please explain this example');
    await screenshot('style');
    await page.locator('#input').press('Enter');
    await page.waitForFunction(()=>document.getElementById('input').value === '');
    await page.waitForTimeout(120);
    const chats = sent.filter(m=>m.type==='chat');
    assert.equal(chats.length,1);
    assert.equal(chats[0].reply_style,'technical');
    assert.equal(chats[0].message,'Please explain this example');
    assert.deepEqual(errors,[]);
    console.log('PASS plain, brief persistence and technical chat payload');
}).catch(e=>{console.error(e);process.exitCode=1;});
