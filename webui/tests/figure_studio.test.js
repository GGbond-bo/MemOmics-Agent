'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const {createHash} = require('node:crypto');
const { parse, summarize, scale, style, guessColumns, formatMedians, offsetFor } = require('../assets/figure_studio.js');
const vendor = require('../assets/vendor/d3/d3.min.js');
const source = fs.readFileSync(require.resolve('../assets/figure_studio.js'),'utf8');

function loadWith(library) {
  const context = {module:{exports:{}},require(path) {
    assert.equal(path,'./vendor/d3/d3.min.js');
    return library;
  }};
  vm.runInNewContext(source,context);
  return context.module.exports;
}

test('vendored browser bundle matches the pinned npm D3 7.9.0 distribution', () => {
  const bytes = fs.readFileSync(require.resolve('../assets/vendor/d3/d3.min.js'));
  assert.equal(createHash('sha256').update(bytes).digest('hex'),
    'f2094bbf6141b359722c4fe454eb6c4b0f0e42cc10cc7af921fc158fceb86539');
  assert.equal(vendor.version,'7.9.0');
});

test('no alternative calculations when D3 is unavailable, incomplete or incompatible', () => {
  for (const library of [undefined, {...vendor,version:'7.8.0'}, {...vendor,median:undefined}, {...vendor,index:null}]) {
    const unavailable = loadWith(library);
    assert.throws(() => unavailable.parse('g,v\nA,10'),/D3 7\.9\.0/);
    assert.throws(() => unavailable.summarize(parse('g,v\nA,10'),0,1,-1,false),/D3 7\.9\.0/);
    assert.throws(() => unavailable.scale([10]),/D3 7\.9\.0/);
  }
});

test('published APIs perform parsing, grouping, pairing, median and axis generation', () => {
  const calls = new Set();
  const observed = {...vendor};
  for (const name of ['dsvFormat','group','index','difference','median','extent','scaleLinear']) {
    observed[name] = (...args) => { calls.add(name); return vendor[name](...args); };
  }
  const studio = loadWith(observed);
  const groups = studio.summarize(studio.parse('group,value,id\nA,5,x\nA,1,y\nB,9,y\nB,20,x'),0,1,2,true);
  assert.equal(groups[1].median, vendor.median([9,20]));
  const axis = studio.scale([1,5,9,20]);
  assert.deepEqual(axis.ticks, vendor.scaleLinear().domain([axis.low,axis.high]).ticks(4));
  assert.deepEqual(calls,new Set(['dsvFormat','group','index','difference','median','extent','scaleLinear']));
});

test('paired point spacing considers both endpoints and keeps the original Y values', () => {
  const prior = [];
  for (const [y,pairY] of [[10,80],[45,81],[46,100],[12,101]]) {
    const p = {y,pairY};
    p.dx = offsetFor(p,prior,2.7,130);
    assert.equal(p.y,y);
    assert.equal(p.pairY,pairY);
    for (const q of prior) {
      assert.ok(Math.hypot(p.dx-q.dx,p.y-q.y)>=5.4);
      assert.ok(Math.hypot(p.dx-q.dx,p.pairY-q.pairY)>=5.4);
    }
    prior.push(p);
  }
  assert.notEqual(prior[0].dx,prior[1].dx);
  assert.ok(Number.isFinite(offsetFor({y:1,pairY:1},[{y:1,pairY:1,dx:0}],3.5,8)));
});

test('ID columns are never guessed as values, explicit measurements win', () => {
  for (const id of ['subject_id','Patient ID','Donor-ID','participantID','patient_id','样本编号','pair_id']) {
    assert.deepEqual(guessColumns([id,'Group','batch','Score']),{id:0,group:1,value:3});
    assert.deepEqual(guessColumns(['group',id,'value']),{id:1,group:0,value:2});
    assert.equal(guessColumns([id,'Group','sample_id']).value,-1);
  }
  assert.deepEqual(guessColumns(['Score','class','subject_id']),{id:2,group:1,value:0});
});

test('median labels stay distinct for large values without ordinary rounding noise', () => {
  const display = values => formatMedians(values.map(median => ({median})));
  assert.deepEqual(display([1e9,1e9+1,0.1+0.2]),[1e9,1e9+1,0.3]);
  assert.deepEqual(display([1,1+Number.EPSILON]),[1,1+Number.EPSILON]);
});

test('quoted CSV, TSV, BOM, line numbers and even/odd medians', () => {
  const data = parse('\ufeffGroup,Value,ID\r\n"A, ""day 1""",3,a\r\n"A, ""day 1""",1e0,b\r\nB,4,a\r\nB,-5,b\r\nB,2,c\r\n');
  const groups = summarize(data,0,1,2,false);
  assert.equal(groups[0].name,'A, "day 1"');
  assert.deepEqual(groups.map(g => g.median),[2,2]);
  assert.equal(groups[0].points[1].line,3);
  assert.equal(groups[0].points[1].raw,'1e0');
  assert.equal(groups[1].points.length,3);
  assert.equal(summarize(parse('g\tv\nA\t0'),0,1,-1,false)[0].median,0);
});

test('pair by ID, never by table position or row count', () => {
  const valid = parse('Group,Value,ID\nA,10,x\nA,20,y\nB,21,y\nB,8,x');
  const [a,b] = summarize(valid,0,1,2,true);
  assert.equal(b.ids.get(a.points[0].key).value,8);
  for (const bad of ['A,10,x\nB,11,y','A,1,x\nB,1,x\nB,2,y','A,1,x\nA,2,x','A,1,x\nB,2,x\nC,3,x']) {
    assert.throws(() => summarize(parse('g,v,id\n'+bad),0,1,2,true));
  }
  assert.throws(() => summarize(valid,0,1,-1,true));
  assert.throws(() => summarize(valid,0,0,2,false));
});

test('missing, malformed and oversized data fail explicitly instead of dropping rows', () => {
  for (const raw of ['g,g\na,1','g,\na,1','g,v\na,1,2','g,v\nA,1\n\nB,2','g,v\n"a,1','g,v\n"a"b,1','g,v\n'+'A,1\n'.repeat(1001)]) {
    assert.throws(() => parse(raw));
  }
  for (const bad of ['','NaN','Infinity','1.1.2','0x10','1e-777','1e500','45 mg','1_000']) {
    assert.throws(() => summarize(parse('g,v\nA,1\nB,'+bad),0,1,-1,false),/3/);
  }
  for (const row of ['A,1,',',2,a','A,2,x\nA,3,x']) {
    assert.throws(() => summarize(parse('g,v,id\n'+row),0,1,2,false));
  }
});

test('ticks bracket all observations at ordinary and unusual scales', () => {
  for (const values of [[0],[2.5],[-1],[-2,4],[-1e-7,3e-7],[1e6,1000020],[1.2e80,1.4e80]]) {
    const {low,high,ticks} = scale(values);
    assert.ok(low < Math.min(...values) && high > Math.max(...values));
    assert.ok(ticks.length >= 2 && ticks.length <= 10);
    assert.ok(ticks.every((v,i) => Number.isFinite(v) && (!i || v > ticks[i-1])));
  }
  assert.throws(() => scale([1,1+Number.EPSILON]));
});

test('only an allowlisted, data-free visual style can be applied', () => {
  const base = {version:1,width:120,palette:'orchard',radius:2.7};
  assert.deepEqual(style(JSON.stringify(base)),base);
  for (const extra of [{palette:'constructor'},{width:'120'},{version:2},{radius:-1},{axis:'ID'},{rows:[1,2]}]) {
    assert.throws(() => style(JSON.stringify({...base,...extra})));
  }
  assert.throws(() => style('{"__proto__":{}}'));
});
