import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

import tracker


THEATRE = {
    "name": "V EPIQ",
    "url": "https://www.district.in/movies/v-epiq-CD18460",
}
PAYLOAD = {
    "meta": {
        "cinema": {"id": 18460},
        "groupedMovies": [{
            "label": "Avengers: Doomsday",
            "languageFormatGroups": [{"fmtGrpId": "film-en", "lang": "English"}],
        }],
    },
    "data": {"sessionDates": ["2026-12-17", "2026-12-18"]},
    "pageData": {"sessions": [{
        "sid": "session-1", "fid": "FILM-EN", "showDate": "2026-12-17",
        "showTimeText": "06:20 PM", "scrnFmt": "2D", "premiumLabel": "EPIQ",
        "avail": 500, "total": 656,
    }]},
}


class TrackerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state_path = Path(self.temp.name) / "seen.json"
        self.config = {
            "ntfy": {"server": "https://ntfy.sh", "topic": "unit-test-topic"},
            "movie_keywords": ["doomsday"], "theatres": [THEATRE],
        }

    def shows(self):
        return tracker.parse_api_sessions(copy.deepcopy(PAYLOAD), "18460")

    def test_api_joins_movie_names_and_languages_to_sessions(self):
        dates, shows = self.shows()
        self.assertEqual(dates, ["2026-12-17", "2026-12-18"])
        self.assertEqual(shows[0]["movie"], "Avengers: Doomsday")
        self.assertEqual(shows[0]["lang"], "English")
        self.assertTrue(tracker.matches_filters(shows[0], ["doomsday"], ["epiq"]))

    def test_missing_api_fields_fail_instead_of_reporting_no_matches(self):
        for field in ["meta", "pageData", "data"]:
            payload = copy.deepcopy(PAYLOAD)
            del payload[field]
            with self.subTest(field=field), self.assertRaises(ValueError):
                tracker.parse_api_sessions(payload, "18460")

    def test_wrong_cinema_and_unknown_movie_are_rejected(self):
        with self.assertRaises(ValueError):
            tracker.parse_api_sessions(PAYLOAD, "999")
        payload = copy.deepcopy(PAYLOAD)
        payload["pageData"]["sessions"][0]["fid"] = "unrecognised"
        with self.assertRaises(ValueError):
            tracker.parse_api_sessions(payload, "18460")

    def test_valid_empty_schedule_is_successful(self):
        payload = copy.deepcopy(PAYLOAD)
        payload["meta"]["groupedMovies"] = []
        payload["data"]["sessionDates"] = []
        payload["pageData"]["sessions"] = []
        self.assertEqual(tracker.parse_api_sessions(payload, "18460"), ([], []))

    def test_fetches_additional_and_explicit_dates_without_duplicates(self):
        dates, shows = self.shows()
        next_show = {**shows[0], "sid": "session-2", "date": "2026-12-18"}
        with patch.object(tracker, "fetch_theatre_sessions", side_effect=[
            (dates, shows), (dates, shows + [next_show]), (dates, []),
        ]) as fetch, patch.object(tracker.time, "sleep"):
            _, actual = tracker.fetch_all_theatre_shows(THEATRE["url"], ["2026-12-18", "2026-12-19"])
        self.assertEqual([s["sid"] for s in actual], ["session-1", "session-2"])
        self.assertEqual([c.args for c in fetch.call_args_list], [
            (THEATRE["url"],), (THEATRE["url"], "2026-12-18"), (THEATRE["url"], "2026-12-19"),
        ])

    def test_dated_api_request_uses_cinema_id_and_date(self):
        with patch.object(tracker, "fetch_api", return_value=PAYLOAD) as fetch:
            tracker.fetch_theatre_sessions(THEATRE["url"] + "?fromdate=ignored", "2026-12-17")
        fetch.assert_called_once_with("v1/cinema/sessions", {
            "meta": "1", "reqData": "1", "cinemaId": "18460", "date": "2026-12-17",
        })

    def test_transient_api_errors_retry_but_access_denial_does_not(self):
        transient = urllib.error.HTTPError("https://api.edition.in", 503, "Unavailable", {}, None)
        with patch.object(tracker, "fetch_html", side_effect=[transient, '{"data": {}}']) as fetch, \
             patch.object(tracker.time, "sleep"):
            self.assertEqual(tracker.fetch_api("v3/cinemas", {"city": "chennai"}), {"data": {}})
            self.assertEqual(fetch.call_count, 2)
        blocked = urllib.error.HTTPError("https://api.edition.in", 403, "Forbidden", {}, None)
        with patch.object(tracker, "fetch_html", side_effect=blocked) as fetch:
            with self.assertRaises(urllib.error.HTTPError):
                tracker.fetch_api("v3/cinemas", {"city": "chennai"})
            self.assertEqual(fetch.call_count, 1)

    def test_directory_discovery_excludes_grand_mall_and_deduplicates_rules(self):
        self.config["theatres"] = []
        self.config["theatre_discovery"] = [
            {"directory_url": "https://www.district.in/movies/cinemas-in-chennai",
             "match_all_keywords": ["pvr"], "match_any_keywords": ["velachery", "xb"],
             "exclude_keywords": ["grand mall", "grand-mall"], "notify_when_listed": True},
            {"directory_url": "https://www.district.in/movies/cinemas-in-chennai",
             "match_any_keywords": ["xb mall"], "notify_when_listed": True},
        ]
        payload = {"data": {"cinemas": [
            {"id": 101, "name": "PVR Grand Mall, Velachery"},
            {"id": 102, "name": "PVR XB Mall, Velachery"},
        ]}}
        seen = {}
        with patch.object(tracker, "fetch_api", return_value=payload) as fetch, \
             patch.object(tracker, "fetch_all_theatre_shows", return_value=([], [])) as shows, \
             patch.object(tracker, "send_ntfy") as notify:
            tracker.run_check_cycle(self.config, seen, self.state_path)
            tracker.run_check_cycle(self.config, seen, self.state_path)
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(shows.call_count, 2)
        self.assertIn("-CD102", shows.call_args.args[0])
        notify.assert_called_once()
        self.assertIn("NEW THEATRE LIVE", notify.call_args.kwargs["title"])

    def test_blocked_directory_does_not_prevent_known_theatre_checks_but_fails_cycle(self):
        self.config["theatre_discovery"] = [{"directory_url": "https://www.district.in/movies/cinemas-in-chennai"}]
        with patch.object(tracker, "fetch_directory_entries", side_effect=ValueError("blocked")), \
             patch.object(tracker, "fetch_all_theatre_shows", return_value=([], [])) as shows:
            with self.assertRaises(tracker.CheckCycleError):
                tracker.run_check_cycle(self.config, {}, self.state_path)
            shows.assert_called_once()

    def test_empty_directory_is_not_treated_as_theatre_not_yet_listed(self):
        with patch.object(tracker, "fetch_api", return_value={"data": {"cinemas": []}}):
            with self.assertRaises(ValueError):
                tracker.fetch_directory_entries("https://www.district.in/movies/cinemas-in-chennai")

    def test_ticket_alert_persists_state_and_does_not_repeat(self):
        seen = {}
        with patch.object(tracker, "fetch_all_theatre_shows", return_value=self.shows()), \
             patch.object(tracker, "send_ntfy") as notify:
            self.assertEqual(tracker.run_check_cycle(self.config, seen, self.state_path), 1)
            self.assertEqual(tracker.run_check_cycle(self.config, seen, self.state_path), 0)
        notify.assert_called_once()
        self.assertIn("TICKETS OPEN:", notify.call_args.kwargs["title"])
        self.assertEqual(json.loads(self.state_path.read_text()), seen)

    def test_failed_notification_is_not_marked_sent(self):
        seen = {}
        with patch.object(tracker, "fetch_all_theatre_shows", return_value=self.shows()), \
             patch.object(tracker, "send_ntfy", side_effect=RuntimeError("ntfy unavailable")):
            with self.assertRaises(tracker.CheckCycleError):
                tracker.run_check_cycle(self.config, seen, self.state_path)
        self.assertEqual(seen, {})
        self.assertFalse(self.state_path.exists())

    def test_successful_alert_is_saved_even_when_another_theatre_fails(self):
        self.config["theatres"].append({"name": "Another theatre", "url": "https://www.district.in/movies/other-CD999"})
        seen = {}
        with patch.object(tracker, "fetch_all_theatre_shows", side_effect=[self.shows(), ValueError("blocked")]), \
             patch.object(tracker, "send_ntfy") as notify:
            with self.assertRaises(tracker.CheckCycleError):
                tracker.run_check_cycle(self.config, seen, self.state_path)
        notify.assert_called_once()
        self.assertEqual(json.loads(self.state_path.read_text()), seen)
        self.assertEqual(len(seen), 1)

    def test_nonmatching_movie_does_not_send_an_alert(self):
        dates, shows = self.shows()
        shows[0]["movie"] = "Another movie"
        with patch.object(tracker, "fetch_all_theatre_shows", return_value=(dates, shows)), \
             patch.object(tracker, "send_ntfy") as notify:
            self.assertEqual(tracker.run_check_cycle(self.config, {}, self.state_path), 0)
        notify.assert_not_called()

    def test_sold_out_or_unopened_session_alerts_when_the_same_session_becomes_bookable(self):
        dates, shows = self.shows()
        unavailable = [{**shows[0], "avail": 0, "status_color": "D"}]
        opened = [{**shows[0], "avail": 200, "status_color": "G"}]
        seen = {}
        with patch.object(tracker, "fetch_all_theatre_shows", side_effect=[
            (dates, unavailable), (dates, opened), (dates, opened),
        ]), patch.object(tracker, "send_ntfy") as notify:
            self.assertEqual(tracker.run_check_cycle(self.config, seen, self.state_path), 0)
            self.assertEqual(seen, {})
            notify.assert_not_called()
            self.assertEqual(tracker.run_check_cycle(self.config, seen, self.state_path), 1)
            self.assertEqual(tracker.run_check_cycle(self.config, seen, self.state_path), 0)
        notify.assert_called_once()

    def test_unknown_availability_and_disabled_sessions_do_not_raise_ticket_alarm(self):
        for show in [
            {"avail": None}, {"avail": "unknown"}, {"avail": -1},
            {"avail": 10, "booking_disabled": True}, {"avail": 10, "status_color": "D"},
            {"avail": 10, "seat_status": "Sold Out"},
        ]:
            with self.subTest(show=show):
                self.assertFalse(tracker.is_bookable(show))
        self.assertTrue(tracker.is_bookable({"avail": None, "status_color": "G"}))
        self.assertTrue(tracker.is_bookable({"avail": 10, "status_color": "R"}))

    def test_all_targets_alert_on_doomsday_booking_opening_including_new_xb_mall(self):
        with open("config.json", encoding="utf-8") as source:
            config = json.load(source)
        config["ntfy"] = self.config["ntfy"]
        dates, shows = self.shows()
        city = {"data": {"cinemas": [
            {"id": 101, "name": "PVR Grand Mall, Velachery"},
            {"id": 102, "name": "PVR Velachery, Chennai"},
        ]}}
        seen = {}
        with patch.object(tracker, "fetch_api", return_value=city), \
             patch.object(tracker, "fetch_all_theatre_shows", return_value=(dates, shows)), \
             patch.object(tracker, "send_ntfy") as notify:
            self.assertEqual(tracker.run_check_cycle(config, seen, self.state_path), 4)
            self.assertEqual(tracker.run_check_cycle(config, seen, self.state_path), 0)
        titles = [call.kwargs["title"] for call in notify.call_args_list]
        self.assertEqual(len(titles), 5)
        self.assertTrue(any("TICKETS OPEN:" in title and "V EPIQ" in title for title in titles))
        self.assertTrue(any("TICKETS OPEN:" in title and "Rakki" in title for title in titles))
        self.assertTrue(any("TICKETS OPEN:" in title and "Vettri" in title for title in titles))
        self.assertTrue(any("TICKETS OPEN:" in title and "PVR Velachery" in title for title in titles))
        self.assertTrue(any("NEW THEATRE LIVE:" in title for title in titles))
        self.assertFalse(any("Grand Mall" in title for title in titles))

    def test_missing_secret_fails_before_any_network_check(self):
        self.config["ntfy"]["topic"] = "set-via-github-secret"
        with patch("sys.argv", ["tracker.py", "--once"]), \
             patch.object(tracker, "load_config", return_value=self.config), \
             patch.object(tracker, "run_check_cycle") as check:
            self.assertEqual(tracker.main(), 1)
        check.assert_not_called()

    def test_local_polling_continues_after_an_incomplete_cycle(self):
        with patch("sys.argv", ["tracker.py"]), \
             patch.object(tracker, "load_config", return_value=self.config), \
             patch.object(tracker, "load_seen_state", return_value={}), \
             patch.object(tracker, "run_check_cycle", side_effect=[tracker.CheckCycleError("blocked"), 0]) as check, \
             patch.object(tracker.time, "sleep", side_effect=[None, KeyboardInterrupt]):
            with self.assertRaises(KeyboardInterrupt):
                tracker.main()
        self.assertEqual(check.call_count, 2)

    def test_once_and_list_modes_exit_nonzero_on_incomplete_check(self):
        for flag in ["--once", "--list-current"]:
            with self.subTest(flag=flag), patch("sys.argv", ["tracker.py", flag]), \
                 patch.object(tracker, "load_config", return_value=self.config), \
                 patch.object(tracker, "load_seen_state", return_value={}), \
                 patch.object(tracker, "run_check_cycle", side_effect=tracker.CheckCycleError("403")):
                self.assertEqual(tracker.main(), 1)

    def test_test_alert_contains_real_alarm_trigger_without_changing_seen_state(self):
        with patch("sys.argv", ["tracker.py", "--test-notify"]), \
             patch.object(tracker, "load_config", return_value=self.config), \
             patch.object(tracker, "send_ntfy") as notify, \
             patch.object(tracker, "save_seen_state") as save:
            self.assertEqual(tracker.main(), 0)
        self.assertIn("TICKETS OPEN", notify.call_args.kwargs["title"])
        self.assertIn("TICKETS OPEN", notify.call_args.kwargs["message"])
        self.assertIn("DUMMY", notify.call_args.kwargs["message"])
        save.assert_not_called()


if __name__ == "__main__":
    unittest.main()
