"""F3：「打卡了！」這類回報句要照 main 記錄；只有帶疑問記號的才回提示。全部 mock。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from test_commands_routing import RoutingBase  # noqa: E402

import commands  # noqa: E402

STATEMENTS = (
    "打卡了", "打卡啦", "打卡喔", "打卡吧", "打卡好了", "打卡過了", "打卡呀", "打卡了啦",
    "打卡了！", "打卡囉", "打卡啊", "打卡耶", "打卡完成", "打卡成功", "打卡成功了",
    "打卡", "打卡！",
)
QUESTIONS = (
    "打卡了嗎", "打卡了沒", "打卡了沒有", "打卡了沒有？", "打卡成功了嗎", "打卡成功了沒",
    "打卡有嗎", "打卡沒", "打卡沒有", "打卡呢", "打卡?", "打卡？", "打卡好了嗎", "打卡完成了沒",
)


class CheckinStatementVsQuestionTests(RoutingBase):
    def test_statements_are_recorded_with_main_content(self):
        for text in STATEMENTS:
            with self.subTest(text=text):
                self.h["handle_checkin"].reset_mock()
                self.assertEqual(self.run_text(text), ["<打卡>"])
                # main 把整句原文傳給 handle_checkin，內容不另外正規化
                self.h["handle_checkin"].assert_called_once_with("毛毛", text, ["讀英文"])

    def test_questions_get_hint_and_record_nothing(self):
        for text in QUESTIONS:
            with self.subTest(text=text):
                self.h["handle_checkin"].reset_mock()
                self.assertEqual(self.run_text(text), [commands._CHECKIN_HINT])
                self.h["handle_checkin"].assert_not_called()

    def test_real_content_with_question_marker_still_recorded(self):
        for text in ("打卡 跑步沒偷懶", "打卡 今天有運動嗎"):
            with self.subTest(text=text):
                self.h["handle_checkin"].reset_mock()
                self.assertEqual(self.run_text(text), ["<打卡>"])
                self.h["handle_checkin"].assert_called_once()


if __name__ == "__main__":
    unittest.main()
