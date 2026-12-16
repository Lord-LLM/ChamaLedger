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
    },
    "required": ["headline", "insights", "suggested_actions"],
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


def build_insight_facts(
    ledger_entries: list[dict[str, Any]],
    members: list[dict[str, Any]],
    monthly_contribution: float,
) -> dict[str, Any]:
    live_entries = [entry for entry in ledger_entries if not entry.get("is_voided")]
    contributions = [entry for entry in live_entries if entry.get("type") == "Contribution"]
    total = sum(float(entry.get("amount_kes", 0)) for entry in contributions)
    owing = sorted(
        [
            {
                "member": str(member.get("name", member.get("id", "member"))).split()[0],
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
    return {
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
        "loans_overdue_kes": sum(
            float(member.get("loan_balance", 0))
            for member in members
            if member.get("status") == "Loan overdue"
        ),
        "members_with_growing_lateness": [
            str(member.get("name", member.get("id", "member"))).split()[0]
            for member in members
            if member.get("lateness_growing")
        ],
    }


def _fact_numbers(facts: dict[str, Any]) -> set[float]:
    numbers: set[float] = set()

    def collect(value: Any) -> None:
        if isinstance(value, bool) or value is None:
            return
        if isinstance(value, (int, float)):
            numbers.add(float(value))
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
    if not isinstance(headline, str) or not isinstance(insights, list) or not isinstance(actions, list):
        raise ValueError("Insight response has invalid field types")
    if len(insights) > 4 or len(actions) > 3:
        raise ValueError("Insight response exceeds item limits")
    if not _contains_only_fact_numbers(headline, _fact_numbers(facts)):
        raise ValueError("Insight headline includes unsupported numbers")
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
    return {
        "headline": headline,
        "insights": valid_insights,
        "suggested_actions": valid_actions,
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
    return {"headline": headline, "insights": insights, "suggested_actions": actions}