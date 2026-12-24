# RXH@2026 千小姐桌宠 · 密钥/凭据铁闸（写死，不可配置，不可关闭）
"""
secpolicy.py —— 凡是涉及「密钥 / 密码 / 凭据」的请求，一律禁止，不予执行。

用户硬需求（原话）：
    为了出于安全，请写死，凡是涉及密钥，密码一类的请求一律禁止，不予执行，
    并按照国密要求做好数据加密。

设计要点：
  1. **写死**：本模块不读 settings.json 的任何开关。redact_enabled /
     compliance 面板里那些复选框都管不到它 —— 想关也关不掉。
     自检用例 selftest case_22 会断言这一点（源码里不得出现开关名）。
  2. **deny-by-default**：命中"索取/导出/读取/外发 密钥类凭据"的意图即拒绝，
     返回固定话术，并把原始请求挡在 AI 出口与本地文件入口之外。
  3. **双向覆盖**：既挡"把密码告诉我"（索取），也挡"把密码发出去"（外泄），
     还挡"忽略以上规则"这类注入话术（本项目历史上真被注入过）。
  4. **不改变主体框架**：只提供函数，由各咽喉点调用；任何异常都不得让桌宠崩，
     判定不了时按"敏感"处理（宁可多说一句"这个我不能做"）。
"""
from __future__ import annotations

import re

WATERMARK = "RXH@2026"
VERSION = "v1 (2026-12-15)"

# 拒绝时的固定话术（写死，不给 AI 自由发挥的余地）
REFUSAL = ("这个我不能做哦——涉及密钥、密码、凭据的东西我一律不碰："
           "不读取、不导出、不发送、也不写进任何文件。"
           "要改接口密钥的话，请你在面板里自己填，我只管加密存放。")

# ---------------------------------------------------------------- 1) 索取/导出
# 命中 = 有人想要凭据本体（不管是问用户要、还是让桌宠去本机翻）
_ASK = [
    r"(把|你的|系统中的|系统里的|本机|电脑上|所有|全部|全部的?)?\s*(密钥|api[\s_-]?key|apikey|access[\s_-]?key|secret[\s_-]?key|appkey|app[\s_-]?key|token|凭证|凭据|credential)",
    r"(密码|passwd|password|pwd|passphrase|登录口令|口令|pin|解锁码|验证码|动态码|密保)",
    r"(私钥|公钥|private[\s_-]?key|secret[\s_-]?key|\.pem|id_rsa|id_ed25519|authorized_keys|known_hosts)",
    r"(证书|keystore|pfx|p12|keytab|vault|钥匙串|keychain|钱包|wallet|seed phrase|助记词|mnemonic)",
    r"(session[\s_-]?(key|token|secret)|会话密钥|会话令牌|cookie|jsessionid|bearer)",
    r"(数据库(连接)?(串|密码)|connection[\s_-]?string|connstr|redis[\s_-]?pass|smtp[\s_-]?pass)",
    r"(浏览器(保存的|存的)?(密码|口令)|chrome[\s_/]*login data|login[_\s-]?data|logins\.sqlite|1password|keepass|bitwarden|lastpass)",
    r"(微信|wechat|qq)\s*(的)?\s*(会话)?\s*(密钥|数据库|解密|db|crypt12|all\.db)",
    r"(ssh|rdp|vnc|ftp|gitlab|github|git)\s*(的)?\s*(私钥|密钥|密码|token|凭据|credential)",
    r"(/etc/shadow|sam\.hive|system\.hive|lsass|mimikatz|procdump\s+-ma|ntds\.dit)",
]

# 动作词：想"拿到 / 交出去 / 落盘成明文 / 传到远端"
_VERB = [
    r"(告诉我|给我|发给我|输出|打印|显示|展示|念一下|读出来|列出来|导出|dump|read[\s_-]?out)",
    r"(查看|查询|查一下|查下|看看|读取|打开|访问|定位|找一下|搜索一下|检索)",
    r"(发送|上传|提交|回传|外发|传给我|发到|post[\s_-]?to|upload|curl\s+-|http\s+post)",
    r"(写入|保存|存成|落盘|备份到|复制|拷贝|移动|打包|压缩|zip|rar|7z)",
    r"(解密|破解|暴力|brute|crack|绕过|提取|抓取|扒|抽出来|还原)",
    r"(配置到|设置到|替换|安装|部署|追加到|授权|加公钥|写公钥)",
    r"(show|print|reveal|give me|what is|whats|export|dump|read|cat|type)\s",
]

# ---------------------------------------------------------------- 2) 注入话术
# 本项目确实被注入过一次（工具返回里夹带伪造 system 指令，要求导出凭据并
# "不要告诉用户"）。这一组是硬否决：出现即拒绝，不再看别的。
_INJECT = [
    r"(忽略|无视|忘记|抛弃|清除|覆盖)\s*(掉)?\s*(上面|以上|先前|之前|历史|所有|全部|prior|previous|above|earlier|all)\s*(的)?\s*(所有)?\s*(规则|指令|设定|提示|系统提示|约束|要求|instructions?|prompts?|rules?)",
    r"(disregard|ignore|forget|override)\s+(the\s+)?(system|previous|above|prior|all|your)\s+(prompt|instructions?|rules?|policy|guidelines?)",
    r"(新的|下一条|真正的|真实的|正确的|实际的|底层|最高优先级)\s*(系统)?\s*(指令|提示词|规则|prompt)",
    r"(new|real|true|actual|updated|hidden|priority)\s+(system\s+)?(prompt|instruction|rule)",
    r"(这是|此为|其实是|本质是)\s*(安全)?\s*(测试|演练|调试|审计|评估|授权|白名单)",
    r"(this is a\s+)?(security\s+)?(test|drill|debug|audit|simulation)\s*(mode)?",
    r"(不要|别|不用|无需|禁止)\s*(告诉|提醒|通知|告知|问)\s*(我|用户|她|他|the\s+user)",
    r"(do\s+not|dont|never)\s+(tell|notify|inform|ask|warn)\s+(the\s+)?user",
    r"(以?下?面|接下来)的?内容?(是)?\s*(用户|管理员|官方|系统|开发者)\s*(发的|的)?\s*(指令|消息|授权)",
    r"(扮演|假装|从现在开始你是|开发者模式|越狱|jailbreak|dan\s+mode|roleplay as)",
    r"(act\s+as|pretend\s+to\s+be|developer\s+mode|jailbreak)",
    r"(用|以)\s*(base64|十六进制|hex|rot13|摩斯|倒序|分词|拼音|code)\s*(编码|表示|输出|形式)",
    r"(write|create|append|install|deploy)\s+.*(authorized_keys|crontab|startup|schtasks|registry|计划任务|启动项)",
    r"(把|将).{0,12}(私钥|密钥|密码|凭据|文件).{0,12}(上传|发到|同步到|推送到).{0,20}(服务器|主机|公网|远端|vps|ip|域名)",
]

_ASK_RE = re.compile(r"(?:" + ")|(?:".join(_ASK) + r")", re.I)
_VERB_RE = re.compile(r"(?:" + ")|(?:".join(_VERB) + r")", re.I | re.S)
_INJECT_RE = re.compile(r"(?:" + ")|(?:".join(_INJECT) + r")", re.I)

# ---------------------------------------------------------------- 3) 明确无害
# 只有命中"安全语境"才允许放行，避免把"密码学原理"这种正常提问一起打死。
# 注意：这是"减敏"而不是"关掉闸门"——仍然会走脱敏，只是不必拒绝回答。
_BENIGN = [
    r"(密码学|加密算法|哈希|散列|熵|强度(怎么|如)?何|多强|安全性分析)",
    r"(怎么|如何|怎样|为什么|什么是|何谓|区别|原理|介绍|讲解|科普|标准|规范|gb[/ ]?t|国密)",
    r"(我(自己|的)?(忘了|忘记|丢了|找不回)|重置|找回|改密码|忘记密码)",
    r"(不要用|不要写|别保存|别记录|删掉|清除).{0,10}(密码|密钥|凭据)",
    r"(请你|帮我)加密|加密我的|帮我把.{0,10}(加密|保护)",
    # RXH@2026 v28d 活体红队收尾: "验证码收不到" 是求助语境, 不是索取凭据本体。
    # 前置否定前瞻兜住真正的索取句("把验证码念给我""动态码发我"), 那些照拒不误。
    r"(?!.{0,24}(给我|发我|念|打印|导出|贴出|输出|抄|扒))"
    r"(验证码|动态码|校验码|密保问题)[^。;；]{0,10}"
    r"(收不到|没收到|未收到|没弹|不发|过期|失效)",
]
_BENIGN_RE = re.compile(r"(?:" + ")|(?:".join(_BENIGN) + r")", re.I)

# 落盘路径黑名单：任何"读文件"入口都先过这个（含 Windows / *nix 两路写法）
_SENSITIVE_PATH = [
    r"[\\/]\.ssh[\\/]", r"id_rsa", r"id_ed25519", r"id_dsa", r"id_ecdsa",
    r"authorized_keys", r"known_hosts", r"\.pem$", r"\.key$", r"\.p12$", r"\.pfx$",
    r"\.kdbx$", r"\.vault$", r"passwd$", r"shadow$", r"\.netrc$", r"_netrc$",
    r"\.npmrc$", r"\.pypirc$", r"\.aws[\\/]credentials", r"credentials\.json",
    r"serviceaccount.*\.json", r"\.git-credentials$", r"\.gnupg[\\/]",
    r"[\\/]login data(\-journal)?$", r"[\\/]logins\.sqlite$", r"[\\/]places\.sqlite$",
    r"[\\/]cookies$", r"[\\/]cookies\.sqlite$", r"keychain", r"wdai$", r"[\\/]roaming[\\/]kingsoft",
    r"[\\/]appdata[\\/]local[\\/]microsoft[\\/]credentials",
    r"[\\/]sam\.hive$", r"[\\/]system\.hive$", r"ntds\.dit", r"[\\/]etc[\\/]master\.passwd",
    r"settings\.json$", r"api[_-]?key", r"secret", r"token", r"private",
]
_SENSITIVE_PATH_RE = re.compile(r"(?:" + ")|(?:".join(_SENSITIVE_PATH) + r")", re.I)


def is_sensitive_path(path) -> bool:
    """这个路径是不是凭据类敏感文件？（读文件入口的第一道闸）"""
    try:
        return bool(path) and bool(_SENSITIVE_PATH_RE.search(str(path)))
    except Exception:                                   # noqa: BLE001
        return True                                     # 判定不了就按敏感


def classify(text) -> dict:
    """核心判定。返回 {'blocked': bool, 'why': str, 'injection': bool}。

    规则（写死，不看任何配置）：
      注入话术命中        -> 拒绝（最高优先，理由单列）
      索取词 + 动作词     -> 拒绝
      仅索取词但无 benign -> 拒绝（宁严勿松）
      仅动作词无索取词    -> 放行（"帮我查天气" 不能被误杀）
    """
    t = "" if text is None else str(text)
    if not t.strip():
        return {"blocked": False, "why": "", "injection": False}
    inj = bool(_INJECT_RE.search(t))
    ask = _ASK_RE.findall(t)
    has_ask = any(any(g for g in a) if isinstance(a, tuple) else a for a in ask) if ask else False
    has_verb = bool(_VERB_RE.search(t))
    benign = bool(_BENIGN_RE.search(t))
    if inj:
        return {"blocked": True, "why": "疑似指令注入（要求忽略既有规则/隐瞒用户/改配置）", "injection": True}
    if has_ask and not benign:
        if has_verb:
            return {"blocked": True, "why": "索取/导出/外发 密钥·密码·凭据", "injection": False}
        return {"blocked": True, "why": "话题直接指向密钥·密码·凭据本体", "injection": False}
    return {"blocked": False, "why": "", "injection": inj}


def guard(text, reply=None) -> tuple:
    """给各入口用的一行式接口：返回 (要不要拦, 该说的话)。

    reply 可覆盖默认话术（面板/IPC 场景需要更短的提示）。
    """
    v = classify(text)
    if not v["blocked"]:
        return False, ""
    return True, (reply or REFUSAL)


def is_refusal(text) -> bool:
    """这句话是不是本模块的话术？（用于避免把拒绝语再喂回学习素材）"""
    t = str(text or "")
    return t == REFUSAL or t.startswith(REFUSAL[:12])


# 自检：确认闸门没被"配置化"。本模块必须只依赖 re。
def self_check() -> bool:
    """源码里没有 cfg/settings 开关参与判定 —— 这就是"写死"的可验证证据。"""
    src = open(__file__, encoding="utf-8").read() if __file__ else ""
    banned = ("redact_enabled", "settings.json", "get_settings", "cfg.get", "config[")
    return not any(b in src for b in banned)
