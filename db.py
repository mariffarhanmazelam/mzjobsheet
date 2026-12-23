"""Local SQLite database layer for JOBSHEET MZ COMPUTER CHUKAI.

Uses only Python's built-in libraries so the shop system works offline
with zero extra packages to install.
"""

from __future__ import annotations

import hashlib
import hmac
import math
import os
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DB_PATH = BASE_DIR / "jobsheet.db"

STATUS_FLOW = ("Pending", "Working On", "Ready to Pickup", "Done")
STATUS_INDEX = {status: idx for idx, status in enumerate(STATUS_FLOW)}
DEVICE_TYPES = ("Laptop", "PC", "Printer")

MIN_ADMIN_PASSWORD_LENGTH = 6
SAMPLE_SEED_KEY = "sample_seeded"
ADMIN_HASH_KEY = "admin_password_hash"


def normalize_phone(phone: str) -> str:
    """Keep digits only so '012-345 6789' and '0123456789' match."""
    return re.sub(r"\D+", "", (phone or "").strip())


def now_str() -> str:
    """Return local date and time formatted as YYYY-MM-DD HH:MM:SS."""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def current_ym() -> str:
    """Return current 2-digit year and 2-digit month, e.g. '2612'."""
    return datetime.now().strftime("%y%m")


def connect(db_path: Path | str | None = None) -> sqlite3.Connection:
    """Open a SQLite connection with foreign keys enabled."""
    target = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
    conn = sqlite3.connect(str(target), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(db_path: Path | str | None = None, seed_samples: bool = False) -> None:
    """Create tables and indexes if they do not exist yet."""
    conn = connect(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS customers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                phone_key TEXT NOT NULL UNIQUE,
                phone TEXT NOT NULL,
                name TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_number TEXT NOT NULL UNIQUE,
                customer_id INTEGER NOT NULL,
                device_type TEXT NOT NULL,
                device_model TEXT NOT NULL,
                serial_number TEXT NOT NULL DEFAULT '',
                device_password TEXT NOT NULL DEFAULT '',
                problem TEXT NOT NULL,
                receiving_tech TEXT NOT NULL,
                repair_price REAL,
                status TEXT NOT NULL,
                registered_at TEXT NOT NULL,
                repair_done_at TEXT,
                picked_up_at TEXT,
                FOREIGN KEY (customer_id) REFERENCES customers(id)
            );

            CREATE TABLE IF NOT EXISTS comments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id INTEGER NOT NULL,
                author TEXT NOT NULL DEFAULT '',
                body TEXT NOT NULL,
                created_at TEXT NOT NULL,
                edited_at TEXT,
                FOREIGN KEY (job_id) REFERENCES jobs(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS job_sequences (
                ym TEXT PRIMARY KEY,
                last_seq INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_jobs_customer_id ON jobs(customer_id);
            CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
            CREATE INDEX IF NOT EXISTS idx_jobs_job_number ON jobs(job_number);
            CREATE INDEX IF NOT EXISTS idx_comments_job_id ON comments(job_id);
            """
        )
        # Safe upgrade for existing databases created before edited_at existed.
        comment_cols = {
            row["name"] for row in conn.execute("PRAGMA table_info(comments)").fetchall()
        }
        if "edited_at" not in comment_cols:
            conn.execute("ALTER TABLE comments ADD COLUMN edited_at TEXT")
            conn.commit()
        if seed_samples:
            seed_sample_data_if_needed(conn)
    finally:
        conn.close()


def _next_job_number(conn: sqlite3.Connection, ym: str | None = None) -> str:
    """Generate the next YYMMNNN job number (e.g. 2612001), resetting each month."""
    prefix = ym if ym is not None else current_ym()
    if not re.fullmatch(r"\d{4}", prefix):
        raise ValueError("Year-month prefix must be 4 digits (YYMM).")

    seq_row = conn.execute(
        "SELECT last_seq FROM job_sequences WHERE ym = ?",
        (prefix,),
    ).fetchone()
    last_seq = int(seq_row["last_seq"]) if seq_row else 0

    max_row = conn.execute(
        "SELECT job_number FROM jobs WHERE job_number LIKE ?",
        (f"{prefix}%",),
    ).fetchall()
    existing_max = 0
    for row in max_row:
        suffix = row["job_number"][4:]
        if suffix.isdigit():
            existing_max = max(existing_max, int(suffix))

    next_seq = max(last_seq, existing_max) + 1
    conn.execute(
        """
        INSERT INTO job_sequences (ym, last_seq) VALUES (?, ?)
        ON CONFLICT(ym) DO UPDATE SET last_seq = excluded.last_seq
        """,
        (prefix, next_seq),
    )
    return f"{prefix}{next_seq:03d}"


def _parse_repair_price(raw: str | float | int | None) -> float | None:
    """Convert a price input into a non-negative float or None when blank."""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        value = float(raw)
    else:
        cleaned = raw.strip().replace(",", "")
        if not cleaned:
            return None
        try:
            value = float(cleaned)
        except ValueError as exc:
            raise ValueError("Repair price must be a number (for example: 120 or 120.50).") from exc
    if not math.isfinite(value) or value < 0:
        raise ValueError("Repair price cannot be negative.")
    return round(value, 2)


def find_customer_by_phone(conn: sqlite3.Connection, phone: str) -> dict[str, Any] | None:
    """Find an existing customer using digits-only phone matching."""
    phone_key = normalize_phone(phone)
    if not phone_key:
        return None
    row = conn.execute(
        """
        SELECT c.id, c.phone_key, c.phone, c.name, c.created_at,
               COUNT(j.id) AS job_count
        FROM customers c
        LEFT JOIN jobs j ON j.customer_id = c.id
        WHERE c.phone_key = ?
        GROUP BY c.id
        """,
        (phone_key,),
    ).fetchone()
    return dict(row) if row else None


def list_customers(conn: sqlite3.Connection, query: str = "") -> list[dict[str, Any]]:
    """List customers with their total job count and latest registration date."""
    trimmed = (query or "").strip()
    digits = normalize_phone(trimmed)

    params: list[Any] = []
    where = ""
    if trimmed:
        like_text = f"%{trimmed}%"
        if digits:
            where = "WHERE c.name LIKE ? OR c.phone LIKE ? OR c.phone_key LIKE ?"
            params.extend([like_text, like_text, f"%{digits}%"])
        else:
            where = "WHERE c.name LIKE ? OR c.phone LIKE ?"
            params.extend([like_text, like_text])

    rows = conn.execute(
        f"""
        SELECT c.id, c.phone, c.name, c.created_at,
               COUNT(j.id) AS job_count,
               MAX(j.registered_at) AS last_job_at
        FROM customers c
        LEFT JOIN jobs j ON j.customer_id = c.id
        {where}
        GROUP BY c.id
        ORDER BY COALESCE(MAX(j.registered_at), c.created_at) DESC, c.id DESC
        """,
        params,
    ).fetchall()
    return [dict(r) for r in rows]


def get_customer_with_jobs(conn: sqlite3.Connection, customer_id: int) -> dict[str, Any] | None:
    """Return one customer and every repair job linked to them (newest first)."""
    customer = conn.execute(
        "SELECT id, phone_key, phone, name, created_at FROM customers WHERE id = ?",
        (customer_id,),
    ).fetchone()
    if not customer:
        return None
    jobs = conn.execute(
        """
        SELECT id, job_number, device_type, device_model, serial_number,
               device_password, problem, receiving_tech, repair_price,
               status, registered_at, repair_done_at, picked_up_at
        FROM jobs
        WHERE customer_id = ?
        ORDER BY id DESC
        """,
        (customer_id,),
    ).fetchall()
    result = dict(customer)
    result["jobs"] = [dict(j) for j in jobs]
    return result


def create_job(
    conn: sqlite3.Connection,
    *,
    customer_phone: str,
    customer_name: str,
    device_type: str,
    device_model: str,
    serial_number: str = "",
    device_password: str = "",
    problem: str,
    receiving_tech: str,
    repair_price: str | float | int | None = None,
    ym_override: str | None = None,
    registered_at_override: str | None = None,
) -> dict[str, Any]:
    """Create a Pending job, automatically reusing an existing customer by phone."""
    phone_display = (customer_phone or "").strip()
    phone_key = normalize_phone(phone_display)
    name_clean = (customer_name or "").strip()
    dtype_clean = (device_type or "").strip()
    model_clean = (device_model or "").strip()
    serial_clean = (serial_number or "").strip()
    password_clean = device_password or ""
    problem_clean = (problem or "").strip()
    tech_clean = (receiving_tech or "").strip()

    if not phone_key:
        raise ValueError("Customer phone number is required.")
    if dtype_clean not in DEVICE_TYPES:
        raise ValueError(f"Device type must be one of: {', '.join(DEVICE_TYPES)}.")
    if not model_clean:
        raise ValueError("Device model is required.")
    if not problem_clean:
        raise ValueError("Device problem is required.")
    if not tech_clean:
        raise ValueError("Receiving technician name is required.")

    price_value = _parse_repair_price(repair_price)
    timestamp = registered_at_override if registered_at_override else now_str()

    # Use BEGIN IMMEDIATE so two quick submissions never receive the same job number.
    conn.execute("BEGIN IMMEDIATE")
    try:
        existing = conn.execute(
            "SELECT id, name, phone FROM customers WHERE phone_key = ?",
            (phone_key,),
        ).fetchone()
        if existing:
            customer_id = int(existing["id"])
            used_name = str(existing["name"])
            reused_customer = True
        else:
            if not name_clean:
                raise ValueError("Customer name is required for a new customer.")
            cur = conn.execute(
                """
                INSERT INTO customers (phone_key, phone, name, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (phone_key, phone_display, name_clean, timestamp),
            )
            customer_id = int(cur.lastrowid)
            used_name = name_clean
            reused_customer = False

        job_number = _next_job_number(conn, ym=ym_override)
        job_cur = conn.execute(
            """
            INSERT INTO jobs (
                job_number, customer_id, device_type, device_model,
                serial_number, device_password, problem, receiving_tech,
                repair_price, status, registered_at, repair_done_at, picked_up_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'Pending', ?, NULL, NULL)
            """,
            (
                job_number,
                customer_id,
                dtype_clean,
                model_clean,
                serial_clean,
                password_clean,
                problem_clean,
                tech_clean,
                price_value,
                timestamp,
            ),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise

    return {
        "id": int(job_cur.lastrowid),
        "job_number": job_number,
        "customer_id": customer_id,
        "customer_name": used_name,
        "reused_customer": reused_customer,
    }


def list_jobs(
    conn: sqlite3.Connection,
    query: str = "",
    status: str = "",
) -> list[dict[str, Any]]:
    """Return jobs newest first, filtered by optional search query and status."""
    conditions: list[str] = []
    params: list[Any] = []

    if status and status in STATUS_INDEX:
        conditions.append("j.status = ?")
        params.append(status)

    trimmed = (query or "").strip()
    if trimmed:
        like_text = f"%{trimmed}%"
        digits = normalize_phone(trimmed)
        if digits:
            conditions.append(
                "(j.job_number LIKE ? OR c.name LIKE ? OR c.phone LIKE ? "
                "OR c.phone_key LIKE ? OR j.serial_number LIKE ? OR j.device_model LIKE ?)"
            )
            params.extend([like_text, like_text, like_text, f"%{digits}%", like_text, like_text])
        else:
            conditions.append(
                "(j.job_number LIKE ? OR c.name LIKE ? OR c.phone LIKE ? "
                "OR j.serial_number LIKE ? OR j.device_model LIKE ?)"
            )
            params.extend([like_text, like_text, like_text, like_text, like_text])

    where_sql = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    rows = conn.execute(
        f"""
        SELECT j.id, j.job_number, j.customer_id,
               c.name AS customer_name, c.phone AS customer_phone,
               j.device_type, j.device_model, j.serial_number,
               j.problem, j.receiving_tech, j.repair_price,
               j.status, j.registered_at, j.repair_done_at, j.picked_up_at,
               (SELECT COUNT(*) FROM jobs j2 WHERE j2.customer_id = j.customer_id) AS customer_job_count
        FROM jobs j
        JOIN customers c ON c.id = j.customer_id
        {where_sql}
        ORDER BY j.id DESC
        """,
        params,
    ).fetchall()
    return [dict(r) for r in rows]


def count_jobs_by_status(conn: sqlite3.Connection) -> dict[str, int]:
    """Return total count and per-status counts for filter badges."""
    counts = {s: 0 for s in STATUS_FLOW}
    rows = conn.execute("SELECT status, COUNT(*) AS cnt FROM jobs GROUP BY status").fetchall()
    total = 0
    for row in rows:
        cnt = int(row["cnt"])
        total += cnt
        if row["status"] in counts:
            counts[row["status"]] = cnt
    counts["All"] = total
    return counts


def get_job(conn: sqlite3.Connection, job_id: int) -> dict[str, Any] | None:
    """Return one job with customer details, device history count, and comments."""
    row = conn.execute(
        """
        SELECT j.id, j.job_number, j.customer_id,
               c.name AS customer_name, c.phone AS customer_phone,
               j.device_type, j.device_model, j.serial_number,
               j.device_password, j.problem, j.receiving_tech, j.repair_price,
               j.status, j.registered_at, j.repair_done_at, j.picked_up_at,
               (SELECT COUNT(*) FROM jobs j2 WHERE j2.customer_id = j.customer_id) AS customer_job_count
        FROM jobs j
        JOIN customers c ON c.id = j.customer_id
        WHERE j.id = ?
        """,
        (job_id,),
    ).fetchone()
    if not row:
        return None
    job = dict(row)
    comments = conn.execute(
        """
        SELECT id, author, body, created_at, edited_at
        FROM comments
        WHERE job_id = ?
        ORDER BY id DESC
        """,
        (job_id,),
    ).fetchall()
    job["comments"] = [dict(c) for c in comments]
    return job


def add_comment(
    conn: sqlite3.Connection,
    job_id: int,
    body: str,
    author: str = "",
) -> dict[str, Any]:
    """Add a timestamped progress note to a job."""
    note = (body or "").strip()
    writer = (author or "").strip()
    if not note:
        raise ValueError("Comment cannot be empty.")

    exists = conn.execute("SELECT 1 FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if not exists:
        raise LookupError("Job not found.")

    timestamp = now_str()
    cur = conn.execute(
        "INSERT INTO comments (job_id, author, body, created_at) VALUES (?, ?, ?, ?)",
        (job_id, writer, note, timestamp),
    )
    conn.commit()
    return {"id": int(cur.lastrowid), "created_at": timestamp}


def update_comment(
    conn: sqlite3.Connection,
    job_id: int,
    comment_id: int,
    body: str,
    author: str = "",
    *,
    is_admin: bool = False,
) -> str:
    """Edit a progress comment (Admin only), keeping the original created_at time."""
    if not is_admin:
        raise PermissionError("Only Admin can edit a progress comment.")

    note = (body or "").strip()
    writer = (author or "").strip()
    if not note:
        raise ValueError("Comment cannot be empty.")

    edited_at = now_str()
    cur = conn.execute(
        """
        UPDATE comments
        SET author = ?, body = ?, edited_at = ?
        WHERE id = ? AND job_id = ?
        """,
        (writer, note, edited_at, comment_id, job_id),
    )
    if cur.rowcount == 0:
        raise LookupError("Comment not found.")
    conn.commit()
    return edited_at


def delete_comment(
    conn: sqlite3.Connection,
    job_id: int,
    comment_id: int,
    *,
    is_admin: bool = False,
) -> None:
    """Delete a progress comment (Admin only)."""
    if not is_admin:
        raise PermissionError("Only Admin can delete a progress comment.")

    cur = conn.execute(
        "DELETE FROM comments WHERE id = ? AND job_id = ?",
        (comment_id, job_id),
    )
    if cur.rowcount == 0:
        raise LookupError("Comment not found.")
    conn.commit()


def update_repair_price(
    conn: sqlite3.Connection,
    job_id: int,
    repair_price: str | float | int | None,
) -> float | None:
    """Update the repair price (RM) for a job."""
    price_value = _parse_repair_price(repair_price)
    cur = conn.execute(
        "UPDATE jobs SET repair_price = ? WHERE id = ?",
        (price_value, job_id),
    )
    if cur.rowcount == 0:
        raise LookupError("Job not found.")
    conn.commit()
    return price_value


def change_status(
    conn: sqlite3.Connection,
    job_id: int,
    new_status: str,
    *,
    is_admin: bool = False,
) -> str:
    """Move job status following Staff/Admin rules and the 3-timestamp rule."""
    if new_status not in STATUS_INDEX:
        raise ValueError(f"Status must be one of: {', '.join(STATUS_FLOW)}.")

    row = conn.execute(
        "SELECT status, repair_done_at, picked_up_at FROM jobs WHERE id = ?",
        (job_id,),
    ).fetchone()
    if not row:
        raise LookupError("Job not found.")

    current_status = str(row["status"])
    if current_status == new_status:
        return current_status

    current_idx = STATUS_INDEX[current_status]
    target_idx = STATUS_INDEX[new_status]

    if target_idx < current_idx and not is_admin:
        raise PermissionError("Only Admin can move a job status backward.")

    if target_idx > current_idx + 1 and not is_admin:
        raise ValueError(
            f"Please move status step by step (next step from '{current_status}' "
            f"is '{STATUS_FLOW[current_idx + 1]}')."
        )

    repair_done_at = row["repair_done_at"]
    picked_up_at = row["picked_up_at"]
    timestamp = now_str()

    # Record only Registered (already saved), Repair Done, and Picked Up timestamps.
    # Never record a timestamp for 'Working On'.
    if target_idx > current_idx:
        if new_status == "Ready to Pickup":
            repair_done_at = timestamp
        elif new_status == "Done":
            if not repair_done_at:
                repair_done_at = timestamp
            picked_up_at = timestamp
    else:
        # Moving backward (Admin only): clear later timestamps so dates stay accurate.
        if target_idx <= STATUS_INDEX["Working On"]:
            repair_done_at = None
            picked_up_at = None
        elif target_idx == STATUS_INDEX["Ready to Pickup"]:
            picked_up_at = None

    conn.execute(
        """
        UPDATE jobs
        SET status = ?, repair_done_at = ?, picked_up_at = ?
        WHERE id = ?
        """,
        (new_status, repair_done_at, picked_up_at, job_id),
    )
    conn.commit()
    return new_status


def delete_job(conn: sqlite3.Connection, job_id: int, *, is_admin: bool = False) -> str:
    """Delete a job (Admin only). Comments cascade-delete automatically."""
    if not is_admin:
        raise PermissionError("Only Admin can delete a job.")

    row = conn.execute("SELECT job_number FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if not row:
        raise LookupError("Job not found.")

    job_number = str(row["job_number"])
    conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
    conn.commit()
    return job_number


def _hash_password(password: str, salt: bytes | None = None) -> str:
    """Hash a password using built-in scrypt with a random salt."""
    used_salt = salt if salt is not None else os.urandom(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=used_salt,
        n=16384,
        r=8,
        p=1,
    )
    return f"{used_salt.hex()}:{digest.hex()}"


def has_admin_password(conn: sqlite3.Connection) -> bool:
    """Return True if an Admin password has already been configured locally."""
    row = conn.execute(
        "SELECT 1 FROM settings WHERE key = ?",
        (ADMIN_HASH_KEY,),
    ).fetchone()
    return row is not None


def set_admin_password(conn: sqlite3.Connection, password: str) -> None:
    """Save the hashed Admin password in the local settings table."""
    if len(password or "") < MIN_ADMIN_PASSWORD_LENGTH:
        raise ValueError(
            f"Admin password must be at least {MIN_ADMIN_PASSWORD_LENGTH} characters."
        )
    encoded = _hash_password(password)
    conn.execute(
        """
        INSERT INTO settings (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (ADMIN_HASH_KEY, encoded),
    )
    conn.commit()


def verify_admin_password(conn: sqlite3.Connection, password: str) -> bool:
    """Check an entered Admin password against the stored scrypt hash."""
    row = conn.execute(
        "SELECT value FROM settings WHERE key = ?",
        (ADMIN_HASH_KEY,),
    ).fetchone()
    if not row or not password:
        return False
    stored = str(row["value"])
    if ":" not in stored:
        return False
    salt_hex, expected_hex = stored.split(":", 1)
    try:
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(expected_hex)
    except ValueError:
        return False
    candidate = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=16384,
        r=8,
        p=1,
    )
    return hmac.compare_digest(candidate, expected)


def seed_sample_data_if_needed(conn: sqlite3.Connection) -> bool:
    """Populate fictional test jobs once so the shop can try the system immediately."""
    already = conn.execute(
        "SELECT value FROM settings WHERE key = ?",
        (SAMPLE_SEED_KEY,),
    ).fetchone()
    if already:
        return False

    job_count = int(conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0])
    if job_count > 0:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, '1')",
            (SAMPLE_SEED_KEY,),
        )
        conn.commit()
        return False

    ym = current_ym()

    # All records below are strictly fictional test data.
    j1 = create_job(
        conn,
        customer_phone="010-000 1001",
        customer_name="Ahmad Test",
        device_type="Laptop",
        device_model="Nusa Book 14",
        serial_number="SN-TEST-1001",
        device_password="testpass123",
        problem="Laptop shuts down randomly when unplugged",
        receiving_tech="Ali (Sample)",
        repair_price=180,
        ym_override=ym,
        registered_at_override="2026-12-10 09:30:00",
    )
    conn.execute(
        """
        UPDATE jobs
        SET status = 'Done',
            repair_done_at = '2026-12-12 16:00:00',
            picked_up_at = '2026-12-13 11:20:00'
        WHERE id = ?
        """,
        (j1["id"],),
    )
    conn.execute(
        "INSERT INTO comments (job_id, author, body, created_at) VALUES (?, ?, ?, ?)",
        (j1["id"], "Ali (Sample)", "Battery health low; replaced test battery and tested 2 hours.", "2026-12-12 15:50:00"),
    )
    conn.commit()

    j2 = create_job(
        conn,
        customer_phone="010-000 2002",
        customer_name="Siti Demo",
        device_type="PC",
        device_model="Custom Desktop Ryzen 5",
        serial_number="SN-TEST-2002",
        device_password="",
        problem="No display on monitor after turning on",
        receiving_tech="Hafiz (Sample)",
        repair_price=120,
        ym_override=ym,
        registered_at_override="2026-12-15 10:15:00",
    )
    conn.execute(
        """
        UPDATE jobs
        SET status = 'Ready to Pickup',
            repair_done_at = '2026-12-16 14:40:00'
        WHERE id = ?
        """,
        (j2["id"],),
    )
    conn.execute(
        "INSERT INTO comments (job_id, author, body, created_at) VALUES (?, ?, ?, ?)",
        (j2["id"], "Hafiz (Sample)", "Cleaned RAM slot and reseated graphics card. Display OK.", "2026-12-16 14:35:00"),
    )
    conn.commit()

    j3 = create_job(
        conn,
        customer_phone="010-000 3003",
        customer_name="Kumar Sample",
        device_type="Printer",
        device_model="OfficeJet Test 420",
        serial_number="SN-TEST-3003",
        device_password="",
        problem="Paper jam error every time printing",
        receiving_tech="Ali (Sample)",
        repair_price=None,
        ym_override=ym,
        registered_at_override="2026-12-18 11:05:00",
    )
    conn.execute(
        "UPDATE jobs SET status = 'Working On' WHERE id = ?",
        (j3["id"],),
    )
    conn.execute(
        "INSERT INTO comments (job_id, author, body, created_at) VALUES (?, ?, ?, ?)",
        (j3["id"], "Ali (Sample)", "Checking paper pickup roller for wear.", "2026-12-18 14:10:00"),
    )
    conn.commit()

    # Returning customer example (same phone as Ahmad Test without dash/spaces).
    create_job(
        conn,
        customer_phone="0100001001",
        customer_name="Different Name Ignored",
        device_type="Printer",
        device_model="LaserPrint Sample 110",
        serial_number="SN-TEST-1002",
        device_password="",
        problem="Faded ink streaks on right side of page",
        receiving_tech="Hafiz (Sample)",
        repair_price=None,
        ym_override=ym,
        registered_at_override="2026-12-20 15:45:00",
    )

    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, '1')",
        (SAMPLE_SEED_KEY,),
    )
    conn.commit()
    return True
