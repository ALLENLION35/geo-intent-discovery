#!/usr/bin/env python3
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Required Notice: Copyright (c) 2026 星辰汇智能科技（南京）有限公司
"""Shared constants, region data, text normalisation and noise classification.

Python 3.9+ standard library only (zero pip dependencies).

Design notes (learned from smoke tests on real Baidu / 360 / Toutiao suggestions):
  * Autocomplete is not search volume. Engines pad short lists with "backoff" completions of a
    shorter prefix and synthesise template tails (怎么样/是真的吗/多少钱一立方) even for brands
    that do not exist. Every filter below exists because a real sample broke the previous version.
  * Every dropped signal gets a reason code so users can audit what was removed and why.
"""
from __future__ import annotations

import functools
import hashlib
import json
import os
import re
import ssl
import unicodedata
from datetime import date, datetime
from pathlib import Path
from typing import Any

VERSION = "1.0.0"
SCHEMA_VERSION = "intent-clusters-v1.0"

# --------------------------------------------------------------------------------------------
# Intent taxonomy
# --------------------------------------------------------------------------------------------
DECISION_STAGES = ("认识需求", "比较选择", "价格预算", "查口碑", "售后保障")

GEO_CATEGORIES = (
    "品类需求类",
    "品牌验证类",
    "竞品对比类",
    "交付使用与售后类",
    "行业认知与科普类",
)
GEO_CATEGORY_META: dict[str, dict[str, Any]] = {
    "品类需求类": {"order": 1, "badge": "获客主战场", "probe": False,
                "tagline": "不带目标品牌名的选型、品牌/商家推荐、报价预算与避坑需求"},
    "品牌验证类": {"order": 2, "badge": "点名核验", "probe": True,
                "tagline": "直接点名核验目标品牌的可信度、口碑、价格、真伪、地址或同名区隔"},
    "竞品对比类": {"order": 3, "badge": "临门对比", "probe": False,
                "tagline": "品牌之间、或不同方案/路线/替代品之间的横向对比"},
    "交付使用与售后类": {"order": 4, "badge": "履约与售后", "probe": False,
                  "tagline": "流程手续、使用方法、注意事项、故障维修、质保退换与维权"},
    "行业认知与科普类": {"order": 5, "badge": "科普引用池", "probe": False,
                  "tagline": "不带品牌名的概念原理、类型差异、适用人群与效果/安全认知"},
}
UNBRANDED_CATEGORIES = {"品类需求类", "行业认知与科普类", "交付使用与售后类"}
AI_PLATFORMS = ("豆包", "DeepSeek", "腾讯元宝", "通义千问")

# Multi-source evidence weights (relative priority, never fabricated search volume).
# Agent-generated question types (tier "G") carry weight 0: they are monitoring probes written by the host
# agent, not evidence that anyone asked them, so they must never raise a cluster's heat or priority rank.
SOURCE_META: dict[str, dict[str, Any]] = {
    "customer_corpus": {"label": "客户/客服原话", "group": "cs", "tier": "A", "weight": 3.0},
    "brand_site":      {"label": "官网/资料核验", "group": "site", "tier": "G", "weight": 0.0},
    "fact_gap":        {"label": "事实缺口核验",  "group": "gap", "tier": "G", "weight": 0.0},
    "brand_check":     {"label": "品牌核验题",    "group": "chk", "tier": "G", "weight": 0.0},
    "ai_scenario":     {"label": "AI场景深挖",    "group": "scn", "tier": "G", "weight": 0.0},
    "ai_related":      {"label": "AI追问信号",    "group": "ai", "tier": "A", "weight": 2.2},
    "ai_fanout":       {"label": "AI检索词",      "group": "ai", "tier": "A", "weight": 1.8},
    "qa_web":          {"label": "公开问答",      "group": "cmt", "tier": "B", "weight": 1.4},
    "suggest_baidu":   {"label": "百度下拉",      "group": "sug", "tier": "B", "weight": 1.1},
    "suggest_toutiao": {"label": "头条搜索下拉",  "group": "sug", "tier": "B", "weight": 1.1},
    "suggest_sogou":   {"label": "搜狗下拉",      "group": "sug", "tier": "B", "weight": 1.1},
    "suggest_bing":    {"label": "必应下拉",      "group": "sug", "tier": "B", "weight": 1.0},
    "suggest_360":     {"label": "360下拉",       "group": "sug", "tier": "B", "weight": 1.0},
    "template":        {"label": "基线探测",      "group": "tpl", "tier": "C", "weight": 0.4},
}
GENERATED_SOURCE_TYPES: tuple[str, ...] = ("brand_site", "fact_gap", "brand_check", "ai_scenario")
EVIDENCE_GROUPS: tuple[str, ...] = ("cs", "ai", "cmt", "sug")

NOISE_REASON_LABELS: dict[str, str] = {
    "too_short": "过短/过长",
    "non_chinese": "非中文问句",
    "trivia": "命理/谜语等无关话题",
    "language": "翻译/读音/字词类",
    "media": "图片/影视/文案素材类",
    "employment": "求职招聘/员工待遇",
    "investor": "股票投资/财务",
    "corporate_trivia": "老板/股权等八卦",
    "practitioner": "从业者视角（加盟/入行/考证/开店/行业前景）",
    "navigational": "官网/APP/旗舰店等导航词",
    "echo_template": "搜索引擎模板拼接（图片/视频/流程图等）",
    "off_topic": "与品牌和产品均无关",
    "foreign_region": "外地区域需求",
    "backoff_drift": "引擎回退到更短词根后的跑题联想",
    "typo_hijack": "纠错到其他相似品牌",
    "brand_offscope": "品牌其他业务线/同名其他含义",
    "competitor_standalone": "单独查询竞品（无对比、无目标品牌）",
    "planted_promo": "第三方商家植入的下拉词（品类词后直接跟公司名）",
    "engine_echo": "360 未经百度印证的前缀拼接",
    "adult": "低俗/擦边无关联想",
}

# --------------------------------------------------------------------------------------------
# Noise pattern families (each match is ignored when it overlaps a product/brand phrase, so a
# "加盟" business or a "英语培训" school never loses its own core queries)
# --------------------------------------------------------------------------------------------
NOISE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("trivia", re.compile(r"面相|算命|命理|吉凶|运势|生肖|星座|周公解梦|玄学|谜语|脑筋急转弯|是什么梗|什么梗|网络热梗|网络用语|顺口溜|段子|笑话")),
    ("language", re.compile(
        r"(?:英文|英语|日语|韩语|法语|德语)(?:怎么说|怎么写|怎么读|怎么念|怎么拼|缩写|简称|全称|叫什么|名称|名字|"
        r"(?:翻译|单词|名|表达|是什么|是什么意思)$)|"
        r"用(?:英语|英文|日语|韩语)|"
        r"的(?:英文|英语|日语|韩语)$|"
        r"(?:怎么|如何)翻译|翻译(?:成|器|软件|一下)|翻译$|"
        r"怎么读|读音|拼音|字怎么写|笔顺|繁体|成语|诗句|造句")),
    ("media", re.compile(
        r"简笔画|壁纸|表情包|头像|手绘|漫画|小说|电视剧|电影|综艺|剧本杀|明星八卦|歌词|手抄报|作文|演讲稿|"
        r"宣传文案|朋友圈文案|发朋友圈|推荐语|好评评语|评语|图片素材|(?<![A-Za-z])ppt(?![A-Za-z])|"
        r"(?<![A-Za-z0-9])ps(?![A-Za-z0-9])(?=.{0,8}(?:教程|效果|怎么做|怎么画|素材))|怎么用ps|用ps做|p图教程|修图教程", re.I)),
    ("adult", re.compile(
        r"自慰|手淫|阴蒂|性高潮|啪啪啪|约炮|黄色视频|色情|成人网站|"
        r"(?:玩|冲|摸|揉|刺激|喷)(?:自己的?|女生的?|女性的?|对着)?小豆豆|"
        r"(?:冲|刺激|摸|揉)(?:自己的?|女生的?|女性的?|对着)?豆豆(?!浆|腐|芽|奶|沙|包|粉|饭|汤|馅|干|酱|面)|"
        r"(?:冲|刺激|摸|揉)(?:自己的?|女生的?|女性的?|女友的?|老婆的?)(?:下面|私处)|"
        r"(?:冲|刺激|摸|揉)(?:下面|私处).{0,4}(?:舒服|爽|高潮|快感|上瘾)|(?:刺激|摸|揉)私处")),
    ("employment", re.compile(
        r"招聘|招人|薪资|工资(?!质|料|源|金)|待遇|校招|社招|面试|笔试|实习生|应届生|管培生|入职|离职|跳槽|内推|员工口碑|员工评价|"
        r"年终奖|加班|岗位职责|工作职责|个人简历|上班怎么样|找工作")),
    ("investor", re.compile(
        r"股票|股价|股吧|股票代码|市值|涨停|跌停|财报|年报|季报|市盈率|概念股|龙头股|目标价|长期持有|被低估|"
        r"主力资金|港股|美股|A股|利好|利空|持仓|减持|增持|有发展潜力|更有潜力|优质公司吗|值得投资吗|希望反弹|股东")),
    ("corporate_trivia", re.compile(r"老板是谁|老板个人|老板背景|老板$|董事长是谁|创始人是谁|总裁是谁|股权结构|身价")),
    ("practitioner", re.compile(
        r"加盟|招商|代理商|经销商|做代理|能代理|代理吗|进货|货源|一件代发|开店|开一家|办厂|开厂|(?:自己|投资)建厂|建厂(?:做|生产|加工|卖)|创业|投资多少|投入多少|需要投资|启动资金|"
        r"利润|赚钱|好做吗|难做|前景|行业现状|真实现状|市场分析|行业分析|行业报告|市场规模|发展趋势|分成比例|政府合作|"
        r"行业(?:需要|怎么|如何|火爆|衰亡|发展|趋势|规模)|行业$|需要办理|"
        r"怎么入行|入行|如何起步|怎么起步|破局|找客户|业务员|合伙人|招募|证怎么考|资格证|考证|报考|报名入口|"
        r"在哪里报名|培训学校|经营范围|申办|生意|是什么行业|怎么选职业|怎么选专业|怎么选行业|店铺转让|"
        r"师(?:是干(?:嘛|什么)的|是做什么的|工资|待遇|证书?怎么考)")),
    ("navigational", re.compile(
        r"(?:官网|官方网站|官网入口|官网首页|官网登录|登录入口|官方登录|网页版|电脑版|下载安装|app下载|安装包|破解版|绿色版|"
        r"官方旗舰店|旗舰店|小程序|软件)$|(?<![A-Za-z])(?:app|cp)$|是什么平台|是什么软件", re.I)),
)

# Domain-universal syntactic/template echoes & visual-media endings produced by autocomplete engines
UNIVERSAL_ECHO_SUFFIX_RE = re.compile(
    r"(?:图片|图片大全|高清图片|照片|视频|视频讲解|视频教程|视频演示|视频详解|宣传片|科普视频|"
    r"流程图|流程图怎么做|原理图|示意图|实拍图|对比图|避坑图|推荐图|宣传图|拆解图|图解|效果图|"
    r"告知书|告知卡|告知牌|管控清单|评估表|海报|模板|范本|教案|调研报告|市场情况分析|"
    r"工作内容|怎么写|承诺书|"
    r"(?:价格|费用|报价|售后|售后服务|注意事项|优缺点)(?:是什么|是什么意思|包括)|"
    r"(?:多久见效|避坑)(?:是什么|是什么意思|是什么原因)|(?:效果|流程|风险)是什么意思|"
    r"(?:价格|费用)(?:公式|算法|在哪里看)|"
    r"是什么开始的|是什么工作|"
    r"(?:推荐|排名|哪家好|多少钱|怎么样|靠谱吗)(?:官网|名单|理由|最新|图|视频|图片|模板|第一名|是什么|下载)|"
    r"哪家好(?:怎么回答|是真的吗|几家|几家医院|电话|医院|机构|平台|专家)|"
    r"多少钱(?:一般|大概)多少钱|排名(?:查询|怎么查|怎么样)|靠谱吗(?:为什么|是真的吗)|"
    r"值得买吗最新|值得去吗最新|口碑最新|退费公告)$",
    re.I,
)
# Vendors plant suggest entries shaped like "<category intent><their company name>" (e.g. "XX哪家好某某科技").
# Only the unmistakable form is filtered by rule: a buyer-intent word immediately followed by a company-shaped
# name. Bare vendor names without a company suffix cannot be told from ordinary qualifiers ("推荐家用") without
# semantics, so those are left to the host agent (see references/host-agent-clustering.md).
PLANTED_PROMO_RE = re.compile(
    r"(?:哪家好|哪家强|哪家靠谱|哪个好|推荐|首选|排名|排行榜|多少钱|价格|费用|报价|收费|流程|区别|怎么样|靠谱吗|公司|厂家|服务商)"
    r"[\s·,，、\-]*(?P<name>[^\s\d]{2,8}?)(?P<suffix>智能科技|信息科技|网络科技|科技|传媒|互联|有限公司|集团|工作室)$"
)
HOLLOW_COMPARISON_RE = re.compile(
    r"(?:区别(?:在哪|在哪里|是什么|大吗|是什么意思|与联系|和联系|在于(?:哪里|什么)?)|"
    r"对比(?:表|表格|分析表|清单|一览表|是什么意思|大吗))$"
)
# Legitimate adult-products businesses: for them, "adult" completions are the demand itself, not noise.
ADULT_CATEGORY_RE = re.compile(r"成人用品|情趣|计生用品|两性|自慰|飞机杯|安全套|避孕套|延时")

# Mainland China illegal industries & categories strictly prohibited from advertising (PRC Advertising Law etc.).
# Checked against user inputs (brand / company / products / aliases / extra_seeds) before any network or output.
# This is a keyword tripwire with no override, so every term is written to avoid ordinary look-alikes
# (大麻花, 长春药业, 外卖精酿, 宣传销售, 吹尘气枪, 电子烟雾报警器 …). It is a floor, not a legal review.
PROHIBITED_INDUSTRY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("烟草/电子烟/槟榔（严禁广告宣传）", re.compile(
        r"(?<!戒|禁|控|无)(?:香烟(?!雾)|卷烟|雪茄|烟草(?!味|色|调|香型)|电子烟(?!雾)|雾化烟)|"
        r"雾化弹|(?<!发|雾)烟弹|加热不燃烧|烟丝|槟榔")),
    ("赌博/非法博彩", re.compile(
        r"赌博|网赌|博彩|赌场|六合彩|(?<!隐)私彩|时时彩|赌球|外围盘|捕鱼上下分|棋牌上下分|炸金花赢钱|老虎机赌博|德州扑克赢钱")),
    ("毒品及特殊管制药品（严禁广告宣传）", re.compile(
        r"毒品|冰毒|大麻(?!花|哈鱼|纤维|纱|布|面料|绳|籽)|海洛因|可卡因|摇头丸|(?<![A-Za-z0-9])k粉(?!色|丝|红|饼|底)|"
        r"笑气(?!镇静|舒适|吸入镇静)|听话水|(?<!昏)迷药|(?<![长宜永阳伊青回迎])春药(?![业店房厂材品妆行堂局])|迷魂药|催情药|"
        r"假药|走私药|处方药代购|麻醉药品|精神药品|毒性药品|放射性药品|戒毒治疗", re.I)),
    ("色情涉黄/非法性服务", re.compile(
        r"色情|黄色网站|黄色视频|成人网站|招嫖|卖淫|嫖娼|裸聊|情色直播|涉黄|约炮软件|一夜情平台")),
    ("枪支弹药/爆炸物/违禁器具", re.compile(
        r"枪支|弹药|(?<!吹尘|除尘|吹气|充气|打气|气动)(?<!吹|喷)气枪(?!钉|吹|喷|除尘)|仿真枪|(?<!油)炸药|(?<!避|防)雷管|"
        r"电击器|电警棍|弓弩|管制刀具|窃听器|偷拍设备|针孔摄像头|伪基站")),
    ("非法医疗/人体买卖", re.compile(
        r"代孕|卖卵(?!石)|捐卵中介|有偿捐卵|卖精(?=子|$)|买卖精子|有偿捐精|买卖器官|卖肾|黑诊所|胎儿性别鉴定|假病历")),
    ("非法金融/传销/诈骗/洗钱", re.compile(
        r"洗钱|跑分平台|跑分洗钱|非法集资|资金盘(?!活|点|整|存)|(?<!宣)传销(?!售)|拉人头返利|刷单兼职|网络诈骗|杀猪盘|"
        r"高利贷|套路贷|现金贷|非法催收|信用卡套现|花呗套现|地下钱庄|非法换汇|虚拟货币交易|炒币带单|合约带单")),
    ("造假/黑灰产/隐私窃取/作弊", re.compile(
        r"办假证|假发票|代开发票|买卖身份证|买卖银行卡|查开房记录|查个人隐私|人肉搜索|私家侦探|"
        r"黑客攻击|ddos攻击|木马病毒|游戏外挂|游戏私服|翻墙软件|vpn代理|科学上网|"
        r"论文代写|枪手代考|考试作弊|作弊器材|水军刷评|黑公关|有偿删帖", re.I)),
    ("邪教/非法野生动物交易", re.compile(
        r"邪教|象牙交易|野生动物买卖|穿山甲买卖|虎骨")),
)
# A hit is not the business when the input is about defending against, detecting or quitting it
# (反洗钱系统, DDoS攻击防护, 针孔摄像头探测器, 毒品检测试剂, 色情内容审核).
_DEFENSIVE_BEFORE_RE = re.compile(r"(?:反|防|防范|防止|防御|防治|预防|抗|打击|戒|拒绝|远离|抵制|举报|识别|检测|查杀|拦截)$")
_DEFENSIVE_AFTER_RE = re.compile(
    r"^.{0,4}?(?:防护|防御|防控|防范|防治|查杀|检测|识别|审核|鉴别|过滤|探测|拦截|治理|举报|预警|报警|监测|清除|取证)")
# Separators people insert to split a keyword ("电 子 烟", "代-孕"); removed before matching.
_SEPARATOR_RE = re.compile(r"[\s\-_·•.,、/\\|*~\u200b-\u200f\ufeff]+")


def check_prohibited_industry(texts: list[str]) -> tuple[str, str]:
    """Return (category_label, matched_keyword) if user inputs target an illegal or ad-prohibited industry."""
    for raw in texts:
        s = _SEPARATOR_RE.sub("", unicodedata.normalize("NFKC", str(raw or "")))
        if not s:
            continue
        for cat, pat in PROHIBITED_INDUSTRY_PATTERNS:
            for m in pat.finditer(s):
                if _DEFENSIVE_BEFORE_RE.search(s[: m.start()]) or _DEFENSIVE_AFTER_RE.match(s[m.end():]):
                    continue
                return cat, m.group(0)
    return "", ""


COMPARATOR_PRESENT_RE = re.compile(
    r"和|与|跟|对比|相比|vs|VS|PK|pk|类型|种类|版本|模式|区别于|哪种|哪个|不同|差别|"
    r"品牌|牌子|型号|参数|配置|性能|系列|各|几款|哪款|哪些|哪家")

# Pure corporate / directory / entity / navigational shells generated by autocomplete for any brand
SHELL_BRAND_SUFFIX_RE = re.compile(
    r"^(?:"
    r"[一-鿿]{0,8}(?:(?:科技|技术|信息|网络|电子|工程|商贸|实业|发展|控股|生物|服务)?(?:有限|股份)?(?:责任)?"
    r"(?:公司|集团|厂|门店|专卖店|工作室|医院|诊所|门诊部|中心|机构|学院|学校|馆|会所|基地|店)|科技|技术)"
    r"(?:官网|官方网站|官网首页|官网入口|电话|地址|在哪|在哪里|简介|招聘|图片|视频)?"
    r"|(?:官网|官方网站|官网首页|官网入口|电脑版|平台|登录|登录入口|app|小程序|"
    r"电话|服务电话|联系电话|客服电话|咨询电话|电话号码|热线|联系方式|微信号|"
    r"地址|在哪|在哪里|在哪里啊|怎么去|位置|营业时间|简介|公司简介|招聘|图片|视频|"
    r"怎么样|好不好|是什么意思|什么意思|了吗|怎么触发|怎么进|攻略|小说)"
    r")$",
    re.I,
)

# Tails that engines synthesise for ANY query, including non-existent brands (verified on Baidu)
TEMPLATE_TAIL_RE = re.compile(
    r"^(?:怎么样|好不好|好吗|是真的吗|真的吗|靠谱吗|可靠吗|正规吗|厂家|官网|电话|地址|在哪|在哪里|"
    r"是什么|是什么意思|什么意思|图片|视频|价格|多少钱)$"
)

# Cues that a brand-led query is about the brand as a seller/provider (not a homonym)
BRAND_INTENT_CUE_RE = re.compile(
    r"怎么样|好不好|好吗|靠谱|可靠|正规|口碑|评价|质量|是什么牌子|什么品牌|哪个公司|哪家公司|哪里的|哪个国家|"
    r"产地|哪里生产|档次|一线|名牌|杂牌|贴牌|挂牌|国货|真假|真伪|防伪|假货|正品|值得|多少钱|价格|价目|报价|收费|"
    r"售后|维修|投诉|客服|是一家吗|什么关系|旗下|官方|型号|哪款|系列|推荐|排名|破产|倒闭|跑路|出事|骗|退款|维权|"
    r"怎么了|还在吗|吗$|和.{1,10}(?:哪个|区别|一家|关系|对比)"
)

COMPARISON_CUE_RE = re.compile(
    r"(?:和|与|跟|对比|vs|VS|PK|pk).{0,14}(?:区别|哪个|哪家|一样|对比|比较|差别|不同|选哪|还是|划算|更好|好用|差几个)"
    r"|还是|(?<![A-Za-z])vs(?![A-Za-z])|对比|区别|是一家吗|什么关系"
)
QUESTION_CUE_RE = re.compile(r"吗|呢|哪|什么|怎么|如何|多少|几|是否|能否|可以|区别|好不好|值得|靠谱|为什么|有没有|要不要|还是|对比|一样|多久|多大")

PLATFORM_SUFFIX_RE = re.compile(r"\s*(?:知乎|贴吧|百度贴吧|小红书|抖音|豆瓣|微博|[bB]站|百度百科|百科)$")
UNIT_COLLAPSE_RE = re.compile(
    r"(多少钱|价格|费用|收费|报价)(?:一|1)(?:个月|个|台|次|颗|棵|瓶|箱|斤|天|月|年|户|单|尸|只|具|立方|辆|套|件|桶|杯|部|支|"
    r"盒|包|位|人|平米|平方|平|克|吨|米|公斤|小时|晚|期|节|课|场|张|份|条)$"
)
PARTICLE_COLLAPSE_RE = re.compile(r"(哪家好|哪个好|哪家强|好不好|怎么样|靠谱吗|多少钱|多久见效)(?:一点|点儿|点|的呢|的|啊|呢|些|呀|哦|吗)$")
PICK_PARTICLE_RE = re.compile(r"(哪家好|哪个好)用$")

ASCII_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z][A-Za-z0-9]{1,8}(?![A-Za-z0-9])")
SITE_OP_RE = re.compile(r"\bsite:\S+\s*", re.IGNORECASE)

# Universal Chinese generic bigrams that should NEVER alone anchor topic relevance
UNIVERSAL_GENERIC_BIGRAMS: set[str] = {
    "服务", "管理", "系统", "设备", "工程", "公司", "医院", "诊所", "中心", "机构", "学校", "学院",
    "培训", "治疗", "检查", "训练", "防控", "医学", "技术", "产品", "方案", "咨询", "定制", "加工",
    "代理", "办理", "配置", "安装", "建设", "建造", "平台", "专业", "高端", "智能", "智慧", "综合",
    "国际", "全球", "跨境", "企业", "家庭", "儿童", "青少", "少年", "成人", "少儿", "本地", "区域",
    "全国", "线上", "线下", "一件", "一体", "开发", "运营", "设计", "制造", "维修", "保养", "护理",
    "康复", "检测", "测试", "评估", "指导", "推荐", "排名", "品牌", "价格", "费用", "效果", "安全",
    "流程", "标准", "项目", "业务", "工作", "生活", "文化", "商业", "工业", "农业", "科技", "信息",
    "优化", "引擎", "搜索", "软件", "工具", "营销", "推广", "分析", "数据", "网络", "数字", "在线",
    "实用", "方法", "技巧",
}

# --------------------------------------------------------------------------------------------
# Region data (mainland prefecture-level cities + HK/Macau/Taiwan). City-level input treats other
# cities of the same province as foreign (a 南京 clinic does not want 苏州 traffic); province-level
# input keeps every city of that province local.
# --------------------------------------------------------------------------------------------
PROVINCE_CITIES: dict[str, tuple[str, ...]] = {
    "北京": (), "上海": (), "天津": (), "重庆": (),
    "河北": ("石家庄", "唐山", "秦皇岛", "邯郸", "邢台", "保定", "张家口", "承德", "沧州", "廊坊", "衡水"),
    "山西": ("太原", "大同", "阳泉", "长治", "晋城", "朔州", "晋中", "运城", "忻州", "临汾", "吕梁"),
    "内蒙古": ("呼和浩特", "包头", "乌海", "赤峰", "通辽", "鄂尔多斯", "呼伦贝尔", "巴彦淖尔", "乌兰察布", "锡林郭勒", "阿拉善"),
    "辽宁": ("沈阳", "大连", "鞍山", "抚顺", "本溪", "丹东", "锦州", "营口", "阜新", "辽阳", "盘锦", "铁岭", "朝阳", "葫芦岛"),
    "吉林": ("长春", "四平", "辽源", "通化", "白山", "松原", "白城", "延边", "延吉"),
    "黑龙江": ("哈尔滨", "齐齐哈尔", "鸡西", "鹤岗", "双鸭山", "大庆", "伊春", "佳木斯", "七台河", "牡丹江", "黑河", "绥化"),
    "江苏": ("南京", "无锡", "徐州", "常州", "苏州", "南通", "连云港", "淮安", "盐城", "扬州", "镇江", "泰州", "宿迁",
           "昆山", "江阴", "张家港", "常熟", "宜兴"),
    "浙江": ("杭州", "宁波", "温州", "嘉兴", "湖州", "绍兴", "金华", "衢州", "舟山", "台州", "丽水",
           "义乌", "慈溪", "余姚", "乐清", "瑞安", "诸暨", "海宁", "桐乡", "德清", "莫干山"),
    "安徽": ("合肥", "芜湖", "蚌埠", "淮南", "马鞍山", "淮北", "铜陵", "安庆", "黄山", "滁州", "阜阳", "宿州", "六安", "亳州", "池州", "宣城"),
    "福建": ("福州", "厦门", "莆田", "三明", "泉州", "漳州", "南平", "龙岩", "宁德", "晋江", "石狮"),
    "江西": ("南昌", "景德镇", "萍乡", "九江", "新余", "鹰潭", "赣州", "吉安", "宜春", "抚州", "上饶"),
    "山东": ("济南", "青岛", "淄博", "枣庄", "东营", "烟台", "潍坊", "济宁", "泰安", "威海", "日照", "临沂", "德州", "聊城", "滨州", "菏泽", "寿光"),
    "河南": ("郑州", "开封", "洛阳", "平顶山", "安阳", "鹤壁", "新乡", "焦作", "濮阳", "许昌", "漯河", "三门峡", "南阳", "商丘", "信阳", "周口", "驻马店", "济源"),
    "湖北": ("武汉", "黄石", "十堰", "宜昌", "襄阳", "鄂州", "荆门", "孝感", "荆州", "黄冈", "咸宁", "随州", "恩施", "仙桃", "潜江", "天门"),
    "湖南": ("长沙", "株洲", "湘潭", "衡阳", "邵阳", "岳阳", "常德", "张家界", "益阳", "郴州", "永州", "怀化", "娄底", "湘西"),
    "广东": ("广州", "韶关", "深圳", "珠海", "汕头", "佛山", "江门", "湛江", "茂名", "肇庆", "惠州", "梅州", "汕尾", "河源", "阳江", "清远",
           "东莞", "中山", "潮州", "揭阳", "云浮", "顺德"),
    "广西": ("南宁", "柳州", "桂林", "梧州", "北海", "防城港", "钦州", "贵港", "玉林", "百色", "贺州", "河池", "来宾", "崇左"),
    "海南": ("海口", "三亚", "儋州", "琼海", "文昌", "万宁"),
    "四川": ("成都", "自贡", "攀枝花", "泸州", "德阳", "绵阳", "广元", "遂宁", "内江", "乐山", "南充", "眉山", "宜宾", "广安", "达州", "雅安",
           "巴中", "资阳", "阿坝", "甘孜", "凉山", "西昌"),
    "贵州": ("贵阳", "六盘水", "遵义", "安顺", "毕节", "铜仁", "黔西南", "黔东南", "黔南"),
    "云南": ("昆明", "曲靖", "玉溪", "保山", "昭通", "丽江", "普洱", "临沧", "楚雄", "红河", "文山", "西双版纳", "大理", "德宏", "怒江", "迪庆"),
    "西藏": ("拉萨", "日喀则", "昌都", "林芝", "山南", "那曲", "阿里"),
    "陕西": ("西安", "铜川", "宝鸡", "咸阳", "渭南", "延安", "汉中", "榆林", "安康", "商洛"),
    "甘肃": ("兰州", "嘉峪关", "金昌", "白银", "天水", "武威", "张掖", "平凉", "酒泉", "庆阳", "定西", "陇南", "临夏", "甘南"),
    "青海": ("西宁", "海东", "玉树", "格尔木"),
    "宁夏": ("银川", "石嘴山", "吴忠", "固原", "中卫"),
    "新疆": ("乌鲁木齐", "克拉玛依", "吐鲁番", "哈密", "昌吉", "博尔塔拉", "巴音郭楞", "库尔勒", "阿克苏", "喀什", "和田", "伊犁", "伊宁",
           "塔城", "阿勒泰", "石河子"),
    "香港": (), "澳门": (),
    "台湾": ("台北", "新北", "桃园", "台中", "台南", "高雄"),
}
REGION_AGGREGATES: dict[str, tuple[str, ...]] = {
    "江浙沪": ("江苏", "浙江", "上海"),
    "长三角": ("上海", "江苏", "浙江", "安徽"),
    "珠三角": ("广州", "深圳", "佛山", "东莞", "中山", "珠海", "江门", "肇庆", "惠州"),
    "大湾区": ("广东", "香港", "澳门"),
    "粤港澳": ("广东", "香港", "澳门"),
    "京津冀": ("北京", "天津", "河北"),
    "东三省": ("辽宁", "吉林", "黑龙江"),
    "东北": ("辽宁", "吉林", "黑龙江"),
    "川渝": ("四川", "重庆"),
    "成渝": ("成都", "重庆"),
    "潮汕": ("潮州", "汕头", "揭阳"),
}
NATIONAL_REGION_TOKENS = {"全国", "中国", "国内", "全网", "线上", "全国各地", "不限"}
# City tokens that are also everyday words, product origins or company names: they are accepted as
# user input but never used to flag a suggestion as "foreign" (大同小异 / 哈密瓜 / 阿里巴巴 / 德州扑克 …)
AMBIGUOUS_REGION_TOKENS = {
    "大同", "开封", "中山", "朝阳", "普洱", "景德镇", "金华", "黄山", "四平", "白山", "阿里", "山南", "海东", "中卫",
    "来宾", "安康", "白银", "哈密", "和田", "阿克苏", "吐鲁番", "德州", "北海", "红河", "文山", "大理", "日照", "宁德",
    "泸州", "柳州", "桂林", "阳江", "黑河", "酒泉", "怒江", "永州", "吉安", "宜春", "通化", "玉树", "延安", "石狮",
    "莫干山", "德清", "寿光", "仙桃", "潜江", "天门", "乐清", "海宁", "文昌", "万宁", "西昌", "伊宁",
}
CITY_TO_PROVINCE: dict[str, str] = {c: p for p, cs in PROVINCE_CITIES.items() for c in cs}
ALL_REGION_TOKENS: tuple[str, ...] = tuple(
    sorted({*PROVINCE_CITIES.keys(), *CITY_TO_PROVINCE.keys()}, key=len, reverse=True)
)
_REGION_SUFFIX_RE = re.compile(r"(?:特别行政区|维吾尔自治区|壮族自治区|回族自治区|自治区|自治州|地区|省|市|盟|县|区)$")


def today_str() -> str:
    return date.today().isoformat()


def now_iso() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


def split_multi_arg(raw: str) -> list[str]:
    """Split CLI list arguments across ASCII/Chinese commas, dunhao, semicolons, or newlines."""
    if not raw:
        return []
    out: list[str] = []
    for x in re.split(r"[,，、;；\r\n]+", str(raw)):
        x = x.strip()
        if x and x not in out:
            out.append(x)
    return out


@functools.lru_cache(maxsize=64)
def _resolve_region_cached(region: str) -> dict[str, Any]:
    raw = unicodedata.normalize("NFKC", region or "").strip()
    info: dict[str, Any] = {
        "input": raw, "label": raw, "seedTerms": [], "local": [], "foreign": [],
        "provinces": [], "cities": [], "unknown": [], "recognized": False, "level": "none",
    }
    if not raw:
        return info
    parts = [p for p in re.split(r"[,，、;；/|\s]+", raw) if p.strip()]
    local: set[str] = set()
    provinces: list[str] = []
    cities: list[str] = []
    unknown: list[str] = []
    seed_terms: list[str] = []

    def add_province(p: str) -> None:
        if p not in provinces:
            provinces.append(p)
        local.add(p)
        local.update(PROVINCE_CITIES.get(p, ()))

    def add_city(c: str) -> None:
        if c not in cities:
            cities.append(c)
        local.add(c)
        prov = CITY_TO_PROVINCE.get(c)
        if prov:
            local.add(prov)

    for part in parts:
        p = part.strip()
        if p in NATIONAL_REGION_TOKENS:
            continue
        if p in REGION_AGGREGATES:
            seed_terms.append(p)
            local.add(p)
            for tok in REGION_AGGREGATES[p]:
                (add_province if tok in PROVINCE_CITIES else add_city)(tok)
            continue
        stripped = p
        for _ in range(2):
            stripped = _REGION_SUFFIX_RE.sub("", stripped) if len(stripped) > 2 else stripped
        found: list[str] = []
        scan = stripped
        for tok in ALL_REGION_TOKENS:
            if tok in scan:
                found.append(tok)
                scan = scan.replace(tok, " ")
        if not found:
            unknown.append(p)
            local.add(p)
            if stripped != p:
                local.add(stripped)
            seed_terms.append(p)
            continue
        municipalities = ("北京", "上海", "天津", "重庆", "香港", "澳门")
        city_hits = [t for t in found if t in CITY_TO_PROVINCE or t in municipalities]
        prov_hits = [t for t in found if t in PROVINCE_CITIES and t not in city_hits]
        if city_hits:
            for c in city_hits:
                if c in municipalities:
                    local.add(c)
                    if c not in cities:
                        cities.append(c)
                else:
                    add_city(c)
            for pv in prov_hits:
                local.add(pv)
            seed_terms.append(city_hits[0])
        else:
            for pv in prov_hits:
                add_province(pv)
            seed_terms.append(prov_hits[0])

    seed_terms = list(dict.fromkeys(t for t in seed_terms if t))[:3]
    recognized = bool(provinces or cities)
    foreign: set[str] = set()
    if recognized:
        foreign = {
            tok for tok in ALL_REGION_TOKENS
            if tok not in local and tok not in AMBIGUOUS_REGION_TOKENS
            and not any(tok in lt or lt in tok for lt in local)
        }
    level = "none"
    if recognized and cities and not provinces:
        level = "city"
    elif recognized and provinces and not cities:
        level = "province"
    elif recognized:
        level = "mixed"
    elif unknown:
        level = "unknown"
    info.update({
        "label": "、".join(seed_terms) or raw,
        "seedTerms": seed_terms,
        "local": sorted(local, key=len, reverse=True),
        "foreign": sorted(foreign, key=len, reverse=True),
        "provinces": provinces,
        "cities": cities,
        "unknown": unknown,
        "recognized": recognized,
        "level": level,
    })
    return info


def resolve_region(region: Any) -> dict[str, Any]:
    """Resolve a free-form region string (city / province / multi-city / 江浙沪) into scoping info."""
    if isinstance(region, dict):
        return region
    return _resolve_region_cached(str(region or "").strip())


def resolve_region_tokens(region: Any) -> tuple[set[str], set[str]]:
    """Backward-compatible helper: (local_tokens, foreign_tokens)."""
    info = resolve_region(region)
    return set(info["local"]), set(info["foreign"])


def find_foreign_region(text: str, region: Any, exempt_terms: list[str] | None = None) -> str:
    """Return the foreign city/province token if `text` targets a region outside the user's scope."""
    if not region or not text:
        return ""
    info = resolve_region(region)
    if not info["recognized"]:
        return ""  # unknown region strings never trigger regional filtering (safer than false drops)
    if any(lt and lt in text for lt in info["local"]):
        return ""
    exempt_joined = " ".join(exempt_terms or [])
    for ft in info["foreign"]:
        if ft in text and ft not in exempt_joined:
            return ft
    return ""


# --------------------------------------------------------------------------------------------
# Text normalisation
# --------------------------------------------------------------------------------------------
def normalize_text(text: str) -> str:
    s = unicodedata.normalize("NFKC", str(text or ""))
    s = re.sub(r"[\s\u3000]+", "", s)
    s = re.sub(r"[？?！!。，,、；;：:（）()【】\[\]\"'“”‘’·…]+", "", s)
    return s.strip().lower()


def clean_signal_text(text: str) -> str:
    """Clean search operators, zero-width chars, bullets and trailing platform names (知乎/贴吧…).

    Leading years/numbers are preserved ("2026新国标充电宝推荐").
    """
    s = unicodedata.normalize("NFKC", str(text or ""))
    s = re.sub(r"[\u200b-\u200f\u2060\ufeff]", "", s).strip()
    s = re.sub(r"^(?:[-*•·]+\s*|\d{1,3}[\.\)、]\s+)", "", s)
    s = SITE_OP_RE.sub("", s)
    s = re.sub(r"[\r\n\t]+", " ", s)
    s = re.sub(r"\s{2,}", " ", s).strip(" \"'“”‘’")
    stripped = PLATFORM_SUFFIX_RE.sub("", s).strip()
    if len(stripped) >= 4:
        s = stripped
    return s


def canonical_intent_key(text: str) -> str:
    """Dedup key: same intent even if engines append unit/particle variants.

    宠物火化多少钱一只 / 一天 / 一立方  ->  宠物火化多少钱
    成都宠物殡葬哪家好一点 / 好点 / 好啊 ->  成都宠物殡葬哪家好
    """
    k = normalize_text(clean_signal_text(text))
    for _ in range(2):
        k2 = UNIT_COLLAPSE_RE.sub(r"\1", k)
        k2 = PARTICLE_COLLAPSE_RE.sub(r"\1", k2)
        k2 = PICK_PARTICLE_RE.sub(r"\1", k2)
        if k2 == k:
            break
        k = k2
    return k


def extract_product_anchors(product: str) -> list[str]:
    """Extract domain-agnostic distinctive tokens from ANY product phrase without hardcoded lexicons.

    Uses a generic-bigram character mask (`gen_mask`) so cross-boundary splices between two adjacent
    generic bigrams (e.g. '引擎'+'优化' -> '擎优', '搜索'+'优化' -> '索优') are never emitted as anchors.
    """
    p = clean_signal_text(product)
    if not p:
        return []
    anchors: list[str] = [p]
    for tok in ASCII_TOKEN_RE.findall(p):
        if len(tok) >= 2 and tok not in anchors:
            anchors.append(tok)
    for run in re.findall(r"[一-鿿]+", p):
        if len(run) == 2 and run not in UNIVERSAL_GENERIC_BIGRAMS and run not in anchors:
            anchors.append(run)
        elif len(run) >= 3:
            gen_mask = [False] * len(run)
            for i in range(len(run) - 1):
                if run[i: i + 2] in UNIVERSAL_GENERIC_BIGRAMS:
                    gen_mask[i] = True
                    gen_mask[i + 1] = True
            for i in range(len(run) - 1):
                bg = run[i: i + 2]
                if bg in UNIVERSAL_GENERIC_BIGRAMS or (gen_mask[i] and gen_mask[i + 1]):
                    continue
                if bg not in anchors:
                    anchors.append(bg)
    return anchors


def match_signal_product(
    text: str,
    products: list[str],
    seed: str = "",
    anchor_map: dict[str, list[str]] | None = None,
    *,
    default_first: bool = False,
) -> str:
    """Assign a signal to its owning product via case-insensitive exact match, IDF-weighted anchors, then seed."""
    clean_prods = [p for p in products if p]
    if not clean_prods:
        return ""
    if len(clean_prods) == 1:
        return clean_prods[0] if (default_first or term_in_text(clean_prods[0], text)) else (
            clean_prods[0] if any(term_in_text(a, text) for a in (anchor_map or {}).get(clean_prods[0], extract_product_anchors(clean_prods[0]))) else ""
        )

    nt = normalize_text(text)
    for p in sorted(clean_prods, key=lambda x: len(normalize_text(x)), reverse=True):
        np = normalize_text(p)
        if np and np in nt:
            return p

    amap = anchor_map or {p: extract_product_anchors(p) for p in clean_prods}
    df: dict[str, int] = {}
    for p in clean_prods:
        seen_p: set[str] = set()
        for a in amap.get(p, [])[1:]:
            na = normalize_text(a)
            if na and na not in seen_p:
                seen_p.add(na)
                df[na] = df.get(na, 0) + 1

    best_prods: list[str] = []
    best_score = 0.0
    for p in clean_prods:
        sc = 0.0
        for a in amap.get(p, [])[1:]:
            if term_in_text(a, text):
                d = max(1, df.get(normalize_text(a), 1))
                sc += len(a) / (d * d)
        if sc > best_score + 1e-9:
            best_score = sc
            best_prods = [p]
        elif sc > 0 and abs(sc - best_score) <= 1e-9:
            best_prods.append(p)

    if len(best_prods) == 1:
        return best_prods[0]
    if seed:
        candidates = best_prods or clean_prods
        for p in candidates:
            if f":{p}:" in seed or seed.endswith(f":{p}"):
                return p
    if best_prods:
        return best_prods[0]
    return clean_prods[0] if default_first else ""


def planted_promo_name(text: str, known_terms: list[str] | None = None) -> str:
    """Return the planted company name if `text` is '<buyer intent><company-shaped name>', else ''.

    `known_terms` (brand, aliases, competitors, products and their anchors) are never treated as planted.
    """
    m = PLANTED_PROMO_RE.search(text or "")
    if not m:
        return ""
    name, tail = m.group("name"), m.group("name") + m.group("suffix")
    if QUESTION_CUE_RE.search(name) or name in UNIVERSAL_GENERIC_BIGRAMS or name in ALL_REGION_TOKENS:
        return ""
    for t in known_terms or []:
        if t and (term_in_text(t, tail) or tail in t):
            return ""
    return tail


def is_hollow_echo(text: str) -> bool:
    """True for syntactic autocomplete echoes or subject-less comparison fragments (e.g. 'XX区别在哪')."""
    if UNIVERSAL_ECHO_SUFFIX_RE.search(text):
        return True
    m = HOLLOW_COMPARISON_RE.search(text)
    if m and not COMPARATOR_PRESENT_RE.search(text[: m.start()]):  # nothing is being compared before "区别…"
        return True
    return False


def term_in_text(term: str, text: str) -> bool:
    """Pure-ASCII tokens use alphanumeric boundaries (OK ≠ book); CJK uses case-insensitive substring."""
    t = (term or "").strip()
    if not t or not text:
        return False
    if t.isascii():
        return bool(re.search(rf"(?<![A-Za-z0-9]){re.escape(t)}(?![A-Za-z0-9])", text, re.I))
    return t.lower() in text.lower()


def brand_in_text(text: str, terms: list[str]) -> bool:
    """Brand matching: case-insensitive; ASCII brands ≥4 chars may be glued to a model code (ulikeair20)."""
    if not text:
        return False
    low = text.lower()
    for t in terms:
        t = (t or "").strip()
        if not t:
            continue
        if t.isascii():
            if len(t) >= 4:
                if re.search(rf"(?<![A-Za-z0-9]){re.escape(t)}", text, re.I):
                    return True
            elif term_in_text(t, text):
                return True
        elif normalize_text(t) and normalize_text(t) in normalize_text(low):
            return True
    return False


def join_brand_product(brand: str, product: str) -> str:
    """大族激光 + 激光打标机 -> 大族激光打标机 (merge the overlapping head instead of 激光激光)."""
    b, p = (brand or "").strip(), (product or "").strip()
    if not b or not p:
        return b + p
    if p.lower().startswith(b.lower()):
        return p
    for k in range(min(len(b), len(p)) - 1, 1, -1):
        if b.endswith(p[:k]):
            return b + p[k:]
    return b + p


_BRAND_PREFIX_FILLERS = ("请问", "关于", "听说", "对比", "比较", "买", "选", "求", "问", "查", "和", "与", "跟", "在", "去",
                         "到", "用", "的", "款", "家", "个", "这个", "那个", "国产", "进口", "正品", "官方")


def brand_prefix_ok(text: str, brand_terms: list[str], context_terms: list[str] | None = None) -> bool:
    """False when the brand string is only part of a look-alike name.

    Engines "correct" small brands into similar names (云帆 -> 云之云帆 / 云帆帆). When the characters
    in front of the brand repeat the brand's own characters, it is a look-alike, not the brand.
    Region, product, competitor and function-word prefixes stay allowed (上海云帆 / 充电宝云帆 / 买ulike).
    """
    low = text.lower()
    idx = -1
    for t in sorted([b for b in brand_terms if b], key=len, reverse=True):
        i = low.find(t.lower())
        if i != -1 and (idx == -1 or i < idx):
            idx = i
    if idx <= 0:
        return True
    prefix = text[:idx].strip()
    for tok in sorted([*ALL_REGION_TOKENS, *(context_terms or []), *_BRAND_PREFIX_FILLERS], key=len, reverse=True):
        if tok and tok in prefix:
            prefix = prefix.replace(tok, "")
    prefix = re.sub(r"[^一-鿿]+", "", prefix)
    brand_chars = {ch for b in brand_terms for ch in (b or "") if "一" <= ch <= "鿿"}
    return not (set(prefix) & brand_chars)


def lcs_ratio(phrase: str, text: str) -> float:
    """Longest-common-subsequence coverage of `phrase` inside `text` (0..1), case-insensitive."""
    a, b = normalize_text(phrase), normalize_text(text)
    if not a or not b:
        return 0.0
    prev = [0] * (len(b) + 1)
    for ch in a:
        cur = [0]
        for j, cb in enumerate(b, 1):
            cur.append(prev[j - 1] + 1 if ch == cb else max(prev[j], cur[-1]))
        prev = cur
    return prev[-1] / len(a)


def contains_any(text: str, terms: list[str]) -> bool:
    nt = normalize_text(text)
    return any(normalize_text(t) and normalize_text(t) in nt for t in terms)


def _overlaps_protected(span: str, protected: list[str]) -> bool:
    """True when a matched noise span shares ≥2 consecutive chars with a product/brand phrase."""
    s = normalize_text(span)
    if not s:
        return False
    for ph in protected:
        p = normalize_text(ph)
        if not p:
            continue
        if s in p or p in s:
            return True
        for i in range(len(s) - 1):
            if s[i: i + 2] in p:
                return True
    return False


def noise_pattern_reason(text: str, protected: list[str] | None = None) -> str:
    """Return the first noise-family reason that matches outside protected (product/brand) phrases."""
    prot = [p for p in (protected or []) if p]
    adult_category = any(ADULT_CATEGORY_RE.search(p) for p in prot)
    for reason, pat in NOISE_PATTERNS:
        if reason == "adult" and adult_category:
            continue
        for m in pat.finditer(text):
            if prot and _overlaps_protected(m.group(0), prot):
                continue
            return reason
    return ""


def basic_noise_reason(text: str) -> str:
    s = clean_signal_text(text)
    if len(s) < 4 or len(s) > 80:
        return "too_short"
    if s.startswith(("http://", "https://", "#", "|")):
        return "too_short"
    cjk_count = len(re.findall(r"[一-鿿]", s))
    min_cjk = 2 if ASCII_TOKEN_RE.search(s) else 3
    if cjk_count < min_cjk:
        return "non_chinese"
    return ""


def is_obvious_noise(text: str, *, allow_terms: list[str] | None = None, protected: list[str] | None = None) -> bool:
    """Backward-compatible boolean noise check (see classify_noise for reason codes)."""
    return bool(classify_noise(text, allow_terms=allow_terms, protected=protected))


def classify_noise(text: str, *, allow_terms: list[str] | None = None, protected: list[str] | None = None) -> str:
    """Domain-agnostic noise check. Returns a reason code from NOISE_REASON_LABELS or ''."""
    s = clean_signal_text(text)
    r = basic_noise_reason(s)
    if r:
        return r
    prot = list(protected or allow_terms or [])
    r = noise_pattern_reason(s, prot)
    if r:
        return r
    if is_hollow_echo(s):
        return "echo_template"
    if allow_terms:
        if not any(term_in_text(t, s) for t in allow_terms if len(t) >= 2):
            return "off_topic"
    return ""


def stable_cluster_id(stage: str, title: str) -> str:
    h = hashlib.sha1(f"{stage}|{normalize_text(title)}".encode("utf-8")).hexdigest()[:8]
    return f"CL-{h}"


# --------------------------------------------------------------------------------------------
# JSON I/O
# --------------------------------------------------------------------------------------------
def read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    raw = path.read_text("utf-8-sig").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
    if not raw:
        return default
    return json.loads(raw)


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out: list[dict[str, Any]] = []
    for line in path.read_text("utf-8-sig").splitlines():
        line = line.strip()
        if line:
            out.append(json.loads(line))
    return out


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), "utf-8")


@functools.lru_cache(maxsize=1)
def build_ssl_context() -> ssl.SSLContext:
    """Return a verified SSLContext resilient to macOS missing system cert bundles."""
    candidates: list[str] = []
    env_ca = os.getenv("SSL_CERT_FILE", "").strip()
    if env_ca:
        candidates.append(env_ca)
    try:
        import certifi  # type: ignore
        candidates.append(certifi.where())
    except Exception:
        pass
    candidates.extend([
        "/etc/ssl/cert.pem",
        "/etc/ssl/certs/ca-certificates.crt",
        "/etc/pki/tls/certs/ca-bundle.crt",
    ])
    for cafile in candidates:
        if cafile and os.path.isfile(cafile):
            try:
                return ssl.create_default_context(cafile=cafile)
            except Exception:
                continue
    return ssl.create_default_context()
