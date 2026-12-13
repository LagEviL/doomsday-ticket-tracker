import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bms_tracker  # noqa: E402


def response(title, sid="1", avail="1", cutoff="0", date="20261217"):
    return {
        "ShowDetails": [
            {
                "Event": [
                    {
                        "EventTitle": title,
                        "ChildEvents": [
                            {
                                "EventName": f"{title} - Tamil",
                                "EventDimension": "2D",
                                "ShowTimes": [
                                    {
                                        "SessionId": sid,
                                        "ShowDateCode": date,
                                        "ShowTime": "09:00 AM",
                                        "AvailStatus": avail,
                                        "CutOffFlag": cutoff,
                                        "Attributes": "ATMOS",
                                        "ScreenName": "S1",
                                    }
                                ],
                            }
                        ],
                    }
                ]
            }
        ]
    }


class BmsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / "bms_seen.json"
        self.config = {
            "ntfy": {"server": "https://ntfy.sh", "topic": "Test_topic_1234", "priority": "urgent"},
            "movie_keywords": ["doomsday"],
            "region_code": "CHEN",
            "venues": [
                {"name": "A", "code": "AAAA"},
                {"name": "B", "code": "BBBB"},
            ],
        }

    def shows(self, **kw):
        return bms_tracker.parse_shows(response("Avengers: Doomsday", **kw))

    def test_matching_ignores_language_and_case(self):
        self.assertTrue(bms_tracker.matches_movie(self.shows()[0], ["doomsday"]))
        self.assertFalse(bms_tracker.matches_movie(bms_tracker.parse_shows(response("Other"))[0], ["doomsday"]))

    def test_bookable_rules(self):
        self.assertTrue(bms_tracker.is_bookable(self.shows(avail="1")[0]))
        self.assertTrue(bms_tracker.is_bookable(self.shows(avail="2")[0]))
        self.assertFalse(bms_tracker.is_bookable(self.shows(avail="3")[0]))
        self.assertFalse(bms_tracker.is_bookable(self.shows(cutoff="1")[0]))

    def test_alerts_once_per_show_and_persists(self):
        fetched = (["20261217"], self.shows(sid="42"))
        seen = {}
        with patch.object(bms_tracker, "fetch_venue_shows", return_value=fetched), \
             patch.object(bms_tracker, "send_ntfy") as notify:
            self.assertEqual(bms_tracker.run_check_cycle(self.config, seen, self.state), 2)
            self.assertEqual(bms_tracker.run_check_cycle(self.config, seen, self.state), 0)
        titles = [c.kwargs["title"] for c in notify.call_args_list]
        self.assertEqual(len(titles), 2)
        self.assertTrue(all("TICKETS OPEN:" in t and "Doomsday" in t for t in titles))
        self.assertEqual(len(json.loads(self.state.read_text())), 2)

    def test_unbookable_show_is_not_marked_seen(self):
        seen = {}
        with patch.object(bms_tracker, "fetch_venue_shows", return_value=([], self.shows(avail="3"))), \
             patch.object(bms_tracker, "send_ntfy") as notify:
            self.assertEqual(bms_tracker.run_check_cycle(self.config, seen, self.state), 0)
        notify.assert_not_called()
        self.assertEqual(seen, {})

    def test_failed_venue_raises_but_other_venue_still_alerts(self):
        def fake(code, region):
            if code == "AAAA":
                raise RuntimeError("blocked")
            return (["20261217"], self.shows(sid="7"))

        seen = {}
        with patch.object(bms_tracker, "fetch_venue_shows", side_effect=fake), \
             patch.object(bms_tracker, "send_ntfy") as notify:
            with self.assertRaises(bms_tracker.BmsCycleError):
                bms_tracker.run_check_cycle(self.config, seen, self.state)
        self.assertEqual(notify.call_count, 1)

    def test_failed_notification_is_retried_next_cycle(self):
        seen = {}
        self.config["venues"] = self.config["venues"][:1]
        with patch.object(bms_tracker, "fetch_venue_shows", return_value=([], self.shows(sid="9"))), \
             patch.object(bms_tracker, "send_ntfy", side_effect=RuntimeError("down")):
            with self.assertRaises(bms_tracker.BmsCycleError):
                bms_tracker.run_check_cycle(self.config, seen, self.state)
        self.assertEqual(seen, {})
        with patch.object(bms_tracker, "fetch_venue_shows", return_value=([], self.shows(sid="9"))), \
             patch.object(bms_tracker, "send_ntfy") as notify:
            self.assertEqual(bms_tracker.run_check_cycle(self.config, seen, self.state), 1)
        notify.assert_called_once()


if __name__ == "__main__":
    unittest.main()
