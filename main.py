

import os
import base64
import time
import hmac
import json
import hashlib
import secrets
import urllib.parse
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import urllib.request
from urllib.parse import parse_qsl

import psycopg
from psycopg.rows import dict_row
from fastapi import FastAPI, Header, HTTPException, Body
from fastapi.middleware.cors import CORSMiddleware

BOT_TOKEN = os.environ["TRAVIC_BOT_TOKEN"]
DATABASE_URL = os.environ["DATABASE_URL"]

MINING_RATE = 5.0
TRAV_JETTON_MASTER = "EQCKxE-GKy0D1LqLh2ztE8AsxEnfWVkN6rJkixbjOfBtmTVp"
MAX_CLAIM_HOURS = 24
MAX_AUTH_AGE = 86400
CHANNEL_CHAT_ID = "@VictorUGCU"
GROUP_CHAT_ID = -1004418513743

CHANNEL_REWARD = 500
GROUP_REWARD = 500
app = FastAPI(title="TRAVIC Mining API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def get_db():
    return psycopg.connect(
        DATABASE_URL,
        row_factory=dict_row,
        connect_timeout=15
    )


def verify_telegram(init_data):
    try:
        fields = dict(parse_qsl(init_data, keep_blank_values=True))
        received_hash = fields.pop("hash")
        auth_date = int(fields["auth_date"])

        if time.time() - auth_date > MAX_AUTH_AGE:
            raise ValueError("Expired Telegram login")

        data_check_string = "\n".join(
            f"{key}={value}"
            for key, value in sorted(fields.items())
        )

        secret_key = hmac.new(
            b"WebAppData",
            BOT_TOKEN.encode(),
            hashlib.sha256
        ).digest()

        calculated_hash = hmac.new(
            secret_key,
            data_check_string.encode(),
            hashlib.sha256
        ).hexdigest()

        if not hmac.compare_digest(calculated_hash, received_hash):
            raise ValueError("Invalid Telegram signature")

        return json.loads(fields["user"])

    except Exception:
        raise HTTPException(
            status_code=401,
            detail="Telegram verification failed. Reopen the Mini App."
        )


def authenticate(authorization):
    if not authorization or not authorization.startswith("tma "):
        raise HTTPException(
            status_code=401,
            detail="Telegram login required"
        )

    return verify_telegram(authorization[4:])



TON_PROOF_VERIFIER_URL = os.environ.get("TON_PROOF_VERIFIER_URL", "").rstrip("/")
TON_PROOF_INTERNAL_SECRET = os.environ.get("TON_PROOF_INTERNAL_SECRET", "")
TONCENTER_API_KEY = os.environ.get("TONCENTER_API_KEY", "")
TRAVIC_TREASURY_ADDRESS = "UQBwfvWKP9RRiT1b4XyUUTtLqXhUYi9g4Ub6AFv_FYQj3jWx"
TON_PROOF_DOMAIN = "travic-hub.github.io"
TON_MAINNET = "-239"

def wallet_rate(balance):
    if balance >= 100000:
        return 20.0
    if balance >= 50000:
        return 12.0
    if balance >= 10000:
        return 8.0
    if balance >= 1000:
        return 6.0
    return MINING_RATE

def get_verified_wallet(conn, user_id):
    return conn.execute("""
        SELECT wallet_address FROM user_wallets
        WHERE telegram_user_id = %s AND verification_status = 'verified'
        ORDER BY verified_at DESC LIMIT 1
    """, (user_id,)).fetchone()

def normalize_ton_address(value):
    value = str(value or "").strip()
    if ":" in value:
        workchain, account = value.split(":", 1)
        if len(account) != 64:
            raise ValueError("Invalid raw TON address")
        return f"{int(workchain)}:{account.lower()}"

    padded = value.replace("-", "+").replace("_", "/")
    padded += "=" * ((4 - len(padded) % 4) % 4)
    decoded = base64.b64decode(padded)
    if len(decoded) != 36 or (decoded[0] & 0x7f) not in (0x11, 0x51):
        raise ValueError("Invalid friendly TON address")

    # Validate the TON friendly-address CRC16-XMODEM checksum.
    crc = 0
    for byte in decoded[:34]:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xffff if crc & 0x8000 else (crc << 1) & 0xffff
    if decoded[34:36] != crc.to_bytes(2, "big"):
        raise ValueError("Invalid TON address checksum")

    workchain = int.from_bytes(decoded[1:2], "big", signed=True)
    return f"{workchain}:{decoded[2:34].hex()}"


def _read_trav_balance_toncenter(wallet_address):
    owner_raw = normalize_ton_address(wallet_address)
    jetton_raw = normalize_ton_address(TRAV_JETTON_MASTER)
    query = urllib.parse.urlencode({
        "owner_address": owner_raw,
        "jetton_address": jetton_raw,
        "limit": 100
    })
    headers = {}
    if TONCENTER_API_KEY:
        headers["X-API-Key"] = TONCENTER_API_KEY
    request = urllib.request.Request(
        "https://toncenter.com/api/v3/jetton/wallets?" + query,
        headers=headers
    )
    with urllib.request.urlopen(request, timeout=12) as response:
        data = json.loads(response.read().decode())

    for item in data.get("jetton_wallets", []):
        try:
            item_owner = normalize_ton_address(item.get("owner"))
            item_jetton = normalize_ton_address(item.get("jetton"))
        except Exception:
            continue
        if item_owner == owner_raw and item_jetton == jetton_raw:
            return int(item["balance"]) / 1_000_000_000
    return 0.0


def _read_trav_balance_tonapi(wallet_address):
    # Independent read-only fallback in case TON Center is rate-limited
    # or its configured API key is rejected.
    account = urllib.parse.quote(str(wallet_address).strip(), safe="")
    headers = {"Accept": "application/json"}
    tonapi_key = os.environ.get("TONAPI_API_KEY", "").strip()
    if tonapi_key:
        headers["Authorization"] = "Bearer " + tonapi_key
    request = urllib.request.Request(
        "https://tonapi.io/v2/accounts/" + account + "/jettons",
        headers=headers
    )
    with urllib.request.urlopen(request, timeout=12) as response:
        data = json.loads(response.read().decode())

    expected_master = normalize_ton_address(TRAV_JETTON_MASTER)
    for item in data.get("balances", []):
        jetton = item.get("jetton") or {}
        candidate = item.get("jetton_address") or jetton.get("address")
        try:
            if normalize_ton_address(candidate) != expected_master:
                continue
            return int(item.get("balance", "0")) / 1_000_000_000
        except Exception:
            continue
    return 0.0


def get_chain_balance(wallet_address):
    errors = []
    try:
        return _read_trav_balance_toncenter(wallet_address)
    except Exception as exc:
        errors.append(type(exc).__name__)
    try:
        return _read_trav_balance_tonapi(wallet_address)
    except Exception as exc:
        errors.append(type(exc).__name__)
    raise RuntimeError("TON balance providers unavailable: " + ", ".join(errors))

def current_mining_rate(conn, user_id):
    wallet = get_verified_wallet(conn, user_id)
    if not wallet:
        return MINING_RATE, 0.0
    try:
        balance = get_chain_balance(wallet["wallet_address"])
        return wallet_rate(balance), balance
    except Exception as exc:
        # Provider failure must never grant a higher tier.
        print("TON balance lookup failed:", type(exc).__name__)
        return MINING_RATE, 0.0

@app.on_event("startup")
def prepare_wallet_tables():
    with get_db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS ton_proof_challenges (
                payload TEXT PRIMARY KEY,
                telegram_user_id BIGINT NOT NULL,
                expires_at DOUBLE PRECISION NOT NULL,
                consumed_at DOUBLE PRECISION
            )
        """)
        conn.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS user_wallets_one_owner
            ON user_wallets (wallet_address)
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS withdrawal_admin_audit (
                audit_id BIGSERIAL PRIMARY KEY,
                withdrawal_id BIGINT NOT NULL,
                admin_telegram_id BIGINT NOT NULL,
                action TEXT NOT NULL,
                note TEXT,
                created_at DOUBLE PRECISION NOT NULL
            )
        """)
        conn.execute("ALTER TABLE withdrawals ADD COLUMN IF NOT EXISTS payout_started_at DOUBLE PRECISION")
        conn.execute("ALTER TABLE withdrawals ADD COLUMN IF NOT EXISTS payout_tx_hash TEXT")
        conn.execute("ALTER TABLE withdrawals ADD COLUMN IF NOT EXISTS payout_boc TEXT")
        conn.execute("ALTER TABLE withdrawals ADD COLUMN IF NOT EXISTS payout_query_id TEXT")
        conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS referred_by BIGINT")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS referral_commissions (
                reward_id BIGSERIAL PRIMARY KEY,
                referrer_id BIGINT NOT NULL REFERENCES users(user_id),
                referred_user_id BIGINT NOT NULL REFERENCES users(user_id),
                claim_transaction_id BIGINT NOT NULL UNIQUE,
                claimed_amount NUMERIC(24, 8) NOT NULL,
                reward_amount NUMERIC(24, 8) NOT NULL,
                created_at DOUBLE PRECISION NOT NULL,
                UNIQUE (referred_user_id, claim_transaction_id)
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS referral_commissions_referrer_idx ON referral_commissions (referrer_id)")

@app.post("/api/ton-proof/payload")
def create_ton_proof_payload(authorization: str = Header(None)):
    user = authenticate(authorization)
    payload = secrets.token_urlsafe(32)
    now = time.time()
    with get_db() as conn:
        conn.execute("""
            INSERT INTO ton_proof_challenges
            (payload, telegram_user_id, expires_at, consumed_at)
            VALUES (%s, %s, %s, NULL)
        """, (payload, int(user["id"]), now + 600))
    return {"payload": payload}

@app.post("/api/ton-proof/verify")
def verify_ton_wallet(
    body: dict = Body(...),
    authorization: str = Header(None)
):
    user = authenticate(authorization)
    user_id = int(user["id"])
    proof = body.get("proof") or {}
    payload = proof.get("payload")
    address = body.get("address")
    network = str(body.get("network", ""))
    if not payload or not address or network != TON_MAINNET:
        raise HTTPException(status_code=400, detail="A TON Mainnet wallet proof is required.")
    if not TON_PROOF_VERIFIER_URL or not TON_PROOF_INTERNAL_SECRET:
        raise HTTPException(status_code=503, detail="Wallet verification service is not configured.")
    with get_db() as conn:
        challenge = conn.execute("""
            SELECT * FROM ton_proof_challenges
            WHERE payload = %s AND telegram_user_id = %s
              AND consumed_at IS NULL AND expires_at > %s
            FOR UPDATE
        """, (payload, user_id, time.time())).fetchone()
        if not challenge:
            raise HTTPException(status_code=401, detail="Wallet proof challenge expired or already used.")
    verifier_body = {
        "address": address,
        "network": network,
        "public_key": body.get("public_key"),
        "proof": proof
    }
    request = urllib.request.Request(
        TON_PROOF_VERIFIER_URL + "/verify",
        data=json.dumps(verifier_body).encode(),
        headers={
            "Content-Type": "application/json",
            "X-Travic-Internal-Secret": TON_PROOF_INTERNAL_SECRET
        },
        method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            verified = json.loads(response.read().decode()).get("valid") is True
    except Exception:
        raise HTTPException(status_code=503, detail="Wallet verification service unavailable.")
    if not verified:
        raise HTTPException(status_code=401, detail="TON wallet ownership proof was not valid.")
    now = time.time()
    now_dt = datetime.now(timezone.utc)
    with get_db() as conn:
        consumed = conn.execute("""
            UPDATE ton_proof_challenges SET consumed_at = %s
            WHERE payload = %s AND telegram_user_id = %s
              AND consumed_at IS NULL AND expires_at > %s
            RETURNING payload
        """, (now, payload, user_id, now)).fetchone()
        if not consumed:
            raise HTTPException(status_code=409, detail="This wallet proof has already been used.")
        conn.execute("""
            INSERT INTO user_wallets
            (telegram_user_id, wallet_address, network, verification_status, created_at, verified_at)
            VALUES (%s, %s, 'TON Mainnet', 'verified', %s, %s)
            ON CONFLICT (wallet_address) DO UPDATE SET
              telegram_user_id = EXCLUDED.telegram_user_id,
              network = EXCLUDED.network,
              verification_status = 'verified',
              verified_at = EXCLUDED.verified_at
            WHERE user_wallets.telegram_user_id = EXCLUDED.telegram_user_id
        """, (user_id, address, now_dt, now_dt))
        wallet = get_verified_wallet(conn, user_id)
        if not wallet or wallet["wallet_address"] != address:
            raise HTTPException(status_code=409, detail="This wallet is already linked to another account.")
    return {"verified": True, "address": address, "network": "TON Mainnet"}


def verify_membership(user_id, chat_id):
    url = (
        f"https://api.telegram.org/bot{BOT_TOKEN}/getChatMember"
        f"?chat_id={chat_id}&user_id={user_id}"
    )

    try:
        with urllib.request.urlopen(url, timeout=15) as response:
            result = json.loads(response.read().decode())

        if not result.get("ok"):
            return False

        status = result["result"]["status"]
        return status in ("member", "administrator", "creator")

    except Exception:
        return False
        
@app.post("/api/tasks/claim")
def claim_task(
    task_key: str,
    authorization: str = Header(None)
):
    user = authenticate(authorization)
    user_id = int(user["id"])
    now = time.time()

    if task_key == "channel":
        chat_id = CHANNEL_CHAT_ID
        reward = CHANNEL_REWARD
        task_name = "Official channel membership"

    elif task_key == "group":
        chat_id = GROUP_CHAT_ID
        reward = GROUP_REWARD
        task_name = "Community group membership"

    else:
        raise HTTPException(
            status_code=400,
            detail="Invalid community task."
        )

    if not verify_membership(user_id, chat_id):
        raise HTTPException(
            status_code=403,
            detail="Join the Telegram channel or group first."
        )

    with get_db() as conn:
        conn.execute("""
            INSERT INTO users
            (user_id, username, balance, referrals, mining_active, created_at)
            VALUES (%s, %s, 0, 0, 0, %s)
            ON CONFLICT (user_id) DO NOTHING
        """, (user_id, user.get("username"), now))

        claimed = conn.execute("""
            INSERT INTO task_claims
            (telegram_user_id, task_key, reward_amount, claimed_at)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (telegram_user_id, task_key) DO NOTHING
            RETURNING id
        """, (user_id, task_key, reward, now)).fetchone()

        if claimed is None:
            raise HTTPException(
                status_code=409,
                detail="You have already claimed this reward."
            )

        conn.execute("""
            UPDATE users
            SET balance = COALESCE(balance, 0) + %s
            WHERE user_id = %s
        """, (reward, user_id))

        conn.execute("""
            LOCK TABLE transactions IN EXCLUSIVE MODE
        """)

        next_id = conn.execute("""
            SELECT COALESCE(MAX(transaction_id), 0) + 1 AS next_id
            FROM transactions
        """).fetchone()["next_id"]

        conn.execute("""
            INSERT INTO transactions
            (transaction_id, user_id, transaction_type,
             amount, description, created_at)
            VALUES (%s, %s, 'task', %s, %s, %s)
        """, (
            next_id, user_id, reward,
            task_name, now
        ))

        return {
            "message": f"Successfully claimed {reward} TRAVIC.",
            "task": task_key,
            "amount": reward
        }



@app.get("/api/withdrawals/summary")
def withdrawal_summary(authorization: str = Header(None)):
    user = authenticate(authorization)
    user_id = int(user["id"])
    with get_db() as conn:
        account = conn.execute(
            "SELECT balance FROM users WHERE user_id = %s",
            (user_id,)
        ).fetchone()
        if not account:
            raise HTTPException(status_code=404, detail="TRAVIC account not found.")
        pending = conn.execute("""
            SELECT COALESCE(SUM(amount), 0) AS total
            FROM withdrawals
            WHERE user_id = %s AND LOWER(status) IN ('pending', 'approved', 'processing')
        """, (user_id,)).fetchone()
        total = Decimal(str(account["balance"] or 0))
        reserved = Decimal(str(pending["total"] or 0))
        available = max(total - reserved, Decimal("0"))
        wallet = get_verified_wallet(conn, user_id)
        return {
            "balance": float(total),
            "pending": float(reserved),
            "available": float(available),
            "wallet_verified": bool(wallet),
            "wallet": wallet["wallet_address"] if wallet else None
        }


@app.get("/api/withdrawals/history")
def withdrawal_history(authorization: str = Header(None)):
    user = authenticate(authorization)
    user_id = int(user["id"])
    with get_db() as conn:
        rows = conn.execute("""
            SELECT withdrawal_id, amount, status, created_at, payout_tx_hash
            FROM withdrawals
            WHERE user_id = %s
            ORDER BY created_at DESC
            LIMIT 25
        """, (user_id,)).fetchall()
        count = conn.execute("""
            SELECT COUNT(*) AS total
            FROM withdrawals
            WHERE user_id = %s
        """, (user_id,)).fetchone()["total"]
        return {
            "count": int(count),
            "history": [
                {
                    "withdrawal_id": int(row["withdrawal_id"]),
                    "amount": float(row["amount"] or 0),
                    "status": str(row["status"] or "pending").lower(),
                    "created_at": float(row["created_at"] or 0),
                    "transaction_hash": row["payout_tx_hash"]
                }
                for row in rows
            ]
        }


def get_admin_user(authorization):
    user = authenticate(authorization)
    with get_db() as conn:
        wallet = get_verified_wallet(conn, int(user["id"]))
    if not wallet:
        raise HTTPException(status_code=403, detail="Connect and verify the TRAVIC treasury wallet to access admin tools.")
    if normalize_ton_address(wallet["wallet_address"]) != normalize_ton_address(TRAVIC_TREASURY_ADDRESS):
        raise HTTPException(status_code=403, detail="Admin access requires the verified TRAVIC treasury wallet.")
    return user


@app.get("/api/admin/withdrawals")
def admin_withdrawal_queue(authorization: str = Header(None)):
    get_admin_user(authorization)
    with get_db() as conn:
        rows = conn.execute("""
            SELECT w.withdrawal_id, w.user_id, u.username, w.amount,
                   w.wallet, w.status, w.created_at
            FROM withdrawals w
            LEFT JOIN users u ON u.user_id = w.user_id
            WHERE LOWER(w.status) IN ('pending', 'approved', 'processing')
            ORDER BY w.created_at ASC
            LIMIT 100
        """).fetchall()
        return {
            "count": len(rows),
            "requests": [
                {
                    "withdrawal_id": int(row["withdrawal_id"]),
                    "user_id": int(row["user_id"]),
                    "username": row["username"],
                    "amount": float(row["amount"] or 0),
                    "wallet": row["wallet"],
                    "status": str(row["status"] or "pending").lower(),
                    "created_at": float(row["created_at"] or 0)
                }
                for row in rows
            ]
        }


@app.post("/api/admin/withdrawals/{withdrawal_id}/approve")
def admin_approve_withdrawal(
    withdrawal_id: int,
    authorization: str = Header(None)
):
    admin = get_admin_user(authorization)
    with get_db() as conn:
        row = conn.execute("""
            SELECT withdrawal_id, status
            FROM withdrawals
            WHERE withdrawal_id = %s
            FOR UPDATE
        """, (withdrawal_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Withdrawal request not found.")
        status = str(row["status"] or "").lower()
        if status != "pending":
            raise HTTPException(status_code=409, detail=f"Request is already {status}.")
        conn.execute("""
            UPDATE withdrawals SET status = 'approved'
            WHERE withdrawal_id = %s AND LOWER(status) = 'pending'
        """, (withdrawal_id,))
        conn.execute("""
            INSERT INTO withdrawal_admin_audit
            (withdrawal_id, admin_telegram_id, action, note, created_at)
            VALUES (%s, %s, 'approved', %s, %s)
        """, (withdrawal_id, int(admin["id"]), "Approved; payout not yet broadcast.", time.time()))
    return {
        "withdrawal_id": withdrawal_id,
        "status": "approved",
        "message": "Approved for payout processing. Tokens have not been sent yet."
    }


@app.post("/api/admin/withdrawals/{withdrawal_id}/prepare-payout")
def admin_prepare_withdrawal_payout(
    withdrawal_id: int,
    authorization: str = Header(None)
):
    admin = get_admin_user(authorization)
    with get_db() as conn:
        row = conn.execute("""
            SELECT withdrawal_id, user_id, amount, wallet, status
            FROM withdrawals WHERE withdrawal_id = %s FOR UPDATE
        """, (withdrawal_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Withdrawal request not found.")
        if str(row["status"] or "").lower() != "approved":
            raise HTTPException(status_code=409, detail="Only approved requests can be paid.")
        recipient = row["wallet"]
        if not recipient:
            raise HTTPException(status_code=409, detail="Withdrawal has no verified destination wallet.")
        try:
            holder_balance = Decimal(str(get_chain_balance(recipient)))
            treasury_balance = Decimal(str(get_chain_balance(TRAVIC_TREASURY_ADDRESS)))
        except Exception as exc:
            print("Payout balance check failed:", type(exc).__name__)
            raise HTTPException(status_code=503, detail="Could not verify the treasury or recipient TRAV balance.")
        amount = Decimal(str(row["amount"] or 0))
        if holder_balance < Decimal("1000"):
            raise HTTPException(status_code=403, detail="Recipient wallet no longer meets the 1,000 TRAV holder requirement.")
        if treasury_balance < amount:
            raise HTTPException(status_code=409, detail="Treasury does not have enough TRAV to cover this withdrawal.")
        amount_raw = int(amount * Decimal("1000000000"))
        started = int(time.time())
        query_id = str(int(time.time() * 1000) + withdrawal_id)
        conn.execute("""
            UPDATE withdrawals
            SET status = 'processing', payout_started_at = %s,
                payout_tx_hash = NULL, payout_boc = NULL, payout_query_id = %s
            WHERE withdrawal_id = %s AND LOWER(status) = 'approved'
        """, (started, query_id, withdrawal_id))
        conn.execute("""
            INSERT INTO withdrawal_admin_audit
            (withdrawal_id, admin_telegram_id, action, note, created_at)
            VALUES (%s, %s, 'payout_prepared', %s, %s)
        """, (withdrawal_id, int(admin["id"]), "Prepared TON Connect treasury transfer.", time.time()))
    return {
        "withdrawal_id": withdrawal_id,
        "status": "processing",
        "treasury_address": TRAVIC_TREASURY_ADDRESS,
        "recipient": recipient,
        "amount": float(amount),
        "amount_raw": str(amount_raw),
        "query_id": query_id,
        "jetton_master": TRAV_JETTON_MASTER,
        "network": TON_MAINNET
    }


@app.post("/api/admin/withdrawals/{withdrawal_id}/verify-payout")
def admin_verify_withdrawal_payout(
    withdrawal_id: int,
    authorization: str = Header(None)
):
    admin = get_admin_user(authorization)
    with get_db() as conn:
        row = conn.execute("""
            SELECT withdrawal_id, user_id, amount, wallet, status, payout_started_at, payout_query_id
            FROM withdrawals WHERE withdrawal_id = %s FOR UPDATE
        """, (withdrawal_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Withdrawal request not found.")
        if str(row["status"] or "").lower() == "paid":
            return {"withdrawal_id": withdrawal_id, "status": "paid", "message": "This payout is already confirmed."}
        if str(row["status"] or "").lower() != "processing" or not row["payout_started_at"]:
            raise HTTPException(status_code=409, detail="No payout is currently processing for this request.")
        amount_raw = str(int(Decimal(str(row["amount"] or 0)) * Decimal("1000000000")))
        start_utime = max(0, int(row["payout_started_at"]) - 120)
        query = urllib.parse.urlencode({
            "owner_address": normalize_ton_address(row["wallet"]),
            "jetton_master": normalize_ton_address(TRAV_JETTON_MASTER),
            "direction": "in",
            "start_utime": start_utime,
            "limit": 100,
            "sort": "desc"
        })
        request = urllib.request.Request(
            "https://toncenter.com/api/v3/jetton/transfers?" + query,
            headers={"X-API-Key": TONCENTER_API_KEY}
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                transfer_data = json.loads(response.read().decode())
        except Exception as exc:
            print("Payout transfer lookup failed:", type(exc).__name__)
            raise HTTPException(status_code=503, detail="TON transfer confirmation is temporarily unavailable.")
        treasury_raw = normalize_ton_address(TRAVIC_TREASURY_ADDRESS)
        recipient_raw = normalize_ton_address(row["wallet"])
        master_raw = normalize_ton_address(TRAV_JETTON_MASTER)
        matched = None
        for transfer in transfer_data.get("jetton_transfers", []):
            try:
                if transfer.get("transaction_aborted") is True:
                    continue
                if normalize_ton_address(transfer.get("source")) != treasury_raw:
                    continue
                if normalize_ton_address(transfer.get("destination")) != recipient_raw:
                    continue
                if normalize_ton_address(transfer.get("jetton_master")) != master_raw:
                    continue
                if str(transfer.get("amount")) != amount_raw:
                    continue
                if str(transfer.get("query_id")) != str(row["payout_query_id"]):
                    continue
                if int(transfer.get("transaction_now") or 0) < start_utime:
                    continue
                matched = transfer
                break
            except Exception:
                continue
        if not matched:
            return {
                "withdrawal_id": withdrawal_id,
                "status": "processing",
                "message": "The matching TRAV transfer is not confirmed on TON Mainnet yet. Check again shortly."
            }
        account = conn.execute("""
            SELECT balance FROM users WHERE user_id = %s FOR UPDATE
        """, (row["user_id"],)).fetchone()
        if not account or Decimal(str(account["balance"] or 0)) < Decimal(str(row["amount"] or 0)):
            raise HTTPException(status_code=409, detail="Mining balance changed unexpectedly; admin reconciliation is required.")
        tx_hash = str(matched.get("transaction_hash") or "")
        conn.execute("""
            UPDATE users SET balance = balance - %s WHERE user_id = %s
        """, (row["amount"], row["user_id"]))
        conn.execute("""
            UPDATE withdrawals
            SET status = 'paid', payout_tx_hash = %s
            WHERE withdrawal_id = %s AND LOWER(status) = 'processing'
        """, (tx_hash, withdrawal_id))
        conn.execute("""
            INSERT INTO withdrawal_admin_audit
            (withdrawal_id, admin_telegram_id, action, note, created_at)
            VALUES (%s, %s, 'paid', %s, %s)
        """, (withdrawal_id, int(admin["id"]), "Verified TON Center jetton transfer " + tx_hash, time.time()))
    return {
        "withdrawal_id": withdrawal_id,
        "status": "paid",
        "transaction_hash": tx_hash,
        "message": "TRAV payout confirmed on TON Mainnet."
    }


@app.post("/api/admin/withdrawals/{withdrawal_id}/cancel-payout")
def admin_cancel_unsubmitted_payout(
    withdrawal_id: int,
    authorization: str = Header(None)
):
    admin = get_admin_user(authorization)
    with get_db() as conn:
        row = conn.execute("""
            SELECT withdrawal_id, amount, wallet, status, payout_started_at, payout_query_id
            FROM withdrawals WHERE withdrawal_id = %s FOR UPDATE
        """, (withdrawal_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Withdrawal request not found.")
        if str(row["status"] or "").lower() != "processing":
            raise HTTPException(status_code=409, detail="This request is not processing.")
        query = urllib.parse.urlencode({
            "owner_address": normalize_ton_address(row["wallet"]),
            "jetton_master": normalize_ton_address(TRAV_JETTON_MASTER),
            "direction": "in",
            "start_utime": max(0, int(row["payout_started_at"] or time.time()) - 120),
            "limit": 100,
            "sort": "desc"
        })
        request = urllib.request.Request(
            "https://toncenter.com/api/v3/jetton/transfers?" + query,
            headers={"X-API-Key": TONCENTER_API_KEY}
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                transfer_data = json.loads(response.read().decode())
        except Exception:
            raise HTTPException(status_code=503, detail="Could not safely check whether the payout was sent.")
        expected_source = normalize_ton_address(TRAVIC_TREASURY_ADDRESS)
        expected_destination = normalize_ton_address(row["wallet"])
        expected_master = normalize_ton_address(TRAV_JETTON_MASTER)
        expected_amount = str(int(Decimal(str(row["amount"] or 0)) * Decimal("1000000000")))
        for transfer in transfer_data.get("jetton_transfers", []):
            try:
                if transfer.get("transaction_aborted") is True:
                    continue
                if normalize_ton_address(transfer.get("source")) != expected_source:
                    continue
                if normalize_ton_address(transfer.get("destination")) != expected_destination:
                    continue
                if normalize_ton_address(transfer.get("jetton_master")) != expected_master:
                    continue
                if str(transfer.get("amount")) != expected_amount:
                    continue
                if str(transfer.get("query_id")) != str(row["payout_query_id"]):
                    continue
                raise HTTPException(status_code=409, detail="A matching on-chain transfer exists. Use VERIFY ON TON; do not retry.")
            except HTTPException:
                raise
            except Exception:
                continue
        conn.execute("""
            UPDATE withdrawals
            SET status = 'approved', payout_started_at = NULL,
                payout_query_id = NULL, payout_boc = NULL
            WHERE withdrawal_id = %s AND LOWER(status) = 'processing'
        """, (withdrawal_id,))
        conn.execute("""
            INSERT INTO withdrawal_admin_audit
            (withdrawal_id, admin_telegram_id, action, note, created_at)
            VALUES (%s, %s, 'payout_cancelled', %s, %s)
        """, (withdrawal_id, int(admin["id"]), "No matching transfer found; retry allowed.", time.time()))
    return {"withdrawal_id": withdrawal_id, "status": "approved", "message": "No matching payout was found. You may retry."}


@app.post("/api/admin/withdrawals/{withdrawal_id}/reject")
def admin_reject_withdrawal(
    withdrawal_id: int,
    body: dict = Body(default={}),
    authorization: str = Header(None)
):
    admin = get_admin_user(authorization)
    note = str(body.get("note", "")).strip()[:500]
    with get_db() as conn:
        row = conn.execute("""
            SELECT withdrawal_id, status
            FROM withdrawals
            WHERE withdrawal_id = %s
            FOR UPDATE
        """, (withdrawal_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Withdrawal request not found.")
        status = str(row["status"] or "").lower()
        if status != "pending":
            raise HTTPException(status_code=409, detail=f"Request is already {status}.")
        conn.execute("""
            UPDATE withdrawals SET status = 'rejected'
            WHERE withdrawal_id = %s AND LOWER(status) = 'pending'
        """, (withdrawal_id,))
        conn.execute("""
            INSERT INTO withdrawal_admin_audit
            (withdrawal_id, admin_telegram_id, action, note, created_at)
            VALUES (%s, %s, 'rejected', %s, %s)
        """, (withdrawal_id, int(admin["id"]), note or None, time.time()))
    return {"withdrawal_id": withdrawal_id, "status": "rejected"}


@app.post("/api/withdrawals/request")
def request_withdrawal(body: dict = Body(...), authorization: str = Header(None)):
    user = authenticate(authorization)
    user_id = int(user["id"])

    try:
        amount = Decimal(str(body.get("amount", "")))
        if not amount.is_finite() or amount <= 0:
            raise ValueError()
        if amount != amount.quantize(Decimal("0.00000001")):
            raise ValueError()
    except (InvalidOperation, ValueError, TypeError):
        raise HTTPException(status_code=400, detail="Enter a valid amount with up to 8 decimal places.")

    with get_db() as conn:
        account = conn.execute("""
            SELECT balance FROM users WHERE user_id = %s FOR UPDATE
        """, (user_id,)).fetchone()
        if not account:
            raise HTTPException(status_code=404, detail="TRAVIC account not found.")

        wallet = get_verified_wallet(conn, user_id)
        if not wallet:
            raise HTTPException(status_code=403, detail="Connect and verify your TON Mainnet wallet first.")

        try:
            holder_balance = Decimal(str(get_chain_balance(wallet["wallet_address"])))
        except Exception as exc:
            print("Withdrawal wallet balance check failed:", type(exc).__name__)
            raise HTTPException(status_code=503, detail="Could not verify your on-chain TRAV balance. Please try again.")

        if holder_balance < Decimal("1000"):
            raise HTTPException(status_code=403, detail="You must hold at least 1,000 TRAV in your verified TON wallet.")

        conn.execute("LOCK TABLE withdrawals IN EXCLUSIVE MODE")
        pending = conn.execute("""
            SELECT COALESCE(SUM(amount), 0) AS total
            FROM withdrawals
            WHERE user_id = %s AND LOWER(status) IN ('pending', 'processing')
        """, (user_id,)).fetchone()
        available = Decimal(str(account["balance"] or 0)) - Decimal(str(pending["total"] or 0))
        if amount > available:
            raise HTTPException(status_code=400, detail=f"Insufficient available balance. Available: {max(available, Decimal('0')):.8f} TRAV.")

        next_id = conn.execute("""
            SELECT COALESCE(MAX(withdrawal_id), 0) + 1 AS next_id
            FROM withdrawals
        """).fetchone()["next_id"]
        conn.execute("""
            INSERT INTO withdrawals
            (withdrawal_id, user_id, amount, wallet, status, created_at)
            VALUES (%s, %s, %s, %s, 'pending', %s)
        """, (next_id, user_id, float(amount), wallet["wallet_address"], time.time()))

    return {
        "message": "Withdrawal request submitted. It is pending secure payout processing.",
        "withdrawal_id": next_id,
        "amount": float(amount),
        "wallet": wallet["wallet_address"],
        "status": "pending"
    }


@app.get("/health")
def health():
    try:
        with get_db() as conn:
            conn.execute("SELECT 1")
        return {"status": "TRAVIC API online", "database": "connected"}
    except Exception:
        raise HTTPException(
            status_code=503,
            detail="Database connection unavailable"
        )


@app.post("/api/referrals/register")
def register_referral(body: dict = Body(default={}), authorization: str = Header(None)):
    user = authenticate(authorization)
    user_id = int(user["id"])
    now = time.time()
    raw_code = str(body.get("referral_code") or "").strip()
    with get_db() as conn:
        conn.execute("""
            INSERT INTO users
            (user_id, username, balance, referrals, mining_active, created_at)
            VALUES (%s, %s, 0, 0, 0, %s)
            ON CONFLICT (user_id) DO NOTHING
        """, (user_id, user.get("username"), now))
        if raw_code.isdigit():
            referrer_id = int(raw_code)
            if referrer_id != user_id:
                own = conn.execute(
                    "SELECT referred_by FROM users WHERE user_id = %s FOR UPDATE",
                    (user_id,)
                ).fetchone()
                referrer = conn.execute(
                    "SELECT user_id FROM users WHERE user_id = %s FOR UPDATE",
                    (referrer_id,)
                ).fetchone()
                if own and own["referred_by"] is None and referrer:
                    conn.execute(
                        "UPDATE users SET referred_by = %s WHERE user_id = %s AND referred_by IS NULL",
                        (referrer_id, user_id)
                    )
                    conn.execute(
                        "UPDATE users SET referrals = COALESCE(referrals, 0) + 1 WHERE user_id = %s",
                        (referrer_id,)
                    )
        return {"registered": True}


@app.get("/api/referrals/summary")
def referral_summary(authorization: str = Header(None)):
    user = authenticate(authorization)
    user_id = int(user["id"])
    with get_db() as conn:
        account = conn.execute(
            "SELECT COALESCE(referrals, 0) AS referrals FROM users WHERE user_id = %s",
            (user_id,)
        ).fetchone()
        totals = conn.execute("""
            SELECT COALESCE(SUM(reward_amount), 0) AS earned,
                   COUNT(*) AS reward_events
            FROM referral_commissions
            WHERE referrer_id = %s
        """, (user_id,)).fetchone()
        return {
            "referrals": int(account["referrals"] or 0) if account else 0,
            "commission_rate": 5,
            "earned": float(totals["earned"] or 0),
            "reward_events": int(totals["reward_events"] or 0),
            "referral_code": str(user_id),
            "referral_link": f"https://t.me/TravicMiningBot?startapp=ref_{user_id}"
        }


@app.get("/api/me")
def my_account(authorization: str = Header(None)):
    user = authenticate(authorization)
    user_id = int(user["id"])

    with get_db() as conn:
        conn.execute("""
            INSERT INTO users
            (user_id, username, balance, referrals, mining_active, created_at)
            VALUES (%s, %s, 0, 0, 0, %s)
            ON CONFLICT (user_id) DO NOTHING
        """, (user_id, user.get("username"), time.time()))

        row = conn.execute(
            "SELECT * FROM users WHERE user_id = %s",
            (user_id,)
        ).fetchone()

        wallet = get_verified_wallet(conn, user_id)
        if wallet:
            try:
                holder_balance = get_chain_balance(wallet["wallet_address"])
                balance_status = "verified"
                rate = wallet_rate(holder_balance)
            except Exception as exc:
                print("TON balance lookup failed:", type(exc).__name__)
                holder_balance = None
                balance_status = "unavailable"
                rate = MINING_RATE
        else:
            holder_balance = None
            balance_status = "not_connected"
            rate = MINING_RATE

        return {
            "user": {
                "id": row["user_id"],
                "username": row["username"],
                "balance": row["balance"] or 0,
                "referrals": row["referrals"] or 0
            },
            "mining": {
                "active": bool(row["mining_active"]),
                "rate": rate,
                "started_at": row["mining_start"],
                "last_claim_at": row["last_claim"] or row["mining_start"]
            },
            "wallet": {
                "verified": bool(wallet),
                "address": wallet["wallet_address"] if wallet else None,
                "balance_status": balance_status,
                "holder_balance": holder_balance,
                "mining_tier": rate,
                "withdrawal_eligible": holder_balance is not None and holder_balance >= 1000
            }
        }


@app.post("/api/mining/start")
def start_mining(authorization: str = Header(None)):
    user = authenticate(authorization)
    user_id = int(user["id"])
    now = time.time()

    with get_db() as conn:
        conn.execute("""
            INSERT INTO users
            (user_id, username, balance, referrals, mining_active, created_at)
            VALUES (%s, %s, 0, 0, 0, %s)
            ON CONFLICT (user_id) DO NOTHING
        """, (user_id, user.get("username"), now))

        row = conn.execute("""
            SELECT mining_active FROM users
            WHERE user_id = %s
            FOR UPDATE
        """, (user_id,)).fetchone()

        if row["mining_active"]:
            return {
                "message": "Your TRAVIC mining session is already active."
            }

        conn.execute("""
            UPDATE users
            SET mining_active = 1,
                mining_start = %s,
                last_claim = %s
            WHERE user_id = %s
        """, (now, now, user_id))

        return {"message": "TRAVIC mining started successfully."}


@app.post("/api/mining/claim")
def claim_mining(authorization: str = Header(None)):
    user = authenticate(authorization)
    user_id = int(user["id"])
    now = time.time()

    with get_db() as conn:
        row = conn.execute("""
            SELECT balance, mining_active, last_claim
            FROM users
            WHERE user_id = %s
            FOR UPDATE
        """, (user_id,)).fetchone()

        if row is None or not row["mining_active"]:
            raise HTTPException(
                status_code=400,
                detail="Start TRAVIC mining before claiming."
            )

        last_claim = row["last_claim"] or now
        elapsed = max(0, now - last_claim)
        hours = min(elapsed / 3600, MAX_CLAIM_HOURS)
        rate, holder_balance = current_mining_rate(conn, user_id)
        amount = round(hours * rate, 8)

        if amount <= 0:
            raise HTTPException(
                status_code=400,
                detail="No TRAVIC is ready to claim yet."
            )

        conn.execute("""
            UPDATE users
            SET balance = COALESCE(balance, 0) + %s,
                last_claim = %s
            WHERE user_id = %s
        """, (amount, now, user_id))

        # Generate a unique transaction ID safely.
        conn.execute("""
            LOCK TABLE transactions IN EXCLUSIVE MODE
        """)

        next_id = conn.execute("""
            SELECT COALESCE(MAX(transaction_id), 0) + 1 AS next_id
            FROM transactions
        """).fetchone()["next_id"]

        conn.execute("""
            INSERT INTO transactions
            (transaction_id, user_id, transaction_type,
             amount, description, created_at)
            VALUES (%s, %s, 'mining', %s,
                    'TRAVIC mining claim', %s)
        """, (next_id, user_id, amount, now))

        # Credit the inviter 5% of this successful mining claim.
        referral = conn.execute(
            "SELECT referred_by FROM users WHERE user_id = %s",
            (user_id,)
        ).fetchone()
        referral_bonus = 0.0
        if referral and referral["referred_by"]:
            referrer_id = int(referral["referred_by"])
            referral_bonus = round(amount * 0.05, 8)
            if referral_bonus > 0:
                conn.execute("""
                    UPDATE users
                    SET balance = COALESCE(balance, 0) + %s
                    WHERE user_id = %s
                """, (referral_bonus, referrer_id))
                conn.execute("""
                    INSERT INTO referral_commissions
                    (referrer_id, referred_user_id, claim_transaction_id,
                     claimed_amount, reward_amount, created_at)
                    VALUES (%s, %s, %s, %s, %s, %s)
                """, (referrer_id, user_id, next_id, amount, referral_bonus, now))
                conn.execute("""
                    INSERT INTO transactions
                    (transaction_id, user_id, transaction_type,
                     amount, description, created_at)
                    VALUES (%s, %s, 'referral', %s, %s, %s)
                """, (next_id + 1, referrer_id, referral_bonus,
                      '5% referral commission', now))

        return {
            "message": f"Successfully claimed {amount:.8f} TRAVIC.",
            "amount": amount,
            "rate": rate,
            "referral_bonus": referral_bonus
        }
