"""No-token, evidence-first grouping for the customer map."""
import hashlib
import json
import re
from contextlib import closing

from hotspot_problem_store import connect, public_excerpt, resolve_problem


MODEL = "local-demand-rules-v2"
# Match an expressed request or a first-hand obstacle. Context can identify the
# object of a short request; it cannot turn an arbitrary reply into a mention.
PATTERNS = (
    ("art", "想领取无偿绘稿", r"(?:蹲|求|等|想要|可以.{0,3}吗).{0,9}无偿|无偿.{0,4}(?:蹲|求)", ""),
    ("draw", "寻找互绘伙伴", r"(?:求|想|来|可以|蹲|想要).{0,5}互绘|互绘.{0,5}(?:吗|嘛|可以|可以吗)", ""),
    ("pattern", "寻找拼豆图纸", r"(?:求|想要|需要|有没|谁有|能发|蹲).{0,15}(?:拼豆|图纸)|(?:拼豆|图纸).{0,8}(?:在哪|哪里|发我|能发)", r"拼豆|图纸"),
    ("wallpaper", "寻找壁纸或高清原图", r"(?:求|想要|谁有|可以发|蹲|有没).{0,9}(?:壁纸|原图)|(?:壁纸|原图).{0,9}(?:有吗|在哪|哪里|发我)", ""),
    ("brush", "寻找绘画笔刷", r"(?:求|想要|跪求|用的什么|什么|哪[个种]).{0,6}笔刷|笔刷.{0,5}(?:哪里|在哪|有吗)", ""),
    ("join", "获取交流群的入群方式", r"^(?:.{0,10}(?:求拉群|求群号|有没有群|有群[嘛吗么]|群号多少|群在哪|怎么加群))", ""),
    ("team", "想按已有角色搭配队伍", r"(?:怎么|咋|求|不会|如何|帮.{0,4}|能.{0,6}吗).{0,6}配[个配下]?队|(?:队伍|阵容).{0,6}(?:怎么搭|怎么配|如何搭)", ""),
    ("anime", "查找动漫名称或出处", r"(?:求|不知道|想知道|谁知道|想问).{0,8}(?:番名|片名)|(?:这是|是哪|叫什么).{0,3}番[？?吗\s]", ""),
    ("mobile-save", "在手机上找不到保存入口", r"(?:没有|找不到|没找到|不显示|看不到).{0,6}保存|保存.{0,4}(?:不了|在哪|不了吗|在哪里)", r"手机|苹果|安卓|保存|签"),
    ("old-material", "替换去年上传的报名材料", r"(?:删不掉|删除不了|不能删除|不能替换|改不了|无法替换).{0,15}(?:去年|旧|材料|资料)|(?:去年|旧).{0,8}(?:资料|材料).{0,8}(?:删不|删除不了|无法替换)", r"报名|审核|材料|资料"),
    ("submitted", "确认报名材料是否提交成功", r"(?:上传|提交).{0,20}(?:怎么知道|成功了吗|有没有问题|没.{0,3}锁定|是否成功)|(?:没.{0,4}上传).{0,14}报名成功", r"报名|考试|审核|材料"),
    ("upload-crash", "报名审核工具上传后闪退", r"(?:上传|审核工具).{0,8}闪退", r"审核|报名|报考"),
    ("component", "希望组件支持 uni-app x 蒸汽模式", r"(?:什么时候|何时|希望|想要|是时候出|顶你出).{0,12}(?:uniappx|蒸汽模式)|(?:蒸汽模式|uniappx).{0,14}(?:需要用|求支持)", r"组件|蒸汽模式"),
    ("image-clarity", "图片压缩后变模糊", r"(?:图[片像]?|照片|压完|压缩后).{0,9}(?:模糊|不清晰|看不清|糊了)", r"压缩|调节kb|文件大小|改大小"),
    ("image-dimensions", "压缩图片时保留原尺寸", r"(?:不改|不变|保持|不改变|保留).{0,7}(?:尺寸|分辨率|像素).{0,8}(?:吗|方法|怎么|如何)|(?:怎么|如何|能否).{0,10}(?:保持|保留).{0,8}(?:尺寸|分辨率)", r"压缩|文件大小"),
    ("batch-images", "一次处理多张图片", r"(?:可以|能否|能不能|能|能把).{0,6}(?:多张|几张|多图|批量).{0,8}(?:一起|处理|改|压缩|操作|吗)|只能一张一张.{0,6}(?:多张|批量)", r"图片|照片|压缩|图像"),
    ("multi-sign", "同一份文件能否由多人签署", r"(?:多人|多方|几个人|两个人).{0,5}签[字订署名约].{0,5}(?:吗|么|嘛)|(?:支持|能否|怎么).{0,5}(?:多人|多方)签[字订署名约]", r"签字|合同|签署|签名"),
    ("application-materials", "确认报名时需要上传哪些材料", r"(?:需要|要不要|还要|用不(?:用|着)).{0,9}上传.{0,8}(?:资料|材料|原件|复印件)|(?:原件|复印件|证明|证书).{0,8}(?:要上传|需要上传|要交).{0,3}(?:吗|么|嘛)", r"报名|上传|报考"),
    ("wallpaper", "寻找壁纸或高清原图", r"^(?:求|蹲|想要)(?:一[张份]|个)?(?:图片|图)[呀啊吗嘛~～！!\s]*$", r"壁纸|桌面背景"),
    ("pattern", "寻找拼豆图纸", r"有.{0,15}(?:图纸|同款).{0,4}[吗嘛么？?]|有没有.{0,8}同款", r"拼豆"),
    ("wallpaper", "寻找壁纸或高清原图", r"^(?:求|求求|蹲一个)[~～！!\s]*$", r"壁纸|桌面背景"),
)
WAIT = re.compile(r"蹲(?:一蹲|蹲|一下|一个|下|个)?|求一个|我也想要")
ASK = re.compile(r"(?:请问|求助|有没有人知道|有谁知道|想知道|想问(?:一下)?|我想要|求一个|求一份|求推荐|跪求|如何|怎么才能|怎样才能|怎样|怎么|为什么|为啥|找不到|无法|不能|没法|删不掉|装不上|打不开|用不了)")
ACTION = re.compile(r"上传|提交|保存|导出|导入|下载|安装|打开|创建|设置|调整|调试|配置|关闭|解除|恢复|修改|删除|更换|替换|更改|查询|转换|登录|认证|签[字名到]|报名|打印|连接|同步|对接|转移|迁移|定位|生成|裁剪|备份|验证|运行|修复|获取|排版|报错|闪退|卡死|超时|训练|测试")
EN_REQUEST = re.compile(r"^(?:how (?:do|can) I|I (?:cannot|can't|need to|am unable to)) "
                        r"(?:install|save|open|export|import|recover|restore|configure|remove|update|connect|reset|back up) "
                        r"[\w][\w +./'’:-]{3,72}(?:[?.!]|$)",re.I)

# An object or activity grounds broad question/complaint signals. "吗" alone
# occurs as readily in banter, promotion, and troubleshooting replies.
SUBJECT = re.compile(r"账[单号]|表[格单]|报表|文档|文件|软件|应用|图片|照片|尺寸|材料|签[字订名署]|窗口|电脑|手机|"
                     r"浏览器|系统|版本|组件|接口|视频|游戏|插件|按钮|硬盘|服务器|模板|图纸|教程|壁纸|链接|笔刷|"
                     r"报名|报考|缴费|资格|考试|审核|订单|预约|证明|快递|课程|社团|协会|联系方式|会员|费用|价格|套餐|权限|活动|"
                     r"计划|面试|地址|填表|图标|截止|第一步|领取|身份组|限制|底色|分辨率|批量")
OBSTACLE = re.compile(r"没有入口|找不到|查不到|看不清|传不上|看不到|打不开|进不去|填不了|登不[上了]|"
                      r"提交不了|上传不了|一直(?:转圈|加载|失败|报错|没反应)|无法|闪退|卡死|不兼容|不支持|太麻烦|太繁琐|"
                      r"没有.{0,5}(?:图标|按钮|选项)|不想换|用不了|不[再能]用")
WISH = re.compile(r"(?:希望|建议|能否|最好|要是).{0,8}(?:增加|新增|提供|支持|加入|修复|改进|优化|开放|允许)|"
                  r"^(?:我想|我需要|有无|有没(?:有)?|求|想要|蹲)(?:一[张个份套]|推荐)?.{0,18}"
                  r"(?:文件|资料|模板|教程|示例|原图|素材|笔刷|图纸|壁纸|链接|推荐|联系方式)(?:[！!呀啊吗呢\s]|$)")
QUESTION = re.compile(r"(?:怎么|咋|如何|在哪|哪[里个种些]|什么(?:时候|流程|软件|办法|方法)|有没|能否|是否|是不是|何时|多久|多少|"
                      r"可不可以|能不能|谁有|有方法吗|可以.{1,18}[吗么嘛]|[吗么嘛][？?]?$)")
EXPLICIT_ASK = re.compile(r"(?:想(?:请教|问问|知道)|请问|有谁知道|求教).{2,48}(?:区别|差[别异]|条件|要求|流程|方式|位置|地址|用法|原因|步骤|区别|时间|价格)|"
                          r"(?:有没(?:有)?|谁有|求推荐).{1,24}(?:社|群|班|组织|攻略|同款|教程|办法|方法|途径|渠道)(?:[？?。.！!\s]|$)|"
                          r"(?:和|跟|与).{1,15}(?:有(?:什么|啥|哪些)区[别分]|有什么不同|差(?:在|别是)哪|哪个(?:适合|合适|更))|"
                          r"(?:是不是|是否|要不要|需不需要|能不能).{2,24}(?:参加|申请|登记|审核|报考|出示|缴纳)|"
                          r"(?:能否|能不能|如何|怎么|想|希望|可以).{0,10}(?:加入|参与|报名|续订|取消|预约|申请).{1,24}|"
                          r"^(?:.*?)\b(?:[a-z][a-z0-9_-]{2,20})\s*(?:能用|兼容|支持)[吗么嘛]",re.I)
SHORT_CONTEXT = re.compile(r"^(?:为啥我的用不了|请问这个要怎么调.{0,5}|怎么(?:加入|参加|领取)|第一步在哪|"
                           r"(?:应届生|往届生|职高|中专生)(?:呢|行吗|可以吗)|多久截止)[呀啊嘛吗呢？?!！\s]*$")
PRICE = re.compile(r"(?:免费.{0,22}(?:收费|扣费|付费|\d+元)|(?:收费|扣费|付费|\d+元).{0,22}免费)")
EN_NEED = re.compile(r"^(?:i (?:can(?:not|'t)|could(?:n't| not)|am unable to|need (?:a|to)|would like|wish)|"
                     r"(?:is there (?:a|any) way to|how (?:can|do|would) i)|"
                     r"(?:my|our) .{1,50} (?:fails? to|crashes|stopped working|won't))\b", re.I)
EN_ACTIVITY = re.compile(r"\b(?:save|open|switch|install|export|import|recover|restore|configure|remove|update|"
                         r"connect|reset|back up|batch|print|convert|disable|enable|download|upload|find|submit|"
                         r"applications?|drivers?|monitors?|networks?|files?|settings|accounts?|connections?|tools?)\b", re.I)
EN_GOAL = re.compile(r"\b(?:i (?:really )?(?:need|want|would like) (?:to|a|an|something|the)|"
                     r"i(?: am|'m) (?:still )?(?:trying to|struggling to|looking for|unable to)|"
                     r"(?:i|my [\w -]{1,24}) (?:keep(?:s)?|repeatedly|still) (?:getting|losing|failing|freezing|crashing|cannot|can't)|"
                     r"i (?:still )?(?:cannot|can't|couldn't|could not|am unable to|don't understand|can't figure out)|"
                     r"(?:my|our) [\w -]{1,35} (?:will not|won't|stopped|no longer|(?:are|is) (?:closed|missing|gone|unusable))|"
                     r"(?:what(?:'s| is) the difference between|how (?:do|can) i|is there (?:a|any) way to))\s+\w+",re.I)
EN_REPORT = re.compile(r"\b(?:next (?:morning|day)|every time|after|whenever|when) .{2,85}?\bmy\b.{1,25}?"
                       r"\b(?:are|is|gets?) (?:closed|reset|lost|deleted|stuck|disconnected|missing)\b",re.I)
EN_VAGUE = re.compile(r"\b(?:anything like that|solve (?:it|this)|help (?:you|with this)|need details|if i (?:want|need|would like) to|"
                      r"to point out|to clarify|to say (?:that|thanks)|looking for testers|to thank)\b",re.I)
EN_REPORTER = re.compile(r"\b(?:i(?:'ve| have) (?:already |tried )?.{5,90}\b(?:but|yet|and want|still).{0,55}"
                         r"(?:fail|fault|crash|error|random|unstable|won't|cannot|stuck|stop|unable|broken)|"
                         r"me not understanding how|i(?:'m| am) (?:confused|unsure) (?:by|about|how|whether))\b", re.I)
CN_FIRST_HAND = re.compile(r"(?:我|我们|我的).{0,18}(?:总是|老是|一直|反复|每次).{0,20}"
                           r"(?:卡(?:住|顿|死)|丢失|失败|闪退|中断|不见|消失|要重[来填做试]|没(?:反应|用|效果))|"
                           r"(?:我|我的|我们).{0,12}(?:搞不懂|弄不清|分不清|找不到|搞不定|打不开|没办法|不知道怎么).{2,30}|"
                           r"(?:希望|想要|请问|如何|能否).{0,14}(?:避免|减少|区分|选择|保留|解决|代替|替代).{2,30}")
TERM_QUERY = re.compile(r"(?:不懂[，, ]*|请问[，, ]*)?(?:啥是|什么是|何为)[\w\u4e00-\u9fff]{2,22}[呀啊吗呢？?]*$|"
                        r"[\w\u4e00-\u9fff]{2,20}(?:是什么意思|是啥意思|是什么|指什么)[呀啊吗呢？?]*$")
CONVERSATION = re.compile(r"扫码(?:进群|领取)|加[微薇]信|私信.{0,5}(?:领|买)|求关注|你不能先|这不是.{0,18}吗|"
                          r"(?:不了|不到|打不开|失败|不行).{0,2}(?:的话|就)(?:可以|试试|建议|选)|"
                          r"(?:换.{0,5}|重试|重装).{0,4}就(?:好|行)了|已经(?:解决|弄好|办成)了")


def literal_issue(text):
    label = text.strip(" ，。；;！？!?.~～")
    normalized = re.sub(r"[\s，。！？!?、,.~～]", "", label).casefold()
    return "request-" + hashlib.sha256(normalized.encode()).hexdigest()[:22], label


def open_request(text, title):
    for sentence in re.split(r"(?<=[。！？!?])\s*|(?<=\.)\s+|[\n；;]", text):
        sentence = sentence.strip()
        if not 4 <= len(sentence) <= 145 or re.fullmatch(r"[a-z]?(?:哪里|哪儿)有(?:打开|找到)[？?]?",sentence,re.I):
            continue
        if not EN_VAGUE.search(sentence):
            if EN_NEED.search(sentence) and EN_ACTIVITY.search(sentence):
                return literal_issue(sentence)
            # Require a concrete complete clause. A quote introduced by an answer
            # or a truncated search excerpt is insufficient evidence of its author's need.
            english = sentence.replace("’","'").replace("‘","'")
            if (EN_GOAL.search(english) or EN_REPORT.search(english) or EN_REPORTER.search(english)) and len(english.split()) >= 5:
                if not english.lstrip().lower().startswith(('"', "'", ">", "related:")) and not re.search(r'["“”]|\byou should\b',english,re.I):
                    return literal_issue(sentence)
        if len(sentence) > 80:
            continue
        # These short questions refer to different objects across threads.
        # Retain an available source title in their identity, never guess a missing one.
        identify_app = re.fullmatch(r"(?:老师|到底|这个|这|请问)?(?:用的)?是什么软件[呀啊？?]?",sentence)
        if SHORT_CONTEXT.fullmatch(sentence) or identify_app:
            scope = public_excerpt(title or "").split("#",1)[0].strip()[:48]
            label = "询问使用的软件" if identify_app else re.sub(r"[呀啊？?!！\s]+$", "", sentence)
            if scope and scope != "指定原作品":
                return literal_issue(label + " · " + scope)
            return literal_issue(label) if "往届生" in label or "职高" in label else None
        concrete = SUBJECT.search(sentence) or ACTION.search(sentence)
        if PRICE.search(sentence) and re.search(r"怎么|为什么|为啥|却|竟|还要|结果|明明|不是|说好",sentence):
            return literal_issue(sentence)
        if EXPLICIT_ASK.search(sentence) or CN_FIRST_HAND.search(sentence) or TERM_QUERY.fullmatch(sentence):
            return literal_issue(sentence)
        if concrete and (OBSTACLE.search(sentence) or WISH.search(sentence) or QUESTION.search(sentence)):
            return literal_issue(sentence)
    return None


def classify(text, title, parent=""):
    quote = public_excerpt(text)
    plain = re.sub(r"\[[^\]]{1,12}\]", "", quote).strip()
    if not plain:
        return None
    if CONVERSATION.search(plain):
        return None
    if re.search("海龟汤|猜谜|猜灯谜", title or "") and not OBSTACLE.search(plain):
        return None
    context = " ".join((plain, parent or "", title or "")).lower()
    for key, label, pattern, scope in PATTERNS:
        if re.search(pattern, plain.lower()) and (not scope or re.search(scope, context)):
            return key, label
    if WAIT.search(plain) and "无偿" in context and re.search("画|绘|稿|oc|服设|例图", context, re.I):
        # An offer mentioning both mutual exchanges and free work is ambiguous.
        if "互绘" not in (title or "") or re.search(r"无偿|画我|我家|自设|可以画", plain):
            return "art", "想领取无偿绘稿"
    # Unseen topics can enter the map using the actual request. Conservative
    # exact normalized phrasing avoids collapsing unrelated goals by keywords.
    for phrase in re.split(r"[，,。！？!?；;\n]", plain):
        marker = ASK.search(phrase)
        if not marker or marker.start() > 12:
            continue
        request = phrase[marker.start():].strip()
        body = request[len(marker.group()):].strip()
        if not (3 <= len(body) and len(request) <= 45) or not ACTION.search(request):
            continue
        if not re.search(r"[\u4e00-\u9fffA-Za-z]{2}", ACTION.sub("", body)):
            continue
        key = re.sub(r"[\s~～呀啊呢嘛吗]+$", "", re.sub(r"\s+", "", request)).casefold()
        return "request-" + hashlib.sha256(key.encode()).hexdigest()[:22], request
    english = EN_REQUEST.match(plain)
    if english:
        request = english.group().rstrip("?.! ")
        return "request-" + hashlib.sha256(request.casefold().encode()).hexdigest()[:22], request
    return open_request(plain, title)


def group_unreviewed(db):
    with closing(connect(db)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        # A later observation may change the comment or its parent. Only
        # locally inferred links can be recomputed without a review decision.
        stale = conn.execute("""SELECT r.evidence_id FROM need_review r JOIN need_comment c USING(evidence_id)
            WHERE r.model_version IN ('local-demand-rules-v1',?) AND r.fingerprint<>c.version AND c.first_seen IS NOT NULL
            AND NOT EXISTS(SELECT 1 FROM need_assignment a WHERE a.evidence_id=r.evidence_id AND a.assigned_by='human')""",
            (MODEL,)).fetchall()
        if stale:
            conn.executemany("DELETE FROM need_assignment WHERE evidence_id=? AND assigned_by='ai'", stale)
            conn.executemany("DELETE FROM need_review WHERE evidence_id=?", stale)
        rows = conn.execute("""SELECT c.evidence_id,c.text,c.version,w.title,p.text AS parent
            FROM need_comment c JOIN need_work w USING(platform,work_id)
            LEFT JOIN need_comment p ON p.platform=c.platform AND p.work_id=c.work_id
                AND p.comment_id=c.parent_id AND p.first_seen IS NOT NULL
            WHERE c.first_seen IS NOT NULL
            AND NOT EXISTS(SELECT 1 FROM need_review r WHERE r.evidence_id=c.evidence_id)
            AND NOT EXISTS(SELECT 1 FROM need_assignment a WHERE a.evidence_id=c.evidence_id)
            ORDER BY c.evidence_id""").fetchall()
        created = 0
        for row in rows:
            match = classify(row["text"], row["title"], row["parent"])
            if not match:
                continue
            key, label = match
            pid = "local_" + key
            # When a curator already uses this label, retain their identifier.
            found = conn.execute("SELECT problem_id FROM need_rule_problem WHERE rule_key=?", (key,)).fetchone()
            if not found:
                found = conn.execute("""SELECT problem_id FROM need_problem
                    WHERE problem_id=? OR title=? ORDER BY (problem_id=?) DESC,rowid LIMIT 1""",
                    (pid, label, pid)).fetchone()
            if found:
                pid = resolve_problem(conn, found[0])
            else:
                conn.execute("INSERT INTO need_problem(problem_id,title) VALUES(?,?)", (pid,label))
            conn.execute("INSERT OR IGNORE INTO need_rule_problem VALUES(?,?)", (key,pid))
            conn.execute("""INSERT INTO need_assignment(evidence_id,problem_id,role,assigned_by,quote,fields_json)
                VALUES(?,?,'mention','ai',?,?)""", (row["evidence_id"],pid,public_excerpt(row["text"]),
                json.dumps({"goal":label},ensure_ascii=False)))
            conn.execute("INSERT INTO need_review VALUES(?,'processed',?,?,?)",
                (row["evidence_id"],row["version"],MODEL,"1"))
            created += 1
        if created or stale:
            conn.execute("UPDATE need_meta SET value=value+1 WHERE key='source_revision'")
        return created + len(stale)
