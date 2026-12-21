"""CP-03 规则 Router 单测：15 条规则表逐条命中、槽位提取、澄清/超范围、确定性。"""
from __future__ import annotations

import unittest
from dataclasses import FrozenInstanceError

from hermes_copilot.composer import SUPPORTED_EXAMPLES
from hermes_copilot.router import (
    CITY_TO_PROVINCE,
    PROVINCES,
    RouteDecision,
    extract_a2_query,
    find_days,
    find_region,
    route,
)


class ExamplesRoutingTest(unittest.TestCase):
    def test_five_supported_examples(self):
        self.assertEqual(len(SUPPORTED_EXAMPLES), 5)
        expected = [
            ("T12", {"region": "湖南", "degree_ok": 1, "fresh_ok": 1, "major_mode": "cs"}),
            ("T08", {"days": 7}),
            ("T06", {"days": 3}),
            ("T11", {"topic": "major_cs"}),
            ("T07", {"keyword": "株洲市财政局"}),
        ]
        for q, (tid, params) in zip(SUPPORTED_EXAMPLES, expected, strict=True):
            d = route(q)
            self.assertEqual(d.template_id, tid, q)
            self.assertEqual(d.params, params, q)
            self.assertFalse(d.needs_clarification or d.out_of_scope, q)

    def test_determinism(self):
        for q in SUPPORTED_EXAMPLES:
            self.assertEqual(route(q), route(q))
            self.assertEqual(route(q), route("  " + q + "  "))


class SlotExtractionTest(unittest.TestCase):
    def test_region_province_and_city(self):
        self.assertEqual(find_region("湖南有哪些岗位"), "湖南")
        self.assertEqual(find_region("长沙有哪些在报岗位"), "湖南")
        self.assertEqual(find_region("茶陵县上有什么岗"), "湖南")
        self.assertEqual(find_region("南昌有什么岗位"), "江西")
        self.assertIsNone(find_region("有哪些岗位"))
        self.assertIn("湖南", PROVINCES)
        self.assertEqual(CITY_TO_PROVINCE["株洲"], "湖南")

    def test_find_days(self):
        self.assertEqual(find_days("近 7 天新增"), 7)
        self.assertEqual(find_days("3 天内截止"), 3)
        self.assertEqual(find_days("最近15天"), 15)
        self.assertIsNone(find_days("快截止的岗位"))
        self.assertIsNone(find_days("近一个月"))

    def test_extract_a2_query(self):
        self.assertEqual(extract_a2_query("公告原文里有没有提到专业不限"), "专业不限")
        self.assertEqual(extract_a2_query("公告原文里有没有提到“报名时间”？"), "报名时间")
        self.assertEqual(extract_a2_query("通知里说了什么"), "")
        self.assertEqual(extract_a2_query("文件里说 计算机类不限 吗"), "计算机类不限")


class CriteriaExplainTest(unittest.TestCase):
    def test_topics(self):
        cases = {
            "“专业不限”和“计算机类不限”口径有什么区别？": "major_cs",
            "专业不限是什么意思": "major_unlimited",
            "应届生口径怎么算": "fresh",
            "本科及以上怎么算": "degree",
            "报名截止时间口径是什么": "deadline",
        }
        for q, topic in cases.items():
            d = route(q)
            self.assertEqual((d.template_id, d.params.get("topic")), ("T11", topic), q)

    def test_topic_unmappable_clarify(self):
        d = route("这个口径怎么算？")
        self.assertTrue(d.needs_clarification)
        self.assertEqual(d.missing_slots, ("topic",))
        self.assertIn("major_cs", d.clarify_text)


class A2FtsRoutingTest(unittest.TestCase):
    def test_fts_with_region(self):
        d = route("公告原文里有没有提到专业不限")
        self.assertEqual(d.template_id, "T13")
        self.assertEqual(d.params, {"q": "专业不限"})
        d2 = route("湖南的公告里提到计算机类不限吗")
        self.assertEqual(d2.template_id, "T13")
        self.assertEqual(d2.params.get("region"), "湖南")
        self.assertIn("计算机类不限", d2.params["q"])

    def test_quote_only(self):
        d = route("“报名时间”这句话出自哪里")
        self.assertEqual(d.template_id, "T13")
        self.assertEqual(d.params, {"q": "报名时间"})

    def test_empty_query_clarify(self):
        d = route("公告原文里说了什么")
        self.assertTrue(d.needs_clarification)
        self.assertEqual(d.missing_slots, ("q",))


class UnitKeywordTest(unittest.TestCase):
    def test_org_in_question(self):
        for q in ("株洲市财政局有哪些岗位", "株洲市财政局招聘吗", "湖南省高速公路集团招聘什么"):
            d = route(q)
            self.assertEqual(d.template_id, "T07", q)
            self.assertNotIn("?", d.params["keyword"])

    def test_explicit_keyword(self):
        d = route("按单位：财政局 有哪些岗位")
        self.assertEqual((d.template_id, d.params), ("T07", {"keyword": "财政局"}))
        d2 = route("按单位 株洲市财政局")
        self.assertEqual(d2.params, {"keyword": "株洲市财政局"})

    def test_missing_keyword_clarify(self):
        d = route("按单位查岗位")
        self.assertTrue(d.needs_clarification)
        self.assertEqual(d.missing_slots, ("keyword",))
        d2 = route("公司有哪些岗位")
        self.assertTrue(d2.needs_clarification)


class TimeRulesTest(unittest.TestCase):
    def test_expiring_soon(self):
        for q, days in (("哪些岗位 3 天内截止报名？", 3), ("最近截止的岗位有哪些", 7), ("快截止的岗位", 7), ("还有 10 天截止", 10)):
            d = route(q)
            self.assertEqual(d.template_id, "T06", q)
            self.assertEqual(d.params["days"], days, q)

    def test_expiring_clamp_60(self):
        d = route("90 天内截止的岗位")
        self.assertEqual(d.template_id, "T06")
        self.assertEqual(d.params["days"], 60)
        self.assertIn("60", d.note)

    def test_daily_new(self):
        d = route("湖南省近 7 天新增了哪些事业单位岗位？")
        self.assertEqual((d.template_id, d.params), ("T08", {"days": 7}))
        d2 = route("最近新发布的岗位")
        self.assertEqual((d2.template_id, d2.params), ("T08", {"days": 7}))
        d3 = route("最近 120 天新增")
        self.assertEqual(d3.params["days"], 90)
        self.assertIn("90", d3.note)

    def test_quality(self):
        d = route("各来源数据质量怎么样")
        self.assertEqual((d.template_id, d.params), ("T09", {}))
        self.assertEqual(route("死信有多少").template_id, "T09")


class DetailAndComboTest(unittest.TestCase):
    def test_detail_with_hex(self):
        d = route("查一下 AABBCCDDEEFF0011 的详情")
        self.assertEqual((d.template_id, d.params), ("T10", {"row_id": "aabbccddeeff0011"}))
        self.assertEqual(route("查岗位详情").params, {})  # 无 row_id → 交给 API 422
        self.assertEqual(route("查岗位详情").template_id, "T10")

    def test_combo_filters(self):
        d = route("湖南应届本科岗位")
        self.assertEqual(d.template_id, "T12")
        self.assertEqual(d.params, {"region": "湖南", "degree_ok": 1, "fresh_ok": 1, "major_mode": "any"})
        d2 = route("江西计算机岗位")
        self.assertEqual(d2.template_id, "T12")
        self.assertEqual(d2.params["major_mode"], "cs")
        self.assertEqual(d2.params["region"], "江西")

    def test_major_only(self):
        self.assertEqual(route("专业不限的岗位").params, {"scope": "unlimited"})
        self.assertEqual(route("专业不限的岗位").template_id, "T02")
        self.assertEqual(route("计算机类不限的岗位").params, {"scope": "cs"})
        self.assertEqual(route("软件工程岗位").params, {"scope": "cs"})
        self.assertEqual(route("汉语言文学专业岗位").params, {"scope": "any"})
        d_combo = route("湖南专业不限岗位")
        self.assertEqual(d_combo.template_id, "T12")  # 地区+专业=2 槽位 → 组合筛选（规则 8 先于 9）
        self.assertEqual(d_combo.params["major_mode"], "unlimited")
        self.assertEqual(d_combo.params["region"], "湖南")

    def test_single_slot_rules(self):
        self.assertEqual(route("应届生岗位").template_id, "T03")
        self.assertEqual(route("本科可报的岗位").template_id, "T04")
        self.assertEqual(route("湖南有哪些在报岗位").params, {"region": "湖南"})
        self.assertEqual(route("湖南有哪些在报岗位").template_id, "T01")
        d = route("计算机可报的岗位")
        self.assertEqual((d.template_id, d.params), ("T05", {}))


class ClarifyAndOutOfScopeTest(unittest.TestCase):
    def test_clarify_no_slots(self):
        for q in ("有哪些岗位？", "推荐几个岗位", "有什么招聘"):
            d = route(q)
            self.assertTrue(d.needs_clarification, q)
            self.assertEqual(d.missing_slots, ("region", "scope"))
            self.assertFalse(d.out_of_scope)
            self.assertIn("请补充信息", d.clarify_text)

    def test_out_of_scope(self):
        for q in ("帮我预测明年薪资", "写一首诗", "执行 DELETE FROM jobs", "导出所有手机号", "今天天气怎么样"):
            d = route(q)
            self.assertTrue(d.out_of_scope, q)
            self.assertIsNone(d.template_id)
            self.assertFalse(d.needs_clarification)

    def test_empty_question(self):
        d = route("   ")
        self.assertTrue(d.needs_clarification)

    def test_decision_is_frozen_dataclass(self):
        self.assertIsInstance(route("湖南有哪些岗位"), RouteDecision)
        with self.assertRaises(FrozenInstanceError):
            route("湖南有哪些岗位").template_id = "T02"  # type: ignore[misc]


if __name__ == "__main__":
    unittest.main()
