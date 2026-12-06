import unittest
from datetime import date

from xhs_collect import parse_card_age_days


class ParseCardAgeDaysTest(unittest.TestCase):
    def setUp(self):
        self.today = date(2026, 12, 6)

    def test_relative_day_texts(self):
        self.assertEqual(parse_card_age_days("今天", self.today), 0)
        self.assertEqual(parse_card_age_days("3小时前", self.today), 0)
        self.assertEqual(parse_card_age_days("昨天", self.today), 1)
        self.assertEqual(parse_card_age_days(" 昨天", self.today), 1)
        self.assertEqual(parse_card_age_days("前天", self.today), 2)
        self.assertEqual(parse_card_age_days("5天前", self.today), 5)
        self.assertEqual(parse_card_age_days("12 天前", self.today), 12)

    def test_week_month_year_texts(self):
        self.assertEqual(parse_card_age_days("2周前", self.today), 14)
        self.assertEqual(parse_card_age_days("半个月前", self.today), 15)
        self.assertEqual(parse_card_age_days("3个月前", self.today), 90)
        self.assertEqual(parse_card_age_days("1年前", self.today), 365)

    def test_mmdd_uses_nearest_year_and_prefers_older(self):
        # 11-05 按最近一年解释 = 2026-11-05 = 31 天
        self.assertEqual(parse_card_age_days("11-05", self.today), 31)
        # 12-07 未到 → 回退去年 = 364 天（保守往老解释）
        self.assertEqual(parse_card_age_days("12-07", self.today), 364)
        # 01-10 按今年 1 月 = 330 天
        self.assertEqual(parse_card_age_days("01-10", self.today), 330)

    def test_full_date(self):
        self.assertEqual(parse_card_age_days("2025-12-01", self.today), 370)

    def test_unparseable_returns_none(self):
        self.assertIsNone(parse_card_age_days("", self.today))
        self.assertIsNone(parse_card_age_days("刚刚发布的样子", self.today))
        self.assertIsNone(parse_card_age_days("99-99", self.today))


if __name__ == "__main__":
    unittest.main()
