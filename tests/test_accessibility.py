import unittest

from meet_halfway.accessibility import classify_accessibility


class AccessibilityTests(unittest.TestCase):
    def test_marks_campus_and_institutional_canteens_as_restricted(self) -> None:
        cases = (
            ("上海大学食堂", "杨浦区某路"),
            ("XX学院学生餐厅", ""),
            ("市政府机关食堂", ""),
            ("医院职工餐厅", ""),
            ("XX公司员工食堂", ""),
            ("XX大学内咖啡厅", ""),
            ("一小卖部", "XX小学校内"),
            ("包一切馅饼(复旦大学店)", "邯郸路220号复旦大学邯郸校区逸夫楼"),
        )
        for name, address in cases:
            with self.subTest(name=name):
                self.assertEqual(
                    classify_accessibility(name, address),
                    "restricted",
                )

    def test_does_not_treat_street_names_as_institutions(self) -> None:
        self.assertNotEqual(
            classify_accessibility("大学路牛肉面", "大学路100号"),
            "restricted",
        )
        self.assertNotEqual(
            classify_accessibility("学院路咖啡", "学院路20号"),
            "restricted",
        )
        self.assertNotEqual(
            classify_accessibility(
                "上海复旦皇冠假日酒店",
                "邯郸路199号(复旦大学地铁站2号口步行350米)",
            ),
            "restricted",
        )
        self.assertNotEqual(
            classify_accessibility(
                "昌笼记嵊州美食",
                "政民路458号(同济大学附属上海市肺科医院2号门对面)",
            ),
            "restricted",
        )

    def test_keeps_public_markers_open(self) -> None:
        self.assertEqual(
            classify_accessibility("对外开放的学校食堂", "XX大学"),
            "public",
        )
        self.assertEqual(
            classify_accessibility("社区食堂", "XX路"),
            "unknown",
        )
        self.assertEqual(classify_accessibility("星巴克", "商场一层"), "unknown")


if __name__ == "__main__":
    unittest.main()
