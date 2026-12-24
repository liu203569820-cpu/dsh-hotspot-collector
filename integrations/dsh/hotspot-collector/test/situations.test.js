import test from 'node:test';
import assert from 'node:assert/strict';
import {assessFit,threadStyle} from '../lib/writing/context.js';
import {assessPulse,classify} from '../lib/writing/pulse.js';
import {makeHandler} from '../lib/index.js';

const first='甲：@我 老电影配饭就是电子榨菜\n乙：[回复 #1] 下顿饭也留着当电子榨菜';
const local=(line,history='fresh')=>assessFit({text:first+'\n'+line,word:'电子榨菜',history});
test('later serious turns override playful evidence without crossing speakers or addressees',()=>{
  for(const history of ['unknown','fresh','rising','steady','fading','mixed']){
    for(const line of ['在急诊，急着找人','我认真的，先说正事','我没在开玩笑','别拿这个说了','不用回了谢谢',
      '下班了，先不聊了','算了，不用回复了','明天帮我看下文件吧','我不是这个意思','其实问的是文件在哪','我说的是字面意思']){
      for(const prefix of ['甲：','甲：[回复 #1] ']){
        assert.notEqual(local(prefix+line,history).decision,'consider',prefix+line);
      }
    }
    for(const text of ['别玩这个了','我是说真的','我们说的不是一个东西'])
      assert.notEqual(local('乙：[回复 #1] '+text,history).decision,'consider',text);
  }
  for(const row of ['丙：我是说真的','甲：@丙 明天帮我看下文件吧','丙：@乙 先说正事'])
    assert.equal(local(row).decision,'consider',row);
  assert.equal(local('甲：[回复 #1] 算了，不用回复了').decision,'skip');
  assert.equal(local('甲：[回复 #1] 不用回了谢谢').decision,'skip');
});
test('rhythm does not borrow private wording or length from a parallel topic or repeated message',()=>{
  const extra='丙：[回复 #1] 下饭还得配它';
  const text=first+'\n'+extra;
  const before=threadStyle({text,self:'我'});
  assert.equal(before.samples,3);
  assert.equal(before.emoji,0);
  assert.doesNotMatch(JSON.stringify(before),/甲|榨菜|老电影/);
  assert.deepEqual(threadStyle({text:text+'\n'+extra+'\n丁：'+('别的事啦🤣'.repeat(50)),self:'我'}),before);
  assert.equal(threadStyle({text:first,self:'我'}),null);
});
test('quoted explanation, copied speech, ASCII fragments and ambiguous negation cannot cast a usage vote',()=>{
  for(const [text,key] of [['她说“甜品”','甜品'],['转发：甜品真好','甜品'],['甜品是个什么梗','甜品'],['不知道甜品啥意思','甜品'],['today','day'],['甜品一点也不过气','甜品'],['甜品甜品甜品','甜品']])
    assert.notEqual(classify(text,key),'use',text);
  assert.equal(classify('甜品一点也不过气','甜品'),'quoted');
  assert.equal(classify('别再刷“甜品”了','甜品'),'negative');
  assert.equal(classify('今晚这份甜品打包带走','甜品'),'use');
});
const now=Date.parse('2026-12-13T11:15:00+08:00');
function series(platform,pattern,totals=[8,8,8]){
  const values=[];
  for(let n=0;n<3;n++)for(let j=0;j<totals[n];j++){
    const id=platform+'-'+n+'-'+j;
    const observed=now-(48*(2-n)+(j%2?30:6))*3600000;
    const word=j<pattern[n]?'甜品':'火锅';
    values.push([id,[{platform,url:'https://example.invalid/'+id,observed,
      lines:[{text:'帖子'+id},{text:word+'吃一口就走'+id,time:observed-3600000}]}]]);
  }
  return values;
}
const pulse=(rows,extra)=>assessPulse(new Map(rows),'甜品',now,extra);
test('one platform rising while another falls is mixed, and changes in exposure alone do not imply growth',()=>{
  const a=series('bilibili',[1,2,6]),b=series('weibo',[6,4,1]);
  assert.equal(pulse([...a,...b]).history,'mixed');
  assert.equal(pulse([...b,...a].reverse()).history,'mixed');
  assert.equal(pulse(series('weibo',[3,4,6],[6,8,12])).history,'steady');
  assert.equal(pulse(series('weibo',[0,0,21],[6,6,24])).history,'unknown');
  assert.equal(pulse(a,{invalid:1}).history,'unknown');
  assert.equal(pulse(a,{days:3}).history,'unknown');
  for(let i=0;i<25;i++){
    const shuffled=a.slice(i).concat(a.slice(0,i));
    assert.deepEqual(pulse(shuffled),pulse(a));
  }
});
test('term endpoint is authenticated, read only, closed to transcripts, no arbitrary arguments or network',async t=>{
  const calls=[];
  const fetch=t.mock.method(globalThis,'fetch',()=>assert.fail('network'));
  const handler=makeHandler(()=>({requestRejection:r=>r.denied}),()=>({get:n=>({execute(args){
    calls.push({n,args});return {pulse:{history:'unknown'},board:[],raw:'must be omitted'};
  }})}));
  const url='/api/hotspot-collector/api/writing/pulse';
  for(const [data,status,extra={}] of [
    [{term:'甜品'},401,{denied:401}],[{term:'甜品'},403,{headers:{'sec-fetch-site':'cross-site'}}],
    [{term:'甜品'},404,{url:url+'?extra=1'}],[{term:'甜品'},404,{method:'GET'}],
    [{term:'甲：你好'},422],[{term:'甜品',text:'不能提交'},422],[{term:'甜品',allow_paid:true},422],
    [{term:'１２３４５６７'},422],[{term:''},422],[{term:'甜品'},200]
  ]){
    const req={url,method:'POST',headers:{'content-type':'application/json'},async *[Symbol.asyncIterator](){yield Buffer.from(JSON.stringify(data))},...extra};
    const res={setHeader(){},writeHead(status,headers){this.status=status;this.headers=headers},end(body){this.value=JSON.parse(body)}};
    await handler(req,res);
    assert.equal(res.status,status);assert.equal(res.headers['cache-control'],'no-store');
    assert.equal(res.value.raw,undefined);
  }
  assert.deepEqual(calls,[{n:'huashu_trends',args:{term:'甜品',days:7,lane:'culture'}}]);
  assert.equal(fetch.mock.callCount(),0);
});
test('one burst observed in just one fetch cannot establish recent adoption',()=>{
  const rows=series('bilibili',[0,0,4]);
  assert.equal(pulse(rows).history,'fresh');
  for(const [,group] of rows.slice(-8,-4))group[0].round=now-1000;
  assert.equal(pulse(rows).history,'unknown');
});
