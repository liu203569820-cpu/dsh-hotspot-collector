import {library,strict,licenses,outcomes} from './sticker-store.js';
import {stickerIntents} from './sticker-fit.js';
import {stickerGroupFields} from './sticker-group.js';
import {readTrends} from './trends.js';
import {discovery} from './sticker-leads.js';
const string=description=>({type:'string',description});
const intent={type:'string',enum:stickerIntents},term=string('只传公开短词，禁止群名、聊天和私梗。');
const formats={type:'string',enum:['png','gif']};
const tool=(name,description,properties,required,execute)=>({
  name:'huashu_sticker_'+name,description:description+' 详见 hotspot_help。',
  parameters:{type:'object',properties,required,additionalProperties:false},
  output:{schema:{type:'object'},render:(_a,v)=>[{type:'text',text:JSON.stringify(v)}]},
  async execute(input={}){
    try{
      if(!strict(input,Object.keys(properties))||!required.every(k=>Object.hasOwn(input,k)))throw Error();
      return {...await execute(input),send_allowed:false};
    }catch{return {status:'unavailable',send_allowed:false,reason:'请核对参数、表情库和已审核图源。不要按成功处理。'}}
  }
});
export function stickerTools(store=library(),trends=readTrends,leads=discovery){
  return [
    tool('search','找图。默认核准库。skip_image_read=true 按备注复用或跳过。leads 支持 concepts 公开概念词与语境字段(intent/tone/target_of_joke/relationship/avoid_tags/can_view_image)，最多返回 3 张含匹配依据、存疑点和动作建议，单轮最多读 2 张未读图。改传 ref 查原图与近邻。public 刷新图名。均禁发，运营用 huashu_prepare。',{
      brief:{type:'boolean',description:'仅 leads 按词查 1 至 3 张。cached 直接复用，ai_keyframes 只看过抽帧。'},
      ref:string('仅 scope=leads，替代 term/concepts，限返回的 bqb- 编号。按原图查相似图，limit 最多 6。'),
      concepts:{type:'array',items:{type:'string'},description:'可选，1 至 5 个公开短概念词（每个 1 至 12 字，不含空格），用于多概念与本地视觉向量语境召回，禁止对话、人名、群名和私梗。'},
      intent,
      tone:stickerGroupFields.tone,
      target_of_joke:stickerGroupFields.target_of_joke,
      relationship:stickerGroupFields.relationship,
      avoid_tags:stickerGroupFields.avoid_tags,
      exclude:{type:'array',items:{type:'string'},description:'仅 scope=leads 语境选图可选，本轮要排除的 bqb-/trial- 编号（最多 32 个）。'},
      can_view_image:{type:'boolean',description:'仅 scope=leads 语境选图可选，调用者当前是否具备看图能力；false 时只返回已读复用，不触发新读图。'},
      vector:{type:'boolean',description:'仅 scope=leads 语境选图可选，是否启用本地视觉向量召回（默认 true）。'},
      term,scope:{type:'string',enum:['local','leads','public']},format:formats,limit:{type:'integer',enum:[1,2,3,4,5,6,7,8,9,10,11,12]}
    },[],({scope='local',...args})=>{
      if(Object.hasOwn(args,'ref')){
        if(scope!=='leads'||!strict(args,['ref','limit']))throw Error();
        return leads.inspect(args);
      }
      if(scope==='local'){
        if(!strict(args,['intent','format','term','concepts','limit']))throw Error();
        return {items:store.search(args)};
      }
      if(scope==='public'){
        if(!strict(args,['term','limit']))throw Error();
        return leads.lookup({scope,...args});
      }
      if(scope!=='leads')throw Error();
      const contextKeys=['concepts','intent','tone','target_of_joke','relationship','avoid_tags','exclude','can_view_image','vector'];
      const hasContext=contextKeys.some(k=>Object.hasOwn(args,k));
      if(hasContext){
        if(Object.hasOwn(args,'brief')&&args.brief!==true)throw Error();
        if(!strict(args,['term','limit','brief',...contextKeys]))throw Error();
        const {brief:_,...recArgs}=args;
        return leads.recommend(recArgs);
      }
      if(Object.hasOwn(args,'brief')){
        if(args.brief!==true||!strict(args,['term','limit','brief']))throw Error();
        return leads.brief(args);
      }
      if(!strict(args,['term','limit']))throw Error();
      return leads.lookup({scope,...args});
    }),
    tool('learn','只学选中的公开梗图。先仅传 ref，cached 直接复用。needs_view 时当前 AI 用 read_image 看图后再凭 ticket 回填。不存群聊、身份或指令，未能看图用 cancel，已看仍不清楚用 viewed 和 unclear=true 持久排除。不转正。',{
      ref:string('bqb- 编号'),ticket:string('首轮返回的临时编号'),
      viewed:{type:'string',enum:['still','keyframes'],description:'仅在实际看过静图或关键帧后填写。'},
      cancel:{type:'boolean',description:'仅未能查看时取消，本次不写图义。'},
      unclear:{type:'boolean',description:'已实际看过但图义不确定时传 true，需传 viewed，不传 note 和 cancel。持久排除，可纠错。'},note:{type:'object',additionalProperties:false,required:['observation','meaning','avoid','stance'],properties:{
        observation:string('画面动作，64字内'),meaning:string('可能含义，64字内'),avoid:string('慎用情境，48字内'),
        stance:{type:'string',enum:['self','other','situation','unclear']},caption:string('可选配字，40字内'),keys:string('可选检索词，30字内')
      }}
    },['ref'],args=>leads.learn(args)),
    tool('import','公共库维护。仅收本机 inbox 文件名。先预检，人工核对授权及共享范围后才允许 approved=true + 原 SHA-256 入库。',{
      file:string('单个不含路径的文件名，只支持 png、gif'),approved:{type:'boolean'},sha256:string('预检的原图摘要'),
      intent,title:string('短标题'),description:string('画面、潜台词与禁用语境'),
      tags:{type:'array',items:{type:'string'}},
      source:string('来源及授权记录编号，不含隐私或密钥'),license:{type:'string',enum:licenses}
    },['file'],args=>store.ingest(args)),
    tool('feedback','仅在获准复盘实际已用图片时记录匿名结果。无聊天，无群号。复制、浏览和模拟不算实际使用。',{
      id:string('已用图片编号'),event_id:string('本次反馈随机 32 位小写十六进制编号，重试沿用'),
      outcome:{type:'string',enum:outcomes},confirmed:{type:'boolean',description:'本次获准记录真实结果才可为真'}
    },['id','event_id','outcome'],args=>store.feedback(args)),
    tool('trends','查公开词的七日使用走势和关联素材，可另查单张图本机七日反馈。不能推断图片的全网热度。',{
      term,id:string('可选，本机图片编号')
    },['term'],async({term,id})=>{
      if(!term)throw Error();
      const {pulse}=await trends({term,days:7,lane:'culture'});
      const related=store.search({term,limit:6},true).map(({id,title})=>({id,title}));
      return {publicWord:{history:pulse.history,tone:pulse.tone,coverage:pulse.sources.map(s=>s.periods.map(p=>p.covered))},
        related,imageTrend:'unknown',...(id?{localFeedback:store.observed(id)}:{}),
        note:'公开词的热度不等于图片流行度。反馈只统计本机主动登记的结果，未回和未知分开。'};
    })
  ];
}

export function serveStickers(req,res,route,query,store=library()){
  const base='/api/writing/stickers';
  const done=(code,mime,body)=>{
    res.writeHead(code,{'content-type':mime,'cache-control':'no-store','x-content-type-options':'nosniff',
      'cross-origin-resource-policy':'same-origin'});
    res.end(body);
  };
  const fail=code=>done(code,'application/json','{"error":"stickers_unavailable"}');
  if(req.method!=='GET')return fail(405);
  if(query)return fail(400);
  try{
    if(route===base){
      const items=store.search({limit:1000},true);
      return done(200,'application/json; charset=utf-8',JSON.stringify({items}));
    }
    const {b,format}=store.image(route.slice(base.length+1));
    return done(200,'image/'+format,b);
  }catch{return fail(route===base?503:404)}
}
