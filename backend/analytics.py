from datetime import date, timedelta
from typing import Any


def _month_start(year: int, month: int) -> date:
    return date(year, month, 1)


def _shift_month(value: date, offset: int) -> date:
    month_index = value.year * 12 + value.month - 1 + offset
    year, month = divmod(month_index, 12)
    return _month_start(year, month + 1)


def _month_key(value: date) -> str:
    return value.strftime("%Y-%m")


def _entry_date(entry: dict[str, Any]) -> date | None:
    try:
        return date.fromisoformat(str(entry["date"])[:10])
    except (KeyError, TypeError, ValueError):
        return None


def _entry_period(entry: dict[str, Any], paid_date: date | None) -> str | None:
    period = str(entry.get("period_month") or "")
    try:
        date.fromisoformat(f"{period}-01")
        return period
    except ValueError:
        return _month_key(paid_date) if paid_date else None


def _round_amount(value: float) -> float:
    return round(value, 2)


def _member_name(member: dict[str, Any]) -> str:
    return str(member.get("name") or member.get("id") or "Member")


def build_analytics(
    ledger_entries: list[dict[str, Any]],
    members: list[dict[str, Any]],
    rules: dict[str, Any],
    unreviewed_items: list[dict[str, Any]],
    evidence: list[dict[str, Any]],
    today: date,
) -> dict[str, Any]:
    monthly_due = max(0.0, float(rules.get("monthly_contribution", 0)))
    due_day = min(28, max(1, int(rules.get("due_day", 5))))
    grace_days = max(0, int(rules.get("grace_days", 0)))
    live_entries = [entry for entry in ledger_entries if not entry.get("is_voided")]
    contributions = [entry for entry in live_entries if entry.get("type") == "Contribution"]
    member_by_id = {str(member.get("id")): member for member in members}
    contributions_by_member_month: dict[tuple[str, str], float] = {}
    on_time_amounts: dict[tuple[str, str], float] = {}
    for entry in contributions:
        member_id = str(entry.get("member_id") or "")
        paid_date = _entry_date(entry)
        period = _entry_period(entry, paid_date)
        if not period:
            continue
        amount = float(entry.get("amount_kes", 0))
        key = (member_id, period)
        contributions_by_member_month[key] = contributions_by_member_month.get(key, 0.0) + amount
        month_start = date.fromisoformat(f"{period}-01")
        grace_end = month_start.replace(day=due_day) + timedelta(days=grace_days)
        if paid_date and month_start <= paid_date <= grace_end:
            on_time_amounts[key] = on_time_amounts.get(key, 0.0) + amount

    def grace_end_for(period: str) -> date:
        month = date.fromisoformat(f"{period}-01")
        due_date = month.replace(day=min(due_day, 28))
        return due_date + timedelta(days=grace_days)

    def eligible_member_months(end_month: date) -> list[tuple[str, str]]:
        eligible: list[tuple[str, str]] = []
        cursor = min(end_month, _month_start(today.year, today.month))
        for member in members:
            joined = _entry_date({"date": member.get("joined_date")})
            if joined is None:
                continue
            month = _month_start(joined.year, joined.month)
            while month <= cursor:
                period = _month_key(month)
                if grace_end_for(period) < today:
                    eligible.append((str(member.get("id")), period))
                month = _shift_month(month, 1)
        return eligible

    past_due_obligations = eligible_member_months(_month_start(today.year, today.month))
    expected_due = monthly_due * len(past_due_obligations)
    collected_due = sum(
        contributions_by_member_month.get(key, 0.0) for key in past_due_obligations
    )
    collection_rate = (
        min(100.0, collected_due / expected_due * 100) if expected_due else 100.0
    )
    contribution_total = sum(float(entry.get("amount_kes", 0)) for entry in contributions)
    verified_source_ids = {
        str(item.get("id"))
        for item in evidence
        if item.get("source") == "mpesa"
    }
    verified_amount = sum(
        float(entry.get("amount_kes", 0))
        for entry in contributions
        if entry.get("verified_by_mpesa")
        or verified_source_ids.intersection(
            str(evidence_id) for evidence_id in entry.get("evidence_ids", [])
        )
    )
    verified_share = (
        min(100.0, verified_amount / contribution_total * 100)
        if contribution_total > 0
        else 0.0
    )
    timely_paid_count = sum(
        on_time_amounts.get(key, 0.0) >= monthly_due for key in past_due_obligations
    )
    on_time_rate = (
        timely_paid_count / len(past_due_obligations) * 100
        if past_due_obligations and monthly_due > 0
        else 100.0
    )
    health_score = round(
        0.5 * collection_rate + 0.25 * verified_share + 0.25 * on_time_rate
    )

    previous_months = [_shift_month(_month_start(today.year, today.month), -offset) for offset in range(6, 0, -1)]
    current_period = _month_key(_month_start(today.year, today.month))
    current_actual_by_member = {
        str(member.get("id")): contributions_by_member_month.get(
            (str(member.get("id")), current_period), 0.0
        )
        for member in members
    }
    forecast_members: list[dict[str, Any]] = []
    for member in members:
        member_id = str(member.get("id"))
        joined = _entry_date({"date": member.get("joined_date")})
        history = [
            contributions_by_member_month.get((member_id, _month_key(month)), 0.0)
            for month in previous_months
            if joined and month >= _month_start(joined.year, joined.month)
        ]
        historical_average = sum(history) / len(history) if history else monthly_due
        forecast = max(current_actual_by_member.get(member_id, 0.0), historical_average)
        forecast_members.append({
            "member_id": member_id,
            "member_name": _member_name(member),
            "forecast_kes": _round_amount(forecast),
            "target_kes": _round_amount(monthly_due),
        })
    forecast_total = sum(item["forecast_kes"] for item in forecast_members)
    target_total = monthly_due * len(members)
    forecast = {
        "forecast_kes": _round_amount(forecast_total),
        "target_kes": _round_amount(target_total),
        "collected_so_far_kes": _round_amount(sum(current_actual_by_member.values())),
        "forecast_percent_of_target": round(forecast_total / target_total * 100) if target_total else 100,
        "members": forecast_members,
    }

    trend = []
    for month in [
        _shift_month(_month_start(today.year, today.month), offset)
        for offset in range(-5, 1)
    ]:
        key = _month_key(month)
        eligible_count = sum(
            bool(
                (joined := _entry_date({"date": member.get("joined_date")}))
                and _month_start(joined.year, joined.month) <= month
            )
            for member in members
        )
        trend.append({
            "month": key,
            "expected_kes": _round_amount(monthly_due * eligible_count),
            "collected_kes": _round_amount(
                sum(
                    amount for (member_id, period), amount in contributions_by_member_month.items()
                    if period == key
                )
            ),
        })

    current_month = _month_start(today.year, today.month)
    if grace_end_for(_month_key(current_month)) < today:
        recent_completed_months = (previous_months + [current_month])[-6:]
    else:
        recent_completed_months = previous_months
    patterns = {
        "on_time_streaks": [],
        "consistently_partial_payers": [],
        "slipping": [],
        "recovered": [],
    }
    for member in members:
        member_id = str(member.get("id"))
        joined = _entry_date({"date": member.get("joined_date")})
        member_months = [
            month for month in recent_completed_months
            if joined and month >= _month_start(joined.year, joined.month)
            and grace_end_for(_month_key(month)) < today
        ]
        streak = 0
        for month in reversed(member_months):
            key = (member_id, _month_key(month))
            if monthly_due > 0 and on_time_amounts.get(key, 0.0) >= monthly_due:
                streak += 1
            else:
                break
        name = _member_name(member)
        patterns["on_time_streaks"].append({
            "member_id": member_id,
            "member_name": name,
            "months": streak,
        })
        payments = [
            contributions_by_member_month.get((member_id, _month_key(month)), 0.0)
            for month in member_months
        ]
        partial_months = sum(0 < amount < monthly_due for amount in payments)
        if monthly_due > 0 and partial_months >= 3:
            patterns["consistently_partial_payers"].append({
                "member_id": member_id,
                "member_name": name,
                "partial_months": partial_months,
                "months_observed": len(payments),
            })
        if len(payments) >= 6:
            older_average = sum(payments[-6:-3]) / 3
            recent_average = sum(payments[-3:]) / 3
            if older_average > 0 and recent_average <= older_average * 0.8:
                patterns["slipping"].append({
                    "member_id": member_id,
                    "member_name": name,
                    "recent_average_kes": _round_amount(recent_average),
                    "previous_average_kes": _round_amount(older_average),
                })
        if monthly_due > 0 and payments and payments[-1] >= monthly_due and any(
            amount < monthly_due for amount in payments[:-1]
        ):
            patterns["recovered"].append({
                "member_id": member_id,
                "member_name": name,
                "latest_month": _month_key(member_months[-1]),
            })
    patterns["on_time_streaks"].sort(key=lambda item: (-item["months"], item["member_name"]))

    contributions_cash = sum(float(entry.get("amount_kes", 0)) for entry in contributions)
    repayments = sum(
        float(entry.get("amount_kes", 0))
        for entry in live_entries if entry.get("type") == "Loan repayment"
    )
    fines = sum(
        float(entry.get("amount_kes", 0))
        for entry in live_entries if entry.get("type") == "Fine"
    )
    loans_given = sum(
        float(entry.get("amount_kes", 0))
        for entry in live_entries if entry.get("type") == "Loan given"
    )
    loans_by_member: dict[str, float] = {}
    for entry in live_entries:
        member_id = str(entry.get("member_id") or "")
        amount = float(entry.get("amount_kes", 0))
        if entry.get("type") == "Loan given":
            loans_by_member[member_id] = loans_by_member.get(member_id, 0.0) + amount
        elif entry.get("type") == "Loan repayment":
            loans_by_member[member_id] = loans_by_member.get(member_id, 0.0) - amount
    loans_outstanding = sum(max(0.0, amount) for amount in loans_by_member.values())
    recorded_position = contributions_cash + repayments + fines - loans_given

    unverified_entries = []
    for entry in live_entries:
        verified = bool(entry.get("verified_by_mpesa")) or bool(
            verified_source_ids.intersection(
                str(evidence_id) for evidence_id in entry.get("evidence_ids", [])
            )
        )
        if not verified:
            unverified_entries.append(str(entry.get("id") or ""))
    mpesa_messages = [item for item in evidence if item.get("source") == "mpesa"]
    unmatched_whatsapp = []
    for claim in unreviewed_items:
        if claim.get("source") != "whatsapp":
            continue
        claim_date = _entry_date({"date": claim.get("parsed_date")})
        matches = any(
            claim.get("parsed_member_id")
            and claim.get("parsed_member_id") == item.get("parsed_member_id")
            and claim.get("parsed_amount") is not None
            and float(claim["parsed_amount"]) == float(item.get("parsed_amount") or 0)
            and claim_date
            and (message_date := _entry_date({"date": item.get("parsed_date")}))
            and abs((claim_date - message_date).days) <= 3
            for item in mpesa_messages
        )
        if not matches:
            member = member_by_id.get(str(claim.get("parsed_member_id") or ""))
            unmatched_whatsapp.append({
                "item_id": str(claim.get("id") or ""),
                "member_id": str(claim.get("parsed_member_id") or ""),
                "member_name": _member_name(member) if member else "Unknown member",
            })

    due_month = current_month
    due_date = due_month.replace(day=due_day)
    grace_end = due_date + timedelta(days=grace_days)
    if today > grace_end:
        due_month = _shift_month(due_month, 1)
        due_date = due_month.replace(day=due_day)
        grace_end = due_date + timedelta(days=grace_days)
    upcoming = {
        "cycle_month": _month_key(due_month),
        "next_due_date": due_date.isoformat(),
        "grace_period_end": grace_end.isoformat(),
        "days_until_due": max(0, (due_date - today).days),
        "days_until_grace_end": max(0, (grace_end - today).days),
    }

    return {
        "forecast": forecast,
        "health_score": {
            "score": health_score,
            "collection_rate_percent": round(collection_rate, 1),
            "verified_contribution_share_percent": round(verified_share, 1),
            "on_time_payment_rate_percent": round(on_time_rate, 1),
        },
        "member_patterns": patterns,
        "cash_position": {
            "recorded_position_kes": _round_amount(recorded_position),
            "loans_outstanding_kes": _round_amount(loans_outstanding),
            "loans_outstanding_share_percent": (
                round(loans_outstanding / recorded_position * 100, 1)
                if recorded_position > 0 else None
            ),
            "contributions_kes": _round_amount(contributions_cash),
            "loan_repayments_kes": _round_amount(repayments),
            "fines_kes": _round_amount(fines),
            "loans_given_kes": _round_amount(loans_given),
        },
        "trend": trend,
        "reconciliation": {
            "unreviewed_inbox_items": len(unreviewed_items),
            "unverified_entries": len(unverified_entries),
            "whatsapp_claims_without_mpesa": unmatched_whatsapp,
            "whatsapp_claims_without_mpesa_count": len(unmatched_whatsapp),
        },
        "upcoming": upcoming,
    }
