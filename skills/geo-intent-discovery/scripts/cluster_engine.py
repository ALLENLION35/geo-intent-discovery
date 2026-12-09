#!/usr/bin/env python3
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Required Notice: Copyright (c) 2026 星辰汇智能科技（南京）有限公司
"""GEO intent clustering engine (domain-agnostic, zero pip dependencies, no external model API).

Two ways to turn denoised signals into the 3-level intent tree:
  - Agent semantic clustering (recommended): the AI agent running this skill reads
    host_agent_packet.json, writes clusters_draft.json, and `assemble_from_draft()` validates, scores
    and assembles it (unknown/duplicate IDs are reported, not hidden).
  - Rule clustering (one-shot preview / offline fallback): deterministic routing with monitoring
    prompts grounded in real queries.
Nothing is ever sent to a model API; no API key is needed.
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter
from typing import Any

from common import (
    AI_PLATFORMS,
    COMPARISON_CUE_RE,
    DECISION_STAGES,
    EVIDENCE_GROUPS,
    GENERATED_SOURCE_TYPES,
    GEO_CATEGORIES,
    QUESTION_CUE_RE,
    GEO_CATEGORY_META,
    SCHEMA_VERSION,
    SOURCE_META,
    UNBRANDED_CATEGORIES,
    VERSION,
    brand_in_text,
    canonical_intent_key,
    contains_any,
    extract_product_anchors,
    join_brand_product,
    match_signal_product,
    normalize_text,
    now_iso,
    resolve_region,
    stable_cluster_id,
    term_in_text,
)

MARKETING_CLAIMS = (
    "首创", "开创者", "第一品牌", "行业领先", "唯一一家", "No.1", "销量第一", "排名第一", "绝对安全", "100%有效", "包治百病",
)
PLACEHOLDER_RE = re.compile(r"XX|xx|某某|\[[^\]]*\]|【[^】]*】|\{[^}]*\}|<[^>]*>|＜[^＞]*＞")


# --------------------------------------------------------------------------------------------
# Draft parsing (agents sometimes wrap JSON in code fences or add a sentence around it)
# --------------------------------------------------------------------------------------------
def parse_draft_text(raw_content: str) -> dict[str, Any]:
    """Parse a JSON object even if wrapped in code fences, <think> blocks or prose."""
    cleaned = re.sub(r"<think>.*?</think>", "", str(raw_content or ""), flags=re.S).strip().lstrip("\ufeff")
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    first, last = cleaned.find("{"), cleaned.rfind("}")
    if first != -1 and last > first:
        try:
            parsed = json.loads(cleaned[first: last + 1])
        except json.JSONDecodeError as exc:
            raise ValueError(f"无法解析为 JSON 对象：{exc}") from exc
        if isinstance(parsed, dict):
            return parsed
    raise ValueError("无法解析为 JSON 对象")


# --------------------------------------------------------------------------------------------
# Rule routing (one-shot rule clustering)
# --------------------------------------------------------------------------------------------
ROUTE_PATTERNS: dict[str, re.Pattern[str]] = {
    "after": re.compile(r"售后|质保|保修|维修|维权|纠纷|投诉|退款|退费|三包|理赔|故障|坏了|不亮|充不进|怎么办|客服|赔偿|退货|换货"),
    "usage": re.compile(r"流程|步骤|怎么用|使用|操作|教程|安装|设置|注意事项|禁忌|手续|证件|多久用|多久一次|周期|保养|清洗|存放|携带|"
                        r"上飞机|托运|登机|怎么做|如何做|准备什么|需要什么|骨灰|合同|方法|技巧|误区"),
    "price": re.compile(r"多少钱|价格|报价|费用|收费|价位|价目|预算|贵不贵|贵吗|便宜|差价|成本|一般多少|价格表|加钱|加价|要钱|免费"),
    "edu": re.compile(r"是什么|什么意思|原理|作用|功效|好处|坏处|危害|有害|健康|适合|能不能|可以吗|有用吗|副作用|成分|类型|种类|"
                      r"分类|发明|含糖|会胖|安全吗|有效|效果|一样吗|真的吗|为什么|是啥|干嘛的|缩写|全称|逻辑|核心|价值|见效|合规"),
    "pick": re.compile(r"哪家|哪个牌子|哪款|哪种|什么牌子|品牌|推荐|排名|排行|十大|前十|榜|怎么选|如何选|选购|挑选|避坑|踩坑|避雷|"
                       r"厂家|工厂|机构|公司|哪里有|附近|一条龙|上门|值得买|最好|好用|性价比|靠谱|服务商|供应商|代运营|外包|名单"),
}
ROUTE_ORDER = ("compare", "after", "usage", "price", "pick", "edu")


def _route(text: str) -> str:
    if COMPARISON_CUE_RE.search(text):
        return "compare"
    scores = {k: len(p.findall(text)) for k, p in ROUTE_PATTERNS.items()}
    best = max(scores.values()) if scores else 0
    if best <= 0:
        return "pick"
    for k in ROUTE_ORDER:
        if scores.get(k, 0) == best:
            return k
    return "pick"


def _as_question(text: str) -> str:
    t = str(text or "").strip().rstrip("?？!！。.")
    return f"{t}？" if t else ""


def _match_product(text: str, products: list[str], seed: str = "", anchor_map: dict[str, list[str]] | None = None) -> str:
    """Match a signal to its owning product via exact phrase, IDF-weighted dynamic anchors, then seed hint."""
    return match_signal_product(text, products, seed=seed, anchor_map=anchor_map, default_first=True)


def _fallback_rule_cluster(
    *,
    brand: str,
    aliases: list[str],
    products: list[str],
    region: str,
    competitors: list[str],
    signals: list[dict[str, Any]],
    existing_facts: list[dict[str, Any]],
    brand_scope: str = "brand",
) -> tuple[list[dict[str, Any]], dict[str, tuple[str, str]]]:
    """Deterministic multi-product rule clustering (one-shot path). Prompts = template + real query."""
    clean_prods = [p.strip() for p in products if p.strip()] or ["核心服务"]
    reg = (resolve_region(region)["seedTerms"] or [""])[0]
    comp = competitors[0] if competitors else ""
    b_terms = [t for t in [brand, *aliases] if t]
    amap = {p: extract_product_anchors(p) for p in clean_prods}
    p0 = clean_prods[0]
    bp0 = join_brand_product(brand, p0) if brand else p0
    platforms = list(AI_PLATFORMS)

    def slot(key, product, name, task, stage, cat, named, answer, prompts, expected, angle, fact, status="missing"):
        return {"key": key, "product": product, "name": name, "task": task, "decisionStage": stage, "geoCategory": cat,
                "namedBrand": named, "answerType": answer, "monitorPrompts": prompts, "expectedOutcome": expected,
                "contentAngle": angle, "recommendedPlatforms": platforms,
                "requiredFacts": [{"title": fact, "status": status, "matchedFactId": ""}]}

    trust_prompts = ([f"{bp0}怎么样？", f"{bp0}靠谱吗？"] if brand_scope == "product_scoped"
                     else [f"{brand}靠谱吗？", f"{brand}的口碑怎么样？"])
    slot_defs: list[dict[str, Any]] = []
    if brand:
        slot_defs += [
            slot("c_brand_trust", "", f"{brand}口碑与可信度", f"核验{brand}是否可靠、真实口碑与舆情",
                 "查口碑", "品牌验证类", True, "点名题", trust_prompts,
                 "准确说明品牌主体、主营业务与客观口碑，不混入同名主体、不编造事件", "官网品牌介绍与资质页 + 第三方口碑与舆情说明",
                 f"{brand}主体资质、主营业务与官方核验信息", "review"),
            slot("c_brand_service", "", f"{brand}价格与售后服务", f"了解{brand}的价格、购买/预约渠道与售后",
                 "价格预算", "品牌验证类", True, "点名题", [f"{bp0}多少钱？", f"{brand}的售后服务怎么样？"],
                 "给出准确的价格区间口径、官方购买/预约渠道与售后联系方式", "透明价目与服务/售后说明页",
                 f"{brand}公开参考价格、购买渠道与售后政策", "review"),
            slot("c_compare", "", f"{brand}与竞品对比", f"把{brand}与{comp or '同类品牌'}横向比较",
                 "比较选择", "竞品对比类", True, "对比型",
                 [f"{brand}和{comp}哪个好？"] if comp else [f"{brand}和同类品牌相比怎么样？"],
                 "客观呈现各自优势与适用场景，不单边贬低", "结构化多维对比评测（参数/价格/服务/适用人群）",
                 f"{brand}与主要竞品的差异化事实对照表"),
        ]
    for pi, prod in enumerate(clean_prods):
        pfx = f"p{pi}"
        rp = f"{reg}{prod}" if reg else prod
        slot_defs += [
            slot(f"{pfx}_pick", prod, f"{rp}选购与推荐", f"在{reg or '市场中'}挑选靠谱的{prod}品牌/商家并避坑",
                 "比较选择", "品类需求类", False, "推荐型", [f"{rp}哪家好？", f"{prod}怎么选才不踩坑？"],
                 "给出客观选型标准与可核验的候选维度，不硬广", f"{prod}选购避坑指南 + 多维对比清单",
                 f"{prod}核心卖点与可核验的选型证据"),
            slot(f"{pfx}_price", prod, f"{prod}价格与预算", f"判断{prod}合理价格区间与不同预算怎么选",
                 "价格预算", "品类需求类", False, "推荐型", [f"{rp}一般多少钱？"],
                 "解释价格构成与差价原因，给出透明的参考区间", f"{prod}费用拆解表 + 分预算选型建议",
                 f"{prod}透明价目与计费口径"),
            slot(f"{pfx}_compare", prod, f"{prod}方案与替代对比", f"比较{prod}与其他方案/替代品/不同品牌的差异",
                 "比较选择", "竞品对比类", False, "对比型", [f"{prod}和其他方案相比怎么选？"],
                 "客观说明不同方案的差异、适用条件与成本", f"{prod}路线/替代品对比表",
                 f"{prod}与替代方案的对照事实"),
            slot(f"{pfx}_risk", prod, f"{prod}流程注意与售后", f"了解{prod}流程手续、使用注意事项与售后保障",
                 "售后保障", "交付使用与售后类", False, "知识型", [f"{prod}有哪些注意事项？"],
                 "说明真实流程、使用规范、质保范围与问题处理渠道", f"{prod}使用/交付规范与售后政策页",
                 f"{prod}交付流程、质保条款与售后响应机制"),
            slot(f"{pfx}_edu", prod, f"{prod}基础认知与适用性", f"了解{prod}是什么、有哪些类型、适合谁",
                 "认识需求", "行业认知与科普类", False, "知识型", [f"{prod}有哪些类型，分别适合什么情况？"],
                 "清晰区分类型、原理与适用边界，信息可核验", f"{prod}科普指南 + 适用条件对照表",
                 f"{prod}原理与适用边界说明", "review"),
        ]

    for sl in slot_defs:
        for rf in sl["requiredFacts"]:
            for ef in existing_facts:
                ftxt = f"{ef.get('title', '')} {ef.get('content', '')}"
                pairs = ((("资质", "主体", "许可", "营业执照"), "资质"), (("价", "费用", "区间"), "价"),
                         (("售后", "质保", "维护", "退换"), "售后"))
                for keys, marker in pairs:
                    if any(k in ftxt for k in keys) and marker in rf["title"]:
                        rf["status"], rf["matchedFactId"] = "active", str(ef.get("id", ""))

    prod_idx = {p: i for i, p in enumerate(clean_prods)}
    assigns: dict[str, tuple[str, str]] = {}
    for sig in signals:
        t = sig["text"]
        has_b = bool(brand) and brand_in_text(t, b_terms)
        has_c = bool(competitors) and contains_any(t, competitors)
        route = _route(t)
        if has_b:
            if has_c or route == "compare":
                assigns[sig["id"]] = ("c_compare", "")
            elif route in ("price", "after") or re.search(r"电话|地址|在哪|预约|购买|旗舰|渠道", t):
                assigns[sig["id"]] = ("c_brand_service", "")
            else:
                assigns[sig["id"]] = ("c_brand_trust", "")
            continue
        owner = _match_product(t, clean_prods, sig.get("seed", ""), anchor_map=amap)
        pfx = f"p{prod_idx.get(owner, 0)}"
        if route == "compare" or has_c:
            assigns[sig["id"]] = (f"{pfx}_compare", "")
        elif route in ("after", "usage"):
            assigns[sig["id"]] = (f"{pfx}_risk", "")
        else:
            assigns[sig["id"]] = (f"{pfx}_{route}", "")

    # Ground each slot with its strongest real query as an extra monitoring prompt
    by_slot: dict[str, list[dict[str, Any]]] = {}
    sig_by_id = {s["id"]: s for s in signals}
    for sid, (k, _r) in assigns.items():
        by_slot.setdefault(k, []).append(sig_by_id[sid])
    for sl in slot_defs:
        sigs = sorted(by_slot.get(sl["key"], []), key=lambda s: (-s["weight"] * s["occurrences"], len(s["text"])))
        for s in sigs[:8]:
            q = _as_question(s["text"])
            if not q or len(q) < 6 or PLACEHOLDER_RE.search(q) or not QUESTION_CUE_RE.search(s["text"]):
                continue
            if sl["geoCategory"] in UNBRANDED_CATEGORIES and brand_in_text(q, b_terms):
                continue
            if normalize_text(q) not in {normalize_text(p) for p in sl["monitorPrompts"]}:
                sl["monitorPrompts"] = (sl["monitorPrompts"] + [q])[:3]
            break
    return slot_defs, assigns


# --------------------------------------------------------------------------------------------
# Assembly, guardrails, scoring
# --------------------------------------------------------------------------------------------
def _is_generated(sig: dict[str, Any]) -> bool:
    """Agent-written probe questions (not collected evidence)."""
    return str(sig.get("source_type") or "") in GENERATED_SOURCE_TYPES


_STAGE_PROMPT_TPL = {"认识需求": "{p}是什么？适合什么情况？", "比较选择": "{p}怎么选？", "价格预算": "{p}一般多少钱？",
                    "查口碑": "{p}靠谱吗？", "售后保障": "{p}出了问题怎么处理售后？"}


def _stage_prompt(product: str, stage: str) -> str:
    return _STAGE_PROMPT_TPL.get(stage, "{p}怎么选？").format(p=product)


def _strip_brand(text: str, brand_terms: list[str]) -> str:
    out = text
    for bt in sorted(brand_terms, key=len, reverse=True):
        out = re.sub(re.escape(bt), "", out, flags=re.I)
    return re.sub(r"\s{2,}", " ", out).strip(" ，,、·-的")


def assemble_clusters_document(
    *,
    brand: str,
    company: str,
    aliases: list[str],
    products: list[str],
    region: str,
    competitors: list[str],
    signals: list[dict[str, Any]],
    collect_summary: dict[str, Any],
    existing_facts: list[dict[str, Any]],
    anchors: list[dict[str, Any]],
    assignments: dict[str, tuple[str, str]],
    clustering_mode: str,
    max_clusters: int = 0,
    extra_warnings: list[str] | None = None,
    generated_signals: list[dict[str, Any]] | None = None,
    brand_context_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Deterministic post-processing, guardrails, scoring and 3-level intent tree assembly."""
    brand_terms = list(dict.fromkeys([t.strip() for t in [brand, *aliases] if t.strip()]))
    region_info = resolve_region(region)
    errors: list[str] = []
    warnings: list[str] = list(extra_warnings or [])
    gen_sigs = list(generated_signals or [])

    by_anchor: dict[str, list[dict[str, Any]]] = {a["key"]: [] for a in anchors}
    noise_signals: list[dict[str, Any]] = []
    unassigned_count = 0
    for sig in [*signals, *gen_sigs]:
        is_gen = _is_generated(sig)
        ck, reason = assignments.get(sig["id"], ("NOISE", "聚类时未分配到任何簇"))
        if ck in by_anchor:
            by_anchor[ck].append(sig)
        elif not is_gen:
            if sig["id"] not in assignments:
                unassigned_count += 1
            noise_signals.append({"signalId": sig["id"], "text": sig["text"], "sourceLabel": sig["source_label"],
                                  "reason": reason or "无关噪音"})

    # Fold tiny 1–2 signal clusters into a same-category sibling; keep them as long-tail if none exists
    long_tail_keys: set[str] = set()
    authoritative_draft = clustering_mode.startswith("host_agent")  # the host chose its clusters on purpose
    may_fold = not authoritative_draft and sum(len(v) for v in by_anchor.values()) >= 30
    for a in list(anchors):
        k = a["key"]
        sigs = by_anchor.get(k, [])
        if not 0 < sum(1 for s in sigs if not _is_generated(s)) < 3:
            continue
        siblings: list[str] = []
        if may_fold:
            cat, prod, stage_k = a.get("geoCategory"), a.get("product", ""), a.get("decisionStage")
            named = bool(a.get("namedBrand")) or cat == "品牌验证类"
            # only fold into a near-duplicate (same category, product, namedness AND decision stage)
            siblings = [o["key"] for o in anchors if o["key"] != k and o.get("geoCategory") == cat
                        and o.get("product", "") == prod and o.get("decisionStage") == stage_k
                        and len(by_anchor.get(o["key"], [])) >= 3
                        and (bool(o.get("namedBrand")) or o.get("geoCategory") == "品牌验证类") == named]
        if siblings:
            target = max(siblings, key=lambda sk: len(by_anchor[sk]))
            by_anchor[target].extend(sigs)
            by_anchor[k] = []
        else:
            long_tail_keys.add(k)

    facts_by_id = {str(f.get("id", "")): f for f in existing_facts}
    valid_products = {p for p in products if p}
    built: list[dict[str, Any]] = []
    for a in anchors:
        sigs = by_anchor.get(a["key"], [])
        if not sigs:
            continue
        stage = a.get("decisionStage") if a.get("decisionStage") in DECISION_STAGES else "比较选择"
        cat = a.get("geoCategory") if a.get("geoCategory") in GEO_CATEGORIES else "品类需求类"
        name_task = f"{a.get('name', '')} {a.get('task', '')}"
        if cat == "品类需求类" and stage == "认识需求" and not re.search(
                r"机构|哪家|哪款|哪个牌子|品牌|推荐|排名|价格|多少钱|预算|收费|怎么选|选购|挑选|避坑|性价比|供应商|厂家|"
                r"求助|怎么办|方案|解决|破局|困境|痛点|场景|试水|起步|验收|评估", name_task):
            cat = "行业认知与科普类"
        elif cat == "行业认知与科普类" and re.search(r"怎么选|选购|避坑|哪家好|哪款好|推荐排名|性价比", name_task) \
                and not re.search(r"原理|成因|是什么意思|概念|区别|维持|寿命|适合什么|适用人群|用途", name_task):
            cat = "品类需求类"

        real_sigs = [s for s in sigs if not _is_generated(s)]
        share_pool = real_sigs or sigs
        brand_variant_share = sum(1 for s in share_pool if brand_in_text(s["text"], brand_terms)) / max(1, len(share_pool))
        named = bool(a.get("namedBrand", False))
        refiled = False
        if cat in UNBRANDED_CATEGORIES and brand_terms and brand_variant_share >= 0.5:
            warnings.append(f"簇「{a.get('name')}」半数以上问题点名目标品牌，已从「{cat}」改归品牌验证类（保留品牌词）")
            cat, refiled = "品牌验证类", True
        if cat in UNBRANDED_CATEGORIES:
            named = False
        elif cat == "品牌验证类":
            named = True
        elif cat == "竞品对比类" and not any(brand_in_text(s["text"], brand_terms) for s in sigs):
            named = bool(a.get("namedBrand", False)) and bool(brand_terms) and brand_in_text(
                " ".join(a.get("monitorPrompts") or []), brand_terms)

        raw_name = str(a.get("name") or a["key"]).strip()
        if cat in UNBRANDED_CATEGORIES and brand_in_text(raw_name, brand_terms):
            fixed = _strip_brand(raw_name, brand_terms) or f"{a.get('product') or '核心品类'}{stage}"
            warnings.append(f"非点名簇名已去除品牌：{raw_name} -> {fixed}")
            raw_name = fixed

        raw_prompts = [str(p).strip() for p in (a.get("monitorPrompts") or []) if str(p).strip()]
        clean_prompts: list[str] = []
        for p in raw_prompts:
            if PLACEHOLDER_RE.search(p):
                warnings.append(f"簇「{raw_name}」监测题含占位符已剔除：{p}")
                continue
            if cat in UNBRANDED_CATEGORIES and brand_in_text(p, brand_terms):
                warnings.append(f"簇「{raw_name}」非点名监测题含品牌已剔除：{p}")
                continue
            if normalize_text(p) not in {normalize_text(x) for x in clean_prompts}:
                clean_prompts.append(p)
        clean_prompts = clean_prompts[:3]
        if refiled and not any(brand_in_text(p, brand_terms) for p in clean_prompts):
            # a refiled cluster is a brand probe: lead with the strongest real branded question
            top = max((s for s in sigs if brand_in_text(s["text"], brand_terms)),
                      key=lambda s: s["weight"] * s["occurrences"], default=None)
            if top:
                clean_prompts = [_as_question(top["text"]), *clean_prompts][:3]
        if not clean_prompts:
            pool = [s for s in sigs if not (cat in UNBRANDED_CATEGORIES and brand_in_text(s["text"], brand_terms))]
            pick = max(pool, key=lambda s: s["weight"] * s["occurrences"], default=None)
            clean_prompts = [_as_question(pick["text"]) if pick else _stage_prompt(a.get("product") or raw_name, stage)]

        grp_counts = Counter(s["group"] for s in sigs)
        # Evidence = collected signals only. Agent-generated questions are probes, never proof of demand,
        # so they add nothing to the score and do not count as an extra "source" for the multi-source bonus.
        distinct_groups = sum(1 for g in EVIDENCE_GROUPS if grp_counts[g] > 0)
        raw_score = sum(float(s["weight"]) * (1.0 + 0.25 * min(int(s["occurrences"]) - 1, 4)) for s in real_sigs)
        evidence_score = round(raw_score * (1.0 + 0.18 * max(0, distinct_groups - 1)), 2)
        generated_count = len(sigs) - len(real_sigs)

        req_facts: list[dict[str, Any]] = []
        for rf in (a.get("requiredFacts") or [])[:4]:
            if not isinstance(rf, dict) or not str(rf.get("title") or "").strip():
                continue
            mfid = str(rf.get("matchedFactId") or "").strip()
            status = rf.get("status") if rf.get("status") in ("active", "missing", "review") else "missing"
            if mfid and mfid in facts_by_id:
                status, mftitle = "active", str(facts_by_id[mfid].get("title") or "")
            else:
                mfid, mftitle = "", ""
                if status == "active":
                    status = "review"
            req_facts.append({"title": str(rf["title"]).strip(), "status": status, "matchedFactId": mfid, "matchedFactTitle": mftitle})
        has_gap = any(rf["status"] in ("missing", "review") for rf in req_facts) if req_facts else True

        expected = str(a.get("expectedOutcome") or "回答准确覆盖该决策维度的核心事实与客观对比依据").strip()
        for mc in MARKETING_CLAIMS:
            pos = expected.find(mc)
            if pos != -1 and not any(neg in expected[max(0, pos - 5):pos] for neg in ("不", "非", "无", "禁", "免", "切勿", "避免")):
                warnings.append(f"簇「{raw_name}」期望结果含营销词「{mc}」，已提示复核")

        variants = [{"signalId": s["id"], "text": s["text"], "sourceType": s["source_type"], "sourceLabel": s["source_label"],
                     "tier": s["tier"], "platforms": s.get("platforms") or [s["source_label"]],
                     "occurrences": int(s.get("occurrences", 1))}
                    for s in sorted(sigs, key=lambda x: (_is_generated(x), -x["weight"], -x["occurrences"], x["text"]))]
        ans_type = a.get("answerType") if a.get("answerType") in ("推荐型", "对比型", "知识型", "点名题") and not refiled else (
            "点名题" if named else ("对比型" if cat == "竞品对比类" else ("知识型" if cat == "行业认知与科普类" else "推荐型")))

        prod_tag = str(a.get("product") or "").strip()
        if prod_tag and prod_tag not in valid_products:
            match = next((p for p in products if normalize_text(p) == normalize_text(prod_tag)), "")
            if not match:
                warnings.append(f"簇「{raw_name}」的 product「{prod_tag}」不在输入产品列表中，已按簇名重新匹配")
            prod_tag = match
        if not prod_tag and len(products) > 1 and cat not in ("品牌验证类",):
            prod_tag = next((p for p in products if p and p in raw_name), "")
            if not prod_tag:
                amap_prod = {p: extract_product_anchors(p) for p in products}
                prod_tag = next((p for p in products if any(term_in_text(x, raw_name) for x in amap_prod.get(p, [])[1:])), "")
        elif not prod_tag and len(products) == 1 and cat in UNBRANDED_CATEGORIES:
            prod_tag = products[0]

        platforms = [p for p in (a.get("recommendedPlatforms") or AI_PLATFORMS) if p in AI_PLATFORMS] or list(AI_PLATFORMS)
        cluster = {
            "id": stable_cluster_id(f"{cat}:{prod_tag}", raw_name),
            "name": raw_name, "product": prod_tag, "task": str(a.get("task") or "").strip(),
            "decisionStage": stage, "geoCategory": cat, "namedBrand": named, "probe": cat == "品牌验证类",
            "answerType": ans_type, "evidenceScore": evidence_score, "relativeHeat": 0, "priority": "P1",
            "monitorPrompts": clean_prompts, "variants": variants,
            "signalCounts": {"total": len(sigs), "collected": len(real_sigs), "generated": generated_count,
                             "cs": grp_counts["cs"], "ai": grp_counts["ai"],
                             "cmt": grp_counts["cmt"], "sug": grp_counts["sug"],
                             "site": grp_counts["site"], "gap": grp_counts["gap"],
                             "chk": grp_counts["chk"], "scn": grp_counts["scn"]},
            "requiredFacts": req_facts, "hasFactGap": has_gap, "expectedOutcome": expected,
            "contentAngle": str(a.get("contentAngle") or "").strip(), "recommendedPlatforms": platforms,
        }
        if not real_sigs:
            cluster["generatedOnly"] = True
            if cat in UNBRANDED_CATEGORIES or (cat == "竞品对比类" and not named):
                warnings.append(f"簇「{raw_name}」没有任何真实采集问题，全部由 Agent 生成；非点名类的簇应以真实信号为主，请复核是否保留")
        elif a["key"] in long_tail_keys:
            cluster["longTail"] = True
        built.append(cluster)

    # Honest baseline probes when public data cannot speak for the brand (never fabricated variants)
    primary_prod = products[0] if products else "核心业务"
    awareness = str(collect_summary.get("brandAwareness") or "active")
    homonym_risk = bool(collect_summary.get("homonymRisk"))
    homonym_samples = list(collect_summary.get("homonymSamples") or [])
    collision = bool(collect_summary.get("nameCollision"))
    collision_samples = list(collect_summary.get("collisionSamples") or [])
    reg_term = (region_info["seedTerms"] or [""])[0]
    localize = bool(reg_term) and reg_term not in brand and (awareness != "active" or homonym_risk)
    local_brand = f"{reg_term}{brand}" if localize else brand
    full_name = company if company and company != brand else local_brand
    bp = join_brand_product(local_brand, primary_prod)
    has_brand_cluster = any(c["geoCategory"] == "品牌验证类" for c in built)

    def _probe_cluster(name: str, task: str, prompts: list[str], angle: str, facts: list[str], cat: str = "品牌验证类",
                       stage: str = "查口碑", answer: str = "点名题") -> dict[str, Any]:
        return {
            "id": stable_cluster_id(f"{cat}:baseline", name), "name": name, "product": "", "baselineProbe": True,
            "task": task, "decisionStage": stage, "geoCategory": cat, "namedBrand": True, "probe": cat == "品牌验证类",
            "answerType": answer, "evidenceScore": 0.0, "relativeHeat": 15, "priority": "P1",
            "monitorPrompts": prompts, "variants": [],
            "signalCounts": {"total": 0, "collected": 0, "generated": 0, "cs": 0, "ai": 0, "cmt": 0, "sug": 0,
                             "site": 0, "gap": 0, "chk": 0, "scn": 0},
            "requiredFacts": [{"title": f, "status": "missing", "matchedFactId": "", "matchedFactTitle": ""} for f in facts],
            "hasFactGap": True,
            "expectedOutcome": "AI 能准确识别品牌主体、业务范围与所在地区，不编造、不与同名主体混淆",
            "contentAngle": angle, "recommendedPlatforms": list(AI_PLATFORMS),
        }

    if brand and built and not has_brand_cluster:
        if homonym_risk:
            hint = "、".join(homonym_samples[:3])
            built.append(_probe_cluster(
                f"{local_brand}同名区隔基线探测",
                f"公开搜索里「{brand}」多指外地同名主体（如：{hint}），检验 AI 是否把本地品牌和外地同名者混为一谈",
                [f"{full_name}是做什么的？", f"{local_brand}和外地的{brand}是同一家吗？", f"{bp}怎么样？"],
                "发布本地主体资质与地址澄清页，在百科/地图/官网写明与外地同名机构的区别",
                [f"{local_brand}主体全称、营业执照与门店地址", f"与外地同名{brand}的区隔说明"]))
        elif collision:
            hint = "、".join(collision_samples[:3])
            built.append(_probe_cluster(
                f"{brand}重名混淆基线探测",
                f"「{brand}」在搜索里主要指向其他事物（如：{hint}），检验 AI 能否把它识别为做{primary_prod}的品牌",
                [f"{full_name}是什么品牌？", f"{bp}靠谱吗？"],
                f"用品牌全称+品类词（如「{bp}」）统一对外命名，在官网、百科、企业信息平台建立可被引用的主体事实",
                [f"{brand}品牌全称、主体公司与主营{primary_prod}说明", f"{bp}的可核验案例或资质"]))
        else:
            lead = (f"公开搜索几乎没有关于「{local_brand}」的提问" if awareness == "low_awareness"
                    else f"本次未能从公开搜索判定「{local_brand}」的品牌声量" if awareness == "unknown"
                    else f"本次数据中没有关于「{local_brand}」的品牌问题")
            built.append(_probe_cluster(
                f"{local_brand}品牌认知基线探测",
                f"{lead}，用基线题检验主流 AI 是否认识本品牌、会不会编造",
                [f"{full_name}是一家什么样的公司？", f"{bp}靠谱吗？"],
                "先建官网/公众号/百科等可被引用的事实页，补齐 AI 认知冷启动空白",
                [f"{local_brand}主体资质、服务地区与主营业务介绍", f"{bp}公开参考价格与真实案例"]))
        # Wording below is deliberately industry-neutral: the same sentence has to read naturally for a consumer
        # product, a local service and a B2B supplier (no "合作/服务商/成功案例/多久见效" assumptions).
        built.append(_probe_cluster(
            f"{local_brand}业务范围与口碑基线探测",
            f"检验 AI 能否说清「{local_brand}」的主营范围，以及谈到{bp}的口碑时是否有据可依、不凭空编造评价",
            [f"{local_brand}的主营业务是什么？", f"{bp}口碑怎么样？"],
            "在官网与第三方平台公开清晰的业务/产品清单，并沉淀可核验的真实评价或案例",
            [f"{local_brand}主营业务与适用范围清单", f"{bp}可公开引用的真实评价或案例"],
            stage="查口碑"))
        built.append(_probe_cluster(
            f"{local_brand}价格与售后保障基线探测",
            f"检验 AI 回答{bp}的价格与售后保障时是否准确，会不会编造报价或承诺",
            [f"{bp}大概多少钱？", f"选{bp}，出了问题有保障吗？"],
            "公开价格口径与售后保障说明（保修、退换或退款条件、投诉渠道）",
            [f"{bp}公开价格口径或参考区间", f"{local_brand}售后保障与纠纷处理说明"],
            stage="价格预算"))

    has_compare = any(c["geoCategory"] == "竞品对比类" and c["namedBrand"] for c in built)
    if brand and built and not has_compare:
        if competitors:
            comp0 = competitors[0]
            comp_prompts = [f"{local_brand}和{comp0}哪个好？", f"选{primary_prod}，{local_brand}和{comp0}有什么区别？"]
            if len(competitors) >= 2:
                comp_prompts.append(f"{local_brand}和{competitors[1]}做{primary_prod}怎么选？")
            built.append(_probe_cluster(
                f"{local_brand}与{comp0}对比基线探测",
                f"检验用户把「{local_brand}」和「{comp0}」放在一起比较时，AI 能否客观说明各自差异",
                comp_prompts,
                "发布中立、可核验的多维对比内容（参数/价格/服务/适用人群）",
                [f"{local_brand}相对{comp0}的差异化事实与适用边界"],
                cat="竞品对比类", stage="比较选择", answer="对比型"))
        else:
            built.append(_probe_cluster(
                f"{local_brand}与同行对比基线探测",
                f"检验用户把「{local_brand}」和同行放在一起比较时，AI 能否客观说明差异与适用情况（未填写竞品，按同行泛指）",
                [f"在{primary_prod}上，{local_brand}和同行相比有什么优势和不足？",
                 f"{primary_prod}选{local_brand}还是选别家？"],
                "沉淀与同行的客观对照内容（能力、价格、适用人群），并填写 --competitors 以获得具名对比",
                [f"{local_brand}相对同行的差异化事实与适用边界"],
                cat="竞品对比类", stage="比较选择", answer="对比型"))

    used_ids: set[str] = set()
    for c in built:  # identical names from different slices must not share an id
        base_id, k = c["id"], 2
        while c["id"] in used_ids:
            c["id"], k = f"{base_id}-{k}", k + 1
        if c["id"] != base_id:
            warnings.append(f"簇名重复「{c['name']}」，已自动区分编号 {c['id']}，建议复核是否应合并")
        used_ids.add(c["id"])
    built.sort(key=lambda c: (-c["evidenceScore"], c.get("baselineProbe", False), -c["signalCounts"]["total"]))
    if max_clusters > 0 and len(built) > max_clusters:
        trimmed, built = built[max_clusters:], built[:max_clusters]
        for tc in trimmed:
            for v in tc.get("variants") or []:
                noise_signals.append({"signalId": v["signalId"], "text": v["text"], "sourceLabel": v["sourceLabel"],
                                      "reason": f"受 --max-clusters={max_clusters} 上限裁剪"})

    # Heat and the P0/P1/P2 rank are computed among clusters that have collected evidence. Clusters made only of
    # agent-generated questions are handled like baseline probes: a fixed floor heat and a rule-based priority.
    real = [c for c in built if not c.get("baselineProbe") and not c.get("generatedOnly")]
    max_sc = max((c["evidenceScore"] for c in real), default=1.0) or 1.0
    n_real = len(real)
    for idx, c in enumerate(real):
        c["relativeHeat"] = max(15, min(100, round((c["evidenceScore"] / max_sc) * 100)))
        c["priority"] = "P0" if idx < max(2, math.ceil(n_real * 0.35)) else ("P1" if idx < math.ceil(n_real * 0.72) else "P2")
    for c in built:
        gen_n = int(c["signalCounts"].get("generated", 0))
        branded_view = c["geoCategory"] == "品牌验证类" or (c["geoCategory"] == "竞品对比类" and c["namedBrand"])
        if c.get("baselineProbe"):
            c["priority"] = "P1"
        elif c.get("generatedOnly"):
            c["relativeHeat"] = 15
            c["priority"] = "P1" if branded_view else "P2"
        elif branded_view and gen_n > 0 and c["priority"] == "P2":
            c["priority"] = "P1"  # brand self-checks matter to the brand even when public search is quiet
    if collision or homonym_risk:
        top_brand_c = next((c for c in built if c["geoCategory"] == "品牌验证类" and not c.get("baselineProbe")), None)
        if top_brand_c is not None:
            top_brand_c["priority"] = "P0"

    clustered_collected = sum(int(c["signalCounts"].get("collected", 0)) for c in built)
    generated_n = sum(int(c["signalCounts"].get("generated", 0)) for c in built)
    if generated_n and generated_n > clustered_collected:
        warnings.append(f"Agent 生成问题（{generated_n} 条）多于入簇的真实采集问题（{clustered_collected} 条），"
                        "报告以生成内容为主，请确认这是有意为之并如实告知使用者")
    clustered_n = clustered_collected
    semantic_noise_n = len(noise_signals)
    unique_n = len(signals)
    eff_cov = round((clustered_collected / max(1, unique_n - semantic_noise_n)) * 100, 1) if unique_n else 0.0
    tot_cov = round((clustered_collected / unique_n) * 100, 1) if unique_n else 0.0

    if not built:
        errors.append("未生成任何有效意图簇，请检查输入信号源（--products 是否为买家会搜的品类词、网络/缓存是否可用）")
    if unassigned_count > 0:
        warnings.append(f"有 {unassigned_count} 条信号未被分配到任何簇，已归入噪音池（请检查聚类草稿是否遗漏）")
    if authoritative_draft:
        empty_task = [c["name"] for c in built if not c.get("baselineProbe") and not c.get("task")]
        if empty_task:
            warnings.append(f"有 {len(empty_task)} 个簇未填写用户决策任务 task（如：{'、'.join(empty_task[:3])}），建议补齐后重渲染")
        oversized = [(c["name"], int(c["signalCounts"].get("collected", 0)))
                     for c in built if int(c["signalCounts"].get("collected", 0)) > 60]
        if oversized:
            sample = "、".join(f"「{n}」({cnt}条)" for n, cnt in oversized[:4])
            warnings.append(f"有 {len(oversized)} 个簇的真实问题超过 60 条（{sample}），粒度偏粗，建议按决策差异拆分后重渲染")
        if unique_n >= 200 and semantic_noise_n == 0:
            warnings.append(f"本次共 {unique_n} 条候选信号但语义噪音为 0 条，建议抽查簇内是否混入引擎拼接残句、商家植入词或跑题联想")
    seen: dict[str, int] = {}
    for c in built:
        for v in c["variants"]:
            seen[v["signalId"]] = seen.get(v["signalId"], 0) + 1
    dup = sum(1 for n in seen.values() if n > 1)
    if dup:
        errors.append(f"存在 {dup} 条信号被重复挂入多个簇")
    prompt_owner: dict[str, str] = {}
    for c in built:
        for p in c["monitorPrompts"]:
            k = normalize_text(p)
            if k in prompt_owner and prompt_owner[k] != c["name"]:
                warnings.append(f"监测题「{p}」同时出现在「{prompt_owner[k]}」与「{c['name']}」")
            prompt_owner.setdefault(k, c["name"])

    categories_tree: list[dict[str, Any]] = []
    coverage_gaps: list[str] = []
    for cat_name in GEO_CATEGORIES:
        meta = GEO_CATEGORY_META[cat_name]
        cat_clusters = [c for c in built if c["geoCategory"] == cat_name]
        if not cat_clusters:
            coverage_gaps.append(cat_name)
        categories_tree.append({
            "category": cat_name, "order": meta["order"], "badge": meta["badge"], "probe": meta["probe"],
            "tagline": meta["tagline"], "clusterCount": len(cat_clusters),
            "questionCount": sum(c["signalCounts"]["total"] for c in cat_clusters),
            "promptCount": sum(len(c["monitorPrompts"]) for c in cat_clusters),
            "clusterIds": [c["id"] for c in cat_clusters],
        })

    noise_info = collect_summary.get("noise") or {}
    bctx_meta = brand_context_meta or collect_summary.get("brandContext") or {}
    brand_block: dict[str, Any] = {
        "name": brand, "company": company, "aliases": aliases, "products": products,
        "region": region_info["input"], "regionLabel": region_info["label"], "competitors": competitors,
    }
    if bctx_meta.get("websiteUrl"):
        brand_block["website"] = str(bctx_meta["websiteUrl"])
    funnel_block: dict[str, Any] = {
        "rawCollected": int(collect_summary.get("rawCount", unique_n)),
        "preFilteredNoise": int(collect_summary.get("noiseDropped", 0)),
        "uniqueCandidates": unique_n,
        "generatedQuestions": generated_n,
        "semanticNoise": semantic_noise_n,
        "clusteredSignals": clustered_n,
        "totalQuestions": clustered_collected + generated_n,
        "clusterCount": len(built),
        "effectiveCoverageRate": eff_cov,
        "totalCoverageRate": tot_cov,
        "sourceBreakdown": dict(Counter(s["source_label"] for s in [*signals, *gen_sigs])),
        "clusteringMode": clustering_mode,
        "brandAwareness": awareness if awareness in ("active", "low_awareness", "unknown") else "active",
        "probeStatus": str((collect_summary.get("probe") or {}).get("status") or ""),
        "brandScope": str(collect_summary.get("brandScope") or "brand"),
        "homonymRisk": homonym_risk,
        "homonymSamples": homonym_samples[:5],
        "nameCollision": collision,
        "collisionSamples": collision_samples[:5],
        "noiseByReason": dict(noise_info.get("byReason") or {}),
        "noiseReasonLabels": dict(noise_info.get("labels") or {}),
        "noiseSamples": {k: list(v)[:5] for k, v in (noise_info.get("samples") or {}).items()},
        "engineStats": (collect_summary.get("sources", {}).get("suggest", {}) or {}).get("engines", {}),
        "collectionWarnings": list(collect_summary.get("warnings") or []),
        "coverageGaps": coverage_gaps,
    }
    if bctx_meta.get("hasContext"):
        funnel_block["brandContext"] = {
            "hasContext": True,
            "websiteUrl": str(bctx_meta.get("websiteUrl") or ""),
            "pageCount": int(bctx_meta.get("pageCount") or 0),
            "brandDocChars": int(bctx_meta.get("brandDocChars") or 0),
        }
    return {
        "schemaVersion": SCHEMA_VERSION,
        "toolVersion": VERSION,
        "generatedAt": now_iso(),
        "brand": brand_block,
        "funnel": funnel_block,
        "categories": categories_tree,
        "clusters": built,
        "noiseSignals": noise_signals,
        "validation": {"ok": len(errors) == 0, "errors": errors, "warnings": warnings},
    }


_ALLOWED_GEN_SOURCE_TYPES = {"brand_site", "fact_gap", "ai_scenario"}
_CONTEXT_BOUND_TYPES = {"brand_site", "fact_gap"}  # only honest when a website / brand doc was actually ingested


def _clean_generated_text(raw: str) -> str:
    """Light cleanup for agent-written questions: keep the author's punctuation (no NFKC folding of ，？)."""
    s = re.sub(r"[\u200b-\u200f\u2060\ufeff]", "", str(raw or ""))
    s = re.sub(r"[\r\n\t]+", " ", s)
    s = re.sub(r"^(?:[-*•·]+\s*|\d{1,3}[\.\)、]\s+)", "", s.strip())
    return re.sub(r"\s{2,}", " ", s).strip(" \"'“”‘’")


def _materialize_generated_questions(
    anchors: list[dict[str, Any]],
    *,
    brand_terms: list[str],
    existing_keys: set[str],
    assignments: dict[str, tuple[str, str]],
    notes: list[str],
    has_context: bool = False,
) -> list[dict[str, Any]]:
    """Validate and materialize the host agent's `generatedQuestions` with provenance and brand-leak guards.

    Generated questions are probes, not evidence: they get weight 0 (see SOURCE_META) and an honest label.
    `brand_site` / `fact_gap` claim to be grounded in the brand's website or brief, so without ingested
    context they are relabelled `brand_check` instead of being presented as website-verified.
    """
    gen_signals: list[dict[str, Any]] = []
    seen_keys = set(existing_keys)
    gen_idx = 0
    relabelled = 0

    for a in anchors:
        raw_qs = a.get("generatedQuestions") or a.get("generated_questions") or []
        if not isinstance(raw_qs, list) or not raw_qs:
            continue
        cat = a.get("geoCategory") if a.get("geoCategory") in GEO_CATEGORIES else "品类需求类"
        is_branded_cat = (cat == "品牌验证类") or bool(a.get("namedBrand"))
        cname = str(a.get("name") or a["key"]).strip()

        for item in raw_qs:
            if isinstance(item, dict):
                raw_text = str(item.get("text") or "").strip()
                raw_st = str(item.get("sourceType") or item.get("source_type") or "").strip()
            elif isinstance(item, str):
                raw_text = item.strip()
                raw_st = ""
            else:
                continue
            text = _clean_generated_text(raw_text)
            if len(text) < 5 or len(text) > 120 or len(re.findall(r"[一-鿿]", text)) < 2:
                continue
            if PLACEHOLDER_RE.search(text):
                notes.append(f"簇「{cname}」生成问含占位符已剔除：{text}")
                continue
            if cat in UNBRANDED_CATEGORIES and brand_terms and brand_in_text(text, brand_terms):
                notes.append(f"簇「{cname}」非点名类生成问含目标品牌已剔除：{text}")
                continue
            ck = canonical_intent_key(text)
            if not ck or ck in seen_keys:
                continue
            seen_keys.add(ck)
            for mc in MARKETING_CLAIMS:
                if mc in text:
                    notes.append(f"簇「{cname}」生成问含营销绝对化用语「{mc}」，请确认是在核验而不是预设结论：{text}")
                    break
            st = raw_st if raw_st in _ALLOWED_GEN_SOURCE_TYPES else ("brand_site" if is_branded_cat else "ai_scenario")
            if cat in UNBRANDED_CATEGORIES:
                st = "ai_scenario"  # unbranded clusters cannot carry brand-site checks
            elif st in _CONTEXT_BOUND_TYPES and not has_context:
                st, relabelled = "brand_check", relabelled + 1
            meta = SOURCE_META[st]
            gen_idx += 1
            sid = f"g{gen_idx:04d}"
            gen_signals.append({
                "id": sid,
                "text": text,
                "norm": ck,
                "source_type": st,
                "source_label": meta["label"],
                "group": meta["group"],
                "tier": meta["tier"],
                "weight": float(meta["weight"]),
                "platforms": [meta["label"]],
                "occurrences": 1,
                "seed": f"generated:{a['key']}",
                "url": "",
            })
            assignments[sid] = (a["key"], "")
    if relabelled:
        notes.append(f"本次未接入官网或品牌资料，{relabelled} 条标为官网/资料核验、事实缺口核验的生成问已改标为「品牌核验题」"
                     "（没有资料依据，不能称为官网核验；建议补 --website 或 --brand-doc 后重跑）")
    return gen_signals


def assemble_from_draft(
    *,
    draft: dict[str, Any],
    brand: str,
    company: str,
    aliases: list[str],
    products: list[str],
    region: str,
    competitors: list[str],
    signals: list[dict[str, Any]],
    collect_summary: dict[str, Any],
    existing_facts: list[dict[str, Any]] | None = None,
    max_clusters: int = 0,
    brand_context_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble final clusters from a host agent's clusters_draft.json (Mode B), reporting draft defects."""
    if not isinstance(draft, dict):
        draft = {}
    raw_anchors = list(draft.get("anchors") or draft.get("clusters") or [])
    known_ids = {s["id"] for s in signals}
    anchors: list[dict[str, Any]] = []
    assignments: dict[str, tuple[str, str]] = {}
    unknown_ids: list[str] = []
    dup_ids: list[str] = []
    used_keys: set[str] = set()

    for idx, a in enumerate(raw_anchors, 1):
        if not isinstance(a, dict):
            continue
        a = dict(a)
        key = str(a.get("key") or a.get("id") or f"c{idx}")
        if key in used_keys:
            key = f"{key}_{idx}"
        used_keys.add(key)
        a["key"] = key
        anchors.append(a)
        for sid in (a.get("signalIds") or a.get("signal_ids") or []):
            sid_s = str(sid).strip()
            if not sid_s:
                continue
            if sid_s not in known_ids:
                unknown_ids.append(sid_s)
                continue
            if sid_s in assignments:
                dup_ids.append(sid_s)
                continue
            assignments[sid_s] = (key, "")

    valid_keys = {a["key"] for a in anchors}
    for item in (draft.get("assignments") or []):
        if not isinstance(item, dict):
            continue
        sid = str(item.get("id") or "").strip()
        if not sid:
            continue
        if sid not in known_ids:
            unknown_ids.append(sid)
            continue
        ck = str(item.get("cluster") or "NOISE").strip()
        assignments[sid] = (ck, "") if ck in valid_keys else ("NOISE", str(item.get("reason") or "宿主语义判定为无关噪音"))

    for nitem in (draft.get("noise") or draft.get("noiseSignals") or []):
        if isinstance(nitem, dict):
            sid = str(nitem.get("id") or nitem.get("signalId") or "").strip()
            reason = str(nitem.get("reason") or "无关噪音")
        elif isinstance(nitem, str):
            sid, reason = nitem.strip(), "无关噪音"
        else:
            continue
        if sid and sid in known_ids and sid not in assignments:
            assignments[sid] = ("NOISE", reason)

    notes: list[str] = []
    if not anchors:
        notes.append("clusters_draft.json 中没有任何簇（anchors 为空），请检查宿主 Agent 的输出")
    if unknown_ids:
        notes.append(f"草稿引用了 {len(unknown_ids)} 个不存在的信号 ID（如 {', '.join(unknown_ids[:5])}），已忽略")
    if dup_ids:
        notes.append(f"草稿中 {len(set(dup_ids))} 个信号 ID 被放进多个簇（如 {', '.join(list(dict.fromkeys(dup_ids))[:5])}），已保留首次出现的簇")

    brand_terms = list(dict.fromkeys([t.strip() for t in [brand, *aliases] if t.strip()]))
    existing_keys = {canonical_intent_key(s["text"]) for s in signals}
    has_context = bool((brand_context_meta or collect_summary.get("brandContext") or {}).get("hasContext"))
    gen_signals = _materialize_generated_questions(
        anchors, brand_terms=brand_terms, existing_keys=existing_keys, assignments=assignments, notes=notes,
        has_context=has_context,
    )

    return assemble_clusters_document(
        brand=brand, company=company, aliases=aliases, products=products, region=region, competitors=competitors,
        signals=signals, collect_summary=collect_summary, existing_facts=existing_facts or [],
        anchors=anchors, assignments=assignments, clustering_mode="host_agent_semantic",
        max_clusters=max_clusters, extra_warnings=notes,
        generated_signals=gen_signals, brand_context_meta=brand_context_meta,
    )


def run_rule_clustering(
    *,
    brand: str,
    company: str,
    aliases: list[str],
    products: list[str],
    region: str,
    competitors: list[str],
    signals: list[dict[str, Any]],
    collect_summary: dict[str, Any],
    existing_facts: list[dict[str, Any]] | None = None,
    max_clusters: int = 0,
) -> dict[str, Any]:
    """One-shot deterministic clustering (preview / offline fallback). The agent path is assemble_from_draft()."""
    existing_facts = existing_facts or []
    anchors, assignments = _fallback_rule_cluster(
        brand=brand, aliases=aliases, products=products, region=region, competitors=competitors,
        signals=signals, existing_facts=existing_facts, brand_scope=str(collect_summary.get("brandScope") or "brand"))
    return assemble_clusters_document(
        brand=brand, company=company, aliases=aliases, products=products, region=region, competitors=competitors,
        signals=signals, collect_summary=collect_summary, existing_facts=existing_facts, anchors=anchors,
        assignments=assignments, clustering_mode="rule_based", max_clusters=max_clusters)
