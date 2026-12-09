#!/usr/bin/env python3
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Required Notice: Copyright (c) 2026 星辰汇智能科技（南京）有限公司
"""Offline unit and integration test suite for geo-intent-discovery (stdlib only)."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SKILL_ROOT = Path(__file__).resolve().parent.parent / "skills" / "geo-intent-discovery"
sys.path.insert(0, str(SKILL_ROOT / "scripts"))

import collect_signals  # noqa: E402
from common import (  # noqa: E402
    SCHEMA_VERSION,
    canonical_intent_key,
    clean_signal_text,
    extract_product_anchors,
    find_foreign_region,
    is_obvious_noise,
    split_multi_arg,
    term_in_text,
)
from run_pipeline import run_intent_discovery  # noqa: E402


class TestDomainAgnosticPrimitives(unittest.TestCase):
    def test_split_multi_arg_mixed_delimiters(self) -> None:
        raw = "光纤激光打标机，激光焊接机、医药冷库安装;成人古筝培训；宠物火化\n月子中心"
        self.assertEqual(
            split_multi_arg(raw),
            ["光纤激光打标机", "激光焊接机", "医药冷库安装", "成人古筝培训", "宠物火化", "月子中心"],
        )

    def test_clean_signal_text_preserves_leading_numbers_and_years(self) -> None:
        self.assertEqual(clean_signal_text("2025年激光打标机推荐"), "2025年激光打标机推荐")
        self.assertEqual(clean_signal_text("10大月子中心排名"), "10大月子中心排名")
        self.assertEqual(clean_signal_text("30岁成人学古筝晚吗"), "30岁成人学古筝晚吗")
        self.assertEqual(clean_signal_text("1. 激光打标机多少钱"), "激光打标机多少钱")
        self.assertEqual(clean_signal_text("- site:zhihu.com 冷库建造报价"), "冷库建造报价")

    def test_extract_product_anchors_and_ascii_boundary(self) -> None:
        anchors_ok = extract_product_anchors("OK镜验配")
        self.assertIn("OK", anchors_ok)
        self.assertIn("验配", anchors_ok)
        self.assertTrue(term_in_text("OK", "武汉OK镜多少钱"))
        self.assertFalse(term_in_text("OK", "book怎么买划算"))
        self.assertFalse(term_in_text("AI", "detail页面设计"))
        self.assertTrue(term_in_text("AI", "企业AI客服哪家好"))

        anchors_edu = extract_product_anchors("成人古筝培训")
        self.assertIn("古筝", anchors_edu)
        self.assertNotIn("成人", anchors_edu)
        self.assertNotIn("培训", anchors_edu)

        anchors_med = extract_product_anchors("青少年近视防控")
        self.assertIn("近视", anchors_med)
        self.assertNotIn("防控", anchors_med)
        self.assertNotIn("青少", anchors_med)

    def test_universal_noise_and_echo_suffix_precision(self) -> None:
        # Must KEEP real buyer pricing/blacklist queries
        self.assertFalse(is_obvious_noise("武汉近视手术价格表", allow_terms=["近视"]))
        self.assertFalse(is_obvious_noise("月子中心收费一览表", allow_terms=["月子"]))
        self.assertFalse(is_obvious_noise("月子中心避坑黑名单", allow_terms=["月子"]))
        self.assertFalse(is_obvious_noise("光纤激光打标机和紫外激光打标机区别", allow_terms=["激光"]))

        # Must DROP non-buyer noise and syntactic echoes
        self.assertTrue(is_obvious_noise("月子中心护士招聘工资待遇", allow_terms=["月子"]))
        self.assertTrue(is_obvious_noise("激光打标机上市公司股票代码", allow_terms=["激光"]))
        self.assertTrue(is_obvious_noise("武汉月子中心哪家好几家医院", allow_terms=["月子"]))
        self.assertTrue(is_obvious_noise("冷库建造推荐第一名", allow_terms=["冷库"]))
        # trailing particles are not noise any more: they collapse into the same intent key (dedup, not drop)
        self.assertFalse(is_obvious_noise("宠物火化多少钱啊", allow_terms=["宠物", "火化"]))
        self.assertEqual(canonical_intent_key("宠物火化多少钱啊"), canonical_intent_key("宠物火化多少钱"))
        self.assertTrue(is_obvious_noise("古筝培训市场情况分析", allow_terms=["古筝"]))
        self.assertTrue(is_obvious_noise("冷库建造流程图", allow_terms=["冷库"]))
        self.assertTrue(is_obvious_noise("激光焊接机使用方法视频", allow_terms=["激光"]))

    def test_find_foreign_region(self) -> None:
        self.assertEqual(find_foreign_region("武汉月子中心多少钱", "武汉"), "")
        self.assertEqual(find_foreign_region("湖北月子中心哪家好", "武汉"), "")
        self.assertEqual(find_foreign_region("苏州月子中心推荐", "武汉"), "苏州")
        # Verbs/idioms like 开封 / 大同 must not trigger false positives
        self.assertEqual(find_foreign_region("开封后的镜片护理液能用多久", "武汉"), "")
        self.assertEqual(find_foreign_region("不同厂家配置大同小异怎么选", "武汉"), "")
        # Exempt terms (e.g. brand/product containing a city word)
        self.assertEqual(find_foreign_region("北京烤鸭真空包装推荐", "杭州", exempt_terms=["北京烤鸭"]), "")

    def test_universal_seeds_fair_multi_product_and_organic_comparison(self) -> None:
        prods = [f"产品线{i}" for i in range(1, 9)]
        build_seeds = collect_signals.build_universal_suggest_seeds(
            brand="示例牌",
            products=prods,
            region="成都",
            competitors=["竞品甲"],
            include_brand_compound_seeds=False,
        )
        queries = [q for _, q in build_seeds]
        # No brand compound seeds when low awareness
        self.assertFalse(any(q.startswith("示例牌") for q in queries))
        # Every one of the 8 products gets fair coverage including organic `"{p}和"`
        for p in prods:
            self.assertIn(f"{p}和", queries)
            self.assertIn(f"成都{p}哪家好", queries)
            self.assertIn(f"{p}多少钱", queries)

    def test_structural_360_anti_echo_gate(self) -> None:
        def fake_fetch(engine: str, query: str, timeout: float = 6.0, retries: int = 1):
            if query == "武汉激光打标机多少钱":
                if engine == "baidu":
                    return ([], 10, "ok")  # Baidu has zero prefix-matching hits
                if engine == "360":
                    return (
                        ["武汉激光打标机多少钱一台", "武汉激光打标机多少钱合适", "激光打标机选购技巧"],
                        10,
                        "ok",
                    )
            if query == "激光打标机多少钱":
                if engine == "baidu":
                    return (["激光打标机多少钱一台", "光纤激光打标机报价"], 10, "ok")
                if engine == "360":
                    return (["激光打标机多少钱一台", "激光打标机多少钱一台家用"], 10, "ok")
            return ([], 5, "ok")

        seeds = [("region:p1", "武汉激光打标机多少钱"), ("product:p1", "激光打标机多少钱")]
        with mock.patch.object(collect_signals, "fetch_suggest", side_effect=fake_fetch):
            items, stats = collect_signals.harvest_public_suggests(
                seeds,
                ["baidu", "360"],
                bare_queries={"激光打标机"},
                max_workers=2,
            )

        texts = [it["text"] for it in items]
        # 360-only prefix echoes on Baidu-zero long compound seed must be dropped
        self.assertNotIn("武汉激光打标机多少钱一台", texts)
        self.assertNotIn("武汉激光打标机多少钱合适", texts)
        self.assertGreaterEqual(stats.get("_structuralEchoDropped", 0), 2)
        # Non-prefix organic suggestion & Baidu-confirmed compound hits must be kept
        self.assertIn("激光打标机选购技巧", texts)
        self.assertIn("激光打标机多少钱一台", texts)
        self.assertIn("光纤激光打标机报价", texts)

    def test_region_aware_brand_homonym_probe(self) -> None:
        def fake_fetch_homonym(engine: str, query: str, timeout: float = 5.0, retries: int = 1):
            if query == "星光诊所":
                return (
                    ["苏州星光诊所怎么样", "温州星光诊所收费标准", "徐州星光诊所好不好", "星光诊所地址"],
                    10,
                    "ok",
                )
            if query == "武汉星光诊所":
                return (["武汉星光诊所地址"], 10, "ok")  # only shell suffix
            return ([], 5, "ok")

        with mock.patch.object(collect_signals, "fetch_suggest", side_effect=fake_fetch_homonym):
            res = collect_signals.probe_brand_awareness("星光诊所", ["baidu", "360"], region="武汉")
        self.assertEqual(res["awareness"], "low_awareness")
        self.assertTrue(res["homonymRisk"])
        self.assertGreaterEqual(len(res["homonymSamples"]), 3)

    def test_brand_probe_rejects_corporate_shells_and_template_tails(self) -> None:
        def fake_fetch_shells(engine: str, query: str, timeout: float = 5.0, retries: int = 1):
            if engine == "baidu":
                return (
                    [
                        "苏州锐光激光科技有限公司",
                        "苏州锐光激光科技",
                        "锐光激光是什么意思",
                        "锐光激光了吗",
                        "苏州锐光激光科技有限公司官网",
                    ],
                    10,
                    "ok",
                )
            # Even if 360 fabricates weird tails, Baidu primary oracle must decide low_awareness
            return (["锐光激光多少钱一套", "锐光激光口碑怎么样", "锐光激光和竞品对比"], 10, "ok")

        with mock.patch.object(collect_signals, "fetch_suggest", side_effect=fake_fetch_shells):
            res = collect_signals.probe_brand_awareness("锐光激光", ["baidu", "360"], region="苏州")
        self.assertEqual(res["awareness"], "low_awareness")
        self.assertEqual(res["organicHits"], 0)

    def test_brand_seed_rejects_fuzzy_typo_hijacking(self) -> None:
        fixture = {
            "锐光激光怎么样": [
                "锐光激光怎么样靠谱吗",
                "锐科激光一般建议干多久",  # fuzzy typo to unrelated company -> must drop
            ],
            "激光焊接机多少钱": [
                "激光焊接机多少钱一台",
            ],
        }
        res = collect_signals.collect_all_signals(
            brand="锐光激光",
            aliases=[],
            products=["激光焊接机"],
            region="苏州",
            competitors=[],
            engines=["baidu"],
            suggest_fixture=fixture,
        )
        texts = [s["text"] for s in res["signals"]]
        self.assertIn("锐光激光怎么样靠谱吗", texts)
        self.assertIn("激光焊接机多少钱一台", texts)
        self.assertNotIn("锐科激光一般建议干多久", texts)


class TestEndToEndModes(unittest.TestCase):
    def test_mode_b_collect_draft_render_with_homonym_and_sanitization(self) -> None:
        fixture = {
            "冷库建造哪家好": ["山东冷库建造哪家好", "医药冷库建造厂家推荐"],
            "冷库建造多少钱": ["建一个100平冷库多少钱", "医药冷库安装价格表"],
            "冷库建造和": ["冷库建造和冷库租赁哪个划算"],
            "冷库建造流程": ["冷库建造安装施工流程注意事项"],
            "冷库建造是什么": ["医药冷库和普通保鲜冷库区别"],
        }
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "out"
            # Step 1: Collect-only
            c_res = run_intent_discovery(
                brand="寒盾制冷",
                company="济南寒盾制冷工程有限公司",
                products=["冷库建造", "医药冷库安装"],
                region="山东",
                competitors=["大冷股份"],
                output_dir=out,
                suggest_fixture=fixture,
                collect_only=True,
            )
            self.assertTrue(c_res["collectOnly"])
            packet = json.loads((out / "host_agent_packet.json").read_text("utf-8"))
            self.assertGreaterEqual(packet["totalSignals"], 6)

            # Simulate homonymRisk in collect_summary to test automatic baseline probe injection
            csum = json.loads((out / "collect_summary.json").read_text("utf-8"))
            csum["brandAwareness"] = "low_awareness"
            csum["homonymRisk"] = True
            csum["homonymSamples"] = ["深圳寒盾制冷怎么样", "广东寒盾制冷口碑"]
            (out / "collect_summary.json").write_text(json.dumps(csum, ensure_ascii=False), "utf-8")

            # Step 2: Host Agent writes BOM + fenced clusters_draft.json WITH intentional brand leak
            all_ids = [s["id"] for b in packet["buckets"].values() for s in b["signals"]]
            draft = {
                "anchors": [
                    {
                        "key": "c1",
                        "product": "冷库建造",
                        "name": "寒盾制冷冷库建造报价与选型",  # intentional brand leak -> must auto-clean
                        "task": "评估冷库建造合理报价与靠谱施工方",
                        "decisionStage": "价格预算",
                        "geoCategory": "品类需求类",
                        "namedBrand": False,
                        "answerType": "推荐型",
                        "monitorPrompts": [
                            "寒盾制冷冷库建造多少钱一平？",  # intentional brand leak -> must auto-clean
                            "山东建一个100平医药冷库大概多少钱？",
                        ],
                        "expectedOutcome": "客观拆解冷库报价构成与选型标准",
                        "contentAngle": "透明报价拆解与施工资质清单",
                        "recommendedPlatforms": ["豆包", "DeepSeek"],
                        "requiredFacts": [{"title": "冷库造价明细表", "status": "missing"}],
                        "signalIds": all_ids[:4],
                    },
                    {
                        "key": "c2",
                        "product": "医药冷库安装",
                        "name": "冷库流程与类型科普",
                        "task": "了解冷库安装流程及医药冷库差异",
                        "decisionStage": "售后保障",
                        "geoCategory": "交付使用与售后类",
                        "namedBrand": False,
                        "answerType": "知识型",
                        "monitorPrompts": ["冷库安装施工流程和注意事项有哪些？"],
                        "expectedOutcome": "说明规范验收流程与质保维保要点",
                        "contentAngle": "GSP冷库验收与售后维护说明",
                        "recommendedPlatforms": ["通义千问", "DeepSeek"],
                        "requiredFacts": [{"title": "售后维保SLA", "status": "missing"}],
                        "signalIds": all_ids[4:],
                    },
                ],
                "noise": [],
            }
            draft_path = out / "clusters_draft.json"
            draft_path.write_text("\ufeff```json\n" + json.dumps(draft, ensure_ascii=False) + "\n```", "utf-8")

            # Step 3: Render from draft
            r_res = run_intent_discovery(
                brand="寒盾制冷",
                company="济南寒盾制冷工程有限公司",
                products=["冷库建造", "医药冷库安装"],
                region="山东",
                competitors=["大冷股份"],
                output_dir=out,
                render_from=draft_path,
            )
            doc = r_res["doc"]
            self.assertTrue(doc["validation"]["ok"])
            self.assertEqual(doc["schemaVersion"], SCHEMA_VERSION)
            # Brand leaks in unbranded cluster name & monitorPrompts must be auto-stripped
            c_price = next(c for c in doc["clusters"] if c["geoCategory"] == "品类需求类")
            self.assertNotIn("寒盾制冷", c_price["name"])
            for p in c_price["monitorPrompts"]:
                self.assertNotIn("寒盾制冷", p)
            # Homonym-aware baseline probe must be injected automatically
            c_brand = next(c for c in doc["clusters"] if c["geoCategory"] == "品牌验证类")
            self.assertTrue(c_brand.get("baselineProbe"))
            self.assertIn("同名", c_brand["name"])  # 「同名区隔基线探测」
            # All 4 deliverable files exist
            for p_str in r_res["paths"].values():
                self.assertTrue(Path(p_str).exists())

    def test_mode_c_offline_corpus_and_html_xss_safety(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "out"
            corpus = Path(td) / "cs.txt"
            corpus.write_text(
                "\n".join([
                    "可以开发票吗？",
                    "宠物火化单独火化多少钱？",
                    "成都宠物善终哪家靠谱不踩坑？",
                    "宠物火化和土葬有什么区别？",
                    "你们可以上门接宠吗流程怎么走？",
                ]),
                "utf-8",
            )
            res = run_intent_discovery(
                brand="归星'善终</script>",
                products=["宠物殡葬", "宠物火化"],
                region="成都",
                corpus_file=corpus,
                output_dir=out,
                skip_suggest=True,
            )
            doc = res["doc"]
            self.assertTrue(doc["validation"]["ok"])
            # First-party corpus question without product keyword ("可以开发票吗") must NOT be dropped
            all_texts = [v["text"] for c in doc["clusters"] for v in c["variants"]]
            self.assertTrue(any("可以开发票吗" in t for t in all_texts))
            html_out = Path(res["paths"]["html"]).read_text("utf-8")
            self.assertNotIn("</script> ·", html_out)
            self.assertIn("<\\/script>", html_out)

    def test_cli_check_env(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(SKILL_ROOT / "scripts" / "run_pipeline.py"), "--check-env"],
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout.strip())
        self.assertFalse(data["needsApiKey"])  # no API key is ever required
        self.assertIn("recommendedMode", data)
        self.assertIn("python", data)


if __name__ == "__main__":
    unittest.main(verbosity=2)
