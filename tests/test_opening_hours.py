import unittest
from datetime import datetime

from meet_halfway.opening_hours import opening_status, parse_opening_hours


class OpeningHoursTests(unittest.TestCase):
    def test_reads_weekday_ranges_and_multiple_windows(self) -> None:
        text = "周一至周五 10:00-14:00,16:30-22:00;周六至周日 09:00-23:30"

        self.assertEqual(parse_opening_hours(text, 0), [(600, 840), (990, 1320)])
        self.assertEqual(parse_opening_hours(text, 5), [(540, 1410)])

    def test_reads_day_lists_and_time_only_text(self) -> None:
        self.assertEqual(
            parse_opening_hours("周一,周三 10:00-22:00", 2),
            [(600, 1320)],
        )
        self.assertEqual(parse_opening_hours("周一,周三 10:00-22:00", 1), [])
        self.assertEqual(parse_opening_hours("10:00-22:00", 3), [(600, 1320)])

    def test_handles_overnight_and_all_day_text(self) -> None:
        self.assertEqual(parse_opening_hours("周一至周日 18:00-02:00", 2), [(1080, 1560)])
        self.assertEqual(parse_opening_hours("每天 24小时营业", 2), [(0, 1440)])
        self.assertEqual(parse_opening_hours("周一至周五 全天营业", 6), [])

    def test_returns_none_when_the_text_cannot_be_read(self) -> None:
        self.assertIsNone(parse_opening_hours("节假日 10:00-22:00", 0))
        self.assertIsNone(parse_opening_hours("周一至周日 10:00-22:00（节假日除外）", 0))
        self.assertIsNone(parse_opening_hours("营业时间请电话咨询", 0))
        self.assertIsNone(parse_opening_hours(None, 0))
        self.assertIsNone(parse_opening_hours("", 0))

    def test_strips_a_leading_business_hours_label(self) -> None:
        self.assertEqual(
            parse_opening_hours("营业时间：10:00-22:00", 0),
            [(600, 1320)],
        )

    def test_reports_open_closed_and_unknown(self) -> None:
        text = "周一至周日 10:00-22:00"
        monday_evening = datetime(2026, 12, 7, 18, 30)

        self.assertEqual(
            opening_status(text, monday_evening, monday_evening.replace(hour=19, minute=40)),
            "open",
        )
        self.assertEqual(
            opening_status(text, monday_evening.replace(hour=22, minute=30),
                           monday_evening.replace(hour=23, minute=0)),
            "closed",
        )
        self.assertEqual(
            opening_status(None, monday_evening, monday_evening.replace(hour=19, minute=40)),
            "unknown",
        )
        self.assertEqual(
            opening_status("节假日 10:00-22:00", monday_evening,
                           monday_evening.replace(hour=19, minute=40)),
            "unknown",
        )

    def test_checks_overnight_windows(self) -> None:
        text = "周一至周日 18:00-02:00"
        monday = datetime(2026, 12, 7, 23, 30)

        self.assertEqual(opening_status(text, monday, monday.replace(hour=23, minute=59)), "open")
        self.assertEqual(
            opening_status(text, monday.replace(day=8, hour=1, minute=30),
                           monday.replace(day=8, hour=2, minute=30)),
            "closed",
        )
