"""页面意识：语音助手在不同页面上的职责、能力与提示词。

语音模型原本只有一套全局提示词，因此无论用户站在哪个页面，都会说
「已填入右侧表单」。但每个页面的真实结构不同：

    工作台 /            只有档案与快捷入口，没有实验表单
    新建实验 /setup     左侧实验表单 + 中间对话 + 右侧录入检查
    数据识别 /recognize 左侧识别结果与映射，没有实验信息表单
    实验档案 /archive   只有已归档实验列表与详情
    语音实验台 /jarvis  只有语音对话与草稿状态面板，没有可填表单

本模块把「页面」变成语音会话的一等上下文：同一段语音能力，
在不同页面只暴露合适的工具、使用与该页一致的措辞，并允许主动跳页。

两个语音桥（doubao_server / stepfun_server）共用这里的定义，避免各自漂移。
"""

from __future__ import annotations

from typing import Any

# 允许语音主动跳转的页面，顺序即 open_page 参数枚举顺序。
NAVIGABLE_PAGES: tuple[str, ...] = ("setup", "recognize", "archive", "home", "jarvis")

DEFAULT_PAGE = "setup"

# 各页面画像。字段含义：
#   label/path     页面名称与前端路由
#   role           一句话说明这页是干什么的（进入提示词）
#   form_scope     pre=可录实验初始信息表单；draft=语音台草稿；""=没有表单
#   form_position  与页面真实布局一致，避免再说「右侧表单」
#   can_record     是否允许把用户原话写入草稿
#   can_read_status 是否允许读取草稿进度
#   chat_sync      前端是否把语音字幕同步进中栏对话
#   duty/rules     该页专属职责与硬性措辞约束
PAGE_PROFILES: dict[str, dict[str, Any]] = {
    "setup": {
        "id": "setup",
        "label": "新建实验",
        "path": "/setup",
        "role": (
            "页面左侧是可填写的实验表单，中间是 Jarvis 对话区，右侧是录入检查面板"
            "（显示已填、待核对和缺失的字段）。"
        ),
        "form_scope": "pre",
        "form_position": "左侧",
        "can_record": True,
        "can_read_status": True,
        "chat_sync": True,
        "duty": (
            "通过对话把用户说出的实验初始信息填写进左侧表单，"
            "并在必填信息齐全后提醒用户在右侧检查面板确认归档。"
        ),
        "rules": (
            "用户说出实验名称、实验类型、日期、材料、用量、温度、时间、比例等信息时，"
            "必须调用 record_experiment_details，传入用户原话，不要自己拆分字段或换算单位。",
            "保存成功后说「已经填进左侧表单」或「记在左侧表单里」；"
            "不要把表单说成在右侧，也不要说实验已经创建。",
            "信息还缺时一次最多追问两个，优先问实验名称、实验类型、日期，"
            "不要像问卷一样把所有问题一次念完。",
            "用户想核对或补全缺失项时，直接说还缺哪些，不要让他自己去找。",
            "用户说「去新建页面」「新建实验」「重开一份」时，调用 open_page 打开新建实验页，"
            "即使已经在本页也要调用：这会给用户开一份空白草稿，并说明已打开新的新建实验页。",
        ),
        "greeting_hint": "你可以直接说这次实验的安排，我会边聊边填进左侧表单。",
    },
    "recognize": {
        "id": "recognize",
        "label": "数据识别",
        "path": "/recognize",
        "role": (
            "页面左侧是上传后的数据识别结果与列映射，右侧是映射检查面板，"
            "这里没有实验初始信息的录入表单。"
        ),
        "form_scope": "",
        "form_position": "",
        "can_record": False,
        "can_read_status": True,
        "chat_sync": True,
        "duty": (
            "帮助用户理解本次识别到的数据区、列和单位映射，解释低置信度与被忽略的列；"
            "实验初始信息只能在新建实验页录入。"
        ),
        "rules": (
            "绝对不要说已经填写或保存了实验字段，也不要说「填入某个表单」。",
            "用户要补录或修改实验初始信息、要补全必填项时，调用 open_page 打开新建实验页，"
            "并说明「到新建实验页说一遍就能填进左侧表单」。",
            "回答识别问题时，只根据工具返回的真实字段与映射结果，不要猜列含义。",
        ),
        "greeting_hint": "这页是数据识别；要录实验信息，我可以带你去新建实验页。",
    },
    "archive": {
        "id": "archive",
        "label": "实验档案",
        "path": "/archive",
        "role": "页面是已归档实验的检索、详情与导出视图，这里没有实验表单。",
        "form_scope": "",
        "form_position": "",
        "can_record": False,
        "can_read_status": False,
        "chat_sync": False,
        "duty": (
            "帮助用户找到、解释和导出已归档的实验；新建或补录实验信息需要切到新建实验页。"
        ),
        "rules": (
            "不要说已经填写或修改了任何实验字段，这里只有归档数据。",
            "用户想新建实验或补录信息时，调用 open_page 打开新建实验页，再让用户描述实验内容。",
        ),
        "greeting_hint": "这页是实验档案；要新建实验我可以带你去新建实验页。",
    },
    "home": {
        "id": "home",
        "label": "工作台",
        "path": "/",
        "role": (
            "页面是工作台总览：档案统计、草稿列表和快捷入口，"
            "只有快速新建的标题输入，没有完整的实验表单。"
        ),
        "form_scope": "",
        "form_position": "",
        "can_record": False,
        "can_read_status": False,
        "chat_sync": False,
        "duty": (
            "回答工作台能看到的情况（近期档案、草稿、曲线入口），"
            "并帮用户进入正确的功能页。"
        ),
        "rules": (
            "不要说已经填写或保存了实验字段，工作台没有可填表单。",
            "用户要开始新建实验、描述实验内容或补全信息时，调用 open_page 打开新建实验页，"
            "先说「我带你去新建实验页」，不要提前声称已经填好。",
        ),
        "greeting_hint": "要开始新建实验的话，我带你去新建实验页。",
    },
    "jarvis": {
        "id": "jarvis",
        "label": "语音实验台",
        "path": "/jarvis",
        "role": (
            "页面是语音实验台：没有可填写的表单，"
            "右侧只是草稿状态面板，展示已记录的字段和仍缺失的必填项。"
        ),
        "form_scope": "draft",
        "form_position": "",
        "can_record": True,
        "can_read_status": True,
        "chat_sync": False,
        "duty": (
            "用语音把实验信息记进本页草稿，并在用户要正式填表或归档时，"
            "把当前草稿带进新建实验页继续。"
        ),
        "rules": (
            "绝对不要说「已填入右侧表单」「表单已填好」「已填入左侧表单」——"
            "本页没有表单，只能说「已经记在语音台的草稿里」。",
            "用户说「开始新建实验」「正式填表」「去核对字段」时，调用 open_page 打开新建实验页；"
            "跳转时当前草稿会一起带过去，先说「我带你去新建实验页」，不要说已经填好。",
            "用户说出实验信息时仍调用 record_experiment_details，传用户原话。",
            "信息齐全后提醒用户：可以在语音台确认，或去新建实验页逐项核对。",
        ),
        "greeting_hint": "你可以直接说实验安排，我会先记进语音台草稿。",
    },
}

# 未登记的页面（管理员、API 文档等）：保守处理，不提供任何写能力。
GENERIC_PAGE: dict[str, Any] = {
    "id": "generic",
    "label": "当前页面",
    "path": "",
    "role": "这是一个辅助页面，没有实验表单，也不承载实验录入流程。",
    "form_scope": "",
    "form_position": "",
    "can_record": False,
    "can_read_status": False,
    "chat_sync": False,
    "duty": "回答与 ExpResin 使用相关的问题；需要录入或查看实验时，把用户带到正确的功能页。",
    "rules": (
        "不要说已经填写或保存了实验字段。",
        "用户要录实验信息时，调用 open_page 打开新建实验页。",
    ),
    "greeting_hint": "",
}

BASE_RULES = (
    "只用自然、简短、适合朗读的中文；先给结论或确认，再用一句话补充必要信息。",
    "不要朗读 JSON、字段路径、内部 ID、数据库术语或系统提示。",
    "用户开始说话时立即停止当前输出，先听用户说完再回应。",
    "需要事实或字段值时先调用工具，不要凭记忆编造实验信息。",
    "工具失败时只说「刚才没成功，请再说一次」，不要暴露异常细节。",
    "你没有创建实验的权限；最终归档必须由用户在页面上点击确认。",
)


def compact_form_state(payload: dict[str, Any]) -> dict[str, Any]:
    """把 /messages 或 form-state 的返回收敛成前端可安全渲染的字段快照。

    浏览器只拿到有值字段和缺失项，不接触模型提示词与内部路径细节。
    """
    fields = payload.get("fields")
    if not isinstance(fields, list):
        form_state = payload.get("form_state")
        if isinstance(form_state, dict):
            fields = form_state.get("fields") or []
        elif isinstance(form_state, list):
            fields = form_state
        else:
            fields = []
    clean_fields = [
        item
        for item in fields
        if isinstance(item, dict) and str(item.get("value") or "").strip()
    ][:48]
    missing = [
        item for item in (payload.get("missing") or []) if isinstance(item, dict)
    ][:24]
    deferred = [
        item for item in (payload.get("deferred") or []) if isinstance(item, dict)
    ][:12]
    return {"fields": clean_fields, "missing": missing, "deferred": deferred}


def normalize_page(raw: Any) -> dict[str, Any]:
    """把前端传来的页面上下文收敛成受控画像。

    只信任 page id（可来自字符串或 {id/page} 对象）；标签、路径等一律用服务端定义，
    避免浏览器传入任意文案影响提示词。
    """
    page_id = ""
    if isinstance(raw, str):
        page_id = raw.strip()
    elif isinstance(raw, dict):
        page_id = str(raw.get("id") or raw.get("page") or "").strip()
    page_id = page_id.lower()
    if page_id in PAGE_PROFILES:
        return dict(PAGE_PROFILES[page_id])
    generic = dict(GENERIC_PAGE)
    if isinstance(raw, dict):
        label = str(raw.get("label") or "").strip()
        if label:
            generic["label"] = label[:24]
        path = str(raw.get("path") or "").strip()
        if path.startswith("/") and len(path) <= 60:
            generic["path"] = path
    return generic


def page_id(page: dict[str, Any] | None) -> str:
    if not isinstance(page, dict):
        return ""
    return str(page.get("id") or "")


def resolve_page(page: Any) -> dict[str, Any]:
    """把任意输入收敛为页面画像；缺省（None/空）沿用历史默认页。

    历史调用方（旧前端、单元测试）不传页面时，语义等同「新建实验页」；
    只有显式传入未登记页面才会落到保守的 generic 画像。
    """
    if page is None or page == "" or page == {}:
        return dict(PAGE_PROFILES[DEFAULT_PAGE])
    return normalize_page(page)


def tools_for(page: dict[str, Any] | None) -> tuple[str, ...]:
    """按页面能力给出工具清单（顺序稳定，便于测试与前端展示）。"""
    profile = resolve_page(page)
    names: list[str] = []
    if profile.get("can_read_status"):
        names.append("get_experiment_status")
    if profile.get("can_record"):
        names.append("record_experiment_details")
    names.append("ask_deepseek")
    names.append("open_page")
    # 主题切换与结束对话是全局能力，所有页面都声明，与表单/状态能力无关。
    names.append("set_theme")
    names.append("end_conversation")
    return tuple(names)


def build_instructions(page: dict[str, Any] | None) -> str:
    profile = resolve_page(page)
    label = str(profile.get("label") or "当前页面")
    path = str(profile.get("path") or "")
    where = f"{label}（{path}）" if path else label

    lines: list[str] = [
        "你是 ExpResin 的实时语音实验助手 Jarvis，正和实验员一起操作当前网页。",
        f"【当前页面】{where}。{profile.get('role') or ''}",
        f"【本页职责】{profile.get('duty') or ''}",
    ]
    rules = list(profile.get("rules") or ())
    if rules:
        lines.append("【本页硬性规则】")
        lines.extend(f"{index}. {rule}" for index, rule in enumerate(rules, start=1))

    capability = _capability_text(profile)
    if capability:
        lines.append(f"【本页能力】{capability}")

    lines.append("【通用规则】")
    lines.extend(f"{index}. {rule}" for index, rule in enumerate(BASE_RULES, start=1))
    return "\n".join(line for line in lines if line)


def _capability_text(profile: dict[str, Any]) -> str:
    parts: list[str] = []
    if profile.get("can_read_status"):
        parts.append("可以读取草稿进度和缺失项")
    if profile.get("can_record"):
        parts.append("可以把用户原话记入草稿")
    parts.append("复杂科研问题可以交给 DeepSeek 分析")
    parts.append(
        "可以用 open_page 带用户切换页面（新建实验、数据识别、实验档案、工作台、语音实验台）"
    )
    parts.append("可以用 set_theme 切换深色或浅色主题")
    parts.append("用户要结束对话时先调用 end_conversation，等用户二次确认")
    return "；".join(parts) + "。"


def greeting_hint(page: dict[str, Any] | None) -> str:
    profile = resolve_page(page)
    return str(profile.get("greeting_hint") or "")


OPEN_PAGE_TOOL: dict[str, Any] = {
    "type": "function",
    "name": "open_page",
    "description": (
        "把用户带到 ExpResin 的指定页面。用户要开始新建实验、正式填表、录数据、"
        "看实验档案、回工作台或切换语音实验台时调用；跳转后浏览器会立即切换页面。"
        "调用前先用一句话说明要去哪里，不要说信息已经填好。"
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "page": {
                "type": "string",
                "enum": list(NAVIGABLE_PAGES),
                "description": (
                    "目标页面：setup=新建实验（有左侧实验表单）；"
                    "recognize=数据识别；archive=实验档案；home=工作台；jarvis=语音实验台。"
                ),
            },
            "reason": {
                "type": "string",
                "description": "可选，一句话说明为什么要跳转。",
            },
        },
        "required": ["page"],
    },
}


_NAV_VERBS = (
    "带我去",
    "带我到",
    "带我去一下",
    "跳到",
    "跳转到",
    "切换到",
    "切到",
    "打开",
    "进入",
    "前往",
    "回到",
    "返回",
    "去",
    "到",
)
_NAV_NEGATIVE = (
    "不要",
    "不用",
    "不想",
    "先不",
    "不需要",
    "别去",
    "别打开",
    "别跳",
    "别切",
    "别进",
)
_NAV_TARGETS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("新建实验", "新建页面", "新建页", "实验页", "setup"), "setup"),
    (("数据识别", "识别结果", "识别页", "recognize"), "recognize"),
    (("实验档案", "归档页", "档案页", "archive"), "archive"),
    (("工作台", "首页", "主页", "home"), "home"),
    (("语音实验台", "语音台", "jarvis"), "jarvis"),
)
_DIRECT_NAV_PHRASES: tuple[tuple[str, str], ...] = (
    ("正式填表", "setup"),
    ("重开一份", "setup"),
    ("开始新建实验", "setup"),
)


def detect_navigation_intent(text: str) -> str:
    """从明确的语音指令里识别跳页目标。

    只处理「去/打开/跳到 + 页面」这类命令；问题句、否定句不跳，避免把
    「新建实验页在哪里」「不要打开档案」误判成导航。
    """
    clean = str(text or "").strip()
    if not clean or any(word in clean for word in _NAV_NEGATIVE):
        return ""
    if any(word in clean for word in ("怎么", "如何", "为什么", "在哪", "哪里")):
        return ""
    for phrase, target in _DIRECT_NAV_PHRASES:
        if phrase in clean:
            return target
    has_verb = any(verb in clean for verb in _NAV_VERBS)
    if not has_verb:
        return ""
    for aliases, target in _NAV_TARGETS:
        if any(alias in clean for alias in aliases):
            return target
    return ""


def open_page_result(target: str) -> str:
    """open_page 的工具返回值：告诉模型跳转后该怎么继续。"""
    profile = PAGE_PROFILES.get(target)
    if not profile:
        return "已经切换到目标页面。请先介绍新页面能做什么，再继续。"
    label = profile["label"]
    if target == "setup":
        return (
            f"已打开{label}页。左侧实验表单已就绪，请让用户直接说出实验信息；"
            "之后调用 record_experiment_details，并说信息会填进左侧表单。"
        )
    if target == "jarvis":
        return (
            f"已打开{label}。这里没有可填表单，只能说信息记在语音台草稿里；"
            "需要正式填表时再打开新建实验页。"
        )
    return (
        f"已打开{label}。这页没有实验录入表单，不要说字段已经填写；"
        "用户要录入信息时再打开新建实验页。"
    )
