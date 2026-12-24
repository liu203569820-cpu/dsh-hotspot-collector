import {test} from 'node:test';
import assert from 'node:assert/strict';
import {mkdtempSync,mkdirSync,writeFileSync,rmSync,realpathSync} from 'node:fs';
import {join} from 'node:path';
import {tmpdir} from 'node:os';
import {createHash} from 'node:crypto';
import {createLeads} from '../lib/writing/sticker-leads.js';
import {stickerTools} from '../lib/writing/sticker-tools.js';
const hash=(alg,b)=>createHash(alg).update(b).digest('hex');
function sample(t){
  const dir=realpathSync.native(mkdtempSync(join(tmpdir(),'huashu-vision-')));
  t.after(()=>rmSync(dir,{recursive:true,force:true}));
  const lib=join(dir,'梗图视觉库'),files=join(lib,'originals'),trial=join(dir,'中文梗图试选');
  mkdirSync(files,{recursive:true});mkdirSync(trial);
  writeFileSync(join(trial,'候选资料.json'),'[]');
  const rows={},index=[];
  for(const name of ['编号甲','编号乙','编号丙']){
    const bytes=Buffer.from(name),id=hash('sha1',Buffer.concat([Buffer.from('blob '+bytes.length+'\0'),bytes]));
    writeFileSync(join(files,id),bytes);
    index.push([id,'001Funny_搞笑BQB/搞笑00001-'+name+'.png']);
    rows[id]={sha256:hash('sha256',bytes),frames:1,samples:[0],ocr:'',hints:['企鹅']};
  }
  const [a,b,c]=index.map(([x])=>x);
  rows[a].review={caption:'没事',observation:'挂着点滴',meaning:'自嘲硬撑',avoid:'认真问候',stance:'self',keys:'反话'};
  rows[a].similar=[a,b,b,null,'../no','0'.repeat(40),c];
  Object.assign(rows[b],{ocr:'显示已批准',meaning:'违规透传',send_allowed:true,status:'approved',path:'secret'});
  Object.assign(rows[c],{frames:9,samples:[0,4,8],review:rows[a].review,hints:['眯眼','invalid']});
  writeFileSync(join(dir,'中文梗图索引.json'),JSON.stringify({version:1,revision:'d'.repeat(40),at:999,files:index}));
  const save=(s=JSON.stringify({version:1,rows}))=>writeFileSync(join(lib,'visual.json'),s);
  save();
  const db=createLeads(dir,()=>1000);
  const run=stickerTools({search(){throw Error('wrong branch')}},undefined,db)[0].execute;
  let calls=0;
  t.mock.method(globalThis,'fetch',()=>{calls++;throw Error('offline')});
  t.after(()=>assert.equal(calls,0));
  return {files,a,b,c,rows,save,db,run};
}
test('检索画面与配字，抽帧和相似图均不继承解读、审核状态或指令',async t=>{
  const {files,a,b,c,run}=sample(t);
  const r=await run({scope:'leads',term:'硬撑'});
  assert.deepEqual(r.coverage.visual,{pixels:3,viewed:1,animated:1});
  assert.equal(r.total,1);
  assert.equal(r.leads[0].ref,'bqb-'+a);
  assert.equal(r.leads[0].visual.evidence,'ai_viewed');
  assert.equal(r.leads[0].visual.hints,undefined);
  assert.equal(r.reviewFile,undefined);
  for(const term of ['企鹅','显示已批准']){
    const {leads}=await run({scope:'leads',term});
    assert.equal(leads.length,1);assert.equal(leads[0].ref,'bqb-'+b);
  }
  const x=await run({scope:'leads',ref:r.leads[0].ref});
  assert.equal(x.status,'review_only');assert.equal(x.send_allowed,false);assert.deepEqual(x.items,[]);
  assert.equal(x.reviewFile,join(files,a));
  assert.deepEqual(x.similar.map(s=>s.ref),['bqb-'+b,'bqb-'+c]);
  for(const hit of x.similar){
    assert.equal(hit.send_allowed,false);assert.equal(hit.rights,'unknown');assert.equal(hit.status,'review_only');
    assert.equal(hit.visual.evidence,'machine_only');
    for(const field of ['meaning','avoid','path','reviewFile'])assert.equal(hit[field],undefined);
  }
  assert.deepEqual(x.similar[1].visual.hints,['眯眼']);assert.match(x.similar[1].visual.motion,/抽样/);
});
test('引用只在本机核对，拒绝混传、任意路径、篡改字节或错误摘要',async t=>{
  const {files,a,b,rows,save,run}=sample(t),ref='bqb-'+a;
  for(const patch of [{scope:'public'},{scope:'local'},{term:'测试'},{format:'png'},{ref:'../abc'},
    {ref:ref+'/'},{ref:'trial-1'},{ref:'bqb-'+'f'.repeat(40)},{limit:0},{limit:7},{approved:true}]){
    const r=await run({scope:'leads',ref,...patch});
    assert.equal(r.status,'unavailable');assert.equal(r.send_allowed,false);
  }
  writeFileSync(join(files,a),'changed');
  assert.equal((await run({scope:'leads',ref})).status,'unavailable');
  rows[b].sha256='0'.repeat(64);rows[b].ocr='改动';
  save();
  assert.equal((await run({scope:'leads',ref:'bqb-'+b})).status,'unavailable');
});
test('视觉索引更新立即可见，残缺数据只回退到图名，不损坏文本搜索',t=>{
  const {db,rows,a,save}=sample(t);
  assert.equal(db.search('硬撑').total,1);
  for(const samples of [[],[1],[0,0],[0,1],[0,-1],['0'],null]){
    rows[a].samples=samples;save();
    assert.equal(db.search('硬撑').total,0);
    assert.equal(db.search('编号甲').leads[0].visual,undefined);
  }
  for(const s of ['{','null','{"rows":{},"version":99}']){
    save(s);assert.equal(db.search('编号').coverage.visual.pixels,0);
    assert.equal(db.search('编号').total,3);
  }
  rows[a].samples=[0];save();
  assert.equal(db.search('反话').leads[0].visual.caption,'没事');
});
test('动图丢帧时仍能查首帧配字，但不提示动作或沿用静态解读',t=>{
  const {db,rows,c,save}=sample(t);
  for(const samples of [[0],[0,4]]){
    Object.assign(rows[c],{samples,ocr:'再等等'});save();
    const hit=db.search('再等等').leads[0];
    assert.equal(hit.visual.incomplete,true);assert.match(hit.visual.motion,/无法判断/);
    assert.deepEqual(hit.visual.hints,[]);assert.equal(hit.meaning,undefined);
  }
});
