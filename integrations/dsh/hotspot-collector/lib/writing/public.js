export const DAY=86400000;
export const day=ms=>new Date(ms+8*3600000).toISOString().slice(0,10);
export const stamp=v=>typeof v==='string'&&/(?:Z|[+-]\d\d:?\d\d)$/.test(v)?Date.parse(v):NaN;
export function clean(text){
  if(typeof text!=='string'||text.length>4096)return '';
  const s=text.normalize('NFKC');
  if(/[<>@\p{Cf}]|(?:\d[ ._-]*){7}|https?:|www\.|(?:微信|手机号|验证码|加群|私聊|口令|密钥|token|secret|api[_ -]?key)/iu.test(s))return '';
  return Array.from(s.replace(/\s+/gu,' ').trim()).slice(0,90).join('');
}
export const normalize=text=>text.normalize('NFKC').toLowerCase().replace(/[\s\p{P}\uFE0F]+/gu,'');
const github=['github.com',/^\/[\w.-]+\/[\w.-]+\/(?:issues|pull)\/\d+\/?$/];
const hosts=new Map([
  ['miniprogram_github',github],['dcloud',github],
  ['superuser',['superuser.com',/^\/questions\/\d+(?:\/[^/?#]*)?\/?$/]],
  ['v2ex',['www.v2ex.com',/^\/t\/\d+\/?$/]],
  ['douyin',['www.douyin.com',/^\/(?:video|note)\/\d+\/?$/]],
  ['bilibili',['www.bilibili.com',/^\/video\/BV[A-Za-z0-9]{10}\/?$/]],
  ['weibo',['weibo.com',/^\/\d+\/[A-Za-z0-9]+\/?$/]],
  ['zhihu',['www.zhihu.com',/^\/(?:question\/\d+(?:\/answer\/\d+)?|answer\/\d+)\/?$/]]
]);
export function publicUrl(platform,value){
  try {
    const u=new URL(value);
    const extra=platform==='weibo'&&u.hostname==='m.weibo.cn'?['m.weibo.cn',/^\/detail\/\d+\/?$/]:
      platform==='zhihu'&&u.hostname==='zhuanlan.zhihu.com'?['zhuanlan.zhihu.com',/^\/p\/\d+\/?$/]:undefined;
    const [host,re]=extra??hosts.get(platform);
    if(u.protocol!=='https:'||u.port||u.username||u.password||!re.test(u.pathname))return;
    if(u.hostname!==host&&!(platform==='v2ex'&&u.hostname==='v2ex.com'))return;
    return 'https://'+host+(platform==='superuser'?u.pathname.split('/').slice(0,3).join('/'):u.pathname.replace(/\/$/,''));
  }catch{return}
}
