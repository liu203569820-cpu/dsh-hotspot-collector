import {stickerTools} from './sticker-tools.js';
import {trendsTool} from './trends.js';
import {rows,ids,prepareTool} from './prepare.js';
export const name = 'huashu-writing';
export const inject = ['tools'];
export function help(args={}) {
  if (!args || typeof args!=='object'||Array.isArray(args)||Object.keys(args).some(k=>k!=='scene')) throw Error('仅接收可选的 scene 场景名。请把脱敏材料放在对话中。');
  const scene=args.scene;
  if(scene!==undefined&&!ids.includes(scene)) throw Error('场景必须在固定清单内。');
  const common = {title:'热点与话术',start:'聊天框输入 /huashu，选中技能后补充对方原话、关系、目的和真实限制。要简短可直接说“只给一句”。',scope:'运营统一用 huashu_prepare。群聊与回消息可选 sticker（含可选 term 或 1–5 个公开概念词 concepts），当前 AI 先判断用图是否合适，再从核准库候选中选一张或不用，待核图与运营隔离。判断与写作由本次调用者负责，不切换模型，不另发模型请求。只做草稿。查一个公开说法的升降用 huashu_trends，传 term、days=7 和 lane=culture。需要新证据时 culture 可加 scope=public 免费更新固定榜单。找图库选材另用 huashu_sticker_search 的 leads 或 public，仅供选材。leads 支持传 concepts 及语境字段（intent/tone/target_of_joke/relationship/avoid_tags/can_view_image）做多概念与本地视觉向量召回，最多返回 3 条并标明匹配依据、存疑点与动作建议；优先复用 cached，需看新图时按 read_first/read_backup 调 huashu_sticker_learn，同轮最多读 2 张新图，视觉近邻不继承图义或已读状态。图片含义可复用，群体适用性每次重判。是否接梗看本群，求助先答、停聊就收。需要场景证据时优先用 hotspot_search 的 local 范围查公开词，禁止传对话或私梗。不得虚构亲历、身份、背书或稀缺。不代发、不追着拒绝者再问。示例均为写作练习。'};
  return scene ? {...common,...rows.find(x=>x.id===scene)} : {...common, scenes:rows.map(({id,label})=>({id,label})), example:'/huashu '+rows[0].example,tool:'huashu_help({"scene":"reply"})'};
}
export function apply(ctx){
  ctx.tools.register({
    name:'huashu_help',
    description:'也可用 hotspot_help 查参数。热点与话术调用说明与七类写作示例。无参数列出用法，可选 scene 查一类。只读本地，不接收聊天正文、不代发。写作时结合 /huashu 或按示例给出新稿。',
    parameters:{type:'object',properties:{scene:{type:'string',enum:ids,description:'reply 回消息、group 群聊与热梗、post 写帖子、video 口播、sales 产品、edit 改稿、learn 拆书'}},required:[],additionalProperties:false},
    output:{schema:{type:'object'},render:(_args,v)=>[{type:'text',text:JSON.stringify(v)}]},
    async execute(args){return help(args)}
  });
  ctx.tools.register(prepareTool);
  for(const tool of stickerTools())ctx.tools.register(tool);
  ctx.tools.register(trendsTool);
}
