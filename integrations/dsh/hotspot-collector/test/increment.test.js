import {test} from 'node:test';
import assert from 'node:assert/strict';
import {mkdtemp,readdir,readFile,rm,writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import { fixtureTempDir } from './fixture-temp.js';
import {refreshCulture} from '../lib/writing/culture.js';
import {readTrends} from '../lib/writing/trends.js';

const minute=60_000,slot=120*minute;
const start=Date.parse('2026-12-13T08:00:00+08:00');
const video=(id,tag=id,published=start-60*minute,replies=10)=>({
  aid:id,bvid:'BV'+String(id).padStart(10,'0'),tid:tag,title:'榜单视频 '+id,
  pubdate:published/1000,stat:{reply:replies}
});
const comment=(text,time)=>({content:{message:text},ctime:time/1000});

async function fixture(t){
  const dir=await mkdtemp(join(fixtureTempDir(),'culture-increment-'));
  t.after(()=>rm(dir,{recursive:true,force:true}));
  const reads=[];
  let feeds=0;
  async function refresh(at,list,reply=()=>[],clock=()=>at){
    return refreshCulture({dir,clock,get:async url=>{
      if(url.includes('popular?')){
        feeds++;
        return {data:{list:typeof list==='function'?await list():list}};
      }
      if(url.includes('/reply?')){
        const aid=Number(new URL(url).searchParams.get('oid'));
        reads.push(aid);
        return {code:0,data:{replies:reply(aid)}};
      }
      if(url.includes('top.baidu.com'))return {data:{cards:[{content:[{word:'示例'}]}]}};
      return [{url:'https://www.v2ex.com/t/12',title:'示例',created:start/1000-100}];
    }});
  }
  const snapshot=async at=>JSON.parse(await readFile(join(dir,Math.floor(at/slot)+'.json'),'utf8'));
  return {refresh,reads,dir,snapshot,feeds:()=>feeds};
}

test('next slot prioritizes recent unread videos in different partitions',async t=>{
  const {refresh,reads,dir,snapshot}=await fixture(t);
  const first=await refresh(start,[video(1),video(2)],()=>[comment('流水历史评论',start-1_000)]);
  assert.equal(first.comments,2);
  const later=start+slot;
  const next=await refresh(later,[video(1),video(2),video(3,3),video(4,3,later-1_000),video(5,5)],
    id=>[comment('实时增量 '+id,later)]);
  assert.deepEqual(reads,[1,2,4,5]);
  assert.deepEqual(next.increment,{newVideos:3,revisitedVideos:0,commentReads:2,newComments:2,repeatedComments:0});
  const current=await snapshot(later);
  assert.deepEqual(current.increment,next.increment);
  assert.deepEqual(current.items.filter(x=>x.platform==='bilibili').map(x=>x.comments.length),[0,0,0,1,1]);
  assert.equal((await readTrends({term:'流水历史'},dir,later,dir)).matching,2);
  assert.equal((await refresh(later,[video(9)])).cached,true);
  assert.deepEqual(reads,[1,2,4,5]);
});

test('increased public comment count triggers one revisit while archived comments retain their dates',async t=>{
  const {refresh,reads,snapshot}=await fixture(t);
  const old=comment('旧评论',start-1_000),unseenOld=comment('以前没采到的评论',start-2_000);
  await refresh(start,[video(1),video(2)],()=>[old]);
  const later=start+slot,newest=comment('新评论',later-1_000),future=comment('未来评论',later+1_000);
  const growing=[video(1,1,undefined,11),video(2)];
  const next=await refresh(later,growing,()=>[old,unseenOld,newest,future,newest]);
  assert.deepEqual(reads,[1,2,1]);
  assert.equal(next.comments,2);
  assert.deepEqual(next.increment,{newVideos:0,revisitedVideos:1,commentReads:1,newComments:1,repeatedComments:2});
  assert.deepEqual((await snapshot(later)).items[0].comments.map(x=>[x.text,Date.parse(x.published_at)]),[
    ['以前没采到的评论',start-2_000],['新评论',later-1_000]
  ]);
  assert.deepEqual((await snapshot(start)).items[0].comments.map(x=>x.text),['旧评论']);
  await refresh(start+2*slot,growing);
  assert.deepEqual(reads,[1,2,1]);
  const cool=await refresh(start+3*slot,growing,()=>[old]);
  assert.deepEqual(reads,[1,2,1,2]);
  assert.equal(cool.increment.revisitedVideos,1);
  assert.equal(cool.increment.newComments,0);
  assert.equal(cool.comments,0);
});

test('concurrent refreshes and the minimum gap coalesce a refresh across midnight',async t=>{
  const {refresh,feeds,dir}=await fixture(t);
  const midnight=Date.parse('2026-12-14T00:00:00+08:00');
  const before=midnight-4*minute,finished=midnight+3*minute;
  let now=before;
  const {promise:entered,resolve:started}=Promise.withResolvers();
  const {promise:barrier,resolve:release}=Promise.withResolvers();
  const task=refresh(before,async()=>{
    started();
    await barrier;
    return [video(1)];
  },undefined,()=>now);
  await entered;
  try{
    await assert.rejects(refresh(before,[video(1)]),/in_progress/);
    await assert.rejects(refresh(midnight,[video(1)]),/in_progress/);
  }finally{
    now=finished;
    release();
    await task;
  }
  const cached=await refresh(finished+15*minute-1,[video(2)]);
  assert.equal(cached.cached,true);
  assert.equal(Date.parse(cached.finished_at),finished);
  assert.equal(feeds(),1);
  assert.deepEqual(await readdir(dir),[Math.floor(before/slot)+'.json']);
  assert.equal((await refresh(finished+15*minute,[video(2)])).cached,false);
  assert.equal(feeds(),2);
});

test('a failed comment attempt stops sampling and is remembered across slots',async t=>{
  const {refresh,reads}=await fixture(t);
  const list=[video(1),video(2)];
  const first=await refresh(start,list,()=>{throw Error('failure')});
  assert.equal(first.sources[0].status,'partial');
  assert.equal(first.increment.commentReads,1);
  assert.equal((await refresh(start+minute,list)).cached,true);
  assert.deepEqual(reads,[1]);
  await refresh(start+slot,list);
  assert.deepEqual(reads,[1,2]);
});

test('an interrupted slot preserves its reservation and cannot repeat the same refresh',async t=>{
  const {refresh,feeds,dir}=await fixture(t);
  const temporary=join(dir,Math.floor(start/slot)+'.json.tmp');
  await writeFile(temporary,'interrupted');
  await assert.rejects(refresh(start,[video(1)]),/unavailable/);
  assert.equal(feeds(),0);
  assert.equal(await readFile(temporary,'utf8'),'interrupted');
  assert.equal((await refresh(start+slot,[video(2)])).cached,false);
  assert.equal(feeds(),1);
});

test('legacy snapshots and receipts preserve old observations',async t=>{
  const {refresh,reads,dir}=await fixture(t);
  const finished_at=new Date(start).toISOString();
  const old={v:1,started_at:finished_at,finished_at,sources:[],items:[{
    platform:'bilibili',url:'https://www.bilibili.com/video/BV0000000001',
    comments:[{text:'早先读过',published_at:new Date(start-1_000).toISOString()}]
  }]};
  await writeFile(join(dir,Math.floor(start/slot)+'.json'),JSON.stringify(old));
  assert.deepEqual(await refresh(start,[video(2)]),{cached:true,finished_at,sources:[],comments:1});
  await refresh(start+slot,[video(1),video(2)]);
  assert.deepEqual(reads,[2]);
});
