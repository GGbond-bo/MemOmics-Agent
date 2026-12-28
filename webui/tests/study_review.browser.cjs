// Synthetic fixtures only. Set MEMOMICS_STUDY_PYTHON to exercise the real pure review function.
'use strict';
const assert = require('node:assert/strict');
const {spawnSync} = require('node:child_process');
const path = require('node:path');
const {withWorkspace} = require('./workspace_fixture.cjs');

const id = 'demo-review';
const sessions = [{id,title:'Synthetic',msg_count:1,is_running:false}];
const chats = {[id]:[{role:'user',turn:1,content:'Synthetic question'}]};
const calls = [];
let hold, done, fail = false;
const guard = /\b(?:P0[1-6]|D0[1-5]|Before|After|donor|Control|score|subject|Alice|Bob|Clara|Dave|secret)\b/;
function review(body) {
  if (process.env.MEMOMICS_STUDY_PYTHON) {
    const cmd = 'import sys,json;sys.path.insert(0,".");from memomics.study_review import review;print(json.dumps(review(json.load(sys.stdin))))';
    const result = spawnSync(process.env.MEMOMICS_STUDY_PYTHON,['-B','-I','-X','utf8','-c',cmd], {
      cwd:path.resolve(__dirname,'../..'),input:JSON.stringify(body),encoding:'utf-8',timeout:20000
    });
    assert.equal(result.status,0,result.stderr);
    return JSON.parse(result.stdout);
  }
  const blocked=body.rows.length===6, paired=body.design==='paired';
  return {status:blocked?'blocked':'complete',summary:blocked?'同组出现重复对象。':'本机计算成功。',design:body.design,
    counts:{rows:body.rows.length,A:paired?6:2,B:paired?6:blocked?3:2,units:paired?6:blocked?5:4,pairs:paired?6:0,batches:0},
    issues:blocked?[{code:'repeated_unit',level:'stop',message:'同一对象出现多次。',english:'Duplicate unit.'}]:[],
    result:blocked?null:{mean_a:3,mean_b:4,difference:1,ci_low:-.2,ci_high:2.2,p_value:.12,method:paired?'Paired t':'Welch',
      sensitivity:{tested:6,min:.4,max:1.1,changed:0}},
    provenance:{sha256:'fixture',packages:{numpy:'x',scipy:'y'},functions:['numpy.mean']}};
}
async function download(page,button) {
  const [download]=await Promise.all([page.waitForEvent('download'),button.click()]);
  const parts=[];
  for await (const c of await download.createReadStream()) parts.push(c);
  const text=Buffer.concat(parts).toString('utf8');
  assert.doesNotMatch(text,guard);
  return text;
}
withWorkspace({sessions,chats,api:async ({p,method,request})=>{
  if(p.endsWith('/annotations')) return {items:[]};
  if(!p.endsWith('/study-review')) return;
  assert.equal(p,'/api/sessions/'+id+'/study-review');
  assert.equal(method,'POST');
  const body=request.postDataJSON();
  assert.doesNotMatch(JSON.stringify(body),guard);
  calls.push(body);
  if(hold) { const pause=hold;hold=null;await pause; }
  if(fail) return 503;
  return review(body);
}},async ({page,errors,sent,screenshot,origin})=>{
  page.setDefaultTimeout(12000);
  await page.goto(origin+'/');
  await page.locator('.turn-nav-tick').first().waitFor();
  await page.fill('#input','Original draft');
  await page.click('#guide-toggle');
  await page.click('#guide-study-review');
  assert.ok(await page.locator('#study-review').isVisible());
  assert.ok(!await page.locator('#workspace-guide').isVisible());
  assert.equal(calls.length,0);
  await page.click('#sr-close');
  await page.click('#nav-results');
  const open=async()=>{
    if (!await page.locator('#study-review-toggle').isVisible()) {
      if (!await page.locator('#nav-results').isVisible()) await page.locator('.sidebar-mini-bar button').click();
      await page.click('#nav-results');
    }
    await page.click('#study-review-toggle');
  };
  const by=k=>page.locator('#sr-'+k);
  const dialog=page.locator('#study-review');
  const fill=data=>by('data').fill(data);
  const run=async()=>{await by('run').click();await by('actions').waitFor();};
  const whenRequested=()=>page.waitForRequest(r=>r.url().endsWith('/study-review'));
  const graph=by('output').locator('svg');
  await open();
  assert.ok(await by('run').isDisabled());
  assert.equal(calls.length,0);
  page.on('dialog',d=>d.accept());
  await by('paired-demo').click();
  assert.equal(await by('design').inputValue(),'paired');
  assert.equal(calls.length,0);
  await run();
  assert.equal(await graph.count(),1);
  assert.equal(calls[0].rows.length,12);
  assert.equal(calls[0].rows[6].unit,calls[0].rows[3].unit);
  assert.notEqual(calls[0].rows[6].arm,calls[0].rows[3].arm);
  const json=JSON.parse(await download(page,by('json')));
  assert.equal(json.counts.pairs,6);
  assert.equal(json.synthetic,true);
  assert.ok(json.result.difference>0);
  assert.match(await download(page,by('svg')),/合成示例|Synthetic example/);
  await screenshot('review-paired');
  await by('append').click();
  assert.ok(!await dialog.isVisible());
  const draft=await page.inputValue('#input');
  assert.ok(draft.startsWith('Original draft\n\n'));
  assert.match(draft,/95% CI/);
  assert.doesNotMatch(draft,guard);
  assert.ok(!sent.some(m=>['chat','steer'].includes(m.type)));
  await open();
  await by('duplicate-demo').click();
  assert.equal(await graph.count(),0);
  await run();
  assert.equal(await graph.count(),0);
  assert.ok(!await by('svg').isVisible());
  assert.ok(JSON.parse(await download(page,by('json'))).issues.some(i=>i.code==='repeated_unit'));
  await screenshot('review-blocked');
  await by('clear').click();
  const data='donor,group,score,sample,batch\nAlice,Base,2,s1,secret\nBob,Base,4,s2,secret\nClara,New,8,s3,secret\nDave,New,7,s4,secret';
  for(const field of ['Ｐａｔｉｅｎｔ ＩＤ','subject-no','Animal.No','paired_id','pair-No','参与者编号','对象号','配对编号']) {
    await fill(data.replace('donor',field).replace('batch','Lane.No'));
    assert.equal(await by('unit').inputValue(),'0');
    assert.equal(await by('batch').inputValue(),'4');
    assert.ok(!await by('confirm').isVisible());
    await by('unit').selectOption('3');
    assert.match(await by('error').textContent(),/独立对象/);
  }
  for(const field of ['Cell_Barcode','barcode','cell no','细胞核编号','文库号','条形码','spot_ID','library','行号','index','nucleus']) {
    await fill(data.replace('donor',field));
    await by('unit').selectOption('3');
    assert.ok(await by('run').isDisabled());
    assert.match(await by('error').textContent(),/非独立列/);
  }
  for (const field of ['受试者编号','BatchNo']) {
    await fill(data.replace('sample',field));
    assert.ok(await by('run').isDisabled());
    assert.match(await by('error').textContent(),/多个/);
  }
  await fill(data.replace('donor','样本编号'));
  await by('unit').selectOption('0');
  await by('design').selectOption('independent');
  await by('a').selectOption('0');
  assert.ok(await by('run').isDisabled());
  assert.ok(await by('confirm').isVisible());
  await by('confirm').check();
  assert.ok(await by('run').isEnabled());
  await by('unit').selectOption('3');
  assert.ok(!await by('confirm').isChecked());
  assert.ok(await by('run').isDisabled());
  for (const bad of [data.replace('Alice','NA'),data.replace('Bob','alice'),data.replace('Alice',' Alice'),
    data.replace('Alice','<NA>'),data.replace('Alice','未知'),
    data.replace('score','DONOR'),data.replace('2,s1','2,2,s1'),data.replace(',secret\n',',\n'),
    data.replace('4,s2','NaN,s2'),data.replace('Alice','"Alice'),data.replace('Dave,New','Dave,Other')]) {
    await fill(bad);
    assert.ok(await by('run').isDisabled());
    assert.match(await by('error').textContent(),/行|列名|两个组/);
  }
  assert.equal(calls.length,2);
  await by('file').setInputFiles({name:'source.tsv',mimeType:'text/tab-separated-values',buffer:Buffer.from(data.replaceAll(',','\t'))});
  await page.waitForFunction(()=>document.getElementById('sr-data').value.includes('\t'));
  await by('unit').selectOption('3');
  assert.match(await by('error').textContent(),/独立对象/);
  await by('unit').selectOption('0');
  await by('design').selectOption('independent');
  assert.ok(await by('run').isDisabled());
  await by('a').selectOption('1');
  await run();
  assert.equal(calls[2].rows[0].arm,'B');
  assert.equal(calls[2].rows[0].batch,'b1');
  assert.equal(JSON.parse(await download(page,by('json'))).synthetic,false);
  await page.setViewportSize({width:375,height:700});
  assert.ok(await dialog.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
  await screenshot('review-mobile');
  await page.setViewportSize({width:1280,height:800});
  hold=new Promise(resolve=>{done=resolve;});
  await Promise.all([whenRequested(),by('run').click()]);
  await by('a').selectOption('0');
  done();
  await page.waitForTimeout(150);
  assert.ok(!await by('actions').isVisible());
  assert.equal(await graph.count(),0);
  fail=true;
  await by('run').click();
  await by('error').waitFor();
  assert.equal(await graph.count(),0);
  fail=false;
  hold=new Promise(resolve=>{done=resolve;});
  await Promise.all([whenRequested(),by('run').click()]);
  await page.evaluate(()=>window.StudyReview.reset());
  done();
  await open();
  assert.equal(await by('data').inputValue(),'');
  assert.equal(await graph.count(),0);
  assert.equal(await page.inputValue('#input'),draft);
  assert.deepEqual(errors,[]);
  console.log('PASS study review: pairing, blocked repeats, anonymization, exports, file, invalid rows, draft, mobile, aborts');
}).catch(e=>{console.error(e);process.exitCode=1;});
