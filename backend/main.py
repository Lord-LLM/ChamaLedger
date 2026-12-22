import json
import hashlib
import logging
import math
import os
import re
import sqlite3
import socket
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator, Literal
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from backend.analytics import build_analytics
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from backend.domain import (
    INSIGHT_SCHEMA,
    build_insight_facts,
    donut_segments,
    fallback_insight,
    validate_insight_reply,
)

GROQ_CHAT_COMPLETIONS_URL = "https://api.groq.com/openai/v1/chat/completions"
logger = logging.getLogger(__name__)
NAIROBI_TIMEZONE = ZoneInfo("Africa/Nairobi")


def today_nairobi() -> date:
    return datetime.now(NAIROBI_TIMEZONE).date()


def parse_mpesa_date(value: str) -> str:
    match = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{2})", value)
    if not match:
        raise ValueError("Invalid M-Pesa date format")
    day, month, year = (int(part) for part in match.groups())
    return date(2000 + year, month, day).isoformat()


def groq_error_message(error: Exception) -> str:
    if isinstance(error, HTTPError):
        body = error.read(200).decode("utf-8", errors="replace")[:200]
        api_key = os.environ.get("GROQ_API_KEY", "").strip()
        if api_key:
            body = body.replace(api_key, "[redacted]")
        return f"Groq returned HTTP {error.code}: {body}"
    if isinstance(error, RuntimeError) and str(error) == "GROQ_API_KEY is not configured":
        return "Groq API key is not configured"
    if isinstance(error, (TimeoutError, socket.timeout)) or (
        isinstance(error, URLError) and isinstance(error.reason, (TimeoutError, socket.timeout))
    ):
        return "Groq request timed out"
    if isinstance(error, (ValueError, KeyError, TypeError, IndexError)):
        return "Groq returned an invalid model response"
    if isinstance(error, URLError):
        return "Groq service could not be reached"
    return f"Groq request failed ({type(error).__name__})"


def log_groq_fallback(context: str, error: Exception) -> str:
    message = groq_error_message(error)
    logger.warning("%s: %s; using the rule-based fallback", context, message)
    return message


def load_backend_environment() -> None:
    env_path = Path(__file__).resolve().parent.parent / ".env"
    if not env_path.is_file():
        return

    for line in env_path.read_text(encoding="utf-8").splitlines():
        stripped_line = line.strip()
        if not stripped_line or stripped_line.startswith("#") or "=" not in stripped_line:
            continue
        key, value = stripped_line.split("=", 1)
        key = key.strip()
        if key not in {"GROQ_API_KEY", "GROQ_MODEL_PARSE", "GROQ_MODEL_INSIGHT"}:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key, value)
        if not os.environ.get(key, "").strip():
            os.environ[key] = value


load_backend_environment()

DATABASE_PATH = Path(
    os.environ.get(
        "CHAMALEDGER_DB_PATH",
        "/tmp/chamaledger.sqlite3"
        if os.environ.get("VERCEL") == "1"
        else str(Path(__file__).with_name("chamaledger.sqlite3")),
    )
)

app = FastAPI(title="ChamaLedger API")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "OPTIONS"],
    allow_headers=["Content-Type"],
)


@contextmanager
def connect_database() -> Iterator[sqlite3.Connection]:
    DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DATABASE_PATH)
    connection.row_factory = sqlite3.Row
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def initialize_database() -> None:
    with connect_database() as connection:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS inbox_items (
                id TEXT PRIMARY KEY,
                raw_text TEXT NOT NULL,
                source TEXT NOT NULL CHECK (source IN ('mpesa', 'whatsapp')),
                parsed_amount REAL,
                parsed_date TEXT,
                parsed_member_id TEXT,
                parsed_mpesa_code TEXT UNIQUE,
                suggested_type TEXT,
                confidence REAL NOT NULL DEFAULT 0,
                state TEXT NOT NULL DEFAULT 'unreviewed'
                    CHECK (state IN ('unreviewed', 'recorded', 'ignored')),
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS ledger_entries (
                id TEXT PRIMARY KEY,
                date TEXT NOT NULL,
                amount_kes REAL NOT NULL,
                member_id TEXT NOT NULL,
                type TEXT NOT NULL,
                method TEXT NOT NULL CHECK (method IN ('mpesa', 'cash', 'other')),
                note TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                evidence_ids TEXT NOT NULL DEFAULT '[]',
                is_voided INTEGER NOT NULL DEFAULT 0,
                void_reason TEXT,
                period_month TEXT,
                edited INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS members (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                phone TEXT NOT NULL DEFAULT '',
                joined_date TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS contribution_rules (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                monthly_contribution REAL NOT NULL DEFAULT 2000,
                due_day INTEGER NOT NULL DEFAULT 5,
                grace_days INTEGER NOT NULL DEFAULT 5,
                fine_amount REAL NOT NULL DEFAULT 500
            );
            CREATE TABLE IF NOT EXISTS ledger_audit (
                id TEXT PRIMARY KEY,
                entry_id TEXT NOT NULL,
                action TEXT NOT NULL,
                old_values TEXT NOT NULL,
                reason TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            """
        )
        ledger_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(ledger_entries)")
        }
        if "period_month" not in ledger_columns:
            connection.execute("ALTER TABLE ledger_entries ADD COLUMN period_month TEXT")
        if "edited" not in ledger_columns:
            connection.execute(
                "ALTER TABLE ledger_entries ADD COLUMN edited INTEGER NOT NULL DEFAULT 0"
            )
        connection.execute(
            """INSERT OR IGNORE INTO contribution_rules
            (id, monthly_contribution, due_day, grace_days, fine_amount)
            VALUES (1, 2000, 5, 5, 500)"""
        )
        connection.execute(
            """UPDATE ledger_entries SET period_month = substr(date, 1, 7)
            WHERE period_month IS NULL"""
        )
        for row in connection.execute(
            """SELECT id, parsed_date FROM inbox_items
            WHERE source = 'mpesa' AND parsed_date LIKE '%/%'"""
        ):
            try:
                iso_date = parse_mpesa_date(str(row["parsed_date"]))
            except ValueError:
                iso_date = None
            connection.execute(
                "UPDATE inbox_items SET parsed_date = ? WHERE id = ?",
                (iso_date, row["id"]),
            )


def storage_summary() -> dict[str, int]:
    with connect_database() as connection:
        inbox_count = connection.execute(
            "SELECT COUNT(*) FROM inbox_items"
        ).fetchone()[0]
        unreviewed_count = connection.execute(
            "SELECT COUNT(*) FROM inbox_items WHERE state = 'unreviewed'"
        ).fetchone()[0]
        ledger_count = connection.execute(
            "SELECT COUNT(*) FROM ledger_entries WHERE is_voided = 0"
        ).fetchone()[0]
    return {
        "inbox_count": inbox_count,
        "unreviewed_count": unreviewed_count,
        "ledger_count": ledger_count,
    }


def month_start(year: int, month: int) -> date:
    return date(year, month, 1)


def shifted_month(year: int, month: int, offset: int) -> date:
    month_index = year * 12 + month - 1 + offset
    shifted_year, zero_based_month = divmod(month_index, 12)
    return month_start(shifted_year, zero_based_month + 1)


def load_sample_data() -> dict[str, int]:
    members = [
        ("member-001", "JANE WANJIKU", "0700001001"),
        ("member-002", "PETER KAMAU", "0700001002"),
        ("member-003", "GRACE ATIENO", "0700001003"),
        ("member-004", "DAVID MWANGI", "0700001004"),
        ("member-005", "AMINA HASSAN", "0700001005"),
        ("member-006", "SAMUEL OTIENO", "0700001006"),
        ("member-007", "LYDIA NJERI", "0700001007"),
        ("member-008", "BRIAN KIPTOO", "0700001008"),
        ("member-009", "FATUMA ALI", "0700001009"),
        ("member-010", "KEVIN MUTUA", "0700001010"),
        ("member-011", "MIRIAM WANJIRU", "0700001011"),
        ("member-012", "JOSEPH OUMA", "0700001012"),
    ]
    payment_history = (
        (2000, 2000, 2000, 2000, 2000, 2000),
        (1500, 1500, 1500, 1500, 1500, 1500),
        (2000, 2000, 2000, 2000, 2000, 2000),
        (1000, 1000, 1000, 1000, 1000, 1000),
        (2000, 2000, 2000, 2000, 2000, 2000),
        (2000, 2000, 0, 2000, 0, 0),
        (1800, 2000, 2000, 2000, 2000, 2000),
        (2000, 0, 0, 1000, 0, 0),
        (2000, 2000, 2000, 2000, 2000, 2000),
        (1000, 1000, 1000, 1000, 1000, 1000),
        (0, 0, 2000, 2000, 2000, 2000),
        (2000, 2000, 0, 0, 0, 0),
    )
    today = today_nairobi()
    joined_date = shifted_month(today.year, today.month, -5).isoformat()
    created_at = datetime.now(timezone.utc).isoformat()

    with connect_database() as connection:
        for member_id, name, phone in members:
            connection.execute(
                """INSERT INTO members (id, name, phone, joined_date)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    phone = excluded.phone,
                    joined_date = excluded.joined_date""",
                (member_id, name.title(), phone, joined_date),
            )
        for month_offset in range(-5, 1):
            paid_month = shifted_month(today.year, today.month, month_offset)
            month_key = paid_month.strftime("%Y-%m")
            for member_index, (member_id, name, phone) in enumerate(members):
                amount = payment_history[member_index][month_offset + 5]
                if amount <= 0:
                    continue
                scheduled_day = 5 + (member_index % 5) * 2
                if month_offset == 0:
                    scheduled_day = min(scheduled_day, today.day)
                paid_date = paid_month.replace(day=scheduled_day)
                code = (
                    f"SLK{paid_month.year % 100:02d}{paid_month.month:02d}"
                    f"{member_index + 1:02d}{month_offset + 6}"
                )
                inbox_id = f"sample-mpesa-{month_key}-{member_id}"
                raw_text = (
                    f"{code} Confirmed. You have received Ksh{amount:,.2f} from "
                    f"{name} {phone} on {paid_date.day}/{paid_date.month}/"
                    f"{paid_date.year % 100:02d} at 3:45 PM."
                )
                connection.execute(
                    """INSERT OR IGNORE INTO inbox_items
                    (id, raw_text, source, parsed_amount, parsed_date,
                     parsed_member_id, parsed_mpesa_code, suggested_type,
                     confidence, state, created_at)
                    VALUES (?, ?, 'mpesa', ?, ?, ?, ?, 'Contribution', 0.98,
                            'recorded', ?)""",
                    (
                        inbox_id,
                        raw_text,
                        amount,
                        paid_date.isoformat(),
                        member_id,
                        code,
                        created_at,
                    ),
                )
                connection.execute(
                    """INSERT OR IGNORE INTO ledger_entries
                    (id, date, amount_kes, member_id, type, method, note,
                         created_at, evidence_ids, period_month)
                    VALUES (?, ?, ?, ?, 'Contribution', 'mpesa',
                            'Monthly contribution', ?, ?, ?)""",
                    (
                        f"sample-ledger-{month_key}-{member_id}",
                        paid_date.isoformat(),
                        amount,
                        member_id,
                        created_at,
                        json.dumps([inbox_id]),
                        month_key,
                    ),
                )

        for month_offset in range(-5, 1):
            paid_month = shifted_month(today.year, today.month, month_offset)
            member_index = month_offset + 5
            member_id, name, _phone = members[member_index]
            amount = payment_history[member_index][month_offset + 5]
            if amount <= 0:
                amount = 1000
            paid_date = paid_month.replace(day=min(5 + (member_index % 5) * 2, today.day) if month_offset == 0 else 5 + (member_index % 5) * 2)
            latest_sample_date = min(today, paid_month.replace(day=28))
            note_date = date.fromordinal(
                min(paid_date.toordinal() + 1, latest_sample_date.toordinal())
            )
            inbox_id = f"sample-whatsapp-v2-{paid_month:%Y-%m}"
            connection.execute(
                """INSERT OR IGNORE INTO inbox_items
                (id, raw_text, source, parsed_amount, parsed_date,
                 parsed_member_id, suggested_type, confidence, state, created_at)
                    VALUES (?, ?, 'whatsapp', ?, ?, ?, 'Contribution', 0.62,
                        'unreviewed', ?)
                    ON CONFLICT(id) DO UPDATE SET
                        raw_text = excluded.raw_text,
                        parsed_amount = excluded.parsed_amount,
                        parsed_date = excluded.parsed_date,
                        parsed_member_id = excluded.parsed_member_id""",
                (
                    inbox_id,
                    f"Hi, {name.title()} here. I sent KSh {amount:,} for my contribution on {note_date:%d/%m/%Y}.",
                    amount,
                    note_date.isoformat(),
                    member_id,
                    created_at,
                ),
            )

        extra_entries = [
            ("sample-loan-brian", "member-008", -2, 12000, "Loan given", "Loan issued by treasurer"),
            ("sample-repayment-brian", "member-008", -1, 3000, "Loan repayment", "Part repayment recorded"),
            ("sample-loan-kevin", "member-010", -1, 8000, "Loan given", "Loan issued by treasurer"),
            ("sample-fine-peter", "member-002", -2, 500, "Fine", "Late meeting attendance"),
            ("sample-loan-fatuma", "member-009", -3, 5000, "Loan given", "Short-term group advance"),
            ("sample-repayment-fatuma", "member-009", -2, 5000, "Loan repayment", "Loan repaid in full"),
        ]
        for entry_id, member_id, month_offset, amount, entry_type, note in extra_entries:
            entry_month = shifted_month(today.year, today.month, month_offset)
            entry_date = entry_month.replace(day=18)
            connection.execute(
                """INSERT OR IGNORE INTO ledger_entries
                (id, date, amount_kes, member_id, type, method, note,
                 created_at, evidence_ids, period_month)
                VALUES (?, ?, ?, ?, ?, 'cash', ?, ?, '[]', ?)""",
                (
                    entry_id,
                    entry_date.isoformat(),
                    amount,
                    member_id,
                    entry_type,
                    note,
                    created_at,
                    entry_month.strftime("%Y-%m"),
                ),
            )

    return storage_summary()


initialize_database()
if os.environ.get("VERCEL") == "1":
    with connect_database() as connection:
        has_members = connection.execute("SELECT 1 FROM members LIMIT 1").fetchone()
    if not has_members:
        load_sample_data()

_insight_cache: dict[str, dict[str, object]] = {}
_groq_last_error = "No Groq request has been made yet"


class ParseRequest(BaseModel):
    message: str


class ParsedEntry(BaseModel):
    mpesa_code: str | None
    amount_kes: float | None
    payer_name: str | None
    payer_phone: str | None
    date: str | None
    confidence: float
    status: Literal["confirmed", "needs_review"]
    raw_text: str
    ai_unavailable: bool = False


MPESA_PARSE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "mpesa_code": {"type": ["string", "null"]},
        "amount_kes": {"type": ["number", "null"]},
        "payer_name": {"type": ["string", "null"]},
        "payer_phone": {"type": ["string", "null"]},
        "date": {"type": ["string", "null"]},
    },
    "required": ["mpesa_code", "amount_kes", "payer_name", "payer_phone", "date"],
}


def call_groq_json(
    *, model: str, schema_name: str, schema: dict[str, object],
    system_prompt: str, user_prompt: str,
) -> object:
    api_key = os.environ.get("GROQ_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GROQ_API_KEY is not configured")

    request_body = {
        "model": model,
        "stream": False,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": schema_name,
                "strict": True,
                "schema": schema,
            },
        },
    }
    request = Request(
        GROQ_CHAT_COMPLETIONS_URL,
        data=json.dumps(request_body).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "ChamaLedger/1.0",
            "Accept": "application/json",
        },
        method="POST",
    )
    with urlopen(request, timeout=15) as response:
        response_body = json.loads(response.read())
    content = response_body["choices"][0]["message"]["content"]
    if not isinstance(content, str):
        raise ValueError("Groq returned non-text content")
    return json.loads(content)


def parse_with_groq(message: str) -> ParsedEntry:
    result = call_groq_json(
        model=os.environ.get("GROQ_MODEL_PARSE", "openai/gpt-oss-120b"),
        schema_name="mpesa_message_parse",
        schema=MPESA_PARSE_SCHEMA,
        system_prompt=(
            "Extract only fields present in the M-Pesa message. Do not guess missing "
            "values. Return dates as DD/MM/YY."
        ),
        user_prompt=message,
    )
    fields = {"mpesa_code", "amount_kes", "payer_name", "payer_phone", "date"}
    if not isinstance(result, dict) or set(result) != fields:
        raise ValueError("Groq returned an invalid parse shape")

    for field in ("mpesa_code", "payer_name", "payer_phone", "date"):
        if result[field] is not None and not isinstance(result[field], str):
            raise ValueError(f"Groq returned an invalid {field}")
    amount = result["amount_kes"]
    if amount is not None and (
        isinstance(amount, bool)
        or not isinstance(amount, (int, float))
        or not math.isfinite(amount)
        or amount < 0
    ):
        raise ValueError("Groq returned an invalid amount")

    parsed_date = result["date"]
    if parsed_date is not None:
        try:
            parsed_date = parse_mpesa_date(parsed_date)
        except ValueError as error:
            raise ValueError("Groq returned an invalid date") from error

    mpesa_code = result["mpesa_code"]
    if mpesa_code is not None:
        mpesa_code = mpesa_code.upper()
    complete = all(
        value is not None
        for value in (
            mpesa_code,
            amount,
            result["payer_name"],
            result["payer_phone"],
            parsed_date,
        )
    )
    return ParsedEntry(
        mpesa_code=mpesa_code,
        amount_kes=float(amount) if amount is not None else None,
        payer_name=result["payer_name"],
        payer_phone=result["payer_phone"],
        date=parsed_date,
        confidence=0.98 if complete else 0.35,
        status="confirmed" if complete else "needs_review",
        raw_text=message,
    )


def parse_received_message(message: str, *, ai_unavailable: bool = False) -> ParsedEntry:
    code_match = re.search(r"\b([A-Z0-9]{8,12})\s+Confirmed\b", message, re.IGNORECASE)
    amount_match = re.search(
        r"received\s+Ksh\s*([\d,]+(?:\.\d{1,2})?)", message, re.IGNORECASE
    )
    payer_match = re.search(
        r"\bfrom\s+(.+?)\s+(0\d{9}|\+?254\d{9})\s+on\b",
        message,
        re.IGNORECASE,
    )
    date_match = re.search(r"\bon\s+(\d{1,2})/(\d{1,2})/(\d{2})\b", message, re.IGNORECASE)

    amount = None
    if amount_match:
        amount = float(amount_match.group(1).replace(",", ""))

    date = None
    if date_match:
        try:
            date = parse_mpesa_date("/".join(date_match.groups()))
        except ValueError:
            pass

    payer_name = payer_match.group(1).strip() if payer_match else None
    payer_phone = payer_match.group(2) if payer_match else None
    mpesa_code = code_match.group(1).upper() if code_match else None
    required_fields = (mpesa_code, amount, payer_name, payer_phone, date)
    complete = all(value is not None for value in required_fields)

    return ParsedEntry(
        mpesa_code=mpesa_code,
        amount_kes=amount,
        payer_name=payer_name,
        payer_phone=payer_phone,
        date=date,
        confidence=0.98 if complete else 0.35,
        status="confirmed" if complete else "needs_review",
        raw_text=message,
        ai_unavailable=ai_unavailable,
    )


@app.post("/api/parse/mpesa", response_model=ParsedEntry)
def parse_mpesa(request: ParseRequest) -> ParsedEntry:
    try:
        return parse_with_groq(request.message)
    except Exception as error:
        log_groq_fallback("M-Pesa parsing failed", error)
        return parse_received_message(request.message, ai_unavailable=True)


@app.get("/api/storage/summary")
def get_storage_summary() -> dict[str, int]:
    return storage_summary()


@app.post("/api/sample-data")
def create_sample_data() -> dict[str, int | str]:
    return {"message": "Sample data is ready.", **load_sample_data()}


class InboxImportRequest(BaseModel):
    raw_text: str
    source: Literal["mpesa", "whatsapp"] = "mpesa"


class RecordInboxRequest(BaseModel):
    amount_kes: float
    date: str
    member_id: str
    type: str
    period_month: str
    method: Literal["mpesa", "cash", "other"] = "mpesa"
    note: str = ""
    evidence_ids: list[str] | None = None


class ManualPaymentRequest(BaseModel):
    amount_kes: float
    date: str
    member_id: str
    type: str
    period_month: str
    method: Literal["cash", "other"]
    note: str = ""


class MemberRequest(BaseModel):
    name: str
    phone: str = ""
    joined_date: str | None = None
    active: bool = True


class RulesRequest(BaseModel):
    monthly_contribution: float
    due_day: int
    grace_days: int
    fine_amount: float


class EditLedgerRequest(BaseModel):
    amount_kes: float
    date: str
    member_id: str
    type: str
    note: str = ""


class VoidLedgerRequest(BaseModel):
    reason: str


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def row_dict(row: sqlite3.Row) -> dict[str, object]:
    return dict(row)


def all_members() -> list[dict[str, object]]:
    with connect_database() as connection:
        rows = connection.execute(
            "SELECT * FROM members ORDER BY name COLLATE NOCASE"
        ).fetchall()
    return [row_dict(row) for row in rows]


def all_ledger_entries() -> list[dict[str, object]]:
    with connect_database() as connection:
        rows = connection.execute(
            "SELECT * FROM ledger_entries ORDER BY date DESC, created_at DESC"
        ).fetchall()
    entries = [row_dict(row) for row in rows]
    for entry in entries:
        try:
            entry["evidence_ids"] = json.loads(str(entry["evidence_ids"]))
        except (TypeError, json.JSONDecodeError):
            entry["evidence_ids"] = []
    return entries


def all_inbox_items() -> list[dict[str, object]]:
    with connect_database() as connection:
        rows = connection.execute(
            "SELECT * FROM inbox_items WHERE state = 'unreviewed' ORDER BY created_at DESC"
        ).fetchall()
    return [row_dict(row) for row in rows]


def inbox_evidence() -> list[dict[str, object]]:
    with connect_database() as connection:
        rows = connection.execute(
            "SELECT * FROM inbox_items ORDER BY created_at DESC"
        ).fetchall()
    return [row_dict(row) for row in rows]


def current_rules() -> dict[str, object]:
    with connect_database() as connection:
        row = connection.execute(
            "SELECT * FROM contribution_rules WHERE id = 1"
        ).fetchone()
    return row_dict(row)


def parse_whatsapp_rules(text: str) -> dict[str, object]:
    amount_match = re.search(r"(?:ksh|kes)\s*([\d,]+(?:\.\d{1,2})?)", text, re.I)
    date_match = re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{2,4})\b", text)
    parsed_date = None
    if date_match:
        day, month, year = (int(value) for value in date_match.groups())
        if year < 100:
            year += 2000
        try:
            parsed_date = date(year, month, day).isoformat()
        except ValueError:
            parsed_date = None
    lowered_text = text.casefold()
    inferred_type = "Loan repayment" if "loan" in lowered_text else "Contribution"
    member_id = None
    for member in all_members():
        if str(member["name"]).casefold() in lowered_text:
            member_id = str(member["id"])
            break
    return {
        "parsed_amount": float(amount_match.group(1).replace(",", "")) if amount_match else None,
        "parsed_date": parsed_date,
        "parsed_member_id": member_id,
        "parsed_mpesa_code": None,
        "suggested_type": inferred_type,
        "confidence": 0.35 if amount_match or parsed_date else 0.2,
    }


def parse_whatsapp_with_groq(text: str) -> dict[str, object]:
    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "amount_kes": {"type": ["number", "null"]},
            "date": {"type": ["string", "null"]},
            "member_name": {"type": ["string", "null"]},
            "suggested_type": {"type": "string"},
        },
        "required": ["amount_kes", "date", "member_name", "suggested_type"],
    }
    result = call_groq_json(
        model=os.environ.get("GROQ_MODEL_PARSE", "openai/gpt-oss-120b"),
        schema_name="whatsapp_note_parse",
        schema=schema,
        system_prompt=(
            "Extract only payment claims explicitly stated in the note. This is a "
            "suggestion, never a ledger decision. Do not infer missing values. Use ISO dates."
        ),
        user_prompt=text,
    )
    if not isinstance(result, dict) or set(result) != set(schema["required"]):
        raise ValueError("Invalid WhatsApp parse response")
    suggested_name = result["member_name"]
    member_match = next(
        (
            member
            for member in all_members()
            if suggested_name
            and str(member["name"]).casefold() == str(suggested_name).casefold()
        ),
        None,
    )
    parsed_date = result["date"]
    if parsed_date is not None:
        parsed_date = date.fromisoformat(str(parsed_date)).isoformat()
    return {
        "parsed_amount": result["amount_kes"],
        "parsed_date": parsed_date,
        "parsed_member_id": member_match["id"] if member_match else None,
        "parsed_mpesa_code": None,
        "suggested_type": str(result["suggested_type"]),
        "confidence": 0.7,
    }


def insert_inbox_item(request: InboxImportRequest) -> dict[str, object]:
    with connect_database() as connection:
        duplicate = connection.execute(
            "SELECT id FROM inbox_items WHERE source = ? AND raw_text = ?",
            (request.source, request.raw_text),
        ).fetchone()
        if duplicate:
            return {"already_imported": True, "id": duplicate["id"]}

    if request.source == "mpesa":
        try:
            parsed = parse_with_groq(request.raw_text)
            parsed_fields = {
                "parsed_amount": parsed.amount_kes,
                "parsed_date": parsed.date,
                "parsed_mpesa_code": parsed.mpesa_code,
                "suggested_type": "Contribution",
                "confidence": parsed.confidence,
            }
            payer_name = parsed.payer_name
            ai_unavailable = False
        except Exception as error:
            log_groq_fallback("M-Pesa inbox parsing failed", error)
            parsed = parse_received_message(request.raw_text, ai_unavailable=True)
            parsed_fields = {
                "parsed_amount": parsed.amount_kes,
                "parsed_date": parsed.date,
                "parsed_mpesa_code": parsed.mpesa_code,
                "suggested_type": "Contribution",
                "confidence": parsed.confidence,
            }
            payer_name = parsed.payer_name
            ai_unavailable = True
        candidate = None
        if parsed.payer_phone:
            candidate = next(
                (member for member in all_members() if member["phone"] == parsed.payer_phone),
                None,
            )
        if candidate is None and payer_name:
            candidate = next(
                (
                    member
                    for member in all_members()
                    if str(member["name"]).casefold() == payer_name.casefold()
                ),
                None,
            )
        parsed_fields["parsed_member_id"] = candidate["id"] if candidate else None
    else:
        try:
            parsed_fields = parse_whatsapp_with_groq(request.raw_text)
            ai_unavailable = False
        except Exception as error:
            log_groq_fallback("WhatsApp inbox parsing failed", error)
            parsed_fields = parse_whatsapp_rules(request.raw_text)
            ai_unavailable = True

    code = parsed_fields.get("parsed_mpesa_code")
    if code:
        with connect_database() as connection:
            duplicate = connection.execute(
                "SELECT id FROM inbox_items WHERE parsed_mpesa_code = ?", (code,)
            ).fetchone()
            if duplicate:
                return {"already_imported": True, "id": duplicate["id"]}

    item_id = str(uuid.uuid4())
    created_at = now_iso()
    with connect_database() as connection:
        connection.execute(
            """INSERT INTO inbox_items
            (id, raw_text, source, parsed_amount, parsed_date, parsed_member_id,
             parsed_mpesa_code, suggested_type, confidence, state, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'unreviewed', ?)""",
            (
                item_id,
                request.raw_text,
                request.source,
                parsed_fields.get("parsed_amount"),
                parsed_fields.get("parsed_date"),
                parsed_fields.get("parsed_member_id"),
                code,
                parsed_fields.get("suggested_type"),
                parsed_fields.get("confidence", 0.2),
                created_at,
            ),
        )
    return {
        "already_imported": False,
        "item": {"id": item_id, "raw_text": request.raw_text, "source": request.source, **parsed_fields, "state": "unreviewed", "created_at": created_at},
        "ai_unavailable": ai_unavailable,
    }


def member_stats() -> list[dict[str, object]]:
    members = all_members()
    entries = [entry for entry in all_ledger_entries() if not entry["is_voided"]]
    rules = current_rules()
    evidence_by_id = {item["id"]: item for item in inbox_evidence()}
    today = today_nairobi()
    output = []
    for member in members:
        member_entries = [entry for entry in entries if entry["member_id"] == member["id"]]
        contributions = [entry for entry in member_entries if entry["type"] == "Contribution"]
        total_contributed = sum(float(entry["amount_kes"]) for entry in contributions)
        loans_given = sum(float(entry["amount_kes"]) for entry in member_entries if entry["type"] == "Loan given")
        repayments = sum(float(entry["amount_kes"]) for entry in member_entries if entry["type"] == "Loan repayment")
        joined = date.fromisoformat(str(member["joined_date"]))
        monthly_due = float(rules["monthly_contribution"])
        paid_by_month: dict[str, float] = {}
        for entry in contributions:
            period_month = str(entry.get("period_month") or str(entry["date"])[:7])
            paid_by_month[period_month] = paid_by_month.get(period_month, 0.0) + float(entry["amount_kes"])
        amount_behind = 0.0
        months_behind = 0
        for month_offset in range(max(0, (today.year - joined.year) * 12 + today.month - joined.month + 1)):
            due_month = shifted_month(joined.year, joined.month, month_offset)
            month_key = due_month.strftime("%Y-%m")
            due_date = due_month.replace(day=min(int(rules["due_day"]), 28))
            grace_end = date.fromordinal(due_date.toordinal() + int(rules["grace_days"]))
            paid = paid_by_month.get(month_key, 0.0)
            if due_month.year == today.year and due_month.month == today.month and today <= grace_end:
                continue
            shortfall = max(0.0, monthly_due - paid)
            amount_behind += shortfall
            if shortfall > 0:
                months_behind += 1
        verified_count = sum(
            1 for entry in contributions
            if any(
                (evidence := evidence_by_id.get(evidence_id))
                and evidence["source"] == "mpesa"
                for evidence_id in entry["evidence_ids"]
            )
        )
        last_payment = max((str(entry["date"]) for entry in contributions), default=None)
        recent_months = sorted(paid_by_month)[-2:]
        lateness_growing = (
            len(recent_months) == 2
            and paid_by_month[recent_months[-1]] < paid_by_month[recent_months[-2]]
        )
        output.append({
            **member,
            "total_contributed": total_contributed,
            "amount_owed": amount_behind,
            "months_behind": months_behind,
            "loan_balance": max(0.0, loans_given - repayments),
            "last_payment_date": last_payment,
            "verified_count": verified_count,
            "payment_count": len(contributions),
            "verified_percent": round(100 * verified_count / len(contributions)) if contributions else 0,
            "lateness_growing": lateness_growing,
            "status": "Loan outstanding" if loans_given > repayments else ("Behind" if amount_behind > 0 else "Up to date"),
        })
    return output


def dashboard_data(period: str) -> dict[str, object]:
    members = member_stats()
    ledger = [entry for entry in all_ledger_entries() if not entry["is_voided"]]
    current_month = today_nairobi().strftime("%Y-%m")
    selected = [entry for entry in ledger if period == "all" or entry.get("period_month") == current_month]
    actual_collected = sum(float(entry["amount_kes"]) for entry in selected if entry["type"] == "Contribution")
    rules = current_rules()
    monthly_due = float(rules["monthly_contribution"])
    if period == "all":
        today = today_nairobi()
        expected_months = sum(
            max(
                0,
                (today.year - date.fromisoformat(str(member["joined_date"])).year) * 12
                + today.month
                - date.fromisoformat(str(member["joined_date"])).month
                + 1,
            )
            for member in members
        )
        expected = expected_months * monthly_due
    else:
        expected = len(members) * monthly_due
    unpaid_fines = sum(float(entry["amount_kes"]) for entry in selected if entry["type"] == "Fine")
    collected = min(actual_collected, expected)
    unpaid_contributions = max(0.0, expected - collected)
    today = today_nairobi()
    current_due_date = date(today.year, today.month, min(int(rules["due_day"]), 28))
    is_past_grace = today > current_due_date + timedelta(days=int(rules["grace_days"]))
    pending = 0.0 if period == "all" or is_past_grace else unpaid_contributions
    owed = unpaid_fines + (unpaid_contributions if is_past_grace or period == "all" else 0.0)
    segments = donut_segments(collected, pending, owed)
    loans_outstanding = sum(float(member["loan_balance"]) for member in members)
    return {
        "period": period,
        "segments": segments,
        "total_contributed": sum(float(entry["amount_kes"]) for entry in ledger if entry["type"] == "Contribution"),
        "amount_owed": sum(float(member["amount_owed"]) for member in members) + unpaid_fines,
        "pending_this_month": max(0.0, expected - sum(float(entry["amount_kes"]) for entry in ledger if entry.get("period_month") == current_month and entry["type"] == "Contribution")) if not is_past_grace else 0.0,
        "loans_outstanding": loans_outstanding,
        "needs_attention": sorted((member for member in members if member["amount_owed"] > 0), key=lambda member: member["amount_owed"], reverse=True)[:5],
        "members": members,
    }


@app.get("/api/state")
def get_state() -> dict[str, object]:
    pending_items = all_inbox_items()
    evidence = inbox_evidence()
    for item in pending_items:
        item["possible_matches"] = [
            candidate["id"]
            for candidate in evidence
            if candidate["source"] == "mpesa"
            and candidate["id"] != item["id"]
            and item.get("source") == "whatsapp"
            and item.get("parsed_member_id")
            and item.get("parsed_member_id") == candidate.get("parsed_member_id")
            and item.get("parsed_amount") is not None
            and item.get("parsed_amount") == candidate.get("parsed_amount")
            and item.get("parsed_date")
            and candidate.get("parsed_date")
            and abs((date.fromisoformat(str(item["parsed_date"])) - date.fromisoformat(str(candidate["parsed_date"]))).days) <= 3
        ]
    return {
        "members": all_members(),
        "rules": current_rules(),
        "inbox": pending_items,
        "evidence": evidence,
        "ledger": [
            {
                **entry,
                "evidence": [
                    item for item in evidence
                    if item["id"] in entry["evidence_ids"]
                ],
                "verified_by_mpesa": any(
                    item["id"] in entry["evidence_ids"] and item["source"] == "mpesa"
                    for item in evidence
                ),
            }
            for entry in all_ledger_entries()
        ],
        "summary": storage_summary(),
    }


@app.post("/api/inbox/import")
def import_inbox_item(request: InboxImportRequest) -> dict[str, object]:
    return insert_inbox_item(request)


@app.post("/api/inbox/{item_id}/record")
def record_inbox_item(item_id: str, request: RecordInboxRequest) -> dict[str, object]:
    if request.amount_kes <= 0 or not request.member_id:
        raise HTTPException(status_code=422, detail="A positive amount and member are required")
    with connect_database() as connection:
        item = connection.execute(
            "SELECT * FROM inbox_items WHERE id = ? AND state = 'unreviewed'", (item_id,)
        ).fetchone()
        if item is None:
            raise HTTPException(status_code=404, detail="Unreviewed inbox item not found")
        evidence_ids = request.evidence_ids if request.evidence_ids is not None else [item_id]
        entry_id = str(uuid.uuid4())
        connection.execute(
            """INSERT INTO ledger_entries
            (id, date, amount_kes, member_id, type, method, note, created_at,
             evidence_ids, period_month)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (entry_id, request.date, request.amount_kes, request.member_id, request.type,
             request.method, request.note, now_iso(), json.dumps(evidence_ids), request.period_month),
        )
        connection.execute("UPDATE inbox_items SET state = 'recorded' WHERE id = ?", (item_id,))
    return {"id": entry_id}


@app.post("/api/inbox/{item_id}/ignore")
def ignore_inbox_item(item_id: str) -> dict[str, bool]:
    with connect_database() as connection:
        result = connection.execute(
            "UPDATE inbox_items SET state = 'ignored' WHERE id = ? AND state = 'unreviewed'",
            (item_id,),
        )
    if result.rowcount == 0:
        raise HTTPException(status_code=404, detail="Unreviewed inbox item not found")
    return {"ignored": True}


@app.post("/api/ledger")
def create_manual_payment(request: ManualPaymentRequest) -> dict[str, str]:
    if request.amount_kes <= 0:
        raise HTTPException(status_code=422, detail="Amount must be positive")
    entry_id = str(uuid.uuid4())
    with connect_database() as connection:
        connection.execute(
            """INSERT INTO ledger_entries
            (id, date, amount_kes, member_id, type, method, note, created_at,
             evidence_ids, period_month)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, '[]', ?)""",
            (entry_id, request.date, request.amount_kes, request.member_id, request.type,
             request.method, request.note, now_iso(), request.period_month),
        )
    return {"id": entry_id}


@app.put("/api/ledger/{entry_id}")
def edit_ledger_entry(entry_id: str, request: EditLedgerRequest) -> dict[str, object]:
    with connect_database() as connection:
        old = connection.execute(
            "SELECT * FROM ledger_entries WHERE id = ? AND is_voided = 0", (entry_id,)
        ).fetchone()
        if old is None:
            raise HTTPException(status_code=404, detail="Ledger entry not found")
        connection.execute(
            "INSERT INTO ledger_audit (id, entry_id, action, old_values, created_at) VALUES (?, ?, 'edited', ?, ?)",
            (str(uuid.uuid4()), entry_id, json.dumps(dict(old)), now_iso()),
        )
        connection.execute(
            """UPDATE ledger_entries SET amount_kes = ?, date = ?, member_id = ?,
            type = ?, note = ?, period_month = substr(?, 1, 7), edited = 1 WHERE id = ?""",
            (request.amount_kes, request.date, request.member_id, request.type,
             request.note, request.date, entry_id),
        )
    return {"edited": True}


@app.post("/api/ledger/{entry_id}/void")
def void_ledger_entry(entry_id: str, request: VoidLedgerRequest) -> dict[str, bool]:
    reason = request.reason.strip()
    if not reason:
        raise HTTPException(status_code=422, detail="A void reason is required")
    with connect_database() as connection:
        old = connection.execute(
            "SELECT * FROM ledger_entries WHERE id = ? AND is_voided = 0", (entry_id,)
        ).fetchone()
        if old is None:
            raise HTTPException(status_code=404, detail="Ledger entry not found")
        connection.execute(
            "INSERT INTO ledger_audit (id, entry_id, action, old_values, reason, created_at) VALUES (?, ?, 'voided', ?, ?, ?)",
            (str(uuid.uuid4()), entry_id, json.dumps(dict(old)), reason, now_iso()),
        )
        connection.execute(
            "UPDATE ledger_entries SET is_voided = 1, void_reason = ? WHERE id = ?",
            (reason, entry_id),
        )
    return {"voided": True}


@app.get("/api/ledger/{entry_id}/audit")
def get_ledger_audit(entry_id: str) -> list[dict[str, object]]:
    with connect_database() as connection:
        rows = connection.execute(
            "SELECT * FROM ledger_audit WHERE entry_id = ? ORDER BY created_at DESC",
            (entry_id,),
        ).fetchall()
    return [row_dict(row) for row in rows]


@app.post("/api/members")
def create_member(request: MemberRequest) -> dict[str, str]:
    member_id = str(uuid.uuid4())
    with connect_database() as connection:
        connection.execute(
            "INSERT INTO members (id, name, phone, joined_date, active) VALUES (?, ?, ?, ?, ?)",
            (member_id, request.name.strip(), request.phone.strip(), request.joined_date or today_nairobi().isoformat(), int(request.active)),
        )
    return {"id": member_id}


@app.put("/api/members/{member_id}")
def update_member(member_id: str, request: MemberRequest) -> dict[str, bool]:
    with connect_database() as connection:
        result = connection.execute(
            "UPDATE members SET name = ?, phone = ?, joined_date = ?, active = ? WHERE id = ?",
            (request.name.strip(), request.phone.strip(), request.joined_date or today_nairobi().isoformat(), int(request.active), member_id),
        )
    if result.rowcount == 0:
        raise HTTPException(status_code=404, detail="Member not found")
    return {"updated": True}


@app.put("/api/rules")
def update_rules(request: RulesRequest) -> dict[str, object]:
    if request.monthly_contribution < 0 or request.fine_amount < 0 or not 1 <= request.due_day <= 28 or request.grace_days < 0:
        raise HTTPException(status_code=422, detail="Invalid contribution rules")
    with connect_database() as connection:
        connection.execute(
            """UPDATE contribution_rules SET monthly_contribution = ?, due_day = ?,
            grace_days = ?, fine_amount = ? WHERE id = 1""",
            (request.monthly_contribution, request.due_day, request.grace_days, request.fine_amount),
        )
    return current_rules()


@app.get("/api/ledger/members")
def get_member_ledger() -> list[dict[str, object]]:
    return member_stats()


@app.get("/api/dashboard")
def get_dashboard(period: Literal["month", "all"] = "month") -> dict[str, object]:
    return dashboard_data(period)


@app.get("/api/analytics")
def get_analytics() -> dict[str, object]:
    return build_analytics(
        all_ledger_entries(),
        all_members(),
        current_rules(),
        all_inbox_items(),
        inbox_evidence(),
        today_nairobi(),
    )


@app.get("/api/insight")
def get_insight(refresh: bool = False) -> dict[str, object]:
    ledger = [entry for entry in all_ledger_entries() if not entry["is_voided"]]
    evidence_by_id = {item["id"]: item for item in inbox_evidence()}
    for entry in ledger:
        entry["verified_by_mpesa"] = any(
            evidence_by_id.get(evidence_id, {}).get("source") == "mpesa"
            for evidence_id in entry["evidence_ids"]
        )
    members = member_stats()
    rules = current_rules()
    facts = build_insight_facts(ledger, members, float(rules["monthly_contribution"]))
    cache_key = hashlib.sha256(
        json.dumps({"facts": facts, "ledger": ledger}, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()
    if not refresh and cache_key in _insight_cache:
        return {**_insight_cache[cache_key], "cached": True}

    ai_unavailable = False
    global _groq_last_error
    try:
        reply = call_groq_json(
            model=os.environ.get("GROQ_MODEL_INSIGHT", "openai/gpt-oss-120b"),
            schema_name="treasurer_insight",
            schema=INSIGHT_SCHEMA,
            system_prompt=(
                "Write a concise plain-English treasurer narrative from the supplied facts. "
                "Do not calculate or introduce any numbers. Return no more than 4 insights "
                "and 3 actions; keep each under 25 words."
            ),
            user_prompt=json.dumps(facts, ensure_ascii=True),
        )
        insight = validate_insight_reply(reply, facts)
        _groq_last_error = ""
    except Exception as error:
        _groq_last_error = log_groq_fallback("Groq insight request failed", error)
        insight = fallback_insight(facts)
        ai_unavailable = True

    selected_model = os.environ.get("GROQ_MODEL_INSIGHT", "openai/gpt-oss-120b")
    result: dict[str, object] = {
        **insight,
        "facts": facts,
        "ai_unavailable": ai_unavailable,
        "ai_source": "groq" if not ai_unavailable else "basic_rules",
        "ai_model": selected_model,
        "ai_error": _groq_last_error if ai_unavailable else "",
        "disclaimer": (
            "AI-generated summary. Check the numbers above."
            if not ai_unavailable
            else "Basic-rule summary. Check the numbers above."
        ),
        "cached": False,
    }
    _insight_cache.clear()
    _insight_cache[cache_key] = result
    return result


@app.get("/api/insight/status")
def get_insight_status() -> dict[str, object]:
    api_key = os.environ.get("GROQ_API_KEY", "").strip()
    return {
        "key_configured": bool(api_key),
        "key_source": "environment_or_dotenv" if api_key else "missing",
        "parse_model": os.environ.get("GROQ_MODEL_PARSE", "openai/gpt-oss-120b"),
        "insight_model": os.environ.get("GROQ_MODEL_INSIGHT", "openai/gpt-oss-120b"),
        "last_error": _groq_last_error,
        "streaming": False,
        "timeout_seconds": 15,
    }


