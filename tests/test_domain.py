import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from urllib.error import HTTPError
from unittest.mock import Mock, patch

os.environ.setdefault("GROQ_API_KEY", "")

from fastapi.testclient import TestClient

from backend import main

from backend.domain import (
    INSIGHT_SCHEMA,
    build_insight_facts,
    donut_segments,
    validate_insight_reply,
)


class DomainTests(unittest.TestCase):
    def test_donut_segments_sum_to_expected(self):
        segments = donut_segments(1200, 300, 500)
        self.assertEqual(
            segments["collected"] + segments["pending"] + segments["owed"],
            segments["expected"],
        )

    def test_facts_use_live_ledger_and_member_balances(self):
        facts = build_insight_facts(
            [
                {"type": "Contribution", "amount_kes": 1000, "verified_by_mpesa": True},
                {"type": "Contribution", "amount_kes": 700, "verified_by_mpesa": False},
                {"type": "Contribution", "amount_kes": 9000, "is_voided": True},
                {"type": "Fine", "amount_kes": 100, "verified_by_mpesa": False},
            ],
            [
                {"id": "m1", "name": "Amina Wanjiku", "amount_owed": 500, "months_behind": 1},
                {
                    "id": "m2",
                    "name": "Brian Otieno",
                    "amount_owed": 0,
                    "months_behind": 0,
                    "loan_balance": 400,
                    "status": "Loan outstanding",
                },
            ],
            monthly_contribution=1000,
        )
        self.assertEqual(facts["total_contributed_kes"], 1700)
        self.assertEqual(facts["top_owing_members"][0]["member"], "Amina")
        self.assertEqual(facts["verified_entries"], 1)
        self.assertEqual(facts["total_entries"], 2)
        self.assertEqual(facts["loans_outstanding_kes"], 400)
        self.assertNotIn("loans_overdue_kes", facts)

    def test_insight_discards_unsupported_numbers(self):
        reply = {
            "headline": "Collection is being monitored.",
            "insights": [
                {"text": "A member has 999 payments outstanding.", "severity": "urgent"},
                {"text": "A member needs a follow-up.", "severity": "watch"},
            ],
            "suggested_actions": ["Review the ledger with the member."],
        }
        facts = {"member_count": 2, "total_entries": 1}
        result = validate_insight_reply(reply, facts)
        self.assertEqual(len(result["insights"]), 1)
        self.assertEqual(result["insights"][0]["severity"], "watch")

    def test_invalid_headline_uses_rule_based_headline_without_discarding_content(self):
        reply = {
            "headline": "999 members paid.",
            "insights": [{"text": "A member needs a follow-up.", "severity": "watch"}],
            "suggested_actions": ["Review the ledger with the member."],
        }
        facts = {"member_count": 2, "members_behind_count": 0}
        result = validate_insight_reply(reply, facts)
        self.assertEqual(
            result["headline"], "No outstanding contribution balances are recorded."
        )
        self.assertEqual(result["insights"], reply["insights"])
        self.assertEqual(result["suggested_actions"], reply["suggested_actions"])

    def test_mpesa_regex_parser_stores_iso_dates_and_rejects_impossible_dates(self):
        valid = main.parse_received_message(
            "ABC12345 Confirmed. You have received Ksh100.00 from Amina "
            "0712345678 on 10/12/26 at 3:45 PM."
        )
        invalid = main.parse_received_message(
            "ABC12345 Confirmed. You have received Ksh100.00 from Amina "
            "0712345678 on 31/02/26 at 3:45 PM."
        )
        self.assertEqual(valid.date, "2026-12-10")
        self.assertIsNone(invalid.date)

    def test_mpesa_groq_parser_stores_iso_dates(self):
        groq_result = {
            "mpesa_code": "ABC12345",
            "amount_kes": 100,
            "payer_name": "Amina Tester",
            "payer_phone": "0712345678",
            "date": "10/12/26",
        }
        with patch.object(main, "call_groq_json", return_value=groq_result):
            self.assertEqual(main.parse_with_groq("payment").date, "2026-12-10")
        impossible_date = {**groq_result, "date": "31/02/26"}
        with patch.object(main, "call_groq_json", return_value=impossible_date):
            with self.assertRaisesRegex(ValueError, "invalid date"):
                main.parse_with_groq("payment")

    def test_groq_request_includes_json_user_agent_headers(self):
        response = Mock()
        response.read.return_value = json.dumps(
            {"choices": [{"message": {"content": "{}"}}]}
        ).encode()
        opener = patch.object(main, "urlopen")
        with patch.dict(os.environ, {"GROQ_API_KEY": "test-key"}), opener as urlopen:
            urlopen.return_value.__enter__.return_value = response
            main.call_groq_json(
                model="test-model",
                schema_name="test",
                schema={"type": "object"},
                system_prompt="",
                user_prompt="",
            )
        request = urlopen.call_args.args[0]
        self.assertEqual(request.get_header("User-agent"), "ChamaLedger/1.0")
        self.assertEqual(request.get_header("Accept"), "application/json")

    def test_insight_schema_is_strict_and_requires_every_property(self):
        self.assertFalse(INSIGHT_SCHEMA["additionalProperties"])
        self.assertEqual(set(INSIGHT_SCHEMA["required"]), set(INSIGHT_SCHEMA["properties"]))
        insight_item = INSIGHT_SCHEMA["properties"]["insights"]["items"]
        self.assertFalse(insight_item["additionalProperties"])
        self.assertEqual(set(insight_item["required"]), set(insight_item["properties"]))


class ApiWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_database_path = main.DATABASE_PATH
        main.DATABASE_PATH = Path(self.temp_dir.name) / "test.sqlite3"
        main.initialize_database()
        self.groq_mock = patch.object(
            main, "call_groq_json", side_effect=RuntimeError("Groq disabled in tests")
        )
        self.groq_mock.start()
        self.client = TestClient(main.app)

    def tearDown(self):
        self.client.close()
        self.groq_mock.stop()
        main.DATABASE_PATH = self.original_database_path
        self.temp_dir.cleanup()

    def create_member(self, joined_date: str | None = None) -> str:
        response = self.client.post(
            "/api/members",
            json={"name": "Amina Tester", "phone": "0712345678", "joined_date": joined_date},
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["id"]

    def test_expanded_sample_data_is_varied_and_repeatable(self):
        first_summary = main.load_sample_data()
        second_summary = main.load_sample_data()
        entries = main.all_ledger_entries()
        self.assertEqual(len(main.all_members()), 12)
        self.assertEqual(first_summary, second_summary)
        self.assertEqual(second_summary["ledger_count"], 65)
        self.assertEqual(second_summary["unreviewed_count"], 6)
        self.assertTrue(any(entry["type"] == "Loan given" for entry in entries))
        self.assertTrue(any(entry["type"] == "Fine" for entry in entries))
        statuses = {member["status"] for member in main.member_stats()}
        self.assertIn("Loan outstanding", statuses)
        self.assertNotIn("Loan overdue", statuses)

    def test_analytics_endpoint_returns_derived_results(self):
        response = self.client.get("/api/analytics")
        self.assertEqual(response.status_code, 200, response.text)
        analytics = response.json()
        self.assertIn("health_score", analytics)
        self.assertEqual(len(analytics["trend"]), 6)
        self.assertIn("recorded_position_kes", analytics["cash_position"])
        self.assertIn("whatsapp_claims_without_mpesa_count", analytics["reconciliation"])
        self.assertIn("grace_period_end", analytics["upcoming"])

    def test_duplicate_mpesa_code_is_rejected(self):
        message = (
            "DUPLICATE123 Confirmed. You have received Ksh100.00 from "
            "Amina Tester 0712345678 on 10/12/26 at 3:45 PM."
        )
        first = self.client.post("/api/inbox/import", json={"raw_text": message, "source": "mpesa"})
        second = self.client.post("/api/inbox/import", json={"raw_text": message, "source": "mpesa"})
        self.assertFalse(first.json()["already_imported"])
        self.assertTrue(second.json()["already_imported"])

    def test_insight_reports_each_groq_failure_category(self):
        http_error = HTTPError(
            main.GROQ_CHAT_COMPLETIONS_URL,
            403,
            "Forbidden",
            hdrs=None,
            fp=io.BytesIO(b'{"error":"Cloudflare blocked this request"}'),
        )
        failures = (
            (RuntimeError("GROQ_API_KEY is not configured"), "Groq API key is not configured"),
            (
                http_error,
                'Groq returned HTTP 403: {"error":"Cloudflare blocked this request"}',
            ),
            (TimeoutError("timed out"), "Groq request timed out"),
            (ValueError("invalid response"), "Groq returned an invalid model response"),
        )
        for error, expected in failures:
            with self.subTest(expected=expected):
                with patch.object(main, "call_groq_json", side_effect=error):
                    response = self.client.get("/api/insight?refresh=true")
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["ai_error"], expected)

    def test_analytics_endpoint_returns_derived_results(self):
        response = self.client.get("/api/analytics")
        self.assertEqual(response.status_code, 200, response.text)
        analytics = response.json()
        self.assertIn("health_score", analytics)
        self.assertEqual(len(analytics["trend"]), 6)
        self.assertIn("recorded_position_kes", analytics["cash_position"])
        self.assertIn("whatsapp_claims_without_mpesa_count", analytics["reconciliation"])
        self.assertIn("grace_period_end", analytics["upcoming"])

    def test_exact_message_without_code_is_also_rejected(self):
        message = "Payment received, but the confirmation code is missing."
        first = self.client.post(
            "/api/inbox/import", json={"raw_text": message, "source": "mpesa"}
        )
        second = self.client.post(
            "/api/inbox/import", json={"raw_text": message, "source": "mpesa"}
        )
        self.assertFalse(first.json()["already_imported"])
        self.assertTrue(second.json()["already_imported"])

    def test_inbox_item_only_enters_ledger_after_explicit_save(self):
        member_id = self.create_member()
        imported = self.client.post(
            "/api/inbox/import",
            json={"raw_text": "I paid KSh 200 on 10/12/26", "source": "whatsapp"},
        ).json()
        self.assertEqual(self.client.get("/api/state").json()["ledger"], [])
        item = imported["item"]
        saved = self.client.post(
            f"/api/inbox/{item['id']}/record",
            json={
                "amount_kes": 200,
                "date": "2026-12-10",
                "member_id": member_id,
                "type": "Contribution",
                "period_month": "2026-12",
                "method": "other",
            },
        )
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(len(self.client.get("/api/state").json()["ledger"]), 1)

    def test_dashboard_groups_collections_by_period_month(self):
        today = main.today_nairobi()
        current_month = today.strftime("%Y-%m")
        previous_month = main.shifted_month(today.year, today.month, -1).strftime("%Y-%m")
        joined_date = main.shifted_month(today.year, today.month, -2).isoformat()
        member_id = self.create_member(joined_date)
        for month, amount in ((previous_month, 250), (current_month, 100)):
            self.client.post(
                "/api/ledger",
                json={
                    "amount_kes": amount,
                    "date": f"{month}-10",
                    "member_id": member_id,
                    "type": "Contribution",
                    "period_month": month,
                    "method": "cash",
                },
            )
        this_month = self.client.get("/api/dashboard?period=month").json()
        all_time = self.client.get("/api/dashboard?period=all").json()
        self.assertEqual(this_month["segments"]["collected"], 100)
        self.assertEqual(all_time["segments"]["collected"], 350)

    def test_saved_mpesa_evidence_counts_as_verified(self):
        member_id = self.create_member()
        message = (
            "VERIFIED123 Confirmed. You have received Ksh500.00 from "
            "Amina Tester 0712345678 on 10/12/26 at 3:45 PM."
        )
        imported = self.client.post(
            "/api/inbox/import", json={"raw_text": message, "source": "mpesa"}
        ).json()["item"]
        saved = self.client.post(
            f"/api/inbox/{imported['id']}/record",
            json={
                "amount_kes": 500,
                "date": "2026-12-10",
                "member_id": member_id,
                "type": "Contribution",
                "period_month": "2026-12",
                "method": "mpesa",
            },
        )
        self.assertEqual(saved.status_code, 200, saved.text)
        member = self.client.get("/api/ledger/members").json()[0]
        self.assertEqual(member["verified_count"], 1)
        self.assertEqual(member["payment_count"], 1)
        self.assertEqual(member["verified_percent"], 100)

    def test_mpesa_import_matches_whatsapp_note_and_state_returns_iso_dates(self):
        self.create_member()
        mpesa = self.client.post(
            "/api/inbox/import",
            json={
                "raw_text": (
                    "MATCH1234 Confirmed. You have received Ksh500.00 from "
                    "Amina Tester 0712345678 on 10/12/26 at 3:45 PM."
                ),
                "source": "mpesa",
            },
        ).json()["item"]
        whatsapp = self.client.post(
            "/api/inbox/import",
            json={
                "raw_text": "Amina Tester paid KSh500 on 10/12/26",
                "source": "whatsapp",
            },
        ).json()["item"]
        state = self.client.get("/api/state")
        self.assertEqual(state.status_code, 200, state.text)
        self.assertEqual(mpesa["parsed_date"], "2026-12-10")
        whatsapp_state_item = next(
            item for item in state.json()["inbox"] if item["id"] == whatsapp["id"]
        )
        self.assertEqual(whatsapp_state_item["parsed_date"], "2026-12-10")
        self.assertIn(mpesa["id"], whatsapp_state_item["possible_matches"])

    def test_initialize_database_migrates_legacy_mpesa_dates(self):
        with main.connect_database() as connection:
            connection.execute(
                """INSERT INTO inbox_items
                (id, raw_text, source, parsed_date, created_at)
                VALUES ('legacy-date', '', 'mpesa', '10/12/26', 'now')"""
            )
            connection.execute(
                """INSERT INTO inbox_items
                (id, raw_text, source, parsed_date, created_at)
                VALUES ('legacy-invalid-date', '', 'mpesa', '31/02/26', 'now')"""
            )
        main.initialize_database()
        with main.connect_database() as connection:
            migrated = connection.execute(
                "SELECT parsed_date FROM inbox_items WHERE id = 'legacy-date'"
            ).fetchone()[0]
            invalid = connection.execute(
                "SELECT parsed_date FROM inbox_items WHERE id = 'legacy-invalid-date'"
            ).fetchone()[0]
        self.assertEqual(migrated, "2026-12-10")
        self.assertIsNone(invalid)


if __name__ == "__main__":
    unittest.main()