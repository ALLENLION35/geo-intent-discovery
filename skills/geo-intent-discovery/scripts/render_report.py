#!/usr/bin/env python3
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Required Notice: Copyright (c) 2026 星辰汇智能科技（南京）有限公司
"""Render clean 3-level GEO User Intent List deliverables (HTML + 12-col CSV + MD + TXT + JSON).

Level 1: 5 GEO Intent Categories
Level 2: Aggregated Intent Clusters (with representative monitoring prompts)
Level 3: Complete Question List under each cluster
"""
from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any

from common import GEO_CATEGORIES, GEO_CATEGORY_META

CN_NUM = ["一", "二", "三", "四", "五"]


def _categories_with_clusters(doc: dict[str, Any]) -> list[dict[str, Any]]:
    clusters = doc.get("clusters") or []
    grouped: list[dict[str, Any]] = []
    for idx, cat in enumerate(GEO_CATEGORIES):
        meta = GEO_CATEGORY_META[cat]
        cs = [c for c in clusters if c.get("geoCategory") == cat]
        cs.sort(key=lambda x: (-x.get("relativeHeat", 0), -x.get("signalCounts", {}).get("total", 0)))
        grouped.append({
            "index": idx + 1,
            "cn": CN_NUM[idx],
            "category": cat,
            "shortName": cat.replace("类", ""),
            "probe": meta["probe"],
            "clusters": cs,
            "clusterCount": len(cs),
            "questionCount": sum(c.get("signalCounts", {}).get("total", 0) for c in cs),
            "promptCount": sum(len(c.get("monitorPrompts") or []) for c in cs),
        })
    return grouped


def _md_cell(text: Any) -> str:
    return str(text if text is not None else "").replace("|", "／").replace("\n", " ").strip()


AWARENESS_LABEL = {"active": "有自然搜索声量", "low_awareness": "公开搜索几乎没有品牌词", "unknown": "未能探测（网络受限）"}


CLUSTER_MODE_LABEL = {"host_agent_semantic": "Agent 语义聚类", "rule_based": "规则聚类（一键预览）"}
RULE_MODE_NOTE = "本次为规则聚类：结果可复现，但不理解语义，簇的粒度与监测题措辞需复核；正式交付建议用 Agent 语义聚类。"


def _mode_label(mode: str) -> str:
    return CLUSTER_MODE_LABEL.get(mode, "规则聚类" if str(mode).startswith("rule") else str(mode or ""))


def _context_note(f: dict[str, Any]) -> str:
    ctx = f.get("brandContext") or {}
    if not ctx.get("hasContext"):
        return ""
    pages, doc_chars = int(ctx.get("pageCount") or 0), int(ctx.get("brandDocChars") or 0)
    if pages and doc_chars:
        return f"；已解析官网 {pages} 页并接入品牌资料"
    return f"；已解析官网 {pages} 页" if pages else "；已接入品牌资料"


def _awareness_label(f: dict[str, Any]) -> str:
    if f.get("brandAwareness") == "unknown" and f.get("probeStatus") == "skipped":
        return "未采集公开搜索，品牌声量未判定"
    return AWARENESS_LABEL.get(f.get("brandAwareness"), str(f.get("brandAwareness") or ""))


GENERATED_TYPES = ("brand_site", "fact_gap", "brand_check", "ai_scenario")


def _counts(c: dict[str, Any]) -> tuple[int, int]:
    """(collected, agent-generated) question counts of a cluster; tolerant of legacy documents."""
    gen = sum(1 for v in c.get("variants") or [] if v.get("sourceType") in GENERATED_TYPES)
    return len(c.get("variants") or []) - gen, gen


def _count_label(c: dict[str, Any]) -> str:
    real, gen = _counts(c)
    if gen and real:
        return f"{real} 条真实问题 + {gen} 条 Agent 生成"
    if gen:
        return f"{gen} 条 Agent 生成 · 无搜索证据"
    return f"{real} 条问题"


def render_markdown(doc: dict[str, Any]) -> str:
    """Comprehensive 3-level Intent & Strategy Playbook (Markdown)."""
    b = doc["brand"]
    f = doc["funnel"]
    cats = _categories_with_clusters(doc)
    total_prompts = sum(g["promptCount"] for g in cats)
    gen_total = int(f.get("generatedQuestions") or 0)
    region_label = b.get("regionLabel") or b.get("region") or "全国"
    lines = [
        f"# {b['name']} · 用户意图清单与解法手册",
        "",
        f"核心产品：{'、'.join(b.get('products') or [])} ｜ 区域：{region_label} ｜ 5 大意图类型 · {f['clusterCount']} 个意图簇 · "
        f"{total_prompts} 条推荐监测问 · {f['clusteredSignals']} 条真实用户问题"
        + (f" · {gen_total} 条 Agent 生成核验/场景题" if gen_total else ""),
        "",
        f"> 品牌搜索声量：{_awareness_label(f)}"
        + ("；品牌词限定在所选产品线内分析" if f.get("brandScope") == "product_scoped" else "")
        + _context_note(f)
        + ("；⚠ 外地存在同名主体" if f.get("homonymRisk") else "")
        + ("；⚠ 品牌名与其他事物重名" if f.get("nameCollision") else ""),
    ]
    for w in f.get("collectionWarnings") or []:
        lines.append(f"> ⚠ {w}")
    lines += [
        "",
        "## 如何使用本手册（4 步 GEO 落地闭环）",
        "",
        "- **簇与具体问题的关系**：1 个「意图簇」= 1 个独立的用户决策任务 = **1 份权威内容资产**。「推荐监测问」拿去测 AI；「具体问题清单」用来证明需求厚度、拆解那 1 篇支柱内容的 H2/FAQ 小标题与用户口语词（Agent 生成题为排雷探针，不代表搜索量），**不要按具体问题逐条写水文**。",
        "- **推荐布局顺序**：① 用 `监测题单_可直接导入模型.txt` 测豆包 / DeepSeek / 腾讯元宝 / 通义千问基线 → ② 优先补齐「品牌验证类」及各簇 `[✗缺失]` / `[△待核]` 事实缺口并做好重名消歧（止血防守；低认知白牌建好官方事实底座后迅速转入下一步）→ ③ 按 `品类需求 P0 → 竞品对比 → 交付售后 → 行业科普` 逐簇打造支柱内容并多源一致分发 → ④ 2–4 周后用同一份监测题单复测迭代。",
        "",
        "## 总览表（五大意图类型 → 聚合意图簇 → 核心解法）",
        "",
        "| 意图类型 | 意图簇 | 优先级 | 推荐监测问 | 问题数 | 定向内容补位解法 | 事实覆盖 |",
        "| :--- | :--- | :---: | :--- | :---: | :--- | :---: |",
    ]
    for g in cats:
        for c in g["clusters"]:
            rf = c.get("requiredFacts") or []
            act = sum(1 for x in rf if x.get("status") == "active")
            gap_s = f"{act}/{len(rf)}" if rf else "-"
            name = _md_cell(c["name"]) + ("（基线探测）" if c.get("baselineProbe") and "基线探测" not in c["name"] else "")
            prompts_md = "<br>".join(_md_cell(p) for p in (c.get("monitorPrompts") or []))
            real_n, gen_n = _counts(c)
            n_cell = f"{real_n}+{gen_n}生成" if gen_n and real_n else (f"{gen_n}生成" if gen_n else str(real_n))
            lines.append(f"| {g['category']} | **{name}** | {c['priority']} | {prompts_md} | {n_cell} | "
                         f"{_md_cell(c.get('contentAngle') or '-')} | {gap_s} |")
    lines += ["", "---", ""]
    for g in cats:
        lines.append(f"## {g['cn']}、{g['category']}（{g['clusterCount']} 簇 · {g['questionCount']} 条问题）")
        lines.append("")
        if not g["clusters"]:
            lines += ["_本次数据中暂无该类意图。可结合客服原话（--corpus）补充，或在监测阶段用通用问法补测。_", ""]
            continue
        for ci, c in enumerate(g["clusters"], 1):
            badge = "（基线探测 · 无公开搜索词）" if c.get("baselineProbe") else ("（长尾）" if c.get("longTail") else "")
            lines.append(f"### {g['index']}.{ci} [{c['priority']}] {c['name']}{badge}（{_count_label(c)}）")
            if c.get("task"):
                lines.append(f"- **用户决策任务**：{c['task']}")
            lines.append(f"- **推荐监测问**：{' ｜ '.join(c['monitorPrompts'])}")
            lines.append(f"- **AI 回答期望判据**：{c['expectedOutcome']}")
            if c.get("contentAngle"):
                lines.append(f"- **定向内容补位解法**：{c['contentAngle']}")
            if c.get("requiredFacts"):
                parts = []
                for rf in c["requiredFacts"]:
                    st = {"active": "✓已备", "missing": "✗缺失", "review": "△待核"}.get(rf["status"], rf["status"])
                    parts.append(f"[{st}] {rf['title']}")
                lines.append(f"- **所需品牌事实核验**：{'；'.join(parts)}")
            lines += ["", f"**完整问题清单（{len(c['variants'])} 条）**：", ""]
            if c["variants"]:
                for qi, v in enumerate(c["variants"], 1):
                    src_tag = f" `[{v['sourceLabel']}]`" if v.get("sourceType") in GENERATED_TYPES else ""
                    lines.append(f"{qi}. {v['text']}{src_tag}")
            else:
                lines.append("_公开搜索里没有这类问题。这不代表没有需求：请直接用上方监测问测试主流 AI 对本品牌的现有认知。_")
            lines.append("")

    lines += ["---", "", "## 数据与方法说明", ""]
    lines.append(f"- 采集漏斗：原始联想 {f['rawCollected']} 条 → 规则去噪 {f['preFilteredNoise']} 条 → 有效问题 "
                 f"{f['uniqueCandidates']} 条 → 入簇 {f['clusteredSignals']} 条（语义噪音 {f['semanticNoise']} 条）")
    if gen_total:
        lines.append(f"- 另有 Agent 生成的核验/场景题 {gen_total} 条（不属于采集数据，不计入热度与优先级排序）")
    if f.get("sourceBreakdown"):
        lines.append("- 来源构成：" + "、".join(f"{k} {v} 条" for k, v in f["sourceBreakdown"].items()))
    lines.append(f"- 聚类方式：{_mode_label(f['clusteringMode'])}")
    if str(f.get("clusteringMode", "")).startswith("rule"):
        lines.append(f"- {RULE_MODE_NOTE}")
    if f.get("coverageGaps"):
        lines.append(f"- 本次未覆盖的意图类型：{'、'.join(f['coverageGaps'])}")
    if f.get("noiseByReason"):
        lines += ["", "**去噪审计（被剔除的原因与样例）**", "", "| 原因 | 数量 | 样例 |", "| :--- | :---: | :--- |"]
        labels = f.get("noiseReasonLabels") or {}
        samples = f.get("noiseSamples") or {}
        for k, n in f["noiseByReason"].items():
            lines.append(f"| {_md_cell(labels.get(k, k))} | {n} | {_md_cell('、'.join(samples.get(k, [])[:4]))} |")
    lines += [
        "",
        "**使用须知**",
        "",
        "1. 下拉联想反映「有人这样搜」，不等于搜索量；热度只由真实采集到的问题计算，是多来源证据的相对强弱，仅用于排序。",
        "2. 标「官网/资料核验」「事实缺口核验」「品牌核验题」「AI场景深挖」的问题由运行 Skill 的 Agent 生成，用来检验 AI 的回答，"
        "不代表有人这样搜过，也不计入热度；其中引用的官网说法是品牌的自我宣称，未经第三方核实。",
        "3. 基线探测簇没有公开搜索证据，是用来检验 AI 是否认识你的「体检题」，不是编造的用户问题。",
        "4. 意图归类由 Agent 语义聚类或规则完成，发布前请人工复核；事实核验状态需对照企业真实资料确认。",
        f"5. 生成时间 {doc.get('generatedAt', '')} ｜ geo-intent-discovery {doc.get('toolVersion', '')} ｜ {doc.get('schemaVersion', '')}",
    ]
    return "\n".join(lines).strip() + "\n"


def render_prompt_txt(doc: dict[str, Any]) -> str:
    """Deduplicated 1-line-per-prompt list ordered by category."""
    out: list[str] = []
    seen: set[str] = set()
    cat_priority = ["品类需求类", "竞品对比类", "交付使用与售后类", "行业认知与科普类", "品牌验证类"]
    by_cat = {g["category"]: g["clusters"] for g in _categories_with_clusters(doc)}
    for cat in cat_priority:
        for c in by_cat.get(cat, []):
            for p in c.get("monitorPrompts") or []:
                p = p.strip()
                if p and p not in seen:
                    seen.add(p)
                    out.append(p)
    return "\n".join(out) + ("\n" if out else "")


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN" data-theme="light">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>__PAGE_TITLE__</title>
<style>
:root {
  --grad: linear-gradient(100deg, #7B4DFF 0%, #D24BB0 55%, #FF8A3D 100%);
  --bg: #F6F7FB;
  --card: #FFFFFF;
  --sub: #F3F2FA;
  --line: #DCD9E8;
  --line-s: #EAE8F2;
  --ink: #141320;
  --ink-2: #46445A;
  --ink-3: #6F6C84;
  --ink-4: #9B97AE;
  --violet: #5632D8;
  --violet-hi: #4724C4;
  --violet-soft: #F2EEFE;
  --violet-mid: #C7B9F6;
  --on-violet: #FFFFFF;
  --ring: rgba(86, 50, 216, .14);
  --shadow-sm: 0 2px 12px -4px rgba(20, 19, 32, .07);
  --shadow-hover: 0 8px 22px -10px rgba(86, 50, 216, .18);
  --toast-bg: #16151F;
  --toast-fg: #F2EFF9;
  --font: "PingFang SC", "Hiragino Sans GB", "HarmonyOS Sans SC", "Inter", "Microsoft YaHei", system-ui, sans-serif;
  --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}
[data-theme="dark"] {
  --bg: #0B0A13;
  --card: #181726;
  --sub: #211F31;
  --line: #2E2B42;
  --line-s: #211F31;
  --ink: #F0ECF8;
  --ink-2: #BCB7CD;
  --ink-3: #938EA8;
  --ink-4: #68637E;
  --violet: #8E6CF8;
  --violet-hi: #9E80FA;
  --violet-soft: #1E1A35;
  --violet-mid: #403284;
  --on-violet: #0E0D15;
  --ring: rgba(142, 108, 248, .22);
  --shadow-sm: 0 2px 14px -4px rgba(0, 0, 0, .36);
  --shadow-hover: 0 10px 26px -10px rgba(142, 108, 248, .28);
  --toast-bg: #F1EFF8;
  --toast-fg: #16151F;
}

* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--ink); font: 14px/1.6 var(--font); -webkit-font-smoothing: antialiased; }
body::before { content: ""; display: block; height: 3px; width: 100%; background: var(--grad); position: fixed; top: 0; left: 0; z-index: 50; }
button { font: inherit; color: inherit; background: none; border: none; padding: 0; cursor: pointer; }
.num { font-variant-numeric: tabular-nums; }

.wrap { max-width: 1060px; margin: 0 auto; padding: 34px 24px 72px; }

.top { display: flex; justify-content: space-between; align-items: flex-end; gap: 16px; flex-wrap: wrap; margin-bottom: 22px; }
.top > div:first-child { flex: 1 1 320px; min-width: 0; }
.brand-row { display: flex; align-items: center; gap: 10px; }
.brand-dot { width: 10px; height: 10px; border-radius: 50%; background: var(--grad); flex-shrink: 0; box-shadow: 0 0 12px rgba(123, 77, 255, .45); }
.top h1 { margin: 0; font-size: 24px; font-weight: 750; letter-spacing: -.02em; }
.sub-meta { margin: 6px 0 0; font-size: 13.5px; color: var(--ink-3); }
.actions { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; flex-shrink: 0; max-width: 100%; }

.btn { height: 34px; padding: 0 13px; border-radius: 8px; font-size: 13px; font-weight: 600; display: inline-flex; align-items: center; gap: 6px; white-space: nowrap; transition: all .15s ease; }
.btn.pri { background: var(--violet); color: var(--on-violet); box-shadow: 0 4px 12px -4px rgba(86, 50, 216, .45); }
.btn.pri:hover { background: var(--violet-hi); transform: translateY(-1px); }
.btn.sec { background: var(--card); border: 1px solid var(--line); color: var(--ink-2); }
.btn.sec:hover { border-color: var(--violet-mid); color: var(--violet); background: var(--violet-soft); }
.btn.icon { width: 34px; padding: 0; justify-content: center; }

.cat-boxes { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 12px; margin-bottom: 18px; }
.cbox { position: relative; text-align: left; background: var(--card); border: 1px solid var(--line); border-radius: 11px; padding: 14px 16px; box-shadow: var(--shadow-sm); display: flex; flex-direction: column; gap: 8px; overflow: hidden; transition: border-color .16s ease, box-shadow .16s ease, transform .14s ease, background .16s ease; }
.cbox::before { content: ""; position: absolute; top: 0; left: 0; right: 0; height: 2.5px; background: var(--grad); opacity: 0; transition: opacity .16s ease; }
.cbox:hover { border-color: var(--violet-mid); box-shadow: var(--shadow-hover); transform: translateY(-1px); }
.cbox:hover::before { opacity: .65; }
.cbox.on { border-color: var(--violet); background: var(--violet-soft); box-shadow: 0 0 0 3px var(--ring); }
.cbox.on::before { opacity: 1; }
.cbox-top { display: flex; justify-content: space-between; align-items: center; gap: 6px; }
.cbox-name { font-size: 14px; font-weight: 700; color: var(--ink); white-space: nowrap; }
.cbox.on .cbox-name { color: var(--violet); }
.cbox-idx { font-family: var(--mono); font-size: 11px; font-weight: 600; color: var(--ink-4); }
.cbox-stat { display: flex; align-items: baseline; gap: 5px; font-size: 12px; color: var(--ink-3); }
.cbox-stat b { font-size: 21px; font-weight: 750; color: var(--ink); letter-spacing: -.02em; line-height: 1; font-variant-numeric: tabular-nums; }
.cbox.on .cbox-stat b { color: var(--violet); }

.bar { position: sticky; top: 3px; z-index: 20; background: color-mix(in srgb, var(--bg) 90%, transparent); backdrop-filter: blur(10px); padding: 10px 0 12px; display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap; border-bottom: 1px solid var(--line-s); margin-bottom: 24px; }
.bar-l { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.all-chip { height: 32px; padding: 0 12px; border-radius: 7px; font-size: 13px; font-weight: 600; border: 1px solid var(--line); background: var(--card); color: var(--ink-2); display: inline-flex; align-items: center; gap: 6px; transition: all .14s ease; }
.all-chip:hover { border-color: var(--violet-mid); color: var(--violet); }
.all-chip.on { background: var(--violet); border-color: var(--violet); color: var(--on-violet); }
.all-chip span { font-size: 11.5px; opacity: .82; font-variant-numeric: tabular-nums; }
.prod-sel { height: 32px; padding: 0 10px; border: 1px solid var(--line); border-radius: 7px; background: var(--card); color: var(--ink-2); font: inherit; font-size: 12.5px; font-weight: 600; outline: none; cursor: pointer; }
.prod-sel:focus { border-color: var(--violet); box-shadow: 0 0 0 3px var(--ring); }
.bar-r { display: flex; align-items: center; gap: 8px; }
.search { height: 32px; width: 220px; padding: 0 12px; border: 1px solid var(--line); border-radius: 7px; background: var(--card); color: var(--ink); font-size: 13px; outline: none; transition: border-color .14s, box-shadow .14s; }
.search:focus { border-color: var(--violet); box-shadow: 0 0 0 3px var(--ring); }
.toggle-all { height: 32px; padding: 0 11px; border-radius: 7px; border: 1px solid var(--line); background: var(--card); font-size: 12.5px; font-weight: 600; color: var(--ink-2); white-space: nowrap; }
.toggle-all:hover { border-color: var(--violet-mid); color: var(--violet); }

.sections { display: flex; flex-direction: column; gap: 36px; }
.l1-head { display: flex; justify-content: space-between; align-items: baseline; gap: 12px; margin-bottom: 14px; padding-bottom: 9px; border-bottom: 1.5px solid var(--line); }
.l1-head h2 { margin: 0; font-size: 17px; font-weight: 750; letter-spacing: -.01em; display: inline-flex; align-items: center; gap: 8px; }
.l1-bar { width: 3.5px; height: 16px; border-radius: 99px; background: var(--grad); display: inline-block; }
.l1-count { font-size: 13px; color: var(--ink-3); font-variant-numeric: tabular-nums; }

.clusters { display: flex; flex-direction: column; gap: 16px; }
.cluster { background: var(--card); border: 1px solid var(--line); border-radius: 12px; box-shadow: var(--shadow-sm); overflow: hidden; }
.c-head { padding: 14px 18px; display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; border-bottom: 1px solid var(--line-s); }
.c-head h3 { margin: 0; font-size: 15.5px; font-weight: 700; display: inline-flex; align-items: center; gap: 8px; }
.c-num { font-family: var(--mono); font-size: 12px; font-weight: 700; color: var(--violet); background: var(--violet-soft); padding: 1px 7px; border-radius: 5px; }
.c-right { display: flex; align-items: center; gap: 12px; font-size: 12.5px; color: var(--ink-3); }
.c-copy { font-size: 12px; font-weight: 600; color: var(--ink-3); padding: 4px 10px; border-radius: 6px; border: 1px solid var(--line); background: var(--bg); transition: all .14s; }
.c-copy:hover { border-color: var(--violet-mid); color: var(--violet); background: var(--violet-soft); }

.rep-bar { padding: 10px 18px; background: var(--violet-soft); border-bottom: 1px solid var(--line-s); display: flex; align-items: baseline; gap: 10px; flex-wrap: wrap; font-size: 13.5px; }
.rep-lbl { font-size: 12px; font-weight: 700; color: var(--violet); flex-shrink: 0; }
.rep-list { display: flex; flex-wrap: wrap; gap: 6px 16px; }
.rep-item { font-weight: 650; color: var(--ink); cursor: pointer; border-radius: 4px; padding: 1px 4px; margin: -1px -4px; }
.rep-item:hover { color: var(--violet); text-decoration: underline; }

.qlist { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); }
.qitem { display: flex; align-items: baseline; gap: 9px; padding: 9px 18px; border-bottom: 1px solid var(--line-s); border-right: 1px solid var(--line-s); font-size: 13.5px; color: var(--ink-2); cursor: pointer; transition: background .1s, color .1s; }
.qitem:nth-child(2n) { border-right: none; }
.qitem:hover { background: var(--sub); color: var(--ink); }
.qitem.hit { background: var(--violet-soft); }
.qi { font-family: var(--mono); font-size: 11.5px; color: var(--ink-4); width: 24px; text-align: right; flex-shrink: 0; }
.qt { word-break: break-word; }

.c-foot { padding: 10px 18px; background: var(--bg); display: flex; justify-content: space-between; align-items: center; gap: 10px; }
.more-btn { font-size: 12.5px; font-weight: 650; color: var(--violet); }
.more-btn:hover { text-decoration: underline; }
.copy-all-q { font-size: 12px; color: var(--ink-3); }
.copy-all-q:hover { color: var(--violet); }

.empty { padding: 48px 20px; text-align: center; color: var(--ink-3); font-size: 14px; }
.toast { position: fixed; bottom: 24px; left: 50%; transform: translateX(-50%); background: var(--toast-bg); color: var(--toast-fg); padding: 9px 18px; border-radius: 99px; font-size: 13px; font-weight: 600; box-shadow: 0 10px 28px rgba(0,0,0,.22); opacity: 0; pointer-events: none; transition: opacity .16s; z-index: 99; }
.toast.show { opacity: 1; }
mark { background: #E9D5FF; color: #141320; padding: 0 2px; border-radius: 3px; }

.status { display: flex; flex-wrap: wrap; gap: 8px; margin: -8px 0 16px; }
.pill { font-size: 12px; font-weight: 650; padding: 3px 10px; border-radius: 99px; border: 1px solid var(--line); background: var(--card); color: var(--ink-2); }
.pill.ok { border-color: #9FD8B5; color: #17804A; background: #EEFAF2; }
.pill.warn { border-color: #F3C98B; color: #9A5B00; background: #FFF6E8; }
[data-theme="dark"] .pill.ok { background: #10291B; border-color: #1E5A36; color: #7FD9A4; }
[data-theme="dark"] .pill.warn { background: #2B1E0B; border-color: #6B4A14; color: #F3C98B; }
.warnbox { border: 1px solid #F3C98B; background: #FFF9F0; color: #7A4A00; border-radius: 10px; padding: 10px 14px; margin-bottom: 16px; font-size: 13px; }
[data-theme="dark"] .warnbox { background: #241A0C; border-color: #6B4A14; color: #F3C98B; }
.warnbox div + div { margin-top: 4px; }
.funnel { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin-bottom: 18px; font-size: 12.5px; color: var(--ink-3); }
.funnel b { color: var(--ink); font-size: 15px; font-variant-numeric: tabular-nums; margin-right: 3px; }
.funnel .arr { color: var(--ink-4); }
details.guide { background: var(--card); border: 1px solid var(--line); border-radius: 10px; margin-bottom: 16px; box-shadow: var(--shadow-sm); overflow: hidden; }
details.guide summary { cursor: pointer; padding: 10px 16px; font-size: 13px; font-weight: 650; color: var(--violet); list-style: none; display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; }
details.guide summary::-webkit-details-marker { display: none; }
details.guide summary .hint { font-size: 12px; font-weight: 500; color: var(--ink-3); }
details.guide[open] summary { border-bottom: 1px solid var(--line-s); background: var(--violet-soft); }
.guide-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; padding: 14px 16px 10px; }
.guide-step { background: var(--sub); border: 1px solid var(--line-s); border-radius: 8px; padding: 10px 12px; font-size: 12.5px; color: var(--ink-2); line-height: 1.55; }
.guide-step b { display: block; font-size: 13px; color: var(--ink); margin-bottom: 4px; }
.guide-note { padding: 0 16px 12px; font-size: 12px; color: var(--ink-3); }
.tag { font-size: 11px; font-weight: 700; padding: 1px 7px; border-radius: 5px; background: var(--sub); color: var(--ink-3); border: 1px solid var(--line-s); }
.tag.probe { background: #FFF3E3; color: #A35A00; border-color: #F6D4A8; }
[data-theme="dark"] .tag.probe { background: #2B1E0B; color: #F3C98B; border-color: #6B4A14; }
.qsrc { display: inline-block; margin-left: 6px; font-size: 10.5px; font-weight: 650; padding: 0 5px; border-radius: 4px; vertical-align: middle; border: 1px solid var(--line); color: var(--ink-3); background: var(--sub); }
.qsrc.site { color: #17804A; border-color: #9FD8B5; background: #EEFAF2; }
.qsrc.gap { color: #A35A00; border-color: #F3C98B; background: #FFF6E8; }
.qsrc.scn { color: var(--violet); border-color: var(--violet-mid); background: var(--violet-soft); }
[data-theme="dark"] .qsrc.site { background: #10291B; border-color: #1E5A36; color: #7FD9A4; }
[data-theme="dark"] .qsrc.gap { background: #2B1E0B; border-color: #6B4A14; color: #F3C98B; }
details.solve { border-bottom: 1px solid var(--line-s); }
details.solve summary { cursor: pointer; padding: 8px 18px; font-size: 12.5px; font-weight: 650; color: var(--violet); list-style: none; }
details.solve summary::-webkit-details-marker { display: none; }
.solve-body { padding: 2px 18px 12px; display: grid; grid-template-columns: 112px 1fr; gap: 6px 12px; font-size: 13px; color: var(--ink-2); }
.solve-body dt { color: var(--ink-3); font-weight: 650; }
.solve-body dd { margin: 0; }
.fact { display: block; }
.fact .st { font-weight: 700; margin-right: 4px; }
.st-active { color: #17804A; } .st-missing { color: #C0392B; } .st-review { color: #A35A00; }
.empty-note { padding: 12px 18px; font-size: 12.5px; color: var(--ink-3); }
.method { margin-top: 40px; border-top: 1.5px solid var(--line); padding-top: 18px; font-size: 13px; color: var(--ink-3); }
.method h2 { font-size: 15px; color: var(--ink); margin: 0 0 10px; }
.method ol { padding-left: 18px; margin: 8px 0; }
.method table { border-collapse: collapse; width: 100%; margin-top: 8px; font-size: 12.5px; }
.method td, .method th { border: 1px solid var(--line-s); padding: 6px 8px; text-align: left; vertical-align: top; }
.method th { background: var(--sub); color: var(--ink-2); }

@media (max-width: 900px) {
  .cat-boxes { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .guide-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 720px) {
  .wrap { padding: 22px 14px 56px; }
  .qlist { grid-template-columns: 1fr; }
  .qitem { border-right: none; }
  .guide-grid { grid-template-columns: 1fr; }
  .search { width: 160px; }
}
@media print {
  body { background: #FFFFFF; }
  body::before, .actions, .bar, .c-copy, .c-foot { display: none !important; }
  .cluster { break-inside: avoid; box-shadow: none; }
  .wrap { max-width: 100%; padding: 0; }
}
</style>
</head>
<body>
<div class="wrap" id="app"></div>
<div class="toast" id="toast"></div>
<script>
const DOC = __DOC_JSON__;
const CAT_ORDER = ['品类需求类', '品牌验证类', '竞品对比类', '交付使用与售后类', '行业认知与科普类'];
const CAT_SHORT = { '品类需求类': '品类需求', '品牌验证类': '品牌验证', '竞品对比类': '竞品对比', '交付使用与售后类': '交付售后', '行业认知与科普类': '行业科普' };
const CN_NUM = ['一', '二', '三', '四', '五'];

const state = {
  theme: 'light',
  cat: '',
  prod: '',
  q: '',
  expanded: {},
  expandAll: false,
  compactMode: false,
};

const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;' }[c]));
function hi(text, kw) {
  const raw = String(text == null ? '' : text);
  if (!kw) return esc(raw);
  const low = raw.toLowerCase(), k = kw.toLowerCase();
  let out = '', i = 0;
  while (true) {
    const j = low.indexOf(k, i);
    if (j < 0) { out += esc(raw.slice(i)); break; }
    out += esc(raw.slice(i, j)) + '<mark>' + esc(raw.slice(j, j + k.length)) + '</mark>';
    i = j + k.length;
  }
  return out;
}
function toast(m) {
  const t = document.getElementById('toast');
  t.textContent = m;
  t.classList.add('show');
  clearTimeout(window.__tt);
  window.__tt = setTimeout(() => t.classList.remove('show'), 2000);
}
function copyText(txt, msg) {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(txt).catch(() => {});
  } else {
    const ta = document.createElement('textarea');
    ta.value = txt; document.body.appendChild(ta); ta.select();
    try { document.execCommand('copy'); } catch (_) {}
    ta.remove();
  }
  toast(msg || '已复制');
}
function toggleTheme() {
  state.theme = state.theme === 'light' ? 'dark' : 'light';
  document.documentElement.setAttribute('data-theme', state.theme);
  render();
}

function buildTree() {
  return CAT_ORDER.map((cat, idx) => {
    const clusters = DOC.clusters
      .filter(c => c.geoCategory === cat)
      .filter(c => {
        if (!state.prod) return true;
        if (state.prod === '__brand__') return !c.product;
        if (c.product) return c.product === state.prod;
        return (c.name || '').includes(state.prod);
      })
      .sort((a, b) => (b.relativeHeat - a.relativeHeat) || (b.signalCounts.total - a.signalCounts.total));
    return {
      index: idx + 1,
      cn: CN_NUM[idx],
      category: cat,
      shortName: CAT_SHORT[cat] || cat,
      clusters,
      clusterCount: clusters.length,
      questionCount: clusters.reduce((s, c) => s + (c.variants || []).length, 0),
    };
  });
}

function allPrompts() {
  const order = ['品类需求类', '竞品对比类', '交付使用与售后类', '行业认知与科普类', '品牌验证类'];
  const tree = buildTree();
  const seen = new Set(), out = [];
  for (const cat of order) {
    const g = tree.find(x => x.category === cat);
    if (!g) continue;
    for (const c of g.clusters) {
      for (const p of (c.monitorPrompts || [])) {
        const s = p.trim();
        if (s && !seen.has(s)) { seen.add(s); out.push(s); }
      }
    }
  }
  return out;
}

function triggerDownload(filename, content, mime) {
  const blob = new Blob([content], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function exportFullCSV() {
  const q = v => '"' + String(v == null ? '' : v).replace(/"/g, '""') + '"';
  const rows = [[
    '意图类型', '意图簇', '优先级', '决策阶段', '用户决策任务', '推荐监测问',
    'AI回答期望判据', '定向内容补位解法', '所需品牌事实与缺口', '用户原始问题', '采集来源', '推荐测试平台'
  ]];
  for (const g of buildTree()) {
    for (const c of g.clusters) {
      const rep = (c.monitorPrompts || []).join(' / ');
      const plats = (c.recommendedPlatforms || []).join('、');
      const facts = (c.requiredFacts || []).map(rf => {
        const st = rf.status === 'active' ? '✓已备' : (rf.status === 'missing' ? '✗缺失' : '△待核');
        return `[${st}]${rf.title}`;
      }).join('；');
      for (const v of (c.variants || [])) {
        rows.push([
          g.category, c.name, c.priority, c.decisionStage, c.task, rep,
          c.expectedOutcome, c.contentAngle, facts, v.text, v.sourceLabel, plats
        ]);
      }
      if (!(c.variants || []).length) {
        rows.push([
          g.category, c.name, c.priority, c.decisionStage, c.task, rep,
          c.expectedOutcome, c.contentAngle, facts, '（公开搜索极少 · 建议直接用推荐监测问做基线探测）', '基线探测', plats
        ]);
      }
    }
  }
  const csv = '\uFEFF' + rows.map(r => r.map(q).join(',')).join('\n');
  triggerDownload(`${DOC.brand.name}_完整用户意图与解法清单.csv`, csv, 'text/csv;charset=utf-8;');
  toast('已下载完整意图与解法清单 CSV');
}

function exportPlaybookMD() {
  const b = DOC.brand;
  const tree = buildTree();
  const totalC = tree.reduce((s, g) => s + g.clusterCount, 0);
  const lines = [
    `# ${b.name} · 用户意图清单与解法手册`,
    '',
    `核心产品：${(b.products || []).join('、')} ｜ 区域：${b.regionLabel || b.region || '全国'} ｜ 共 5 大类 · ${totalC} 个意图簇 · ${qSummary(tree)}`,
    '',
    '## 如何使用本手册（4 步 GEO 落地闭环）',
    '',
    '- **簇与具体问题的关系**：1 个「意图簇」= 1 个独立的用户决策任务 = **1 份权威内容资产**。「推荐监测问」拿去测 AI；「具体问题清单」用来证明需求厚度、拆解那 1 篇支柱内容的 H2/FAQ 小标题与用户口语词（Agent 生成题为排雷探针，不代表搜索量），**不要按具体问题逐条写水文**。',
    '- **推荐布局顺序**：① 用 `监测题单_可直接导入模型.txt` 测豆包 / DeepSeek / 腾讯元宝 / 通义千问基线 → ② 优先补齐「品牌验证类」及各簇 `[✗缺失]` / `[△待核]` 事实缺口并做好重名消歧（止血防守；低认知白牌建好官方事实底座后迅速转入下一步）→ ③ 按 `品类需求 P0 → 竞品对比 → 交付售后 → 行业科普` 逐簇打造支柱内容并多源一致分发 → ④ 2–4 周后用同一份监测题单复测迭代。',
    '',
  ];
  for (const g of tree) {
    lines.push(`## ${g.cn}、${g.category}（${g.clusterCount} 簇 · ${g.questionCount} 条问题）`, '');
    for (let ci = 0; ci < g.clusters.length; ci++) {
      const c = g.clusters[ci];
      const facts = (c.requiredFacts || []).map(rf => `[${rf.status==='active'?'✓已备':rf.status==='missing'?'✗缺失':'△待核'}] ${rf.title}`).join('；');
      lines.push(`### ${g.index}.${ci + 1} [${c.priority}] ${c.name}（${countLabel(c.variants || [])}）`);
      if (c.task) lines.push(`- **用户决策任务**：${c.task}`);
      lines.push(`- **推荐监测问**：${(c.monitorPrompts || []).join(' ｜ ')}`);
      lines.push(`- **AI 回答期望判据**：${c.expectedOutcome}`);
      lines.push(`- **定向内容补位解法**：${c.contentAngle || '-'}`);
      if (facts) lines.push(`- **所需品牌事实核验**：${facts}`);
      lines.push('', '**完整问题清单**：', '');
      if ((c.variants || []).length) {
        (c.variants || []).forEach((v, qi) => lines.push(`${qi + 1}. ${v.text}${GEN_TYPES.includes(v.sourceType) ? ' `[' + (v.sourceLabel || 'Agent 生成') + ']`' : ''}`));
      } else {
        lines.push('_暂无公开热搜词 · 建议直接使用上方推荐监测问做基线探测_');
      }
      lines.push('');
    }
  }
  triggerDownload(`${b.name}_用户意图与解法手册.md`, lines.join('\n'), 'text/markdown;charset=utf-8;');
  toast('已下载完整解法手册 Markdown');
}

const AW = { active: ['ok', '品牌有自然搜索声量'], low_awareness: ['warn', '公开搜索几乎没有品牌词'], unknown: ['warn', '品牌声量未能探测'] };
const GEN_TYPES = ['brand_site', 'fact_gap', 'brand_check', 'ai_scenario'];
function countLabel(vs) {
  const gen = vs.filter(v => GEN_TYPES.includes(v.sourceType)).length, real = vs.length - gen;
  if (gen && real) return `${real} 条真实问题 + ${gen} 条生成`;
  if (gen) return `${gen} 条 Agent 生成题`;
  return `${real} 条问题`;
}
function qSummary(tree) {
  let real = 0, gen = 0;
  tree.forEach(g => g.clusters.forEach(c => c.variants.forEach(v => { GEN_TYPES.includes(v.sourceType) ? gen++ : real++; })));
  return gen ? `${real} 条真实问题 + ${gen} 条 Agent 生成题` : `${real} 条问题`;
}
const MODE_LABEL = __MODE_LABEL__;
const RULE_NOTE = __RULE_NOTE__;
function statusPanel() {
  const f = DOC.funnel || {};
  const aw = (f.brandAwareness === 'unknown' && f.probeStatus === 'skipped')
    ? ['', '未采集公开搜索 · 品牌声量未判定'] : (AW[f.brandAwareness] || AW.active);
  const pills = [`<span class="pill ${aw[0]}">${aw[1]}</span>`];
  if (f.brandContext && f.brandContext.hasContext) {
    const pc = f.brandContext.pageCount || 0;
    pills.push(`<span class="pill ok">${pc ? `官网已解析 ${pc} 页` : '品牌资料已接入'}</span>`);
  }
  if (f.brandScope === 'product_scoped') pills.push('<span class="pill">品牌词已限定在所选产品线</span>');
  if (f.homonymRisk) pills.push('<span class="pill warn">外地存在同名主体</span>');
  if (f.nameCollision) pills.push('<span class="pill warn">品牌名与其他事物重名</span>');
  pills.push(`<span class="pill">${esc(MODE_LABEL[f.clusteringMode] || (String(f.clusteringMode || '').startsWith('rule') ? '规则聚类' : (f.clusteringMode || '')))}</span>`);
  const warns = (f.collectionWarnings || []).map(w => `<div>⚠ ${esc(w)}</div>`).join('');
  const genSeg = f.generatedQuestions ? `<span class="arr">·</span><span title="由 Agent 生成，不属于采集数据，不计入热度"><b>${f.generatedQuestions}</b>Agent 生成题（不计热度）</span>` : '';
  const funnel = `
    <div class="funnel">
      <span><b>${f.rawCollected || 0}</b>原始联想</span><span class="arr">→</span>
      <span><b>${f.preFilteredNoise || 0}</b>规则去噪</span><span class="arr">→</span>
      <span><b>${f.uniqueCandidates || 0}</b>有效问题</span><span class="arr">→</span>
      <span><b>${f.clusteredSignals || 0}</b>入簇</span>${genSeg}<span class="arr">·</span>
      <span>${Object.entries(f.sourceBreakdown || {}).map(([k, v]) => esc(k) + ' ' + v).join(' / ')}</span>
    </div>`;
  return `<div class="status">${pills.join('')}</div>${warns ? `<div class="warnbox">${warns}</div>` : ''}${funnel}`;
}
function guidePanel() {
  return `<details class="guide">
    <summary><span>如何使用本报告 · 4 步 GEO 布局顺序（按「簇」建资产，不要 1 词写 1 篇） ▾</span><span class="hint">监测问测现状 · 事实补底座 · 具体问题拆细纲</span></summary>
    <div class="guide-grid">
      <div class="guide-step"><b>① 先测基线（用监测问）</b>点击页面顶部「复制监测问」批量提问豆包 / DeepSeek / 元宝 / 通义，对照每簇「AI 回答判据」，标出幻觉、认错人与不可见的簇（不必跑全量问题）。</div>
      <div class="guide-step"><b>② 先补底座（止血防守）</b>优先补齐「品牌验证类」及各簇 [✗缺失]/[△待核] 事实缺口，统一官网、价目、资质、售后与重名消歧口径（白牌建好官方事实页后迅速转入下一步）。</div>
      <div class="guide-step"><b>③ 按簇出支柱（1 簇 1 资产）</b>按 品类需求 P0 → 竞品对比 → 交付售后 → 行业科普 推进。每簇按「内容补位」做 1 篇权威内容，把簇内高频具体问题拆成小标题和 FAQ，多平台口径一致分发。</div>
      <div class="guide-step"><b>④ 定期复测（滚动迭代）</b>2–4 周后用同一份监测题单复测可见度与准确率变化；把客服/销售新收到的真实问题通过 --corpus 滚回工具，进入下一轮。</div>
    </div>
    <div class="guide-note">提示：簇内「真实问题」用于衡量需求厚度与拆解文章细纲；带「资料核验 / 缺口核验 / 品牌核验 / AI场景」标签的 Agent 生成题是体检探针，不代表搜索量，也不计入热度排序。</div>
  </details>`;
}
function solvePanel(c) {
  const facts = (c.requiredFacts || []).map(rf => {
    const st = rf.status === 'active' ? ['st-active', '✓ 已备'] : (rf.status === 'missing' ? ['st-missing', '✗ 缺失'] : ['st-review', '△ 待核']);
    return `<span class="fact"><span class="st ${st[0]}">${st[1]}</span>${esc(rf.title)}</span>`;
  }).join('');
  return `<details class="solve"><summary>解法：用户任务 · AI 判据 · 内容补位 · 事实缺口 ▾</summary>
    <dl class="solve-body">
      <dt>用户决策任务</dt><dd>${esc(c.task || '-')}</dd>
      <dt>AI 回答判据</dt><dd>${esc(c.expectedOutcome || '-')}</dd>
      <dt>内容补位</dt><dd>${esc(c.contentAngle || '-')}</dd>
      <dt>所需事实</dt><dd>${facts || '-'}</dd>
      <dt>推荐测试平台</dt><dd>${esc((c.recommendedPlatforms || []).join('、'))}</dd>
    </dl></details>`;
}
function methodPanel() {
  const f = DOC.funnel || {};
  const labels = f.noiseReasonLabels || {}, samples = f.noiseSamples || {};
  const rows = Object.entries(f.noiseByReason || {}).map(([k, n]) =>
    `<tr><td>${esc(labels[k] || k)}</td><td>${n}</td><td>${esc((samples[k] || []).slice(0, 4).join('、'))}</td></tr>`).join('');
  return `<section class="method">
    <h2>数据与方法说明</h2>
    <ol>
      <li>下拉联想说明「有人这样搜」，不等于搜索量；热度只由真实采集到的问题计算，是多来源证据的相对强弱，只用于排序。</li>
      <li>标「资料核验」「缺口核验」「品牌核验」「AI场景」的问题由运行 Skill 的 Agent 生成，用来检验 AI 的回答，不代表有人这样搜过，也不计入热度；其中引用的官网说法是品牌的自我宣称，未经第三方核实。</li>
      <li>标「基线探测」的簇没有公开搜索证据，是检验 AI 是否认识本品牌的体检题，不是编造的用户问题。</li>
      <li>意图归类由 Agent 语义聚类或规则完成，正式使用前请人工复核；事实核验状态需对照企业真实资料确认。</li>
      ${String(f.clusteringMode || '').startsWith('rule') ? '<li>' + esc(RULE_NOTE) + '</li>' : ''}
    </ol>
    ${(f.coverageGaps || []).length ? `<p>本次未覆盖的意图类型：${esc(f.coverageGaps.join('、'))}（可补充客服原话 --corpus 后重跑）</p>` : ''}
    ${rows ? `<details><summary>去噪审计：被剔除的原因与样例（共 ${f.preFilteredNoise || 0} 条）</summary><table><tr><th>原因</th><th>数量</th><th>样例</th></tr>${rows}</table></details>` : ''}
    <p>生成时间 ${esc(DOC.generatedAt || '')} · geo-intent-discovery ${esc(DOC.toolVersion || '')} · ${esc(DOC.schemaVersion || '')}</p>
  </section>`;
}

function toggleExpand(cid) { state.expanded[cid] = !state.expanded[cid]; render(); }
function toggleExpandAll() {
  state.expandAll = !state.expandAll;
  for (const c of DOC.clusters) state.expanded[c.id] = state.expandAll;
  render();
}
function renderKeepFocus() {
  const el = document.getElementById('qSearch');
  const pos = el ? el.selectionStart : null;
  render();
  const next = document.getElementById('qSearch');
  if (next) { next.focus(); if (pos != null) next.setSelectionRange(pos, pos); }
}

function render() {
  const b = DOC.brand;
  const tree = buildTree();
  const prompts = allPrompts();
  const totalQ = tree.reduce((s, g) => s + g.questionCount, 0);
  const totalC = tree.reduce((s, g) => s + g.clusterCount, 0);
  const kw = state.q.trim();
  const kwLow = kw.toLowerCase();

  const visibleTree = tree
    .filter(g => !state.cat || g.category === state.cat)
    .map(g => {
      if (!kwLow) return g;
      const cs = g.clusters
        .map(c => {
          const nameHit = c.name.toLowerCase().includes(kwLow) || (c.monitorPrompts || []).some(p => p.toLowerCase().includes(kwLow));
          const matchedV = (c.variants || []).filter(v => v.text.toLowerCase().includes(kwLow));
          if (nameHit) return c;
          if (matchedV.length) return { ...c, variants: matchedV };
          return null;
        })
        .filter(Boolean);
      return { ...g, clusters: cs, questionCount: cs.reduce((s, c) => s + c.variants.length, 0) };
    })
    .filter(g => g.clusters.length > 0);

  document.getElementById('app').innerHTML = `
    <header class="top">
      <div>
        <div class="brand-row">
          <span class="brand-dot"></span>
          <h1>${esc(b.name)} · 用户意图清单</h1>
        </div>
        <p class="sub-meta">${esc((b.products || []).join('、'))}${(b.regionLabel || b.region) ? ' · ' + esc(b.regionLabel || b.region) : ''} · 5 大类 · ${totalC} 个意图簇 · ${qSummary(tree)}</p>
      </div>
      <div class="actions">
        <button class="btn pri" data-copy="${esc(prompts.join('\n'))}" onclick="copyText(this.dataset.copy,'已复制全部 ${prompts.length} 条推荐监测问')">复制监测问 (${prompts.length})</button>
        <button class="btn sec" onclick="exportFullCSV()">下载完整清单 CSV</button>
        <button class="btn sec" onclick="exportPlaybookMD()">下载解法手册</button>
        <button class="btn sec icon" title="切换深浅色" onclick="toggleTheme()">${state.theme === 'light' ? '☾' : '☀'}</button>
      </div>
    </header>

    ${statusPanel()}
    ${guidePanel()}
    <section class="cat-boxes">
      ${tree.map(g => `
        <button class="cbox ${state.cat === g.category ? 'on' : ''}" onclick="state.cat=state.cat==='${g.category}'?'':'${g.category}';render()">
          <div class="cbox-top">
            <span class="cbox-name">${esc(g.shortName)}</span>
            <span class="cbox-idx">0${g.index}</span>
          </div>
          <div class="cbox-stat"><b>${g.questionCount}</b><span>条 · ${g.clusterCount} 簇</span></div>
        </button>
      `).join('')}
    </section>

    <nav class="bar">
      <div class="bar-l">
        <button class="all-chip ${!state.cat && !state.prod ? 'on' : ''}" onclick="state.cat='';state.prod='';render()">全部意图 <span>${totalQ}</span></button>
        ${(b.products || []).length > 1 ? `
          <select class="prod-sel" onchange="state.prod=this.value;render()">
            <option value="">全部品类 (${b.products.length})</option>
            ${b.products.map(p => `<option value="${esc(p)}" ${state.prod===p?'selected':''}>${esc(p)}</option>`).join('')}
            <option value="__brand__" ${state.prod==='__brand__'?'selected':''}>品牌与竞品通用</option>
          </select>
        ` : ''}
        ${state.cat ? `<span style="font-size:12.5px;color:var(--ink-3)">当前：<b style="color:var(--violet)">${esc(state.cat)}</b></span>` : ''}
      </div>
      <div class="bar-r">
        <input id="qSearch" class="search" type="text" value="${esc(state.q)}" placeholder="搜索问题…" oninput="state.q=this.value;renderKeepFocus()" />
        ${totalC >= 12 ? `<button class="toggle-all" onclick="state.compactMode=!state.compactMode;render()">${state.compactMode ? '显示问题列表' : '仅看簇与监测问'}</button>` : ''}
        <button class="toggle-all" onclick="toggleExpandAll()">${state.expandAll ? '收起全部' : '展开全部'}</button>
      </div>
    </nav>

    <main class="sections">
      ${visibleTree.length ? visibleTree.map(g => `
        <section>
          <div class="l1-head">
            <h2><i class="l1-bar"></i>${g.cn}、${esc(g.category)}</h2>
            <span class="l1-count">${g.clusters.length} 个意图簇 · ${g.questionCount} 条问题</span>
          </div>
          <div class="clusters">
            ${g.clusters.map((c, ci) => {
              const allV = c.variants || [];
              const isExp = !!state.expanded[c.id] || !!kwLow;
              const shown = isExp ? allV : allV.slice(0, 14);
              const remain = allV.length - shown.length;
              return `
              <article class="cluster">
                <div class="c-head">
                  <h3><span class="c-num">${g.index}.${ci + 1}</span>${hi(c.name, kw)}${c.baselineProbe ? '<span class="tag probe">基线探测</span>' : ''}${c.generatedOnly ? '<span class="tag probe" title="本簇没有真实采集到的问题，全部由 Agent 生成">Agent 生成 · 无搜索证据</span>' : ''}${c.longTail ? '<span class="tag">长尾</span>' : ''}<span class="tag">${esc(c.priority)}</span></h3>
                  <div class="c-right">
                    <span class="num">${countLabel(allV)}</span>
                    <button class="c-copy" data-copy="${esc((c.monitorPrompts || []).join('\n'))}" data-msg="${esc('已复制「' + c.name + '」监测问')}" onclick="copyText(this.dataset.copy,this.dataset.msg)">复制监测问</button>
                  </div>
                </div>
                <div class="rep-bar">
                  <span class="rep-lbl">推荐监测问</span>
                  <div class="rep-list">
                    ${(c.monitorPrompts || []).map(p => `<span class="rep-item" title="点击复制" data-copy="${esc(p)}" onclick="copyText(this.dataset.copy,'已复制监测问')">${hi(p, kw)}</span>`).join('')}
                  </div>
                </div>
                ${solvePanel(c)}
                ${!state.compactMode || kwLow ? (allV.length ? `
                <div class="qlist">
                  ${shown.map((v, qi) => {
                    const bmap = { brand_site: ['site', '资料核验'], fact_gap: ['gap', '缺口核验'], brand_check: ['gap', '品牌核验'], ai_scenario: ['scn', 'AI场景'] };
                    const bm = bmap[v.sourceType];
                    const badge = bm ? `<span class="qsrc ${bm[0]}">${bm[1]}</span>` : '';
                    return `
                    <div class="qitem ${kwLow ? 'hit' : ''}" title="点击复制" data-copy="${esc(v.text)}" onclick="copyText(this.dataset.copy,'已复制该问题')">
                      <span class="qi">${qi + 1}.</span>
                      <span class="qt">${hi(v.text, kw)}${badge}</span>
                    </div>`;
                  }).join('')}
                </div>
                ${allV.length > 14 && !kwLow ? `
                <div class="c-foot">
                  <button class="more-btn" onclick="toggleExpand('${c.id}')">${isExp ? '收起' : `展开其余 ${remain} 条问题 ▾`}</button>
                  <button class="copy-all-q" data-copy="${esc(allV.map(v => v.text).join('\n'))}" onclick="copyText(this.dataset.copy,'已复制本簇全部 ${allV.length} 条问题')">复制本簇全部 ${allV.length} 条</button>
                </div>` : ''}` : `<div class="empty-note">公开搜索里没有这类问题（不代表没有需求）· 直接复制上方监测问，测试主流 AI 对本品牌的现有认知</div>`) : ''}
              </article>`;
            }).join('')}
          </div>
        </section>
      `).join('') : `<div class="empty">${kw ? `没有匹配「${esc(kw)}」的问题` : '当前筛选条件下暂无意图簇'}</div>`}
    </main>
    ${methodPanel()}
  `;
}
render();
</script>
</body>
</html>
"""


def render_html(doc: dict[str, Any]) -> str:
    title = html.escape(f"{doc['brand']['name']} · 用户意图清单")
    doc_json = (
        json.dumps(doc, ensure_ascii=False)
        .replace("</", "<\\/")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )
    page = (HTML_TEMPLATE.replace("__MODE_LABEL__", json.dumps(CLUSTER_MODE_LABEL, ensure_ascii=False))
            .replace("__RULE_NOTE__", json.dumps(RULE_MODE_NOTE, ensure_ascii=False)))
    return page.replace("__PAGE_TITLE__", title).replace("__DOC_JSON__", doc_json)


def render_all(doc: dict[str, Any], out_dir: Path) -> dict[str, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    p_json = out_dir / "intent_clusters.json"
    p_md = out_dir / "品牌GEO意图簇清单.md"
    p_html = out_dir / "品牌GEO意图簇报告.html"
    p_txt = out_dir / "监测题单_可直接导入模型.txt"

    p_json.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", "utf-8")
    p_md.write_text(render_markdown(doc), "utf-8")
    p_html.write_text(render_html(doc), "utf-8")
    p_txt.write_text(render_prompt_txt(doc), "utf-8")
    return {"json": p_json, "md": p_md, "html": p_html, "prompts": p_txt}
