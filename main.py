

import os
import time
import hmac
import json
import hashlib
import urllib.request
from urllib.parse import parse_qsl

import psycopg
from psycopg.rows import dict_row
from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware

BOT_TOKEN = os.environ["TRAVIC_BOT_TOKEN"]
DATABASE_URL = os.environ["DATABASE_URL"]

MINING_RATE = 5.0
MAX_CLAIM_HOURS = 24
MAX_AUTH_AGE = 86400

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

@app.get("/api/admin/group-id")
def get_group_id(key: str):
    if not hmac.compare_digest(
        key, os.environ.get("TRAVIC_ADMIN_LOOKUP_KEY", "")
    ):
        raise HTTPException(status_code=403, detail="Forbidden")

    import urllib.request

    base_url = f"https://api.telegram.org/bot{BOT_TOKEN}/"

    try:
        # Check whether a webhook is active
        with urllib.request.urlopen(
            base_url + "getWebhookInfo", timeout=15
        ) as response:
            webhook = json.loads(response.read().decode())

        if webhook.get("result", {}).get("url"):
            return {
                "message": "Telegram webhook is active. getUpdates cannot be used."
            }

        # Retrieve Telegram updates
        with urllib.request.urlopen(
            base_url + "getUpdates", timeout=15
        ) as response:
            data = json.loads(response.read().decode())

        for update in data.get("result", []):
            message = (
                update.get("message")
                or update.get("edited_message")
                or update.get("my_chat_member")
            )

            if not message:
                continue

            chat = message.get("chat", {})

            if chat.get("type") in ("group", "supergroup"):
                return {
                    "group_id": chat.get("id"),
                    "group_title": chat.get("title")
                }

        return {
            "message": "No group update found. Send a fresh message in your group and try again."
        }

    except Exception:
        raise HTTPException(
            status_code=500,
            detail="Could not retrieve Telegram group information."
        )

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

        return {
            "user": {
                "id": row["user_id"],
                "username": row["username"],
                "balance": row["balance"] or 0,
                "referrals": row["referrals"] or 0
            },
            "mining": {
    "active": bool(row["mining_active"]),
    "rate": MINING_RATE,
    "started_at": row["mining_start"],
    "last_claim_at": row["last_claim"] or row["mining_start"]
            
                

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
        amount = round(hours * MINING_RATE, 8)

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

        return {
            "message": f"Successfully claimed {amount:.8f} TRAVIC.",
            "amount": amount
        }
