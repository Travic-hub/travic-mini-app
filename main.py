
import os
import time
import hmac
import json
import hashlib
import sqlite3
from urllib.parse import parse_qsl

from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware

BOT_TOKEN = os.environ["TRAVIC_BOT_TOKEN"]
DATABASE = os.getenv("DATABASE_PATH", "/var/data/travic_database.db")

MINING_RATE = 0.5
MAX_CLAIM_HOURS = 24
MAX_AUTH_AGE = 86400

app = FastAPI(title="TRAVIC Mining API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "https://travic-hub.github.io"
    ],
    allow_methods=["GET", "POST"],
    allow_headers=["Authorization", "Content-Type"],
)


def get_db():
    os.makedirs(os.path.dirname(DATABASE), exist_ok=True)
    conn = sqlite3.connect(DATABASE, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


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

        user = json.loads(fields["user"])
        return user

    except Exception:
        raise HTTPException(
            status_code=401,
            detail="Telegram verification failed. Reopen the Mini App."
        )


def authenticate(authorization):
    if not authorization or not authorization.startswith("tma "):
        raise HTTPException(status_code=401, detail="Telegram login required")

    return verify_telegram(authorization[4:])


@app.get("/health")
def health():
    return {"status": "TRAVIC API online"}


@app.get("/api/me")
def my_account(authorization: str = Header(None)):
    user = authenticate(authorization)
    user_id = int(user["id"])

    conn = get_db()
    try:
        row = conn.execute(
            "SELECT * FROM users WHERE user_id = ?",
            (user_id,)
        ).fetchone()

        if row is None:
            conn.execute("""
                INSERT INTO users
                (user_id, username, balance, referrals, wallet,
                 referred_by, mining_start, last_claim,
                 mining_active, created_at)
                VALUES (?, ?, 0, 0, NULL, NULL, NULL, NULL, 0, ?)
            """, (user_id, user.get("username"), time.time()))
            conn.commit()

            row = conn.execute(
                "SELECT * FROM users WHERE user_id = ?",
                (user_id,)
            ).fetchone()

        return {
            "user": {
                "id": row["user_id"],
                "username": row["username"],
                "balance": row["balance"],
                "referrals": row["referrals"]
            },
            "mining": {
                "active": bool(row["mining_active"]),
                "rate": MINING_RATE
            }
        }
    finally:
        conn.close()


@app.post("/api/mining/start")
def start_mining(authorization: str = Header(None)):
    user = authenticate(authorization)
    user_id = int(user["id"])
    now = time.time()

    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")

        row = conn.execute(
            "SELECT mining_active FROM users WHERE user_id = ?",
            (user_id,)
        ).fetchone()

        if row is None:
            conn.execute("""
                INSERT INTO users
                (user_id, username, balance, referrals, created_at)
                VALUES (?, ?, 0, 0, ?)
            """, (user_id, user.get("username"), now))
            row = {"mining_active": 0}

        if row["mining_active"]:
            conn.commit()
            return {"message": "Your TRAVIC mining session is already active."}

        conn.execute("""
            UPDATE users
            SET mining_active = 1, mining_start = ?, last_claim = ?
            WHERE user_id = ?
        """, (now, now, user_id))

        conn.commit()
        return {"message": "TRAVIC mining started successfully."}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@app.post("/api/mining/claim")
def claim_mining(authorization: str = Header(None)):
    user = authenticate(authorization)
    user_id = int(user["id"])
    now = time.time()

    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")

        row = conn.execute("""
            SELECT balance, mining_active, last_claim
            FROM users WHERE user_id = ?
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
            SET balance = balance + ?, last_claim = ?
            WHERE user_id = ?
        """, (amount, now, user_id))

        conn.execute("""
            INSERT INTO transactions
            (user_id, transaction_type, amount, description, created_at)
            VALUES (?, 'mining', ?, 'TRAVIC mining claim', ?)
        """, (user_id, amount, now))

        conn.commit()

        return {
            "message": f"Successfully claimed {amount:.8f} TRAVIC.",
            "amount": amount
        }

    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

