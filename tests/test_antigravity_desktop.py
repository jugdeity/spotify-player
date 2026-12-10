import unittest
from unittest.mock import patch

from app import antigravity_desktop as desktop


QUOTA_TEXT = [
    "Gemini Models", "Weekly Limit Remaining", "It will fully refresh in 2 days, 9 hours.", "38%",
    "Five Hour Limit Remaining", "It will fully refresh in 37 minutes.", "74%",
    "Claude and GPT models", "Weekly Limit Remaining", "It will fully refresh in 5 days.", "62%",
    "Five Hour Limit Remaining", "100%",
]


class AntigravityDesktopTests(unittest.TestCase):
    def test_parses_groups_and_estimates_reset_from_displayed_countdown(self):
        groups = desktop._parse_groups(QUOTA_TEXT, 100, [])
        gemini, other = groups
        self.assertEqual([row["used"] for row in gemini["windows"]], [26, 62])
        self.assertEqual([row["used"] for row in other["windows"]], [0, 38])
        self.assertEqual(gemini["windows"][0]["resets_at"], 2320)
        self.assertIsNone(other["windows"][0]["resets_at"])
        self.assertEqual(desktop._parse_groups(QUOTA_TEXT, 105, groups), groups)

    def test_settings_closed_preserves_read_time_and_last_values(self):
        with patch.object(desktop, "_snapshot", []), patch.object(desktop, "_read_at", None), \
                patch.object(desktop, "_desktop_window", return_value=1), \
                patch.object(desktop, "_settings_text", side_effect=[QUOTA_TEXT, []]), \
                patch.object(desktop.time, "time", side_effect=[100, 105]):
            live, stale = desktop.card(), desktop.card()
        self.assertEqual((live["status"], stale["status"]), ("ok", "desktop_waiting"))
        self.assertEqual((live["updated_at"], stale["updated_at"]), (100, 100))
        self.assertEqual([g["name"] for g in stale["groups"]], ["Gemini Models", "Claude and GPT models"])
        self.assertTrue(stale["windows"][0]["reset_estimated"])
