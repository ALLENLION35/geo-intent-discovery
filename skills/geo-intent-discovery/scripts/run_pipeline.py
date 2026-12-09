#!/usr/bin/env python3
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Required Notice: Copyright (c) 2026 星辰汇智能科技（南京）有限公司
"""Universal CLI runner for geo-intent-discovery (Python 3.9+ stdlib only, no API key, no model API).

Workflows:
  - Agent semantic clustering (recommended):
      1) --collect-only   -> signals.jsonl + host_agent_packet.json (+ raw_suggest_cache.json)
      2) the AI agent running the skill clusters the packet -> clusters_draft.json
      3) --render-from clusters_draft.json -> validate, score, render.
  - One-shot rule clustering (no flags): collect -> deterministic rule clustering -> render.
  - No network in the sandbox? --plan-only lists the suggest URLs still needed; fetch them with any
    browser tool into a cache JSON and re-run with --suggest-cache <file>.
"""
from __future__ import annotations

import argparse
import json
import platform
import sys
import time
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

sys.path.insert(0, str(Path(__file__).resolve().parent))
from brand_context import BINARY_DOC_SUFFIXES, build_brand_context, url_is_fetchable  # noqa: E402
from cluster_engine import assemble_from_draft, parse_draft_text, run_rule_clustering  # noqa: E402
from collect_signals import (  # noqa: E402
    DEFAULT_ENGINES,
    SUGGEST_ENDPOINTS,
    build_host_agent_packet,
    collect_all_signals,
    fetch_suggest,
    load_suggest_cache,
    plan_suggest_queries,
)
from common import (  # noqa: E402
    VERSION,
    check_prohibited_industry,
    read_json,
    read_jsonl,
    split_multi_arg,
    write_json,
    write_jsonl,
)
from render_report import render_all  # noqa: E402


class UserInputError(Exception):
    """Raised for problems the user can fix (missing files, empty inputs)."""


def _enforce_compliance(brand: str, company: str, aliases: list[str], products: list[str], extra_seeds: list[str]) -> None:
    """Refuse Mainland China illegal industries and categories strictly prohibited from advertising."""
    cat, hit = check_prohibited_industry([brand, company, *aliases, *products, *extra_seeds])
    if cat:
        raise UserInputError(
            f"拒绝执行：检测到受限或非法行业关键词「{hit}」（{cat}）。"
            "本工具禁止检测中国大陆法律法规禁止的非法行业及严禁进行广告宣传的行业"
            "（如烟草/电子烟/槟榔、赌博博彩、毒品及特殊管制药品、色情涉黄、枪支违禁品、"
            "代孕/器官买卖、非法金融/传销/诈骗/套现、假证/黑客/偷拍窃听/外挂/翻墙/学术造假/水军删帖等）。"
            "防护、检测、合规与戒断类业务不在此列；如属误判，请到项目仓库提交 issue，不要换词绕过。"
        )


def _load_facts(facts_file: Path | None) -> list[dict]:
    if not facts_file:
        return []
    if not facts_file.exists():
        raise UserInputError(f"--facts 文件不存在：{facts_file}")
    raw_facts = read_json(facts_file, {})
    if isinstance(raw_facts, dict) and isinstance(raw_facts.get("items"), list):
        return raw_facts["items"]
    if isinstance(raw_facts, list):
        return raw_facts
    raise UserInputError("--facts 需为 JSON 数组，或带 items 数组的对象，例如 [{\"id\":\"f1\",\"title\":\"...\",\"content\":\"...\"}]")


def _progress(quiet: bool):
    t0 = time.perf_counter()

    def say(stage: str, msg: str) -> None:
        if not quiet:
            print(f"[geo-intent-discovery {time.perf_counter() - t0:5.1f}s] {msg}", file=sys.stderr, flush=True)
    return say


def run_intent_discovery(
    *,
    brand: str,
    company: str = "",
    aliases: list[str] | None = None,
    brand_skus: list[str] | None = None,
    products: list[str],
    region: str = "",
    competitors: list[str] | None = None,
    website: str = "",
    brand_doc_file: Path | None = None,
    engines: list[str] | None = None,
    extra_seeds: list[str] | None = None,
    monitor_dir: Path | None = None,
    corpus_file: Path | None = None,
    facts_file: Path | None = None,
    output_dir: Path,
    skip_suggest: bool = False,
    suggest_fixture: dict | None = None,
    suggest_cache_file: Path | None = None,
    cache_only: bool = False,
    max_seeds: int = 0,
    max_clusters: int = 0,
    collect_only: bool = False,
    render_from: Path | None = None,
    quiet: bool = True,
) -> dict:
    aliases = aliases or []
    brand_skus = [s.strip() for s in (brand_skus or []) if s.strip()]
    brand_aliases_all = list(dict.fromkeys([*aliases, *brand_skus]))
    competitors = competitors or []
    engines = engines if engines is not None else list(DEFAULT_ENGINES)
    products = [p for p in (products or []) if p.strip()]
    if not products:
        raise UserInputError("--products 不能为空：请填写买家会搜索的品类/服务词，如「充电宝」「宠物火化」")
    _enforce_compliance(brand, company, brand_aliases_all, products, list(extra_seeds or []))
    unknown_engines = [e for e in engines if e not in SUGGEST_ENDPOINTS]
    if unknown_engines:
        raise UserInputError(f"未知的下拉引擎：{', '.join(unknown_engines)}；可选：{', '.join(SUGGEST_ENDPOINTS)}")
    for label, path in (
        ("--corpus", corpus_file),
        ("--monitor-dir", monitor_dir),
        ("--suggest-cache", suggest_cache_file),
        ("--brand-doc", brand_doc_file),
    ):
        if path is not None and not Path(path).exists():
            raise UserInputError(f"{label} 路径不存在：{path}")
    if brand_doc_file is not None and Path(brand_doc_file).suffix.lower() in BINARY_DOC_SUFFIXES:
        raise UserInputError(f"--brand-doc 只支持 .md / .txt 文本文件（收到 {Path(brand_doc_file).suffix}），请先把资料内容另存为文本")
    if website and render_from is None:
        site_url = website if "://" in website else f"https://{website}"
        if not url_is_fetchable(site_url):
            raise UserInputError(f"--website 需要是公网可访问的 http(s) 地址（收到 {website}）")
    if skip_suggest and render_from is None and corpus_file is None and monitor_dir is None:
        raise UserInputError("--skip-suggest 需要同时提供 --corpus 或 --monitor-dir，否则没有任何可分析的问题")
    existing_facts = _load_facts(facts_file)
    output_dir.mkdir(parents=True, exist_ok=True)
    say = _progress(quiet)

    if render_from is not None:
        if not render_from.exists():
            raise UserInputError(f"找不到聚类草稿：{render_from}")
        sig_path = output_dir / "signals.jsonl"
        if not sig_path.exists() and (render_from.parent / "signals.jsonl").exists():
            sig_path = render_from.parent / "signals.jsonl"
        if not sig_path.exists():
            raise UserInputError(f"找不到 signals.jsonl（应由 --collect-only 生成于 {output_dir}），请先运行采集")
        signals = read_jsonl(sig_path)
        collect_summary = read_json(sig_path.parent / "collect_summary.json", {"rawCount": len(signals), "noiseDropped": 0})
        # collect_summary.json is rewritten by every collect run, so it (not a possibly stale brand_context.json
        # left over from an earlier run) decides whether brand context was really ingested for these signals.
        saved_ctx = collect_summary.get("brandContext") if isinstance(collect_summary, dict) else None
        bctx_meta = dict(saved_ctx) if isinstance(saved_ctx, dict) and saved_ctx.get("hasContext") else {"hasContext": False}
        try:
            draft = parse_draft_text(render_from.read_text("utf-8-sig"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise UserInputError(f"clusters_draft.json 不是合法 JSON：{exc}") from exc
        say("render", f"校验并渲染宿主聚类草稿（{len(signals)} 条信号）")
        doc = assemble_from_draft(draft=draft, brand=brand, company=company or brand, aliases=brand_aliases_all,
                                  products=products, region=region, competitors=competitors, signals=signals,
                                  collect_summary=collect_summary, existing_facts=existing_facts,
                                  max_clusters=max_clusters, brand_context_meta=bctx_meta)
        paths = render_all(doc, output_dir)
        return {"doc": doc, "paths": {k: str(v) for k, v in paths.items()}}

    brand_ctx: dict | None = None
    bctx_file: Path | None = None
    offline_run = skip_suggest or cache_only  # both flags promise "no network", so the website is not fetched either
    if website or brand_doc_file:
        say("brand_context", "读取品牌资料" if offline_run or not website else "读取官网与品牌资料")
        brand_ctx = build_brand_context(website_url=website, brand_doc_path=brand_doc_file, skip_website=offline_run)
        # always (re)write, so a failed fetch never leaves an older run's context lying around as if it were current
        bctx_file = output_dir / "brand_context.json"
        write_json(bctx_file, brand_ctx)

    cache = load_suggest_cache(suggest_cache_file) if suggest_cache_file else None
    collected = collect_all_signals(
        brand=brand, aliases=aliases, brand_skus=brand_skus, products=products, region=region,
        competitors=competitors, engines=engines, extra_seeds=extra_seeds, monitor_dir=monitor_dir,
        corpus_file=corpus_file, suggest_fixture=suggest_fixture, skip_suggest=skip_suggest, max_seeds=max_seeds,
        suggest_cache=cache, cache_only=cache_only, progress=say,
    )
    if brand_ctx is not None:
        site_info = brand_ctx.get("website") or {}
        doc_info = brand_ctx.get("brandDoc") or {}
        warn = collected["summary"].setdefault("warnings", [])
        if brand_ctx.get("hasContext"):
            collected["summary"]["brandContext"] = {
                "hasContext": True,
                "websiteUrl": str(site_info.get("url") or "") if site_info.get("ok") else "",
                "pageCount": int(site_info.get("pageCount") or 0) if site_info.get("ok") else 0,
                "brandDocChars": int(doc_info.get("chars") or 0),
            }
        warn.extend(_brand_context_warnings(website, brand_doc_file, site_info, doc_info, offline_run))
    write_jsonl(output_dir / "signals.jsonl", collected["signals"])
    write_json(output_dir / "collect_summary.json", collected["summary"])
    fetcher = collected.get("fetcher")
    cache_path = None
    if fetcher is not None and suggest_fixture is None:
        cache_path = output_dir / "raw_suggest_cache.json"
        write_json(cache_path, fetcher.export_cache())
    say("collect", f"有效信号 {collected['summary']['uniqueSignals']} 条（去噪 {collected['summary']['noiseDropped']} 条）")

    if collect_only:
        s = collected["summary"]
        packet = build_host_agent_packet(
            brand=brand, company=company or brand, aliases=brand_aliases_all, products=products, region=region,
            competitors=competitors, signals=collected["signals"], existing_facts=existing_facts,
            brand_awareness=str(s.get("brandAwareness") or "active"),
            organic_bare_brand_hits=int(s.get("organicBareBrandHits") or 0),
            homonym_risk=bool(s.get("homonymRisk")), homonym_samples=list(s.get("homonymSamples") or []),
            collect_summary=s, brand_context=brand_ctx,
        )
        packet_path = output_dir / "host_agent_packet.json"
        write_json(packet_path, packet)
        paths = {"signals": str(output_dir / "signals.jsonl"), "packet": str(packet_path),
                 "summary": str(output_dir / "collect_summary.json")}
        if bctx_file:
            paths["brandContext"] = str(bctx_file)
        if cache_path:
            paths["rawCache"] = str(cache_path)
        return {"collectOnly": True, "summary": s, "paths": paths}

    say("cluster", "规则聚类（一键预览；正式交付请用 --collect-only → Agent 语义聚类 → --render-from）")
    doc = run_rule_clustering(
        brand=brand, company=company or brand, aliases=brand_aliases_all, products=products, region=region,
        competitors=competitors, signals=collected["signals"], collect_summary=collected["summary"],
        existing_facts=existing_facts, max_clusters=max_clusters,
    )
    paths = render_all(doc, output_dir)
    out_paths = {k: str(v) for k, v in paths.items()}
    if cache_path:
        out_paths["rawCache"] = str(cache_path)
    return {"doc": doc, "paths": out_paths}


def _brand_context_warnings(website: str, brand_doc_file: Path | None, site: dict, doc: dict, offline_run: bool) -> list[str]:
    """Plain-language warnings about what was (not) read from the website / brand brief."""
    out: list[str] = []
    errs = [str(e) for e in (site.get("errors") or [])]
    if website and offline_run:
        out.append(f"离线模式（--skip-suggest / --cache-only）不联网，未抓取官网 {website}；"
                   "需要官网信息时，请把官网文字另存为 .md/.txt 后用 --brand-doc 传入")
    elif website and not site.get("ok"):
        if any("no_readable_text" in e for e in errs):
            why = "首页几乎没有可读文字，可能是 JavaScript 渲染的页面"
        elif any(e.startswith("homepage:HTTP") for e in errs):
            why = "服务器返回 " + next(e for e in errs if e.startswith("homepage:HTTP")).split(":", 1)[1]
        elif any("blocked" in e for e in errs):
            why = "地址被安全规则拦截（内网地址或跳转到内网）"
        else:
            why = "网站不可达或超时"
        out.append(f"未能读取官网 {website}（{why}），本次没有官网依据；"
                   "可把官网文字另存为 .md/.txt 后用 --brand-doc 传入")
    else:
        redirected = next((e.split(":", 1)[1] for e in errs if e.startswith("homepage_redirected:")), "")
        if redirected:
            out.append(f"官网 {website} 跳转到了 {redirected}，已按跳转后的站点读取，请确认这是同一品牌的网站")
    if brand_doc_file is not None and not doc.get("ok"):
        out.append(f"品牌资料 {Path(brand_doc_file).name} 是空文件，未提供任何依据")
    elif doc.get("truncated"):
        out.append(f"品牌资料 {Path(brand_doc_file).name} 超过 8000 字，只读取了前 8000 字；请把最关键的事实放在前面或精简后重跑")
    return out


def _check_env(check_network: bool) -> dict:
    out = {
        "version": VERSION,
        "needsApiKey": False,
        "recommendedMode": "agent_semantic_clustering",
        "defaultEngines": list(DEFAULT_ENGINES),
        "os": platform.system(),
        "python": platform.python_version(),
    }
    if check_network:
        reach = {}
        for eng in DEFAULT_ENGINES:
            hits, ms, status = fetch_suggest(eng, "充电宝", timeout=5.0, retries=0)
            reach[eng] = {"status": status, "ms": ms, "hits": len(hits)}
        out["network"] = reach
        out["networkOk"] = any(v["status"] == "ok" and v["hits"] > 0 for v in reach.values())
        if not out["networkOk"]:
            out["networkHint"] = "搜索引擎不可达：在可联网的本机运行；或用 --plan-only 生成待抓取 URL，交给浏览器工具抓取后用 --suggest-cache 回放"
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="GEO User Intent Discovery & Clustering Engine")
    ap.add_argument("--version", action="version", version=f"geo-intent-discovery {VERSION}")
    ap.add_argument("--check-env", action="store_true", help="Print JSON environment check (version, Python, OS; no API key needed)")
    ap.add_argument("--check-network", action="store_true", help="With --check-env: test whether suggest engines are reachable")
    ap.add_argument("--brand", default="", help="Brand short name")
    ap.add_argument("--company", default="", help="Legal/full entity name (optional)")
    ap.add_argument("--aliases", default="", help="Brand aliases, comma-separated")
    ap.add_argument("--brand-skus", default="", help="Brand-owned SKU/plan/series names (isolated to brand validation)")
    ap.add_argument("--products", default="", help="Generic buyer-facing product/service terms, comma-separated")
    ap.add_argument("--region", default="", help="City/province (e.g. 成都, 江苏, 上海,杭州, 江浙沪); omit for national/online")
    ap.add_argument("--competitors", default="", help="Known competitors, comma-separated")
    ap.add_argument("--website", default="", help="Optional official website URL (crawls homepage + /llms.txt + key subpages)")
    ap.add_argument("--brand-doc", default="", help="Optional local Markdown/TXT brand brief for grounded brand-self verification")
    ap.add_argument("--engines", default=",".join(DEFAULT_ENGINES),
                    help=f"Suggest engines (default {','.join(DEFAULT_ENGINES)}; available: {','.join(SUGGEST_ENDPOINTS)})")
    ap.add_argument("--extra-seeds", default="", help="Optional custom seed queries, comma-separated")
    ap.add_argument("--max-seeds", type=int, default=0, help="Seed limit (0 = auto-scale with product count)")
    ap.add_argument("--max-clusters", type=int, default=0, help="Cluster cap (0 = uncapped)")
    ap.add_argument("--monitor-dir", default="", help="Optional directory of AI answer Markdown logs")
    ap.add_argument("--corpus", default="", help="Optional first-party customer questions (.txt one per line, or .csv first column)")
    ap.add_argument("--facts", default="", help="Optional brand facts JSON for fact-gap checking")
    ap.add_argument("--llm-config", default="", help=argparse.SUPPRESS)  # legacy flag: ignored
    ap.add_argument("--suggest-cache", default="", help="Replay raw suggest responses from this cache JSON (misses are fetched live)")
    ap.add_argument("--cache-only", action="store_true", help="With --suggest-cache: never touch the network")
    ap.add_argument("--plan-only", action="store_true", help="Write suggest_plan.json listing suggest URLs still missing from the cache")
    ap.add_argument("--collect-only", action="store_true", help="Collect and denoise signals into host_agent_packet.json")
    ap.add_argument("--render-from", default="", help="Validate and render deliverables from a host-agent clusters_draft.json")
    ap.add_argument("--no-llm", action="store_true", help=argparse.SUPPRESS)  # rule clustering is the one-shot default
    ap.add_argument("--skip-suggest", action="store_true", help="Skip public suggest collection (use with --corpus / --monitor-dir)")
    ap.add_argument("--quiet", action="store_true", help="Suppress progress lines on stderr")
    ap.add_argument("--output-dir", default="", help="Output directory for deliverables")
    ap.add_argument("--lexicon", default="auto", help=argparse.SUPPRESS)  # backwards-compatible no-op
    args = ap.parse_args(argv)

    if args.llm_config:
        print("[geo-intent-discovery] 提示：本工具不再调用外部模型 API，--llm-config 已忽略；语义聚类由运行本 Skill 的 Agent 完成",
              file=sys.stderr)
    if args.check_env:
        print(json.dumps(_check_env(args.check_network), ensure_ascii=False))
        return 0
    if not args.brand.strip() or not args.products.strip() or not args.output_dir.strip():
        print("[geo-intent-discovery] 输入错误：缺少必填参数 --brand、--products、--output-dir（只做环境检查请用 --check-env）",
              file=sys.stderr)
        return 2

    common_kw = dict(
        brand=args.brand.strip(), aliases=split_multi_arg(args.aliases), brand_skus=split_multi_arg(args.brand_skus),
        products=split_multi_arg(args.products), region=args.region.strip(), competitors=split_multi_arg(args.competitors),
        engines=split_multi_arg(args.engines) or list(DEFAULT_ENGINES), extra_seeds=split_multi_arg(args.extra_seeds),
    )
    out_dir = Path(args.output_dir)
    try:
        if args.plan_only:
            _enforce_compliance(
                common_kw["brand"], args.company.strip(),
                [*common_kw["aliases"], *common_kw["brand_skus"]],
                common_kw["products"], common_kw["extra_seeds"],
            )
            bad = [e for e in common_kw["engines"] if e not in SUGGEST_ENDPOINTS]
            if bad:
                raise UserInputError(f"未知的下拉引擎：{', '.join(bad)}；可选：{', '.join(SUGGEST_ENDPOINTS)}")
            cache_file = Path(args.suggest_cache) if args.suggest_cache else out_dir / "suggest_cache.json"
            plan = plan_suggest_queries(
                brand=common_kw["brand"], aliases=common_kw["aliases"], brand_skus=common_kw["brand_skus"],
                products=common_kw["products"], region=common_kw["region"], competitors=common_kw["competitors"],
                engines=common_kw["engines"], extra_seeds=common_kw["extra_seeds"],
                suggest_cache=load_suggest_cache(cache_file), max_seeds=args.max_seeds,
            )
            plan["cacheFile"] = str(cache_file)
            plan["cacheFormat"] = ('{"<engine>": {"<query>": "<响应原文>"}}，或已解析的 {"<engine>": {"<query>": ["联想词1", "联想词2"]}}；'
                                   '空结果写 []。写入 cacheFile 后重复 --plan-only，直到 phase 为 done')
            write_json(out_dir / "suggest_plan.json", plan)
            print(json.dumps({k: plan[k] for k in ("phase", "pendingCount", "cacheFile")} |
                             {"plan": str(out_dir / "suggest_plan.json")}, ensure_ascii=False))
            return 0
        res = run_intent_discovery(
            **common_kw,
            company=args.company.strip(),
            website=args.website.strip(),
            brand_doc_file=Path(args.brand_doc) if args.brand_doc else None,
            monitor_dir=Path(args.monitor_dir) if args.monitor_dir else None,
            corpus_file=Path(args.corpus) if args.corpus else None,
            facts_file=Path(args.facts) if args.facts else None,
            output_dir=out_dir,
            skip_suggest=args.skip_suggest,
            suggest_cache_file=Path(args.suggest_cache) if args.suggest_cache else None,
            cache_only=args.cache_only,
            max_seeds=args.max_seeds,
            max_clusters=args.max_clusters,
            collect_only=args.collect_only,
            render_from=Path(args.render_from) if args.render_from else None,
            quiet=args.quiet,
        )
    except UserInputError as exc:
        print(f"[geo-intent-discovery] 输入错误：{exc}", file=sys.stderr)
        return 2

    if res.get("collectOnly"):
        s = res["summary"]
        print("=" * 64)
        print(f"[geo-intent-discovery] COLLECT_ONLY DONE (awareness={s.get('brandAwareness', 'n/a')}, "
              f"scope={s.get('brandScope', 'brand')}, homonymRisk={s.get('homonymRisk', False)}, "
              f"nameCollision={s.get('nameCollision', False)})")
        print(f"  Raw={s['rawCount']} | Denoised={s['noiseDropped']} | Unique={s['uniqueSignals']}")
        for w in s.get("warnings") or []:
            print(f"  ! {w}")
        for k, v in res["paths"].items():
            print(f"    - {k}: {v}")
        return 0

    doc = res["doc"]
    f = doc["funnel"]
    v = doc["validation"]
    print("=" * 64)
    print(f"[geo-intent-discovery] DONE ({f['clusteringMode']})")
    print(f"  Raw={f['rawCollected']} | Denoised={f['preFilteredNoise']} | Unique={f['uniqueCandidates']} | SemNoise={f['semanticNoise']}")
    gen_note = f" + {f['generatedQuestions']} agent-generated (not evidence)" if f.get("generatedQuestions") else ""
    print(f"  Clustered={f['clusteredSignals']}{gen_note} -> {f['clusterCount']} Clusters "
          f"(Effective={f['effectiveCoverageRate']}%, Total={f['totalCoverageRate']}%)")
    print(f"  Brand: awareness={f['brandAwareness']} scope={f['brandScope']} homonym={f['homonymRisk']} collision={f['nameCollision']}")
    print(f"  Validation: ok={v['ok']} errors={len(v['errors'])} warnings={len(v['warnings'])}")
    for w in f.get("collectionWarnings") or []:
        print(f"  ! {w}")
    for w in v["errors"]:
        print(f"  x {w}")
    for w in v["warnings"][:12]:
        print(f"  ~ {w}")
    if len(v["warnings"]) > 12:
        print(f"  ~ …另有 {len(v['warnings']) - 12} 条提示，见 intent_clusters.json 的 validation.warnings")
    for c in doc["clusters"]:
        first_p = (c.get("monitorPrompts") or [""])[0]
        tag = " [基线探测]" if c.get("baselineProbe") else (" [Agent生成·无搜索证据]" if c.get("generatedOnly") else "")
        print(f"    [{c['priority']}] [{c['geoCategory'][:2]}] {c['name']}{tag} ({c['signalCounts']['total']}条 · 热度{c['relativeHeat']}) -> {first_p}")
    print("  Outputs:")
    for k, path in res["paths"].items():
        print(f"    - {k}: {path}")
    return 0 if v["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
