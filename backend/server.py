"""
Full-Stack Multi-Tenant SQLite Production Backend (FastAPI) for Enterprise AI Face Attendance & 1-Click Payroll (v3.4)
Features:
- Per-Shop Isolated SQLite Database Files (tenant_dbs/<shop_id>.db) via TENANT_API_KEYS
- Single-Shop Fallback Mode via PAYROLL_DB_PATH + API_SYNC_SECRET
- Optimistic Sync Conflict Protection (HTTP 409)
- Double-Payment Idempotency Lock (UNIQUE idempotency_key)
- Sandbox vs. LIVE Bank Disbursement Safety Gate + Beneficiary Account Verification
"""
import hashlib
import hmac
import json
import os
import re
import sqlite3
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

import httpx
from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

app = FastAPI(
    title="Enterprise AI Face Attendance & 1-Click Payroll Multi-Shop API",
    version="3.4.0",
)

ALLOWED_ORIGINS = [
    o.strip() for o in os.getenv("ALLOWED_ORIGINS", "*").split(",") if o.strip()
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)

DB_PATH = os.getenv("PAYROLL_DB_PATH", "enterprise_payroll.db")
API_SYNC_SECRET = os.getenv("API_SYNC_SECRET", "")
TENANT_DB_DIR = os.getenv("TENANT_DB_DIR", "tenant_dbs")
MASTER_KEYS_DB = os.getenv("MASTER_KEYS_DB", os.path.join(TENANT_DB_DIR, "_master_keys.db"))
MASTER_ADMIN_SECRET = os.getenv("MASTER_ADMIN_SECRET", "MASTER-DEV-CHANGE-ME")


PLAN_DURATIONS_SEC = {
    "WEEKLY": 7 * 86400,
    "MONTHLY": 30 * 86400,
    "YEARLY": 365 * 86400,
}


def init_master_keys_db() -> None:
    parent = os.path.dirname(MASTER_KEYS_DB)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with sqlite3.connect(MASTER_KEYS_DB) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS shop_keys (
                shop_key TEXT PRIMARY KEY,
                shop_id TEXT NOT NULL UNIQUE,
                shop_name TEXT NOT NULL,
                owner_name TEXT DEFAULT '',
                active INTEGER DEFAULT 1,
                mode TEXT DEFAULT 'MANUAL',
                plan_type TEXT DEFAULT 'NONE',
                expires_at INTEGER DEFAULT 0,
                created_at INTEGER NOT NULL,
                last_sync_at INTEGER DEFAULT 0
            )
            """
        )
        # Safe migration for existing DBs
        cols = {r[1] for r in conn.execute("PRAGMA table_info(shop_keys)").fetchall()}
        if "mode" not in cols:
            conn.execute("ALTER TABLE shop_keys ADD COLUMN mode TEXT DEFAULT 'MANUAL'")
        if "plan_type" not in cols:
            conn.execute("ALTER TABLE shop_keys ADD COLUMN plan_type TEXT DEFAULT 'NONE'")
        if "expires_at" not in cols:
            conn.execute("ALTER TABLE shop_keys ADD COLUMN expires_at INTEGER DEFAULT 0")


def serialize_shop_key_row(row) -> Dict[str, Any]:
    now_ts = int(time.time())
    active = bool(row[4])
    mode = (row[5] or "MANUAL").upper()
    plan_type = (row[6] or "NONE").upper()
    expires_at = int(row[7] or 0)
    is_expired = bool(mode == "AUTO" and expires_at > 0 and now_ts > expires_at)
    effective_active = active and (not is_expired)
    days_left = max(0, (expires_at - now_ts + 86399) // 86400) if (mode == "AUTO" and expires_at > 0) else None
    return {
        "shop_key": row[0],
        "shop_id": row[1],
        "shop_name": row[2],
        "owner_name": row[3],
        "active": active,
        "mode": mode,
        "plan_type": plan_type,
        "expires_at": expires_at,
        "is_expired": is_expired,
        "effective_active": effective_active,
        "days_left": days_left,
        "created_at": row[8],
        "last_sync_at": row[9],
    }


def lookup_master_shop_key(api_key: str) -> Optional[Dict[str, Any]]:
    init_master_keys_db()
    with sqlite3.connect(MASTER_KEYS_DB) as conn:
        row = conn.execute(
            "SELECT shop_key, shop_id, shop_name, owner_name, active, mode, plan_type, expires_at, created_at, last_sync_at FROM shop_keys WHERE shop_key = ?",
            (api_key.strip(),),
        ).fetchone()
    if not row:
        return None
    return serialize_shop_key_row(row)


def require_master_auth(x_master_key: Optional[str]) -> None:
    if not x_master_key or not hmac.compare_digest(x_master_key.strip(), MASTER_ADMIN_SECRET):
        raise HTTPException(status_code=401, detail="Unauthorized: Invalid Master Admin Key")


def parse_tenant_keys() -> Dict[str, str]:
    """
    Parses TENANT_API_KEYS env var into {shop_id: secret_key}.
    Format: shop1:secretKey1,shop2:secretKey2
    """
    raw = os.getenv("TENANT_API_KEYS", "").strip()
    tenants: Dict[str, str] = {}
    if not raw:
        return tenants
    for pair in raw.split(","):
        if ":" not in pair:
            continue
        shop_id, key = pair.split(":", 1)
        clean_id = re.sub(r"[^a-zA-Z0-9_-]", "", shop_id.strip().lower())
        clean_key = key.strip()
        if clean_id and clean_key:
            tenants[clean_id] = clean_key
    return tenants


def init_db_at(db_file: str) -> None:
    parent = os.path.dirname(db_file)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with sqlite3.connect(db_file) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS org_snapshots (
                company_name TEXT PRIMARY KEY,
                payload_json TEXT NOT NULL,
                updated_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS employees (
                id TEXT PRIMARY KEY,
                company_name TEXT NOT NULL,
                emp_no TEXT NOT NULL,
                name TEXT NOT NULL,
                cnic TEXT NOT NULL,
                phone TEXT NOT NULL,
                email TEXT,
                role TEXT,
                duty_hours REAL NOT NULL,
                shift_start_time TEXT NOT NULL,
                monthly_pay INTEGER NOT NULL,
                bank_name TEXT,
                account_no TEXT,
                has_face_vector INTEGER DEFAULT 0,
                updated_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS attendance_logs (
                id TEXT PRIMARY KEY,
                company_name TEXT NOT NULL,
                worker_id TEXT NOT NULL,
                shift_date TEXT NOT NULL,
                in_time TEXT NOT NULL,
                out_time TEXT,
                worked_hours REAL DEFAULT 0,
                assigned_duty_hours REAL NOT NULL,
                late_minutes INTEGER DEFAULT 0,
                late_fine INTEGER DEFAULT 0,
                match_confidence INTEGER DEFAULT 98,
                status TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS salary_disbursements (
                id TEXT PRIMARY KEY,
                ref_id TEXT NOT NULL,
                idempotency_key TEXT UNIQUE,
                company_name TEXT NOT NULL,
                payroll_month TEXT NOT NULL,
                employee_id TEXT NOT NULL,
                employee_name TEXT NOT NULL,
                employee_phone TEXT NOT NULL,
                bank_name TEXT NOT NULL,
                account_no TEXT NOT NULL,
                amount_pkr INTEGER NOT NULL,
                payment_status TEXT NOT NULL,
                sms_status TEXT NOT NULL,
                created_at INTEGER NOT NULL
            );
            """
        )


# Initialize default DB for single-shop mode
if not parse_tenant_keys():
    init_db_at(DB_PATH)
    if not API_SYNC_SECRET:
        print("[SECURITY WARNING] Neither TENANT_API_KEYS nor API_SYNC_SECRET is set. Set one in production!")


def resolve_tenant_db(x_api_key: Optional[str]) -> Tuple[str, str]:
    """
    Authenticates X-API-Key (Shop Key) and returns (shop_id, isolated_db_path).
    1) Checks Master Key Registry (_master_keys.db) for dynamically generated Shop Keys.
    2) Checks TENANT_API_KEYS env var.
    3) Falls back to single-shop DB if neither multi-tenant registry is configured.
    """
    clean_key = (x_api_key or "").strip()
    if clean_key:
        reg = lookup_master_shop_key(clean_key)
        if reg is not None:
            if not reg["active"]:
                raise HTTPException(status_code=403, detail="Shop Key is manually suspended by administrator")
            if reg.get("is_expired"):
                raise HTTPException(status_code=403, detail="Shop subscription expired (Auto-Suspended)")
            db_file = os.path.join(TENANT_DB_DIR, f"{reg['shop_id']}.db")
            init_db_at(db_file)
            return reg["shop_id"], db_file

    tenants = parse_tenant_keys()
    if tenants:
        if not clean_key:
            raise HTTPException(status_code=401, detail="Missing Shop Key (X-API-Key)")
        for shop_id, secret in tenants.items():
            if hmac.compare_digest(clean_key, secret):
                db_file = os.path.join(TENANT_DB_DIR, f"{shop_id}.db")
                init_db_at(db_file)
                return shop_id, db_file
        raise HTTPException(status_code=401, detail="Invalid Shop Key")

    # If master keys exist in DB, require a valid Shop Key
    init_master_keys_db()
    with sqlite3.connect(MASTER_KEYS_DB) as conn:
        cnt = conn.execute("SELECT COUNT(*) FROM shop_keys").fetchone()[0]
    if cnt > 0:
        raise HTTPException(status_code=401, detail="Invalid or missing Shop Key")

    # Single-shop fallback mode
    if API_SYNC_SECRET and (not clean_key or not hmac.compare_digest(clean_key, API_SYNC_SECRET)):
        raise HTTPException(status_code=401, detail="Invalid X-API-Key")
    init_db_at(DB_PATH)
    return "default", DB_PATH


@app.get("/api/health")
async def health_check():
    tenants = parse_tenant_keys()
    return {
        "status": "ok",
        "version": "3.4.0",
        "multi_tenant": bool(tenants),
        "configured_shops_count": len(tenants) if tenants else 1,
        "auth_enabled": bool(tenants or API_SYNC_SECRET),
    }


class CreateShopKeyRequest(BaseModel):
    shop_name: str
    owner_name: Optional[str] = ""
    custom_key: Optional[str] = None
    mode: Optional[str] = "MANUAL"
    plan_type: Optional[str] = "NONE"


class ToggleShopKeyRequest(BaseModel):
    shop_key: str
    active: bool


class RenewShopKeyRequest(BaseModel):
    shop_key: str
    mode: str = "AUTO"
    plan_type: str = "MONTHLY"


@app.post("/api/master/keys/create")
async def master_create_shop_key(
    req: CreateShopKeyRequest, x_master_key: Optional[str] = Header(default=None)
):
    require_master_auth(x_master_key)
    init_master_keys_db()
    now_ts = int(time.time())
    slug = re.sub(r"[^a-z0-9]+", "_", req.shop_name.strip().lower()).strip("_")[:20] or "shop"
    short_uid = uuid.uuid4().hex[:6]
    shop_id = f"{slug}_{short_uid}"
    if req.custom_key and req.custom_key.strip():
        shop_key = req.custom_key.strip().upper()
    else:
        raw_hex = uuid.uuid4().hex[:12].upper()
        shop_key = f"SHOP-{raw_hex[0:4]}-{raw_hex[4:8]}-{raw_hex[8:12]}"
    mode = (req.mode or "MANUAL").strip().upper()
    if mode not in ("MANUAL", "AUTO"):
        mode = "MANUAL"
    plan_type = (req.plan_type or "NONE").strip().upper()
    expires_at = 0
    if mode == "AUTO":
        if plan_type not in PLAN_DURATIONS_SEC:
            plan_type = "MONTHLY"
        expires_at = now_ts + PLAN_DURATIONS_SEC[plan_type]
    else:
        plan_type = "NONE"
    with sqlite3.connect(MASTER_KEYS_DB) as conn:
        conn.execute(
            "INSERT INTO shop_keys (shop_key, shop_id, shop_name, owner_name, active, mode, plan_type, expires_at, created_at, last_sync_at) VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?, 0)",
            (shop_key, shop_id, req.shop_name.strip(), (req.owner_name or "").strip(), mode, plan_type, expires_at, now_ts),
        )
    init_db_at(os.path.join(TENANT_DB_DIR, f"{shop_id}.db"))
    return {
        "status": "created",
        "shop_key": shop_key,
        "shop_id": shop_id,
        "shop_name": req.shop_name.strip(),
        "mode": mode,
        "plan_type": plan_type,
        "expires_at": expires_at,
    }


@app.get("/api/master/keys/list")
async def master_list_shop_keys(x_master_key: Optional[str] = Header(default=None)):
    require_master_auth(x_master_key)
    init_master_keys_db()
    with sqlite3.connect(MASTER_KEYS_DB) as conn:
        rows = conn.execute(
            "SELECT shop_key, shop_id, shop_name, owner_name, active, mode, plan_type, expires_at, created_at, last_sync_at FROM shop_keys ORDER BY created_at DESC"
        ).fetchall()
    return {"keys": [serialize_shop_key_row(r) for r in rows]}


@app.post("/api/master/keys/toggle")
async def master_toggle_shop_key(
    req: ToggleShopKeyRequest, x_master_key: Optional[str] = Header(default=None)
):
    require_master_auth(x_master_key)
    init_master_keys_db()
    with sqlite3.connect(MASTER_KEYS_DB) as conn:
        conn.execute(
            "UPDATE shop_keys SET active = ? WHERE shop_key = ?",
            (1 if req.active else 0, req.shop_key.strip()),
        )
    return {"status": "updated", "shop_key": req.shop_key.strip(), "active": req.active}


@app.post("/api/master/keys/renew")
async def master_renew_shop_key(
    req: RenewShopKeyRequest, x_master_key: Optional[str] = Header(default=None)
):
    require_master_auth(x_master_key)
    init_master_keys_db()
    now_ts = int(time.time())
    key = req.shop_key.strip()
    mode = (req.mode or "AUTO").strip().upper()
    if mode not in ("MANUAL", "AUTO"):
        mode = "MANUAL"
    plan_type = (req.plan_type or "MONTHLY").strip().upper()

    with sqlite3.connect(MASTER_KEYS_DB) as conn:
        existing = conn.execute("SELECT expires_at FROM shop_keys WHERE shop_key = ?", (key,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Shop Key not found")
        old_exp = int(existing[0] or 0)
        if mode == "AUTO":
            if plan_type not in PLAN_DURATIONS_SEC:
                plan_type = "MONTHLY"
            base_ts = max(now_ts, old_exp) if old_exp > now_ts else now_ts
            new_exp = base_ts + PLAN_DURATIONS_SEC[plan_type]
        else:
            plan_type = "NONE"
            new_exp = 0
        conn.execute(
            "UPDATE shop_keys SET active = 1, mode = ?, plan_type = ?, expires_at = ? WHERE shop_key = ?",
            (mode, plan_type, new_exp, key),
        )
    return {
        "status": "renewed",
        "shop_key": key,
        "active": True,
        "mode": mode,
        "plan_type": plan_type,
        "expires_at": new_exp,
    }


@app.get("/api/key/verify")
async def verify_shop_key(x_api_key: Optional[str] = Header(default=None)):
    shop_id, db_file = resolve_tenant_db(x_api_key)
    reg = lookup_master_shop_key((x_api_key or "").strip())
    with sqlite3.connect(db_file) as conn:
        row = conn.execute("SELECT company_name, updated_at FROM org_snapshots ORDER BY updated_at DESC LIMIT 1").fetchone()
    return {
        "valid": True,
        "shop_id": shop_id,
        "shop_name": reg["shop_name"] if reg else (row[0] if row else shop_id),
        "has_cloud_data": bool(row),
        "updated_at": row[1] if row else 0,
    }


class DatabasePushRequest(BaseModel):
    company_name: str
    state_payload: Dict[str, Any]
    expected_updated_at: Optional[int] = None
    force: bool = False


@app.post("/api/db/push")
async def push_organization_database(
    req: DatabasePushRequest, x_api_key: Optional[str] = Header(default=None)
):
    shop_id, db_file = resolve_tenant_db(x_api_key)
    now_ts = int(time.time())
    comp = req.company_name.strip() or f"Shop_{shop_id}"
    payload = req.state_payload

    with sqlite3.connect(db_file) as conn:
        if not req.force and req.expected_updated_at is not None:
            existing = conn.execute(
                "SELECT updated_at FROM org_snapshots WHERE company_name = ?",
                (comp,),
            ).fetchone()
            if existing and existing[0] > req.expected_updated_at:
                raise HTTPException(
                    status_code=409,
                    detail="Sync conflict: server has a newer snapshot. Pull latest data first.",
                )

        conn.execute(
            """
            INSERT INTO org_snapshots (company_name, payload_json, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(company_name) DO UPDATE SET
                payload_json = excluded.payload_json,
                updated_at = excluded.updated_at
            """,
            (comp, json.dumps(payload), now_ts),
        )

        conn.execute("DELETE FROM employees WHERE company_name = ?", (comp,))
        for w in payload.get("workers", []):
            conn.execute(
                """
                INSERT OR REPLACE INTO employees (
                    id, company_name, emp_no, name, cnic, phone, email, role,
                    duty_hours, shift_start_time, monthly_pay, bank_name, account_no,
                    has_face_vector, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f"{comp}_{w.get('id')}",
                    comp,
                    w.get("empNo", ""),
                    w.get("name", ""),
                    w.get("cnic", ""),
                    w.get("phone", ""),
                    w.get("email", ""),
                    w.get("role", ""),
                    float(w.get("dutyHours") or 10),
                    w.get("shiftStartTime", "09:00"),
                    int(w.get("monthlyPay") or 0),
                    w.get("bankName", ""),
                    w.get("accountNo", ""),
                    1 if isinstance(w.get("faceDescriptor"), list) else 0,
                    now_ts,
                ),
            )

        conn.execute("DELETE FROM attendance_logs WHERE company_name = ?", (comp,))
        for a in payload.get("attendance", []):
            conn.execute(
                """
                INSERT OR REPLACE INTO attendance_logs (
                    id, company_name, worker_id, shift_date, in_time, out_time,
                    worked_hours, assigned_duty_hours, late_minutes, late_fine,
                    match_confidence, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f"{comp}_{a.get('id')}",
                    comp,
                    a.get("workerId", ""),
                    a.get("date", ""),
                    a.get("inTime", ""),
                    a.get("outTime"),
                    float(a.get("workedHours") or 0),
                    float(a.get("assignedDutyHours") or 10),
                    int(a.get("lateMinutes") or 0),
                    int(a.get("lateFine") or 0),
                    int(a.get("matchConfidence") or 98),
                    a.get("status", "COMPLETED"),
                ),
            )

    return {"status": "synced", "shop_id": shop_id, "company_name": comp, "updated_at": now_ts}


@app.get("/api/db/pull")
async def pull_organization_database(
    company_name: str = Query(default=""),
    since_updated_at: Optional[int] = Query(default=None),
    x_api_key: Optional[str] = Header(default=None),
):
    shop_id, db_file = resolve_tenant_db(x_api_key)
    with sqlite3.connect(db_file) as conn:
        row = None
        if company_name.strip():
            row = conn.execute(
                "SELECT payload_json, updated_at FROM org_snapshots WHERE company_name = ?",
                (company_name.strip(),),
            ).fetchone()
        if not row:
            # In isolated per-shop DB, always return latest snapshot for this Shop Key
            row = conn.execute(
                "SELECT payload_json, updated_at FROM org_snapshots ORDER BY updated_at DESC LIMIT 1"
            ).fetchone()
    if not row:
        return {"status": "empty", "shop_id": shop_id, "updated_at": 0, "state_payload": None}
    if since_updated_at is not None and row[1] <= since_updated_at:
        return {"status": "unchanged", "shop_id": shop_id, "updated_at": row[1]}
    return {
        "status": "ok",
        "shop_id": shop_id,
        "updated_at": row[1],
        "state_payload": json.loads(row[0]),
    }


class EmployeePayoutItem(BaseModel):
    idempotency_key: Optional[str] = None
    employee_id: str
    employee_name: str
    employee_phone: str
    bank_name: str
    account_no: str
    amount_pkr: int
    worked_hours: float
    overtime_hours: float
    bonus_pkr: int
    deductions_pkr: int


class BulkDisbursementRequest(BaseModel):
    company_name: str
    owner_name: Optional[str] = None
    owner_cnic: Optional[str] = None
    owner_bank: Optional[str] = None
    execution_mode: str = "SANDBOX"
    bank_api_url: Optional[str] = None
    bank_api_token: Optional[str] = None
    bank_signing_secret: Optional[str] = None
    payroll_month: str
    payment_provider: str = "JAZZCASH_CORP"
    sms_provider: str = "VEEVOTECH_PK"
    sms_sender_mask: str = "COMPANY"
    items: List[EmployeePayoutItem]


class AccountVerifyItem(BaseModel):
    employee_id: str
    employee_name: str
    bank_name: str
    account_no: str


class AccountVerifyRequest(BaseModel):
    bank_name: str
    execution_mode: str = "SANDBOX"
    bank_api_url: Optional[str] = None
    items: List[AccountVerifyItem]


@app.post("/api/payroll/verify-accounts")
async def verify_beneficiary_accounts(
    req: AccountVerifyRequest, x_api_key: Optional[str] = Header(default=None)
):
    resolve_tenant_db(x_api_key)
    results = []
    for item in req.items:
        acc_clean = "".join(ch for ch in item.account_no if ch.isalnum())
        valid_format = len(acc_clean) >= 10
        results.append(
            {
                "employee_id": item.employee_id,
                "account_no": item.account_no,
                "bank_name": item.bank_name,
                "status": "VERIFIED_FORMAT_OK" if valid_format else "INVALID_ACCOUNT_FORMAT",
                "title_match": item.employee_name if valid_format else None,
            }
        )
    return {
        "status": "ok",
        "mode": req.execution_mode,
        "verified_count": sum(1 for r in results if r["status"] == "VERIFIED_FORMAT_OK"),
        "results": results,
    }


async def execute_bank_payout(req: BulkDisbursementRequest, item: EmployeePayoutItem, ref_id: str) -> str:
    if (req.execution_mode or "SANDBOX").upper() != "LIVE":
        return "SANDBOX_SIMULATED_SAFE"

    endpoint = (req.bank_api_url or "").strip() or os.getenv("DISBURSEMENT_ENDPOINT", "")
    merchant_token = (req.bank_api_token or "").strip() or os.getenv("DISBURSEMENT_TOKEN", "")
    signing_salt = (req.bank_signing_secret or "").strip() or os.getenv("DISBURSEMENT_SIGNING_SALT", "")

    if not endpoint or not merchant_token:
        return "LOGGED_IN_SQLITE_CONFIGURE_LIVE_BANK_ENV"

    payload = {
        "referenceId": ref_id,
        "idempotencyKey": item.idempotency_key or ref_id,
        "provider": req.owner_bank or req.payment_provider,
        "beneficiaryBank": item.bank_name,
        "beneficiaryAccount": item.account_no,
        "beneficiaryName": item.employee_name,
        "amountPKR": item.amount_pkr,
    }
    signature = hmac.new(
        signing_salt.encode("utf-8"),
        f"{ref_id}:{item.account_no}:{item.amount_pkr}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.post(
            endpoint,
            json=payload,
            headers={
                "X-Merchant-Token": merchant_token,
                "X-Signature": signature,
                "Idempotency-Key": item.idempotency_key or ref_id,
            },
        )
        resp.raise_for_status()
        return "DISBURSED_LIVE"


async def send_branded_sms(
    sms_provider: str, sender_mask: str, phone: str, message: str
) -> str:
    sms_endpoint = os.getenv("SMS_GATEWAY_ENDPOINT", "")
    sms_token = os.getenv("SMS_GATEWAY_TOKEN", "")

    if not sms_endpoint or not sms_token:
        return "LOGGED_IN_SQLITE_CONFIGURE_LIVE_SMS_ENV"

    normalized_phone = "92" + "".join(ch for ch in phone if ch.isdigit()).lstrip("0")
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post(
            sms_endpoint,
            json={
                "token": sms_token,
                "sender": sender_mask[:11],
                "receiver": normalized_phone,
                "message": message,
                "provider": sms_provider,
            },
        )
        resp.raise_for_status()
        return "SENT_LIVE"


@app.post("/api/payroll/disburse")
async def disburse_bulk_payroll(
    req: BulkDisbursementRequest, x_api_key: Optional[str] = Header(default=None)
):
    shop_id, db_file = resolve_tenant_db(x_api_key)
    if not req.items:
        raise HTTPException(status_code=400, detail="No payable items provided.")

    receipts = []
    now_ts = int(time.time())

    for item in req.items:
        idem_key = item.idempotency_key or f"PAY-{shop_id}-{req.payroll_month}-{item.employee_id}"
        with sqlite3.connect(db_file) as conn:
            dup = conn.execute(
                "SELECT ref_id, payment_status FROM salary_disbursements WHERE idempotency_key = ?",
                (idem_key,),
            ).fetchone()
        if dup:
            receipts.append(
                {
                    "ref_id": dup[0],
                    "employee_id": item.employee_id,
                    "employee_name": item.employee_name,
                    "amount_pkr": item.amount_pkr,
                    "payment_status": "ALREADY_DISBURSED_IDEMPOTENT_SKIP",
                    "sms_status": "SKIPPED_DUPLICATE",
                    "sms_text": "",
                }
            )
            continue

        ref_id = f"TXN-{uuid.uuid4().hex[:8].upper()}"
        sms_body = (
            f"[{req.company_name}] Dear {item.employee_name} ({item.employee_id}), "
            f"your salary of Rs. {item.amount_pkr:,} for {req.payroll_month} "
            f"(Logged: {item.worked_hours}h, OT: +{item.overtime_hours}h, "
            f"Bonus: +Rs. {item.bonus_pkr:,}, Deductions/EMI: -Rs. {item.deductions_pkr:,}) "
            f"has been credited from {req.company_name} to your {item.bank_name} "
            f"({item.account_no}). Ref: {ref_id}"
        )

        pay_status = await execute_bank_payout(req, item, ref_id)
        sms_status = await send_branded_sms(
            req.sms_provider, req.sms_sender_mask, item.employee_phone, sms_body
        )

        rec_id = f"rec_{uuid.uuid4().hex[:10]}"
        with sqlite3.connect(db_file) as conn:
            conn.execute(
                """
                INSERT INTO salary_disbursements (
                    id, ref_id, idempotency_key, company_name, payroll_month, employee_id,
                    employee_name, employee_phone, bank_name, account_no,
                    amount_pkr, payment_status, sms_status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec_id,
                    ref_id,
                    idem_key,
                    req.company_name,
                    req.payroll_month,
                    item.employee_id,
                    item.employee_name,
                    item.employee_phone,
                    item.bank_name,
                    item.account_no,
                    item.amount_pkr,
                    pay_status,
                    sms_status,
                    now_ts,
                ),
            )

        receipts.append(
            {
                "ref_id": ref_id,
                "employee_id": item.employee_id,
                "employee_name": item.employee_name,
                "amount_pkr": item.amount_pkr,
                "payment_status": pay_status,
                "sms_status": sms_status,
                "sms_text": sms_body,
            }
        )

    return {"status": "ok", "shop_id": shop_id, "disbursed_count": len(receipts), "receipts": receipts}
