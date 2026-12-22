import unittest
from datetime import date

from backend.analytics import build_analytics


class AnalyticsTests(unittest.TestCase):
    def setUp(self):
        self.members = [
            {"id": "a", "name": "Amina Wafula", "joined_date": "2026-01-01", "active": 1},
            {"id": "b", "name": "Brian Otieno", "joined_date": "2026-01-01", "active": 1},
            {"id": "c", "name": "Caro Njeri", "joined_date": "2026-01-01", "active": 1},
            {"id": "d", "name": "Dayo Kamau", "joined_date": "2026-01-01", "active": 1},
        ]
        monthly_amounts = {
            "a": [100, 100, 100, 100, 100, 100],
            "b": [50, 50, 50, 50, 50, 50],
            "c": [200, 200, 200, 100, 50, 0],
            "d": [50, 50, 50, 50, 50, 100],
        }
        months = ["2026-01", "2026-02", "2026-03", "2026-04", "2026-05", "2026-06"]
        self.entries = []
        self.evidence = []
        for member_id, amounts in monthly_amounts.items():
            for month, amount in zip(months, amounts):
                if amount <= 0:
                    continue
                entry_id = f"{member_id}-{month}"
                self.entries.append({
                    "id": entry_id,
                    "date": f"{month}-05",
                    "period_month": month,
                    "member_id": member_id,
                    "type": "Contribution",
                    "amount_kes": amount,
                    "evidence_ids": [entry_id] if member_id == "a" else [],
                    "is_voided": 0,
                })
                if member_id == "a":
                    self.evidence.append({
                        "id": entry_id,
                        "source": "mpesa",
                        "parsed_member_id": "a",
                        "parsed_amount": amount,
                        "parsed_date": f"{month}-05",
                    })
        self.entries.extend([
            {
                "id": "loan",
                "date": "2026-06-05",
                "period_month": "2026-06",
                "member_id": "a",
                "type": "Loan given",
                "amount_kes": 400,
                "evidence_ids": [],
                "is_voided": 0,
            },
            {
                "id": "repayment",
                "date": "2026-06-06",
                "period_month": "2026-06",
                "member_id": "a",
                "type": "Loan repayment",
                "amount_kes": 100,
                "evidence_ids": [],
                "is_voided": 0,
            },
            {
                "id": "fine",
                "date": "2026-06-06",
                "period_month": "2026-06",
                "member_id": "b",
                "type": "Fine",
                "amount_kes": 50,
                "evidence_ids": [],
                "is_voided": 0,
            },
            {
                "id": "voided",
                "date": "2026-06-06",
                "period_month": "2026-06",
                "member_id": "a",
                "type": "Contribution",
                "amount_kes": 9999,
                "evidence_ids": [],
                "is_voided": 1,
            },
        ])
        self.evidence.extend([
            {
                "id": "claim-matched",
                "source": "whatsapp",
                "parsed_member_id": "a",
                "parsed_amount": 100,
                "parsed_date": "2026-06-06",
            },
            {
                "id": "claim-unmatched",
                "source": "whatsapp",
                "parsed_member_id": "b",
                "parsed_amount": 50,
                "parsed_date": "2026-06-05",
            },
        ])
        self.inbox = [
            {
                **self.evidence[-2],
                "state": "unreviewed",
            },
            {
                **self.evidence[-1],
                "state": "unreviewed",
            },
        ]

    def get_analytics(self, today=date(2026, 7, 9)):
        return build_analytics(
            self.entries,
            self.members,
            {"monthly_contribution": 100, "due_day": 5, "grace_days": 5},
            self.inbox,
            self.evidence,
            today,
        )

    def test_forecast_health_cash_and_trend_are_derived_from_ledger(self):
        analytics = self.get_analytics()
        self.assertEqual(analytics["forecast"]["target_kes"], 400)
        self.assertEqual(analytics["forecast"]["forecast_kes"], 333.33)
        self.assertEqual(analytics["forecast"]["collected_so_far_kes"], 0)
        self.assertEqual(analytics["health_score"]["score"], 61)
        self.assertEqual(analytics["health_score"]["collection_rate_percent"], 83.3)
        self.assertEqual(analytics["health_score"]["verified_contribution_share_percent"], 30.0)
        self.assertEqual(analytics["health_score"]["on_time_payment_rate_percent"], 45.8)
        self.assertEqual(analytics["cash_position"]["recorded_position_kes"], 1750)
        self.assertEqual(analytics["cash_position"]["loans_outstanding_kes"], 300)
        self.assertEqual(analytics["cash_position"]["loans_outstanding_share_percent"], 17.1)
        self.assertEqual(len(analytics["trend"]), 6)
        self.assertEqual(analytics["trend"][-2], {
            "month": "2026-06",
            "expected_kes": 400,
            "collected_kes": 250,
        })

    def test_member_patterns_reconciliation_and_upcoming_dates(self):
        analytics = self.get_analytics()
        patterns = analytics["member_patterns"]
        self.assertEqual(
            next(item for item in patterns["on_time_streaks"] if item["member_id"] == "a")["months"],
            6,
        )
        self.assertIn("b", [item["member_id"] for item in patterns["consistently_partial_payers"]])
        self.assertIn("c", [item["member_id"] for item in patterns["slipping"]])
        self.assertIn("d", [item["member_id"] for item in patterns["recovered"]])
        reconciliation = analytics["reconciliation"]
        self.assertEqual(reconciliation["unreviewed_inbox_items"], 2)
        self.assertEqual(reconciliation["unverified_entries"], 20)
        self.assertEqual(reconciliation["whatsapp_claims_without_mpesa_count"], 1)
        self.assertEqual(analytics["upcoming"], {
            "cycle_month": "2026-07",
            "next_due_date": "2026-07-05",
            "grace_period_end": "2026-07-10",
            "days_until_due": 0,
            "days_until_grace_end": 1,
        })

    def test_upcoming_moves_to_next_cycle_after_grace_period(self):
        analytics = self.get_analytics(date(2026, 7, 20))
        self.assertEqual(analytics["upcoming"]["next_due_date"], "2026-08-05")
        self.assertEqual(analytics["upcoming"]["grace_period_end"], "2026-08-10")
        self.assertEqual(analytics["upcoming"]["days_until_due"], 16)
        self.assertEqual(analytics["upcoming"]["days_until_grace_end"], 21)


if __name__ == "__main__":
    unittest.main()
