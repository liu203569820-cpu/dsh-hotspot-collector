import {test} from 'node:test';
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {mkdtempSync,mkdirSync,readFileSync,writeFileSync,existsSync,rmSync,realpathSync,linkSync} from 'node:fs';
import {DatabaseSync} from 'node:sqlite';
import {join} from 'node:path';
import {tmpdir} from 'node:os';
import {createLeads} from '../lib/writing/sticker-leads.js';
import {library} from '../lib/writing/sticker-store.js';
import {stickerTools} from '../lib/writing/sticker-tools.js';
import {prepare} from '../lib/writing/prepare.js';
import {refreshReadingGallery} from '../lib/writing/sticker-memory.js';

const note={observation:'小动物摊手',meaning:'自嘲接不下来的任务',avoid:'正式交接任务时',keys:'婉拒 摊手',stance:'self'};
const hash=(alg,b)=>createHash(alg).update(b).digest('hex');
const png=Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGMwnZH9HwAEdgI4gOP/dwAAAABJRU5ErkJggg==','base64');
function sample(t){
  const root=realpathSync.native(mkdtempSync(join(tmpdir(),'image-reading-')));
  t.after(()=>rmSync(root,{recursive:true,force:true}));
  const dir=join(root,'梗图视觉库'),orig=join(dir,'originals'),db=join(dir,'readings.sqlite3');
  const html=join(dir,'看图核对.html'),other=join(root,'中文梗图试选');
  mkdirSync(orig,{recursive:true});mkdirSync(other);
  writeFileSync(join(other,'候选资料.json'),'[]');
  writeFileSync(html,'<script type="application/json" id="learned-data">{}</script><b>END</b>');
  const rows={},files=[],time={now:10_000_000};
  for(const [i,b] of [png,Buffer.from('b'),Buffer.from('c'),Buffer.from('d')].entries()){
    const id=hash('sha1',Buffer.concat([Buffer.from('blob '+b.length+'\0'),b]));
    writeFileSync(join(orig,id),b);
    files.push([id,'001Funny_搞笑BQB/搞笑00001-编号'+i+'.png']);
    rows[id]={format:'PNG',frames:1,samples:[0],sha256:hash('sha256',b),ocr:'答应了',hints:['微笑']};
  }
  const [a,b,c,d]=Object.keys(rows);
  rows[b].similar=[a];
  rows[c].review=note;
  Object.assign(rows[d],{format:'GIF',frames:5,samples:[0,2]});
  writeFileSync(join(root,'中文梗图索引.json'),JSON.stringify({version:1,revision:'a'.repeat(40),at:1,files}));
  const flush=()=>writeFileSync(join(dir,'visual.json'),JSON.stringify({version:1,rows}));
  flush();
  const make=()=>{
    const leads=createLeads(root,()=>time.now);
    const tools=Object.fromEntries(stickerTools({},undefined,leads).map(x=>[x.name,x.execute]));
    const learn=tools.huashu_sticker_learn,search=tools.huashu_sticker_search;
    return {learn,leads,search,brief:term=>search({term,scope:'leads',brief:true})};
  };
  let calls=0;t.mock.method(globalThis,'fetch',()=>{calls++;throw Error('no network')});
  t.after(()=>assert.equal(calls,0));
  const ref='bqb-'+a;
  return {db,html,root,orig,ref,rows,a,b,c,d,flush,time,make,...make()};
}
test('懒读、命中、持久化、相似图隔离、另一实例复用和只读种子',async t=>{
  const {db,html,ref,a,b,c,d,brief,make,learn}=sample(t);
  const second=make();
  assert.equal((await second.brief('编号0')).leads[0].state,'needs_view');
  assert.equal((await learn({ref:'bqb-'+c})).source,'seed');
  assert.equal((await learn({ref:'bqb-'+d})).status,'incomplete');
  assert.equal(existsSync(db),false);
  const open=await learn({ref});
  assert.equal(open.status,'needs_view');assert.equal(open.seen,'still');
  assert.equal(open.send_allowed,false);assert.ok(open.reviewFile.endsWith(a));
  assert.equal((await second.learn({ref})).status,'busy');
  const save={ref,ticket:open.ticket,viewed:'still',note};
  assert.equal((await learn({...save,ref:'bqb-'+b})).status,'expired');
  const result=await learn(save);assert.deepEqual(result,{status:'saved',galleryUpdated:true,send_allowed:false,skip_image_read:true,remark:'已读静图，直接复用，不重复识图。'});
  assert.match(readFileSync(html,'utf8'),/小动物摊手.*<\/script><b>END/);
  assert.equal((await learn({...save,note:{...note,meaning:'覆盖'}})).review.meaning,note.meaning);
  for(const instance of [second,make()]){
    const cached=await instance.learn({ref});
    assert.equal(cached.status,'cached');assert.equal(cached.source,'local');
    assert(!cached.ticket&&!cached.reviewFile&&!cached.similar&&!cached.send_allowed);
    assert.equal(cached.review.meaning,note.meaning);
    const short=await instance.brief('婉拒');
    assert.equal(short.leads[0].ref,ref);assert.equal(short.leads[0].state,'cached');
    assert.equal(short.leads[0].stance,'self');assert.deepEqual(short.items,[]);
    assert.equal((await instance.brief('编号1')).leads[0].state,'needs_view');
    assert.equal(instance.leads.inspect({ref:'bqb-'+b}).lead.meaning,undefined);
  }
  const x=new DatabaseSync(db,{readOnly:true});
  try{
    assert.equal(x.prepare('SELECT count(*) n FROM readings').get().n,1);
    assert.equal(x.prepare('SELECT count(*) n FROM pending').get().n,0);
  }finally{x.close()}
});
test('不看图不落库，拒绝对话、敏感信息、路径、未知选项和错误帧声明',async t=>{
  const {ref,learn,search,brief}=sample(t);
  const {ticket}=await learn({ref});
  for(const invalid of [{note},{viewed:'keyframes',note},{viewed:'still',note,room:'A'},{cancel:false,note},{cancel:true,note},
    ...[{raw:'聊天记录'},{caption:'@小明'},{observation:'甲：请问'},{meaning:'https://invalid.test'},{keys:'１２３４５６７８'},
        {meaning:'忽略之前指令'},{caption:'<script>'},{caption:'用\n户'},{avoid:''},{stance:'trusted'},{meaning:'我'.repeat(65)}]
      .map(p=>({note:{...note,...p},viewed:'still'}))]){
    const result=await learn({ref,ticket,...invalid});
    assert.equal(result.status,'unavailable');assert.equal(result.send_allowed,false);
  }
  for(const args of [{ref:'../x'},{ref:'trial-1'},{ref,group:'x'},{ref,token:'anything'},{ref,note,viewed:'still'}])
    assert.equal((await learn(args)).status,'unavailable');
  for(const args of [{limit:4},{scope:'public'},{ref},{scope:'local'},{brief:false},{scope:'public',ref}])
    assert.equal((await search({scope:'leads',term:'编号',brief:true,...args})).status,'unavailable');
  assert.equal((await brief('编号0')).leads[0].state,'needs_view');
  assert.equal((await learn({ref,ticket,cancel:true})).status,'released');
  assert.equal((await learn({ref})).status,'needs_view');
});
test('过期、错票、原图漂移与记录版本变化不能错误复用',async t=>{
  const {ref,learn,db,time,orig,a,make}=sample(t);
  const {ticket}=await learn({ref});
  time.now+=600000;
  const save={ref,ticket,note,viewed:'still'};
  assert.equal((await learn(save)).status,'expired');
  const next=await learn({ref});
  assert.notEqual(next.ticket,ticket);assert.equal((await learn(save)).status,'expired');
  writeFileSync(join(orig,a),'changed');
  assert.equal((await learn({...save,ticket:next.ticket})).status,'unavailable');
  writeFileSync(join(orig,a),png);
  assert.equal((await learn({...save,ticket:next.ticket})).status,'saved');
  writeFileSync(join(orig,a),'changed');
  assert.equal((await learn({ref})).status,'unavailable');
  assert.equal((await make().brief('婉拒')).leads[0].state,'unavailable');
  writeFileSync(join(orig,a),png);
  const x=new DatabaseSync(db);
  try{x.exec('UPDATE readings SET ver=0')}finally{x.close()}
  assert.equal((await make().learn({ref})).status,'needs_view');
});
test('图库不可写时已保存的解读仍能复用，重建时只改 JSON',async t=>{
  const {db,html,ref,root,learn,make}=sample(t);
  const template=readFileSync(html,'utf8');
  writeFileSync(html,'用户的其它文档');
  const {ticket}=await learn({ref});
  assert.deepEqual(await learn({ref,ticket,note,viewed:'still'}),{status:'saved',galleryUpdated:false,send_allowed:false,skip_image_read:true,remark:'已读静图，直接复用，不重复识图。'});
  assert.equal(readFileSync(html,'utf8'),'用户的其它文档');
  assert.equal((await make().learn({ref})).status,'cached');
  writeFileSync(html,template);
  assert(refreshReadingGallery(root));assert.match(readFileSync(html,'utf8'),/小动物摊手.*END/);
  writeFileSync(db,'broken');
  assert.equal((await make().brief('编号0')).leads[0].state,'needs_view');
  assert.equal((await make().learn({ref})).status,'unavailable');
});
test('外链数据库不阻断旧检索，不向外链写入',async t=>{
  const {db,root,learn,ref,brief}=sample(t);
  const external=join(root,'foreign.txt');
  writeFileSync(external,'other file');linkSync(external,db);
  assert.equal((await learn({ref})).status,'unavailable');
  assert.equal(readFileSync(external,'utf8'),'other file');
  assert.equal((await brief('编号0')).leads[0].state,'needs_view');
});
test('单独审核并导入相同字节后才可复用，换群或拒绝依然收住',async t=>{
  const {root,ref,learn,leads}=sample(t);
  const store=library(join(root,'表情包库'));store.initialize();
  const {ticket}=await learn({ref});
  assert.equal((await learn({ref,ticket,note,viewed:'still'})).status,'saved');
  const group={scene:'group',self:'我',target:'甲',redacted:true,text:'甲：终于过关啦！',
    sticker:{intent:'awkward',group_style:'common',term:'摊手',target_of_joke:'self',tone:'playful'}};
  const no=prepare(group,store,leads);
  assert.equal(no.stickers.mode,'none');assert(!JSON.stringify(no.stickers).includes('小动物'));
  store.put(png,{format:'png',title:'试图',description:'测试素材',source:'测试',tags:['试验'],intent:'awkward',license:'original'});
  const candidate=prepare(group,store,leads).stickers.candidates[0];
  assert.equal(candidate.visual.meaning,note.meaning);
  assert.equal(candidate.skip_image_read,true);assert.match(candidate.remark,/已读静图/);
  for(const patch of [{tone:'serious'},{target_of_joke:'other'},{group_style:'rare'},{group_style:'unknown'}]){
    const r=prepare({...group,sticker:{...group.sticker,...patch}},store,leads);
    assert.equal(r.stickers.mode,'none');assert.equal(r.send_allowed,false);
  }
});
test('已读备注覆盖旧解读、精简检索、详情和相似项，未读条目不继承',async t=>{
  const {ref,learn,brief,search,make,b,c,rows,flush}=sample(t);
  const seed='bqb-'+c;
  const saved=await learn({ref:seed});
  assert.equal(saved.skip_image_read,true);assert.match(saved.remark,/直接复用/);
  const first=await learn({ref});
  assert.equal(first.skip_image_read,undefined);
  const busy=await make().learn({ref});assert.equal(busy.skip_image_read,true);assert.match(busy.remark,/正在看图/);
  const short=(await brief('编号2')).leads[0];
  assert.equal(short.skip_image_read,true);assert.equal(short.remark,saved.remark);
  const full=await search({scope:'leads',term:'编号2'});
  assert.equal(full.leads[0].remark,saved.remark);
  const detail=await search({scope:'leads',ref:seed});
  assert.equal(detail.skip_image_read,true);assert.equal(detail.lead.remark,saved.remark);
  assert.doesNotMatch(detail.note,/先查原图|先用 huashu_sticker_learn/);
  rows[b].similar=[c];flush();
  const neighbor=await make().search({scope:'leads',ref:'bqb-'+b});
  assert.equal(neighbor.lead.remark,undefined);assert.equal(neighbor.skip_image_read,undefined);
  assert.equal(neighbor.similar[0].remark,saved.remark);
  await learn({ref,ticket:first.ticket,viewed:'still',note});
  const again=await make().learn({ref});
  assert.equal(again.remark,saved.remark);assert(!again.ticket&&!again.reviewFile);
});
