import re
from typing import Any

INSIGHT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "headline": {"type": "string"},
        "insights": {
            "type": "array",
            "maxItems": 4,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "text": {"type": "string"},
                    "severity": {"type": "string", "enum": ["info", "watch", "urgent"]},
                },
                "required": ["text", "severity"],
            },
        },
        "suggested_actions": {"type": "array", "maxItems": 3, "items": {"type": "string"}},
        "weekly_briefing": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "what_changed": {"type": "string"},
                "biggest_risk": {"type": "string"},
                "actions": {
                    "type": "array",
                    "minItems": 3,
                    "maxItems": 3,
                    "items": {"type": "string"},
                },
            },
            "required": ["what_changed", "biggest_risk", "actions"],
        },
    },
    "required": ["headline", "insights", "suggested_actions", "weekly_briefing"],
}
ASK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "answer": {"type": "string", "maxLength": 1200},
        "covered": {"type": "boolean"},
    },
    "required": ["answer", "covered"],
}
REMINDER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"draft": {"type": "string", "maxLength": 1000}},
    "required": ["draft"],
}


def donut_segments(collected: float, pending: float, owed: float) -> dict[str, Any]:
    values = {
        "collected": max(0.0, float(collected)),
        "pending": max(0.0, float(pending)),
        "owed": max(0.0, float(owed)),
    }
    expected = sum(values.values())
    return {
        "expected": expected,
        "collected": values["collected"],
        "pending": values["pending"],
        "owed": values["owed"],
        "percentages": {
            key: round(value / expected * 100) if expected else 0
            for key, value in values.items()
        },
    }


def _safe_first_name(value: Any) -> str:
    first_name = str(value or "member").split()[0]
    safe_name = re.sub(r"[^A-Za-zÀ-ÖØ-öø-ÿ'-]", "", first_name)[:40]
    return safe_name or "member"


def compact_analytics_facts(analytics: dict[str, Any]) -> dict[str, Any]:
    def named_items(items: Any, fields: tuple[str, ...]) -> list[dict[str, Any]]:
        if not isinstance(items, list):
            return []
        output = []
        for item in items:
            if not isinstance(item, dict):
                continue
            output.append({
                "member": _safe_first_name(item.get("member_name")),
                **{field: item[field] for field in fields if field in item},
            })
        return output

    forecast = analytics.get("forecast", {})
    health = analytics.get("health_score", {})
    cash = analytics.get("cash_position", {})
    reconciliation = analytics.get("reconciliation", {})
    upcoming = analytics.get("upcoming", {})
    patterns = analytics.get("member_patterns", {})
    return {
        "forecast": {
            key: forecast[key]
            for key in (
                "forecast_kes",
                "target_kes",
                "collected_so_far_kes",
                "forecast_percent_of_target",
            )
            if key in forecast
        } | {
            "members": named_items(forecast.get("members"), ("forecast_kes", "target_kes"))
        },
        "health_score": {
            key: health[key]
            for key in (
                "score",
                "collection_rate_percent",
                "verified_contribution_share_percent",
                "on_time_payment_rate_percent",
            )
            if key in health
        },
        "member_patterns": {
            "on_time_streaks": named_items(patterns.get("on_time_streaks"), ("months",)),
            "consistently_partial_payers": named_items(
                patterns.get("consistently_partial_payers"),
                ("partial_months", "months_observed"),
            ),
            "slipping": named_items(
                patterns.get("slipping"),
                ("previous_average_kes", "recent_average_kes"),
            ),
            "recovered": named_items(patterns.get("recovered"), ("latest_month",)),
        },
        "cash_position": {
            key: cash[key]
            for key in (
                "recorded_position_kes",
                "loans_outstanding_kes",
                "loans_outstanding_share_percent",
            )
            if key in cash
        },
        "trend": [
            {
                key: item[key]
                for key in ("month", "expected_kes", "collected_kes")
                if key in item
            }
            for item in analytics.get("trend", [])
            if isinstance(item, dict)
        ],
        "reconciliation": {
            key: reconciliation[key]
            for key in (
                "unreviewed_inbox_items",
                "unverified_entries",
                "whatsapp_claims_without_mpesa_count",
            )
            if key in reconciliation
        },
        "upcoming": {
            key: upcoming[key]
            for key in (
                "cycle_month",
                "next_due_date",
                "grace_period_end",
                "days_until_due",
                "days_until_grace_end",
            )
            if key in upcoming
        },
    }


def build_insight_facts(
    ledger_entries: list[dict[str, Any]],
    members: list[dict[str, Any]],
    monthly_contribution: float,
    analytics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    live_entries = [entry for entry in ledger_entries if not entry.get("is_voided")]
    contributions = [entry for entry in live_entries if entry.get("type") == "Contribution"]
    total = sum(float(entry.get("amount_kes", 0)) for entry in contributions)
    owing = sorted(
        [
            {
                "member": _safe_first_name(member.get("name", member.get("id", "member"))),
                "amount": float(member.get("amount_owed", 0)),
                "months_behind": int(member.get("months_behind", 0)),
            }
            for member in members
            if float(member.get("amount_owed", 0)) > 0
        ],
        key=lambda item: item["amount"],
        reverse=True,
    )[:5]
    total_owed = sum(
        float(member.get("amount_owed", 0))
        for member in members
    )
    facts = {
        "member_count": len(members),
        "members_behind_count": sum(
            1 for member in members if float(member.get("amount_owed", 0)) > 0
        ),
        "total_contributed_kes": total,
        "collection_rate_percent": round(
            total / max(1.0, total + total_owed) * 100
        ),
        "top_owing_members": owing,
        "verified_entries": sum(bool(entry.get("verified_by_mpesa")) for entry in contributions),
        "total_entries": len(contributions),
        "loans_outstanding_kes": sum(
            float(member.get("loan_balance", 0))
            for member in members
            if member.get("status") == "Loan outstanding"
        ),
        "members_with_growing_lateness": [
            _safe_first_name(member.get("name", member.get("id", "member")))
            for member in members
            if member.get("lateness_growing")
        ],
    }
    if analytics is not None:
        facts["analytics"] = compact_analytics_facts(analytics)
    return facts


def _fact_numbers(facts: dict[str, Any]) -> set[float]:
    numbers: set[float] = set()

    def collect(value: Any) -> None:
        if isinstance(value, bool) or value is None:
            return
        if isinstance(value, (int, float)):
            numbers.add(float(value))
        elif isinstance(value, str):
            for token in re.findall(r"(?<!\w)\d[\d,]*(?:\.\d+)?%?", value):
                normalized = token.rstrip("%").replace(",", "")
                try:
                    numbers.add(float(normalized))
                except ValueError:
                    continue
        elif isinstance(value, dict):
            for nested in value.values():
                collect(nested)
        elif isinstance(value, (list, tuple)):
            for nested in value:
                collect(nested)

    collect(facts)
    return numbers


def _contains_only_fact_numbers(text: str, numbers: set[float]) -> bool:
    for token in re.findall(r"(?<!\w)\d[\d,]*(?:\.\d+)?%?", text):
        normalized = token.rstrip("%").replace(",", "")
        try:
            value = float(normalized)
        except ValueError:
            return False
        if value not in numbers:
            return False
    return True


def validate_insight_reply(reply: Any, facts: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(reply, dict) or set(reply) != set(INSIGHT_SCHEMA["required"]):
        raise ValueError("Insight response has invalid object shape")
    headline = reply["headline"]
    insights = reply["insights"]
    actions = reply["suggested_actions"]
    weekly = reply["weekly_briefing"]
    if (
        not isinstance(headline, str)
        or not isinstance(insights, list)
        or not isinstance(actions, list)
        or not isinstance(weekly, dict)
        or set(weekly) != {"what_changed", "biggest_risk", "actions"}
    ):
        raise ValueError("Insight response has invalid field types")
    if len(insights) > 4 or len(actions) > 3:
        raise ValueError("Insight response exceeds item limits")
    if not _contains_only_fact_numbers(headline, _fact_numbers(facts)):
        headline = fallback_insight(facts)["headline"]
    valid_insights = []
    for item in insights:
        if not isinstance(item, dict) or set(item) != {"text", "severity"}:
            raise ValueError("Insight item has invalid object shape")
        text = item["text"]
        if not isinstance(text, str) or item["severity"] not in {"info", "watch", "urgent"}:
            raise ValueError("Insight item has invalid values")
        if len(text.split()) <= 25 and _contains_only_fact_numbers(text, _fact_numbers(facts)):
            valid_insights.append({"text": text, "severity": item["severity"]})
    valid_actions = [
        action
        for action in actions
        if isinstance(action, str)
        and len(action.split()) <= 25
        and _contains_only_fact_numbers(action, _fact_numbers(facts))
    ]
    weekly_fallback = fallback_weekly_briefing(facts)
    weekly_changed = weekly["what_changed"]
    weekly_risk = weekly["biggest_risk"]
    if (
        not isinstance(weekly_changed, str)
        or len(weekly_changed.split()) > 35
        or not _contains_only_fact_numbers(weekly_changed, _fact_numbers(facts))
    ):
        weekly_changed = weekly_fallback["what_changed"]
    if (
        not isinstance(weekly_risk, str)
        or len(weekly_risk.split()) > 35
        or not _contains_only_fact_numbers(weekly_risk, _fact_numbers(facts))
    ):
        weekly_risk = weekly_fallback["biggest_risk"]
    weekly_actions = weekly["actions"]
    if not isinstance(weekly_actions, list) or len(weekly_actions) != 3 or any(
        not isinstance(action, str)
        or len(action.split()) > 25
        or not _contains_only_fact_numbers(action, _fact_numbers(facts))
        for action in weekly_actions
    ):
        weekly_actions = weekly_fallback["actions"]
    return {
        "headline": headline,
        "insights": valid_insights,
        "suggested_actions": valid_actions,
        "weekly_briefing": {
            "what_changed": weekly_changed,
            "biggest_risk": weekly_risk,
            "actions": weekly_actions,
        },
    }


def validate_ask_reply(reply: Any, facts: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(reply, dict) or set(reply) != {"answer", "covered"}:
        raise ValueError("Answer response has invalid object shape")
    answer = reply["answer"]
    covered = reply["covered"]
    if not isinstance(answer, str) or not isinstance(covered, bool):
        raise ValueError("Answer response has invalid field types")
    if len(answer) > 1200 or len(answer.split()) > 120:
        raise ValueError("Answer response exceeds length limits")
    if not _contains_only_fact_numbers(answer, _fact_numbers(facts)):
        return {
            "answer": "The computed facts do not cover that question.",
            "covered": False,
        }
    if not covered:
        return {
            "answer": "The computed facts do not cover that question.",
            "covered": False,
        }
    return {"answer": answer, "covered": True}


def validate_reminder_reply(
    reply: Any,
    facts: dict[str, Any],
    required_amount: str,
    required_months: list[str],
) -> str:
    if not isinstance(reply, dict) or set(reply) != {"draft"}:
        raise ValueError("Reminder response has invalid object shape")
    draft = reply["draft"]
    if not isinstance(draft, str) or len(draft) > 1000 or len(draft.split()) > 120:
        raise ValueError("Reminder response has invalid draft text")
    if required_amount not in draft or any(month not in draft for month in required_months):
        raise ValueError("Reminder response changed the amount or month")
    if not _contains_only_fact_numbers(draft, _fact_numbers(facts)):
        raise ValueError("Reminder response includes unsupported numbers")
    return draft


def fallback_weekly_briefing(facts: dict[str, Any]) -> dict[str, Any]:
    analytics = facts.get("analytics", {})
    trend = analytics.get("trend", []) if isinstance(analytics, dict) else []
    if len(trend) >= 2:
        previous, latest = trend[-2], trend[-1]
        changed = (
            f"Recorded collections were KES {float(latest['collected_kes']):,.0f} "
            f"against KES {float(latest['expected_kes']):,.0f} expected in "
            f"{latest['month']}, following KES {float(previous['collected_kes']):,.0f} "
            f"in {previous['month']}."
        )
    else:
        changed = (
            f"{int(facts.get('members_behind_count', 0))} members currently have "
            "recorded contribution balances to follow up."
        )
    owing = facts.get("top_owing_members", [])
    if owing:
        biggest_risk = (
            f"{owing[0]['member']} has the largest recorded contribution balance "
            f"at KES {float(owing[0]['amount']):,.0f}."
        )
    else:
        biggest_risk = "No outstanding contribution balances are currently recorded."
    reconciliation = analytics.get("reconciliation", {}) if isinstance(analytics, dict) else {}
    return {
        "what_changed": changed,
        "biggest_risk": biggest_risk,
        "actions": [
            f"Review {int(reconciliation.get('unreviewed_inbox_items', 0))} unreviewed inbox items with their evidence.",
            f"Verify {int(reconciliation.get('unverified_entries', 0))} ledger entries before the meeting.",
            f"Follow up with {int(facts.get('members_behind_count', 0))} members who have outstanding contributions.",
        ],
    }


def fallback_insight(facts: dict[str, Any]) -> dict[str, Any]:
    owing = facts.get("top_owing_members", [])
    member_count = int(facts.get("member_count", 0))
    behind_count = int(facts.get("members_behind_count", len(owing)))
    if owing:
        top_name = str(owing[0]["member"])
        top_amount = float(owing[0]["amount"])
        headline = f"{behind_count} of {member_count} members are behind; {top_name} owes KES {top_amount:,.0f}."
        insights = [
            {"text": f"{top_name} has the largest recorded amount owing.", "severity": "watch"}
        ]
        actions = [f"Review {top_name}'s recent contributions with them."]
    else:
        headline = "No outstanding contribution balances are recorded."
        insights = [{"text": "All member contribution balances are currently up to date.", "severity": "info"}]
        actions = ["Keep recording payments as the treasurer confirms them."]
    return {
        "headline": headline,
        "insights": insights,
        "suggested_actions": actions,
        "weekly_briefing": fallback_weekly_briefing(facts),
    }