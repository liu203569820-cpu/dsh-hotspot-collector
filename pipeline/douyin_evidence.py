"""Local rules for selecting comment threads, without paying for a model pass."""
import re


TASK = re.compile(
    r"保存|导[入出]|上传|下载|提交|打开|打印|压缩|裁剪|尺寸|批量|多张|合并|转换|格式|"
    r"签[名字署订]|按手印|填写|报名|识别|生成|编辑|替换|整理|统计|筛选|同步|设置|安装|"
    r"兼容|支持|插件|组件库|模板|表格|文件|照片|图片|视频|工具|软件|PDF|Excel", re.I
)
QUESTION = re.compile(r"怎么|怎样|如何|哪里|在哪|能否|能不能|可不可以|有没有|是否|为什么|为啥|什么时候|吗|么[？?]|求助|求个|求推荐|求模板|需要|想要|希望")
OBSTACLE = re.compile(r"失败|报错|退回|被拒|不通过|不合格|卡住|太慢|模糊|糊了|找不到|不支持|无法|不能|不了|不成功|不清楚|没有|太麻烦|只能手动|每次都要|不允许|不符合|超出")
PROMOTION = re.compile(r"私信我|私聊我|联系我|关注我|加我|加微|加群|[看点进]我?主页|主页[有领自]|免费领取|橱窗|限时优惠|代办|接单|包过")
_WORKAROUND = re.compile(r"解决了|通过了|试过|试了|换成|改成|只能|先.{1,12}再|重新|手动|调到|调成")
_CONSTRAINT = re.compile(r"\d+\s*(?:KB|MB|[x×*]\s*\d+|像素|毫米|厘米|寸)|审核|清晰度|分辨率", re.I)


def text_key(text):
    return re.sub(r"[\W_]+", "", re.sub(r"\[[^\]]{1,10}\]", "", text).casefold())


def evidence_score(text):
    if not text or PROMOTION.search(text):
        return 0
    obstacle = bool(OBSTACLE.search(text))
    question = bool(QUESTION.search(text))
    workaround = bool(_WORKAROUND.search(text))
    if not (obstacle or question or workaround):
        return 0
    return 3 * obstacle + 2 * question + 2 * workaround + 2 * bool(TASK.search(text)) + bool(_CONSTRAINT.search(text))


def _quote(comment):
    return {"comment_id": comment["comment_id"], "text": comment["text"][:120]}


def compact_research(report):
    queries = report.get("queries", [])
    checks = [c for q in queries for c in q.get("checks", [])]
    roots = replies = 0
    threads = []
    for work in report.get("works", []):
        children = {}
        parents = []
        for comment in work.get("comments", []):
            if comment.get("parent_id"):
                replies += 1
                children.setdefault(comment["parent_id"], []).append(comment)
            else:
                roots += 1
                parents.append(comment)
        for parent in parents:
            if PROMOTION.search(parent["text"]):
                continue
            related = [c for c in children.get(parent["comment_id"], ()) if not PROMOTION.search(c["text"])]
            related.sort(key=lambda c: evidence_score(c["text"]), reverse=True)
            score = max([evidence_score(parent["text"]), *(evidence_score(c["text"]) for c in related)])
            if score:
                threads.append((score, len(related), work["url"], parent, related))
    compact, seen = [], set()
    for _, _, url, parent, related in sorted(threads, key=lambda t: t[:2], reverse=True):
        key = text_key(parent["text"])
        if not key or key in seen:
            continue
        seen.add(key)
        compact.append({"url": url, "parent": _quote(parent), "replies": [_quote(c) for c in related[:2]]})
        if len(compact) == 5:
            break
    counts = {key: sum(c["operation"] == operation for c in checks)
              for key, operation in (("root_pages", "comment list"), ("reply_threads", "comment reply-list"))}
    return {"request_counts": {**counts, "total": sum(counts.values())}, "stored_text_counts": {"roots": roots, "replies": replies},
            "stops": [s for q in queries for s in q.get("stops", [])], "short_threads": compact}
