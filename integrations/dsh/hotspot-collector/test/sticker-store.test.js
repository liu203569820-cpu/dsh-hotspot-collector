import {test} from 'node:test';
import assert from 'node:assert/strict';
import {mkdirSync,existsSync,mkdtempSync,readFileSync,writeFileSync,readdirSync,linkSync} from 'node:fs';
import { fixtureTempDir } from './fixture-temp.js';
import {join} from 'node:path';
import {library} from '../lib/writing/sticker-store.js';
import {stickerTools,serveStickers} from '../lib/writing/sticker-tools.js';
import {prepare} from '../lib/writing/prepare.js';
import {makeHandler} from '../lib/index.js';

const png=Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGMwnZH9HwAEdgI4gOP/dwAAAABJRU5ErkJggg==','base64');
const meta={file:'test.png',title:'击掌',description:'一起做成一件事时庆祝',tags:['庆祝','成功'],intent:'celebrate',source:'合成测试',license:'original'};
const input={scene:'group',redacted:true,self:'我',target:'甲',text:'甲：终于过了，撒花！',sticker:{group_style:'common',intent:'celebrate'}};
function fixture(){
  const dir=mkdtempSync(join(fixtureTempDir(),'sticker-fixture-')),store=library(dir);
  store.initialize();
  const file=join(dir,'inbox',meta.file);
  writeFileSync(file,png);
  const tools=Object.fromEntries(stickerTools(store,async()=>({pulse:{history:'fresh',tone:'unknown',sources:[]}})).map(t=>[t.name.slice(15),t.execute]));
  const sha256=store.ingest({file:meta.file}).sha256;
  return {store,tools,dir,file,approved:{...meta,sha256,approved:true}};
}
test('inspection alone writes no image, import is hash-bound and idempotent',async()=>{
  const {store,tools,dir,approved}=fixture();
  assert.equal(store.search().length,0);
  assert.equal((await tools.import({file:meta.file})).status,'confirmation_required');
  for(const patch of [{sha256:'0'.repeat(64)},{source:''},{license:'unknown'},{intent:'other'},{tags:[]},{url:'https://invalid.test'},{group:'test'}, {file:'../test.png'},{file:'CON.png'}]){
    assert.equal((await tools.import({...approved,...patch})).status,'unavailable');
  }
  const a=await tools.import(approved),b=await tools.import({...approved,title:'不同标题'});
  assert.equal(a.status,'imported');assert.equal(b.status,'duplicate');
  assert.equal(a.id,b.id);assert.equal(store.search()[0].title,meta.title);
  assert.equal(readdirSync(join(dir,'originals')).length,1);
  assert.deepEqual(store.image(a.id).b,png);
  assert.equal((await tools.search({term:'成功'})).items.length,1);
  assert.equal((await tools.search({term:'完全没有'})).items.length,0);
  assert.equal((await tools.search({text:'不能当搜索材料'})).status,'unavailable');
  assert.equal((await tools.search({limit:100})).status,'unavailable');
});
test('inbox cannot substitute arbitrary files, stale approvals or forged images',()=>{
  const {store,file,dir,approved}=fixture();
  for(const content of [Buffer.from('not an image'),png.subarray(0,18),Buffer.concat([png,Buffer.from('private')])]){
    writeFileSync(file,content);
    assert.throws(()=>store.ingest({file:'test.png'}));
    assert.throws(()=>store.ingest(approved));
  }
  writeFileSync(file,png);
  linkSync(file,join(dir,'inbox','linked.png'));
  assert.throws(()=>store.ingest({...approved,file:'linked.png'}));
  assert.equal(store.search().length,0);
});
test('ordinary calls never consult library, constraints do not disturb existing decisions',()=>{
  const {sticker,...args}=input;
  const trap={search(){assert.fail('unexpected lookup')}};
  assert.equal(prepare(args,trap).stickers,undefined);
  for(const text of ['甲：不用再回了','甲：我现在有点烦，这事让我不太好受','甲：稍等一下','甲：[回复 #8] 消息','甲：图就别发了\n甲：上线啦','甲：几点集合？']){
    const r=prepare({...input,text},trap),base=prepare({...args,text});
    assert.equal(r.next,base.next);assert.equal(r.instruction,base.instruction);
    assert.equal(r.stickers.mode,'none');assert.notEqual(r.stickers.reason,'library_unavailable');
    assert.deepEqual(r.stickers.candidates,[]);assert.equal(r.send_allowed,false);
  }
  for(const bad of [{format:'apng'},{intent:'other'},{group_style:1},{exclude:['x']},{send:true},{recent_image:1}]){
    const r=prepare({...input,sticker:{...sticker,...bad}},trap);
    assert.equal(r.next,'draft');assert.equal(r.stickers.reason,'invalid_sticker');
  }
  assert.equal(prepare(input,{search(){throw Error()}}).stickers.reason,'library_unavailable');
});
test('the caller makes the choice, no implied confirmation, scope stays local',async()=>{
  const {store,tools,approved}=fixture();
  const {id}=store.ingest(approved);
  const result=prepare(input,store);
  assert.equal(result.stickers.mode,'optional');
  assert.equal(result.send_allowed,false);
  assert.deepEqual(result.stickers.candidates.map(x=>x.id),[id]);
  assert.ok(!('selected' in result.stickers));
  assert.doesNotMatch(JSON.stringify(result),/终于过了|撒花/);
  for(const filter of [{format:'gif'},{exclude:[id]},{intent:'cheer'},{group_style:'rare'}]){
    assert.equal(prepare({...input,sticker:{...input.sticker,...filter}},store).stickers.mode,'none');
  }
  assert.deepEqual(store.observed(id),[]);
  const inputFeedback={id,outcome:'no_reply',event_id:'a'.repeat(32)};
  assert.equal((await tools.feedback(inputFeedback)).status,'confirmation_required');
  assert.deepEqual(store.observed(id),[]);
  const record={...inputFeedback,confirmed:true};
  assert.equal((await tools.feedback({...record,text:'不留正文'})).status,'unavailable');
  assert.equal((await tools.feedback(record)).status,'recorded');
  assert.equal((await tools.feedback(record)).status,'duplicate');
  assert.equal((await tools.feedback({...record,outcome:'forced'})).status,'conflict');
  const review=await tools.trends({term:'庆祝',id});
  assert.equal(review.publicWord.history,'fresh');assert.equal(review.imageTrend,'unknown');
  assert.equal(review.related[0].id,id);
  assert.deepEqual(review.localFeedback,[{outcome:'no_reply',n:1}]);
  writeFileSync(result.stickers.candidates[0].path,'tampered');
  assert.equal(prepare(input,store).stickers.mode,'none');
  assert.throws(()=>store.image(id));
});
test('catalog only serves authenticated, verified local content; paths are not in catalog',async()=>{
  const {store,approved}=fixture(),base='/api/writing/stickers';
  const {id}=store.ingest(approved);
  const res={setHeader(){},writeHead(code,headers){this.code=code;this.headers=headers},end(body){this.body=body}};
  const req={method:'GET',url:'/api/hotspot-collector'+base};
  await makeHandler(()=>({requestRejection:()=>401}),()=>assert.fail())(req,res);
  assert.equal(res.code,401);
  const run=(route,query='',method='GET')=>{serveStickers({method},res,route,query,store);return res.code};
  assert.equal(run(base),200);
  assert.equal(JSON.parse(res.body).items[0].path,undefined);
  assert.equal(run(base+'/'+id),200);assert.equal(res.headers['content-type'],'image/png');
  assert.deepEqual(res.body,png);
  assert.equal(run(base,'term=xxx'),400);
  assert.equal(run(base,'','POST'),405);
  for(const name of ['../foo','%2e%2e','x',id+'.png',id+'/test','s_'+'3'.repeat(64)])
    assert.equal(run(base+'/'+name),404);
});

test('first approved import creates an empty installation’s storage, never on read or preview', () => {
  const dir=mkdtempSync(join(fixtureTempDir(),'sticker-clean-'));
  const store=library(dir), db=join(dir,'stickers.sqlite3');
  assert.deepEqual(store.search(),[]);
  mkdirSync(join(dir,'inbox'));
  writeFileSync(join(dir,'inbox',meta.file),png);
  const {sha256}=store.ingest({file:meta.file});
  assert.equal(existsSync(db),false);
  assert.equal(store.ingest({...meta,approved:true,sha256}).status,'imported');
  assert.equal(store.search().length,1);
});
