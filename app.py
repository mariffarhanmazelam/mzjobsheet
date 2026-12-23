"""Local web server for JOBSHEET MZ COMPUTER CHUKAI.

Runs offline on this computer using only Python's standard library and SQLite.
Open http://127.0.0.1:8000 in a web browser after starting this script.
"""

from __future__ import annotations

import contextlib
import html
import hmac
import json
import os
import re
import secrets
import threading
import time
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urlparse

import db

BASE_DIR = Path(__file__).resolve().parent
STYLE_PATH = BASE_DIR / "style.css"

ADMIN_COOKIE = "jobsheet_admin"
CSRF_COOKIE = "jobsheet_csrf"
SESSION_TTL_SECONDS = 8 * 60 * 60  # 8 hours idle timeout


class AppState:
    """Holds server-wide settings and in-memory Admin sessions."""

    def __init__(self, db_path: Path | str | None = None, seed_samples: bool = True) -> None:
        self.db_path = Path(db_path) if db_path is not None else db.DEFAULT_DB_PATH
        self.seed_samples = seed_samples
        self._lock = threading.Lock()
        self._admin_sessions: dict[str, float] = {}
        db.init_db(self.db_path, seed_samples=self.seed_samples)

    def create_admin_session(self) -> str:
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._prune_expired_locked()
            self._admin_sessions[token] = time.time() + SESSION_TTL_SECONDS
        return token

    def is_admin_session(self, token: str | None) -> bool:
        if not token:
            return False
        now = time.time()
        with self._lock:
            expiry = self._admin_sessions.get(token)
            if not expiry:
                return False
            if expiry < now:
                self._admin_sessions.pop(token, None)
                return False
            # Extend active session window.
            self._admin_sessions[token] = now + SESSION_TTL_SECONDS
            return True

    def clear_admin_session(self, token: str | None) -> None:
        if not token:
            return
        with self._lock:
            self._admin_sessions.pop(token, None)

    def _prune_expired_locked(self) -> None:
        now = time.time()
        expired = [k for k, v in self._admin_sessions.items() if v < now]
        for key in expired:
            self._admin_sessions.pop(key, None)


def esc(value: Any) -> str:
    """Escape text safely for HTML output."""
    return html.escape("" if value is None else str(value), quote=True)


def fmt_rm(value: Any) -> str:
    """Format a repair price in Malaysian Ringgit or show a dash when blank."""
    if value is None or value == "":
        return "—"
    try:
        return f"RM {float(value):.2f}"
    except (TypeError, ValueError):
        return "—"


def status_badge(status: str) -> str:
    slug = status.lower().replace(" ", "-")
    return f'<span class="badge badge-{esc(slug)}">{esc(status)}</span>'


def render_page(
    *,
    title: str,
    body_html: str,
    active_nav: str,
    is_admin: bool,
    csrf_token: str,
    flash_msg: str = "",
    flash_kind: str = "success",
) -> bytes:
    """Wrap page content in the shared layout, header, and Admin indicator."""
    if flash_kind not in ("success", "error", "info"):
        flash_kind = "info"

    flash_html = (
        f'<div class="alert alert-{flash_kind}">{esc(flash_msg)}</div>'
        if flash_msg
        else ""
    )

    admin_nav_cls = "nav-admin-on" if is_admin else "nav-admin"
    admin_nav_label = "Admin Mode: ON" if is_admin else "Admin Login"
    admin_banner = ""
    if is_admin:
        admin_banner = f"""
        <div class="admin-banner">
          <div class="admin-banner-inner">
            <span><strong>Admin Mode is unlocked.</strong> You can move job status backward and delete jobs. Lock when finished.</span>
            <form method="post" action="/admin/logout">
              <input type="hidden" name="csrf_token" value="{esc(csrf_token)}">
              <button type="submit" class="btn btn-sm btn-light-on-dark">Lock / Return to Staff Mode</button>
            </form>
          </div>
        </div>
        """

    doc = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{esc(title)} — JOBSHEET MZ COMPUTER CHUKAI</title>
  <link rel="stylesheet" href="/static/style.css">
</head>
<body>
  <header class="topbar">
    <div class="topbar-inner">
      <a class="brand" href="/">
        <span>JOBSHEET MZ COMPUTER CHUKAI</span>
        <small>Local Repair Job Tracker (Offline Test Mode)</small>
      </a>
      <nav class="nav">
        <a href="/" class="{'active' if active_nav == 'jobs' else ''}">Jobs</a>
        <a href="/customers" class="{'active' if active_nav == 'customers' else ''}">Customers</a>
        <a href="/jobs/new" class="nav-cta {'active' if active_nav == 'new' else ''}">+ New Job</a>
        <a href="/admin" class="{admin_nav_cls} {'active' if active_nav == 'admin' else ''}">{esc(admin_nav_label)}</a>
      </nav>
    </div>
  </header>
  {admin_banner}
  <main class="container">
    {flash_html}
    {body_html}
  </main>
  <footer class="footer">
    JOBSHEET MZ COMPUTER CHUKAI &middot; Local computer only (127.0.0.1) &middot; Test data only — never store real customer data while practicing.
  </footer>
</body>
</html>
"""
    return doc.encode("utf-8")


def make_handler(app_state: AppState) -> type[BaseHTTPRequestHandler]:
    """Build a request handler class bound to the given AppState."""

    class JobsheetHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            # Keep terminal output quiet and readable for shop staff.
            return

        # --- Cookie & CSRF helpers ---
        def _parse_cookies(self) -> cookies.SimpleCookie:
            jar = cookies.SimpleCookie()
            raw = self.headers.get("Cookie", "")
            if raw:
                try:
                    jar.load(raw)
                except cookies.CookieError:
                    pass
            return jar

        def _get_cookie(self, name: str) -> str | None:
            jar = self._parse_cookies()
            morsel = jar.get(name)
            return morsel.value if morsel else None

        def _get_or_init_csrf(self) -> tuple[str, bool]:
            existing = self._get_cookie(CSRF_COOKIE)
            if existing and len(existing) >= 16:
                return existing, False
            return secrets.token_urlsafe(24), True

        def _is_admin(self) -> bool:
            return app_state.is_admin_session(self._get_cookie(ADMIN_COOKIE))

        def _check_csrf(self, form: dict[str, list[str]]) -> bool:
            cookie_tok = self._get_cookie(CSRF_COOKIE) or ""
            form_tok = (form.get("csrf_token") or [""])[0]
            return bool(cookie_tok) and bool(form_tok) and hmac.compare_digest(cookie_tok, form_tok)

        def _send_bytes(
            self,
            status_code: int,
            payload: bytes,
            content_type: str,
            extra_headers: list[tuple[str, str]] | None = None,
        ) -> None:
            self.send_response(status_code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Cache-Control", "no-store")
            if extra_headers:
                for key, val in extra_headers:
                    self.send_header(key, val)
            self.end_headers()
            self.wfile.write(payload)

        def _send_html(
            self,
            status_code: int,
            page_bytes: bytes,
            set_csrf: str | None = None,
            extra_headers: list[tuple[str, str]] | None = None,
        ) -> None:
            headers = list(extra_headers or [])
            if set_csrf:
                headers.append(
                    ("Set-Cookie", f"{CSRF_COOKIE}={set_csrf}; Path=/; HttpOnly; SameSite=Lax")
                )
            self._send_bytes(status_code, page_bytes, "text/html; charset=utf-8", headers)

        def _send_json(self, status_code: int, data: dict[str, Any]) -> None:
            raw = json.dumps(data).encode("utf-8")
            self._send_bytes(status_code, raw, "application/json; charset=utf-8")

        def _redirect(
            self,
            location: str,
            extra_headers: list[tuple[str, str]] | None = None,
        ) -> None:
            self.send_response(303)
            self.send_header("Location", location)
            self.send_header("Cache-Control", "no-store")
            if extra_headers:
                for key, val in extra_headers:
                    self.send_header(key, val)
            self.end_headers()

        def _redirect_with_flash(self, path: str, msg: str, kind: str = "success") -> None:
            sep = "&" if "?" in path else "?"
            qs = urlencode({"msg": msg, "kind": kind})
            self._redirect(f"{path}{sep}{qs}")

        def _read_form(self) -> dict[str, list[str]]:
            length_raw = self.headers.get("Content-Length", "0")
            try:
                length = int(length_raw)
            except ValueError:
                return {}
            if length < 0 or length > 2_000_000:
                return {}
            raw = self.rfile.read(length).decode("utf-8", errors="replace")
            return parse_qs(raw, keep_blank_values=True)

        def _field(self, form: dict[str, list[str]], key: str) -> str:
            return (form.get(key) or [""])[0]

        def _render_error_page(self, status_code: int, heading: str, message: str) -> None:
            csrf, need_cookie = self._get_or_init_csrf()
            body = f"""
            <div class="card">
              <h1>{esc(heading)}</h1>
              <p class="muted">{esc(message)}</p>
              <div class="form-actions">
                <a class="btn btn-primary" href="/">Back to Job List</a>
              </div>
            </div>
            """
            page = render_page(
                title=heading,
                body_html=body,
                active_nav="",
                is_admin=self._is_admin(),
                csrf_token=csrf,
            )
            self._send_html(status_code, page, set_csrf=csrf if need_cookie else None)

        # --- Routing ---
        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)
            flash_msg = (qs.get("msg") or [""])[0]
            flash_kind = (qs.get("kind") or ["success"])[0]

            if path == "/static/style.css":
                if not STYLE_PATH.exists():
                    self._send_bytes(404, b"Not found", "text/plain; charset=utf-8")
                    return
                self._send_bytes(200, STYLE_PATH.read_bytes(), "text/css; charset=utf-8")
                return

            if path == "/api/customer-lookup":
                phone = (qs.get("phone") or [""])[0]
                self._handle_customer_lookup(phone)
                return

            if path == "/":
                q = (qs.get("q") or [""])[0]
                status = (qs.get("status") or [""])[0]
                self._handle_job_list(q, status, flash_msg, flash_kind)
                return

            if path == "/customers":
                q = (qs.get("q") or [""])[0]
                self._handle_customer_list(q, flash_msg, flash_kind)
                return

            cust_match = re.fullmatch(r"/customers/(\d+)", path)
            if cust_match:
                self._handle_customer_detail(int(cust_match.group(1)), flash_msg, flash_kind)
                return

            if path == "/jobs/new":
                prefill_phone = (qs.get("phone") or [""])[0]
                self._handle_new_job_form(prefill_phone=prefill_phone, flash_msg=flash_msg, flash_kind=flash_kind)
                return

            job_match = re.fullmatch(r"/jobs/(\d+)", path)
            if job_match:
                self._handle_job_detail(int(job_match.group(1)), flash_msg, flash_kind)
                return

            if path == "/admin":
                self._handle_admin_page(flash_msg, flash_kind)
                return

            self._render_error_page(404, "Page not found", "The page you requested does not exist.")

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            form = self._read_form()

            if not self._check_csrf(form):
                self._render_error_page(
                    403,
                    "Form check failed",
                    "Please go back, refresh the page, and submit the form again.",
                )
                return

            if path == "/jobs/new":
                self._handle_create_job(form)
                return

            status_match = re.fullmatch(r"/jobs/(\d+)/status", path)
            if status_match:
                self._handle_change_status(int(status_match.group(1)), form)
                return

            comment_match = re.fullmatch(r"/jobs/(\d+)/comment", path)
            if comment_match:
                self._handle_add_comment(int(comment_match.group(1)), form)
                return

            comment_edit_match = re.fullmatch(r"/jobs/(\d+)/comments/(\d+)/edit", path)
            if comment_edit_match:
                self._handle_edit_comment(
                    int(comment_edit_match.group(1)),
                    int(comment_edit_match.group(2)),
                    form,
                )
                return

            comment_delete_match = re.fullmatch(r"/jobs/(\d+)/comments/(\d+)/delete", path)
            if comment_delete_match:
                self._handle_delete_comment(
                    int(comment_delete_match.group(1)),
                    int(comment_delete_match.group(2)),
                )
                return

            price_match = re.fullmatch(r"/jobs/(\d+)/price", path)
            if price_match:
                self._handle_update_price(int(price_match.group(1)), form)
                return

            delete_match = re.fullmatch(r"/jobs/(\d+)/delete", path)
            if delete_match:
                self._handle_delete_job(int(delete_match.group(1)), form)
                return

            if path == "/admin/setup":
                self._handle_admin_setup(form)
                return

            if path == "/admin/login":
                self._handle_admin_login(form)
                return

            if path == "/admin/password":
                self._handle_admin_change_password(form)
                return

            if path == "/admin/logout":
                self._handle_admin_logout()
                return

            self._render_error_page(404, "Page not found", "The action you requested does not exist.")

        # --- API handler ---
        def _handle_customer_lookup(self, phone: str) -> None:
            digits = db.normalize_phone(phone)
            if len(digits) < 3:
                self._send_json(200, {"found": False})
                return
            with contextlib.closing(db.connect(app_state.db_path)) as conn:
                customer = db.find_customer_by_phone(conn, phone)
                if not customer:
                    self._send_json(200, {"found": False})
                    return
                history = db.get_customer_with_jobs(conn, int(customer["id"]))
                recent = []
                if history:
                    for item in history["jobs"][:5]:
                        recent.append(
                            {
                                "job_number": item["job_number"],
                                "device_type": item["device_type"],
                                "device_model": item["device_model"],
                                "status": item["status"],
                            }
                        )
            self._send_json(
                200,
                {
                    "found": True,
                    "customer": {
                        "id": int(customer["id"]),
                        "name": customer["name"],
                        "phone": customer["phone"],
                        "job_count": int(customer["job_count"]),
                        "recent_devices": recent,
                    },
                },
            )

        # --- GET page handlers ---
        def _handle_job_list(self, query: str, status: str, flash_msg: str, flash_kind: str) -> None:
            csrf, need_cookie = self._get_or_init_csrf()
            active_status = status if status in db.STATUS_INDEX else ""
            with contextlib.closing(db.connect(app_state.db_path)) as conn:
                counts = db.count_jobs_by_status(conn)
                jobs = db.list_jobs(conn, query=query, status=active_status)

            chip_parts = []
            for label in ("All", *db.STATUS_FLOW):
                target_status = "" if label == "All" else label
                params: dict[str, str] = {}
                if query:
                    params["q"] = query
                if target_status:
                    params["status"] = target_status
                href = "/" + (f"?{urlencode(params)}" if params else "")
                is_active = (label == "All" and not active_status) or (label == active_status)
                cls = "chip active" if is_active else "chip"
                chip_parts.append(
                    f'<a class="{cls}" href="{esc(href)}">{esc(label)} '
                    f'<span class="count">{counts.get(label, 0)}</span></a>'
                )

            rows_html = []
            for job in jobs:
                returning = (
                    f'<span class="badge-returning">{int(job["customer_job_count"])} jobs</span>'
                    if int(job["customer_job_count"]) > 1
                    else ""
                )
                serial_line = (
                    f'<div class="muted mono">SN: {esc(job["serial_number"])}</div>'
                    if job["serial_number"]
                    else ""
                )
                rows_html.append(
                    f"""
                    <tr>
                      <td class="mono"><strong><a href="/jobs/{job['id']}">{esc(job['job_number'])}</a></strong></td>
                      <td>
                        <a href="/customers/{job['customer_id']}"><strong>{esc(job['customer_name'])}</strong></a>{returning}
                        <div class="muted mono">{esc(job['customer_phone'])}</div>
                      </td>
                      <td>
                        <strong>{esc(job['device_type'])}</strong> &middot; {esc(job['device_model'])}
                        {serial_line}
                      </td>
                      <td class="truncate">{esc(job['problem'])}</td>
                      <td>{esc(job['receiving_tech'])}</td>
                      <td class="mono">{esc(fmt_rm(job['repair_price']))}</td>
                      <td>{status_badge(job['status'])}</td>
                      <td class="mono muted">{esc(job['registered_at'])}</td>
                      <td><a class="btn btn-sm" href="/jobs/{job['id']}">Open</a></td>
                    </tr>
                    """
                )

            if rows_html:
                table_html = f"""
                <div class="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>Job #</th>
                        <th>Customer</th>
                        <th>Device</th>
                        <th>Problem</th>
                        <th>Received By</th>
                        <th>Price</th>
                        <th>Status</th>
                        <th>Registered</th>
                        <th></th>
                      </tr>
                    </thead>
                    <tbody>
                      {''.join(rows_html)}
                    </tbody>
                  </table>
                </div>
                """
            else:
                table_html = (
                    '<div class="empty-state">'
                    'No matching repair jobs found. Try clearing your search or click <strong>+ New Job</strong>.'
                    '</div>'
                )

            hidden_status = (
                f'<input type="hidden" name="status" value="{esc(active_status)}">'
                if active_status
                else ""
            )
            clear_btn = (
                f'<a class="btn" href="/">Clear</a>'
                if (query or active_status)
                else ""
            )

            body = f"""
            <div class="page-head">
              <div>
                <h1>Repair Jobs</h1>
                <p>Newest jobs appear first. Click a customer's name to see all their previous devices.</p>
              </div>
              <a class="btn btn-primary" href="/jobs/new">+ New Repair Job</a>
            </div>

            <div class="card toolbar">
              <form class="search-form" method="get" action="/">
                {hidden_status}
                <input type="search" name="q" value="{esc(query)}"
                       placeholder="Search job number (e.g. 2612001), customer name, phone, model, or serial number...">
                <button class="btn btn-primary" type="submit">Search</button>
                {clear_btn}
              </form>
              <div class="chips">
                {''.join(chip_parts)}
              </div>
            </div>

            <div class="card" style="padding:0;">
              {table_html}
            </div>
            """

            page = render_page(
                title="Repair Jobs",
                body_html=body,
                active_nav="jobs",
                is_admin=self._is_admin(),
                csrf_token=csrf,
                flash_msg=flash_msg,
                flash_kind=flash_kind,
            )
            self._send_html(200, page, set_csrf=csrf if need_cookie else None)

        def _handle_customer_list(self, query: str, flash_msg: str, flash_kind: str) -> None:
            csrf, need_cookie = self._get_or_init_csrf()
            with contextlib.closing(db.connect(app_state.db_path)) as conn:
                customers = db.list_customers(conn, query=query)

            rows = []
            for cust in customers:
                rows.append(
                    f"""
                    <tr>
                      <td><a href="/customers/{cust['id']}"><strong>{esc(cust['name'])}</strong></a></td>
                      <td class="mono">{esc(cust['phone'])}</td>
                      <td><strong>{int(cust['job_count'])}</strong></td>
                      <td class="mono muted">{esc(cust['last_job_at'] or '—')}</td>
                      <td>
                        <a class="btn btn-sm" href="/customers/{cust['id']}">View Devices</a>
                        <a class="btn btn-sm btn-primary" href="/jobs/new?phone={quote(cust['phone'])}">+ New Job</a>
                      </td>
                    </tr>
                    """
                )

            if rows:
                table_html = f"""
                <div class="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>Customer Name</th>
                        <th>Phone Number</th>
                        <th>Total Jobs / Devices</th>
                        <th>Latest Job Date</th>
                        <th>Actions</th>
                      </tr>
                    </thead>
                    <tbody>{''.join(rows)}</tbody>
                  </table>
                </div>
                """
            else:
                table_html = '<div class="empty-state">No customers found.</div>'

            clear_btn = '<a class="btn" href="/customers">Clear</a>' if query else ""
            body = f"""
            <div class="page-head">
              <div>
                <h1>Customers &amp; Device History</h1>
                <p>Matched automatically by phone number (spaces and dashes are ignored).</p>
              </div>
              <a class="btn btn-primary" href="/jobs/new">+ New Repair Job</a>
            </div>

            <div class="card">
              <form class="search-form" method="get" action="/customers">
                <input type="search" name="q" value="{esc(query)}" placeholder="Search customer name or phone number...">
                <button class="btn btn-primary" type="submit">Search</button>
                {clear_btn}
              </form>
            </div>

            <div class="card" style="padding:0;">
              {table_html}
            </div>
            """
            page = render_page(
                title="Customers",
                body_html=body,
                active_nav="customers",
                is_admin=self._is_admin(),
                csrf_token=csrf,
                flash_msg=flash_msg,
                flash_kind=flash_kind,
            )
            self._send_html(200, page, set_csrf=csrf if need_cookie else None)

        def _handle_customer_detail(self, customer_id: int, flash_msg: str, flash_kind: str) -> None:
            csrf, need_cookie = self._get_or_init_csrf()
            with contextlib.closing(db.connect(app_state.db_path)) as conn:
                customer = db.get_customer_with_jobs(conn, customer_id)

            if not customer:
                self._render_error_page(404, "Customer not found", "This customer record does not exist.")
                return

            rows = []
            for job in customer["jobs"]:
                serial_line = (
                    f'<div class="muted mono">SN: {esc(job["serial_number"])}</div>'
                    if job["serial_number"]
                    else ""
                )
                rows.append(
                    f"""
                    <tr>
                      <td class="mono"><strong><a href="/jobs/{job['id']}">{esc(job['job_number'])}</a></strong></td>
                      <td><strong>{esc(job['device_type'])}</strong> &middot; {esc(job['device_model'])}{serial_line}</td>
                      <td class="truncate">{esc(job['problem'])}</td>
                      <td>{status_badge(job['status'])}</td>
                      <td class="mono">{esc(fmt_rm(job['repair_price']))}</td>
                      <td class="mono muted">{esc(job['registered_at'])}</td>
                      <td class="mono muted">{esc(job['repair_done_at'] or '—')}</td>
                      <td class="mono muted">{esc(job['picked_up_at'] or '—')}</td>
                      <td><a class="btn btn-sm" href="/jobs/{job['id']}">Open</a></td>
                    </tr>
                    """
                )

            if rows:
                table_html = f"""
                <div class="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>Job #</th>
                        <th>Device</th>
                        <th>Problem</th>
                        <th>Status</th>
                        <th>Price</th>
                        <th>Registered</th>
                        <th>Repair Done</th>
                        <th>Picked Up</th>
                        <th></th>
                      </tr>
                    </thead>
                    <tbody>{''.join(rows)}</tbody>
                  </table>
                </div>
                """
            else:
                table_html = (
                    '<div class="empty-state">No repair jobs are linked to this customer right now.</div>'
                )

            body = f"""
            <div class="page-head">
              <div>
                <div class="muted"><a href="/customers">&larr; Back to Customers</a></div>
                <h1>{esc(customer['name'])}</h1>
                <p>Phone: <span class="mono"><strong>{esc(customer['phone'])}</strong></span> &middot; Total jobs recorded: <strong>{len(customer['jobs'])}</strong></p>
              </div>
              <a class="btn btn-primary" href="/jobs/new?phone={quote(customer['phone'])}">+ New Job for {esc(customer['name'])}</a>
            </div>

            <div class="card" style="padding:0;">
              {table_html}
            </div>
            """
            page = render_page(
                title=f"Customer: {customer['name']}",
                body_html=body,
                active_nav="customers",
                is_admin=self._is_admin(),
                csrf_token=csrf,
                flash_msg=flash_msg,
                flash_kind=flash_kind,
            )
            self._send_html(200, page, set_csrf=csrf if need_cookie else None)

        def _handle_new_job_form(
            self,
            *,
            prefill_phone: str = "",
            values: dict[str, str] | None = None,
            error_msg: str = "",
            flash_msg: str = "",
            flash_kind: str = "success",
        ) -> None:
            csrf, need_cookie = self._get_or_init_csrf()
            vals = values or {}
            phone_val = vals.get("customer_phone", prefill_phone)
            name_val = vals.get("customer_name", "")
            dtype_val = vals.get("device_type", "Laptop")
            model_val = vals.get("device_model", "")
            serial_val = vals.get("serial_number", "")
            pass_val = vals.get("device_password", "")
            problem_val = vals.get("problem", "")
            tech_val = vals.get("receiving_tech", "")
            price_val = vals.get("repair_price", "")

            existing_customer = None
            existing_recent: list[dict[str, Any]] = []
            if db.normalize_phone(phone_val):
                with contextlib.closing(db.connect(app_state.db_path)) as conn:
                    existing_customer = db.find_customer_by_phone(conn, phone_val)
                    if existing_customer:
                        name_val = str(existing_customer["name"])
                        history = db.get_customer_with_jobs(conn, int(existing_customer["id"]))
                        if history:
                            existing_recent = history["jobs"][:5]

            readonly_attr = " readonly" if existing_customer else ""
            if existing_customer:
                recent_li = "".join(
                    f'<li><span class="mono">{esc(item["job_number"])}</span> — '
                    f'{esc(item["device_type"])} {esc(item["device_model"])} ({esc(item["status"])})</li>'
                    for item in existing_recent
                )
                recent_ul = f"<ul>{recent_li}</ul>" if recent_li else ""
                lookup_box = f"""
                <div id="lookup-box" class="lookup-box">
                  Returning customer found: <strong>{esc(existing_customer['name'])}</strong>
                  ({int(existing_customer['job_count'])} previous job(s)).
                  <a href="/customers/{existing_customer['id']}">View full history</a>
                  {recent_ul}
                </div>
                """
            else:
                lookup_box = '<div id="lookup-box" class="lookup-box hidden"></div>'

            type_options = "".join(
                f'<option value="{esc(t)}" {"selected" if dtype_val == t else ""}>{esc(t)}</option>'
                for t in db.DEVICE_TYPES
            )

            error_html = (
                f'<div class="alert alert-error">{esc(error_msg)}</div>' if error_msg else ""
            )

            body = f"""
            <div class="page-head">
              <div>
                <div class="muted"><a href="/">&larr; Back to Job List</a></div>
                <h1>Register New Repair Job</h1>
                <p>Enter the customer's phone number first to auto-fill returning customers. Job number (format <span class="mono">YYMMNNN</span>) and Registered timestamp are created automatically.</p>
              </div>
            </div>

            {error_html}

            <div class="card">
              <form method="post" action="/jobs/new" id="new-job-form">
                <input type="hidden" name="csrf_token" value="{esc(csrf)}">

                <h2>1. Customer Details</h2>
                <div class="form-grid">
                  <div>
                    <label for="customer_phone">Phone Number <span class="req">*</span></label>
                    <input type="text" id="customer_phone" name="customer_phone" value="{esc(phone_val)}"
                           placeholder="e.g. 012-345 6789" required autofocus autocomplete="off">
                    <div class="field-hint">Spaces and dashes are ignored when matching returning customers.</div>
                    {lookup_box}
                  </div>
                  <div>
                    <label for="customer_name">Customer Name <span class="req">*</span></label>
                    <input type="text" id="customer_name" name="customer_name" value="{esc(name_val)}"
                           placeholder="Full name (auto-filled if returning)" required{readonly_attr}>
                    <div class="field-hint" id="name-hint">
                      {"Using saved name from customer history." if existing_customer else "Enter name for a new customer."}
                    </div>
                  </div>
                </div>

                <h2 style="margin-top:22px;">2. Device Details</h2>
                <div class="form-grid">
                  <div>
                    <label for="device_type">Device Type <span class="req">*</span></label>
                    <select id="device_type" name="device_type" required>
                      {type_options}
                    </select>
                  </div>
                  <div>
                    <label for="device_model">Model <span class="req">*</span></label>
                    <input type="text" id="device_model" name="device_model" value="{esc(model_val)}"
                           placeholder="e.g. Nusa Book 14" required>
                  </div>
                  <div>
                    <label for="serial_number">Serial Number</label>
                    <input type="text" id="serial_number" name="serial_number" value="{esc(serial_val)}"
                           placeholder="Optional serial number">
                  </div>
                  <div>
                    <label for="device_password">Device Password (if available)</label>
                    <input type="text" id="device_password" name="device_password" value="{esc(pass_val)}"
                           placeholder="Optional — shown as plain text" autocomplete="off">
                    <div class="field-hint">Shown as plain text for technicians. Use fake test passwords while practicing.</div>
                  </div>
                </div>

                <h2 style="margin-top:22px;">3. Repair Details</h2>
                <div class="form-grid">
                  <div class="full">
                    <label for="problem">Device Problem <span class="req">*</span></label>
                    <textarea id="problem" name="problem" required placeholder="Describe what problem the customer reported...">{esc(problem_val)}</textarea>
                  </div>
                  <div>
                    <label for="receiving_tech">Receiving Technician <span class="req">*</span></label>
                    <input type="text" id="receiving_tech" name="receiving_tech" value="{esc(tech_val)}"
                           placeholder="Technician name who received the device" required>
                  </div>
                  <div>
                    <label for="repair_price">Repair Price (RM)</label>
                    <input type="text" id="repair_price" name="repair_price" value="{esc(price_val)}"
                           placeholder="Optional now (e.g. 120 or 120.50)">
                    <div class="field-hint">You can leave this empty now and update it later on the job page.</div>
                  </div>
                </div>

                <div class="form-actions">
                  <button class="btn btn-primary" type="submit">Save Repair Job (Pending)</button>
                  <a class="btn" href="/">Cancel</a>
                </div>
              </form>
            </div>

            <script>
            (function () {{
              const phoneInput = document.getElementById("customer_phone");
              const nameInput = document.getElementById("customer_name");
              const nameHint = document.getElementById("name-hint");
              const lookupBox = document.getElementById("lookup-box");
              let timer = null;
              let lastQueryId = 0;

              function clearReturning() {{
                if (nameInput.readOnly) {{
                  nameInput.readOnly = false;
                  nameInput.value = "";
                }}
                nameHint.textContent = "Enter name for a new customer.";
                lookupBox.classList.add("hidden");
                lookupBox.innerHTML = "";
              }}

              function showReturning(customer) {{
                nameInput.value = customer.name;
                nameInput.readOnly = true;
                nameHint.textContent = "Using saved name from customer history.";
                lookupBox.innerHTML = "";

                const msg = document.createElement("span");
                msg.appendChild(document.createTextNode("Returning customer found: "));
                const strong = document.createElement("strong");
                strong.textContent = customer.name;
                msg.appendChild(strong);
                msg.appendChild(document.createTextNode(" (" + customer.job_count + " previous job(s)). "));

                const link = document.createElement("a");
                link.href = "/customers/" + encodeURIComponent(customer.id);
                link.textContent = "View full history";
                msg.appendChild(link);
                lookupBox.appendChild(msg);

                if (Array.isArray(customer.recent_devices) && customer.recent_devices.length > 0) {{
                  const ul = document.createElement("ul");
                  customer.recent_devices.forEach(function (item) {{
                    const li = document.createElement("li");
                    const num = document.createElement("span");
                    num.className = "mono";
                    num.textContent = item.job_number;
                    li.appendChild(num);
                    li.appendChild(
                      document.createTextNode(" — " + item.device_type + " " + item.device_model + " (" + item.status + ")")
                    );
                    ul.appendChild(li);
                  }});
                  lookupBox.appendChild(ul);
                }}
                lookupBox.classList.remove("hidden");
              }}

              async function lookupNow() {{
                const digits = phoneInput.value.replace(/\\D+/g, "");
                const queryId = ++lastQueryId;
                if (digits.length < 3) {{
                  clearReturning();
                  return;
                }}
                try {{
                  const resp = await fetch("/api/customer-lookup?phone=" + encodeURIComponent(phoneInput.value));
                  if (!resp.ok || queryId !== lastQueryId) return;
                  const data = await resp.json();
                  if (queryId !== lastQueryId) return;
                  if (data.found && data.customer) {{
                    showReturning(data.customer);
                  }} else {{
                    clearReturning();
                  }}
                }} catch (_err) {{
                  // Server-side lookup still protects matching on submit.
                }}
              }}

              phoneInput.addEventListener("input", function () {{
                clearTimeout(timer);
                timer = setTimeout(lookupNow, 220);
              }});
              phoneInput.addEventListener("blur", lookupNow);
            }})();
            </script>
            """

            page = render_page(
                title="New Repair Job",
                body_html=body,
                active_nav="new",
                is_admin=self._is_admin(),
                csrf_token=csrf,
                flash_msg=flash_msg,
                flash_kind=flash_kind,
            )
            self._send_html(200, page, set_csrf=csrf if need_cookie else None)

        def _handle_job_detail(self, job_id: int, flash_msg: str, flash_kind: str) -> None:
            csrf, need_cookie = self._get_or_init_csrf()
            is_admin = self._is_admin()
            with contextlib.closing(db.connect(app_state.db_path)) as conn:
                job = db.get_job(conn, job_id)

            if not job:
                self._render_error_page(404, "Job not found", "This repair job does not exist or may have been deleted by Admin.")
                return

            current_idx = db.STATUS_INDEX[job["status"]]
            steps_html = []
            for idx, st in enumerate(db.STATUS_FLOW):
                if idx < current_idx:
                    cls = "step completed"
                elif idx == current_idx:
                    cls = "step current"
                else:
                    cls = "step"
                steps_html.append(f'<div class="{cls}">{idx + 1}. {esc(st)}</div>')

            forward_html = ""
            if current_idx < len(db.STATUS_FLOW) - 1:
                next_status = db.STATUS_FLOW[current_idx + 1]
                btn_cls = "btn btn-success" if next_status == "Ready to Pickup" else "btn btn-primary"
                forward_html = f"""
                <form method="post" action="/jobs/{job['id']}/status">
                  <input type="hidden" name="csrf_token" value="{esc(csrf)}">
                  <input type="hidden" name="new_status" value="{esc(next_status)}">
                  <button type="submit" class="{btn_cls}">Move Forward to: {esc(next_status)}</button>
                </form>
                """
            else:
                forward_html = '<span class="muted"><strong>Job completed:</strong> customer has picked up this device.</span>'

            staff_note = (
                ""
                if is_admin
                else '<p class="muted" style="margin:10px 0 0;">To move status backward or delete this job, please inform Admin.</p>'
            )

            admin_panel = ""
            if is_admin:
                backward_buttons = []
                for idx in range(current_idx - 1, -1, -1):
                    target = db.STATUS_FLOW[idx]
                    backward_buttons.append(
                        f"""
                        <form method="post" action="/jobs/{job['id']}/status">
                          <input type="hidden" name="csrf_token" value="{esc(csrf)}">
                          <input type="hidden" name="new_status" value="{esc(target)}">
                          <button type="submit" class="btn btn-sm btn-warning-outline">&larr; Move back to {esc(target)}</button>
                        </form>
                        """
                    )
                backward_section = (
                    '<div class="action-row">' + "".join(backward_buttons) + "</div>"
                    '<div class="field-hint">Moving backward clears any later timestamp (Repair Done / Picked Up) so dates stay accurate.</div>'
                    if backward_buttons
                    else '<div class="muted">Already at the first status (Pending).</div>'
                )
                confirm_js = (
                    f"return confirm('Permanently delete job {job['job_number']} and all its progress comments?');"
                )
                admin_panel = f"""
                <div class="card card-admin">
                  <h2>Admin Controls</h2>
                  <div><strong>Move Status Backward</strong></div>
                  <div style="margin-top:8px;">{backward_section}</div>
                  <hr class="divider">
                  <div><strong>Delete Repair Job</strong></div>
                  <p class="muted" style="margin:6px 0 10px;">Deletes job <span class="mono">{esc(job['job_number'])}</span> and its comments. The customer record and their other jobs are kept.</p>
                  <form method="post" action="/jobs/{job['id']}/delete" onsubmit="{esc(confirm_js)}">
                    <input type="hidden" name="csrf_token" value="{esc(csrf)}">
                    <button type="submit" class="btn btn-danger">Delete Job {esc(job['job_number'])}</button>
                  </form>
                </div>
                """

            comments_html = []
            for note in job["comments"]:
                author_label = f'<strong>{esc(note["author"])}</strong>' if note["author"] else "Technician"
                ts_label = esc(note["created_at"])
                if note.get("edited_at"):
                    ts_label += f' (edited {esc(note["edited_at"])})'
                comment_admin_html = ""
                if is_admin:
                    comment_admin_html = f"""
                    <div class="comment-admin-bar">
                      <details class="comment-admin-edit">
                        <summary class="btn btn-sm">Edit</summary>
                        <form class="comment-edit-form" method="post" action="/jobs/{job['id']}/comments/{note['id']}/edit">
                          <input type="hidden" name="csrf_token" value="{esc(csrf)}">
                          <div>
                            <label for="comment-author-{note['id']}">Technician Name (optional)</label>
                            <input type="text" id="comment-author-{note['id']}" name="author" value="{esc(note['author'])}">
                          </div>
                          <div>
                            <label for="comment-body-{note['id']}">Progress Note <span class="req">*</span></label>
                            <textarea id="comment-body-{note['id']}" name="body" required>{esc(note['body'])}</textarea>
                          </div>
                          <div class="form-actions" style="margin-top:8px;">
                            <button type="submit" class="btn btn-sm btn-primary">Save Changes</button>
                          </div>
                        </form>
                      </details>
                      <form method="post" action="/jobs/{job['id']}/comments/{note['id']}/delete"
                            onsubmit="return confirm('Permanently delete this progress comment?');">
                        <input type="hidden" name="csrf_token" value="{esc(csrf)}">
                        <button type="submit" class="btn btn-sm btn-danger">Delete</button>
                      </form>
                    </div>
                    """
                comments_html.append(
                    f"""
                    <div class="comment-item">
                      <div class="comment-meta">
                        <span>{author_label}</span>
                        <span class="mono">{ts_label}</span>
                      </div>
                      <div class="comment-body">{esc(note['body'])}</div>
                      {comment_admin_html}
                    </div>
                    """
                )
            comment_list_block = (
                '<div class="comment-list">' + "".join(comments_html) + "</div>"
                if comments_html
                else '<p class="muted" style="margin-top:12px;">No progress comments yet.</p>'
            )

            price_input_val = "" if job["repair_price"] is None else f"{float(job['repair_price']):.2f}"
            pw_html = (
                f'<span class="password-box">{esc(job["device_password"])}</span>'
                if job["device_password"]
                else '<span class="muted">None recorded</span>'
            )

            body = f"""
            <div class="page-head">
              <div>
                <div class="muted"><a href="/">&larr; Back to Job List</a></div>
                <h1>Job <span class="mono">{esc(job['job_number'])}</span> {status_badge(job['status'])}</h1>
                <p>Received by <strong>{esc(job['receiving_tech'])}</strong></p>
              </div>
              <a class="btn" href="/customers/{job['customer_id']}">Customer History ({int(job['customer_job_count'])} jobs)</a>
            </div>

            <div class="stepper">
              {''.join(steps_html)}
            </div>

            <div class="grid-2">
              <div class="card">
                <h2>Customer Details</h2>
                <dl>
                  <div class="dl-row"><dt>Name</dt><dd><a href="/customers/{job['customer_id']}"><strong>{esc(job['customer_name'])}</strong></a></dd></div>
                  <div class="dl-row"><dt>Phone</dt><dd class="mono">{esc(job['customer_phone'])}</dd></div>
                  <div class="dl-row"><dt>History</dt><dd><a href="/customers/{job['customer_id']}">View all {int(job['customer_job_count'])} job(s) from this customer &rarr;</a></dd></div>
                </dl>
              </div>

              <div class="card">
                <h2>Job Status &amp; Repair Price</h2>
                <div class="action-row">{forward_html}</div>
                {staff_note}
                <hr style="border:0;border-top:1px solid var(--border);margin:14px 0;">
                <form class="inline-form" method="post" action="/jobs/{job['id']}/price">
                  <input type="hidden" name="csrf_token" value="{esc(csrf)}">
                  <label for="repair_price" style="margin:0;">Repair Price (RM):</label>
                  <input type="text" id="repair_price" name="repair_price" value="{esc(price_input_val)}" placeholder="e.g. 120.00">
                  <button type="submit" class="btn btn-sm btn-primary">Save Price</button>
                </form>
              </div>
            </div>

            <div class="card">
              <h2>Timestamps</h2>
              <div class="grid-3">
                <div class="ts-box">
                  <div class="ts-label">Registered (Pending)</div>
                  <div class="ts-value">{esc(job['registered_at'])}</div>
                </div>
                <div class="ts-box">
                  <div class="ts-label">Repair Done (Ready to Pickup)</div>
                  <div class="ts-value">{esc(job['repair_done_at'] or '—')}</div>
                </div>
                <div class="ts-box">
                  <div class="ts-label">Picked Up (Done)</div>
                  <div class="ts-value">{esc(job['picked_up_at'] or '—')}</div>
                </div>
              </div>
              <div class="field-hint" style="margin-top:8px;">No timestamp is recorded when moving to <strong>Working On</strong>.</div>
            </div>

            <div class="card">
              <h2>Device &amp; Problem Details</h2>
              <dl>
                <div class="dl-row"><dt>Device Type</dt><dd>{esc(job['device_type'])}</dd></div>
                <div class="dl-row"><dt>Model</dt><dd>{esc(job['device_model'])}</dd></div>
                <div class="dl-row"><dt>Serial Number</dt><dd class="mono">{esc(job['serial_number'] or '—')}</dd></div>
                <div class="dl-row"><dt>Device Password</dt><dd>{pw_html}</dd></div>
                <div class="dl-row"><dt>Receiving Tech</dt><dd>{esc(job['receiving_tech'])}</dd></div>
                <div class="dl-row"><dt>Repair Price</dt><dd class="mono"><strong>{esc(fmt_rm(job['repair_price']))}</strong></dd></div>
                <div class="dl-row"><dt>Problem</dt><dd style="white-space:pre-wrap;">{esc(job['problem'])}</dd></div>
              </dl>
            </div>

            {admin_panel}

            <div class="card">
              <h2>Progress Comments</h2>
              <form method="post" action="/jobs/{job['id']}/comment">
                <input type="hidden" name="csrf_token" value="{esc(csrf)}">
                <div class="form-grid">
                  <div>
                    <label for="author">Technician Name (optional)</label>
                    <input type="text" id="author" name="author" placeholder="Who is writing this update?">
                  </div>
                  <div class="full">
                    <label for="body">Progress Note <span class="req">*</span></label>
                    <textarea id="body" name="body" required placeholder="Write repair progress, parts ordered, or test result..."></textarea>
                  </div>
                </div>
                <div class="form-actions">
                  <button type="submit" class="btn btn-primary">Add Progress Comment</button>
                </div>
              </form>
              {comment_list_block}
            </div>
            """

            page = render_page(
                title=f"Job {job['job_number']}",
                body_html=body,
                active_nav="jobs",
                is_admin=is_admin,
                csrf_token=csrf,
                flash_msg=flash_msg,
                flash_kind=flash_kind,
            )
            self._send_html(200, page, set_csrf=csrf if need_cookie else None)

        def _handle_admin_page(self, flash_msg: str, flash_kind: str) -> None:
            csrf, need_cookie = self._get_or_init_csrf()
            is_admin = self._is_admin()
            with contextlib.closing(db.connect(app_state.db_path)) as conn:
                has_pw = db.has_admin_password(conn)

            if is_admin:
                body = f"""
                <div class="page-head">
                  <div>
                    <h1>Admin Mode</h1>
                    <p>Unlocked on this browser session.</p>
                  </div>
                </div>
                <div class="card card-admin">
                  <h2>Admin Controls Active</h2>
                  <p>While unlocked, you can open any job to <strong>move its status backward</strong> or <strong>delete it</strong>.</p>
                  <form method="post" action="/admin/logout">
                    <input type="hidden" name="csrf_token" value="{esc(csrf)}">
                    <button type="submit" class="btn btn-danger">Lock Admin Mode (Return to Staff)</button>
                  </form>
                </div>
                <div class="card">
                  <h2>Change Admin Password</h2>
                  <form method="post" action="/admin/password">
                    <input type="hidden" name="csrf_token" value="{esc(csrf)}">
                    <div class="form-grid">
                      <div>
                        <label for="current_password">Current Admin Password <span class="req">*</span></label>
                        <input type="password" id="current_password" name="current_password" required>
                      </div>
                      <div>
                        <label for="new_password">New Admin Password <span class="req">*</span></label>
                        <input type="password" id="new_password" name="new_password" minlength="{db.MIN_ADMIN_PASSWORD_LENGTH}" required>
                      </div>
                      <div>
                        <label for="confirm_password">Confirm New Password <span class="req">*</span></label>
                        <input type="password" id="confirm_password" name="confirm_password" minlength="{db.MIN_ADMIN_PASSWORD_LENGTH}" required>
                      </div>
                    </div>
                    <div class="form-actions">
                      <button type="submit" class="btn btn-primary">Update Password</button>
                    </div>
                  </form>
                </div>
                """
            elif not has_pw:
                body = f"""
                <div class="page-head">
                  <div>
                    <h1>Set Up Admin Password</h1>
                    <p>First-time setup. Choose a private Admin password (at least {db.MIN_ADMIN_PASSWORD_LENGTH} characters). It is stored hashed on this computer.</p>
                  </div>
                </div>
                <div class="alert alert-note">
                  Only Admin will be able to delete jobs or move a job status backward. Never share this password in chat or commit it to Git.
                </div>
                <div class="card">
                  <form method="post" action="/admin/setup">
                    <input type="hidden" name="csrf_token" value="{esc(csrf)}">
                    <div class="form-grid">
                      <div>
                        <label for="new_password">New Admin Password <span class="req">*</span></label>
                        <input type="password" id="new_password" name="new_password" minlength="{db.MIN_ADMIN_PASSWORD_LENGTH}" required autofocus>
                      </div>
                      <div>
                        <label for="confirm_password">Confirm Password <span class="req">*</span></label>
                        <input type="password" id="confirm_password" name="confirm_password" minlength="{db.MIN_ADMIN_PASSWORD_LENGTH}" required>
                      </div>
                    </div>
                    <div class="form-actions">
                      <button type="submit" class="btn btn-primary">Save Password &amp; Unlock Admin</button>
                      <a class="btn" href="/">Cancel</a>
                    </div>
                  </form>
                </div>
                """
            else:
                body = f"""
                <div class="page-head">
                  <div>
                    <h1>Admin Login</h1>
                    <p>Enter the Admin password to delete jobs or move a job status backward.</p>
                  </div>
                </div>
                <div class="card" style="max-width:460px;">
                  <form method="post" action="/admin/login">
                    <input type="hidden" name="csrf_token" value="{esc(csrf)}">
                    <label for="password">Admin Password</label>
                    <input type="password" id="password" name="password" required autofocus>
                    <div class="form-actions">
                      <button type="submit" class="btn btn-primary">Unlock Admin Mode</button>
                      <a class="btn" href="/">Back</a>
                    </div>
                  </form>
                </div>
                """

            page = render_page(
                title="Admin Mode",
                body_html=body,
                active_nav="admin",
                is_admin=is_admin,
                csrf_token=csrf,
                flash_msg=flash_msg,
                flash_kind=flash_kind,
            )
            self._send_html(200, page, set_csrf=csrf if need_cookie else None)

        # --- POST action handlers ---
        def _handle_create_job(self, form: dict[str, list[str]]) -> None:
            values = {
                "customer_phone": self._field(form, "customer_phone"),
                "customer_name": self._field(form, "customer_name"),
                "device_type": self._field(form, "device_type"),
                "device_model": self._field(form, "device_model"),
                "serial_number": self._field(form, "serial_number"),
                "device_password": self._field(form, "device_password"),
                "problem": self._field(form, "problem"),
                "receiving_tech": self._field(form, "receiving_tech"),
                "repair_price": self._field(form, "repair_price"),
            }
            try:
                with contextlib.closing(db.connect(app_state.db_path)) as conn:
                    created = db.create_job(conn, **values)
            except ValueError as exc:
                self._handle_new_job_form(values=values, error_msg=str(exc))
                return

            if created["reused_customer"]:
                msg = (
                    f"Job {created['job_number']} created! "
                    f"Reused returning customer record: {created['customer_name']}."
                )
            else:
                msg = f"Job {created['job_number']} created for new customer {created['customer_name']}."
            self._redirect_with_flash(f"/jobs/{created['id']}", msg, "success")

        def _handle_change_status(self, job_id: int, form: dict[str, list[str]]) -> None:
            new_status = self._field(form, "new_status")
            is_admin = self._is_admin()
            try:
                with contextlib.closing(db.connect(app_state.db_path)) as conn:
                    db.change_status(conn, job_id, new_status, is_admin=is_admin)
            except PermissionError as exc:
                self._render_error_page(403, "Admin access required", str(exc))
                return
            except LookupError:
                self._render_error_page(404, "Job not found", "This repair job does not exist.")
                return
            except ValueError as exc:
                self._redirect_with_flash(f"/jobs/{job_id}", str(exc), "error")
                return

            self._redirect_with_flash(f"/jobs/{job_id}", f"Status updated to {new_status}.", "success")

        def _handle_add_comment(self, job_id: int, form: dict[str, list[str]]) -> None:
            body_text = self._field(form, "body")
            author = self._field(form, "author")
            try:
                with contextlib.closing(db.connect(app_state.db_path)) as conn:
                    db.add_comment(conn, job_id, body_text, author=author)
            except LookupError:
                self._render_error_page(404, "Job not found", "This repair job does not exist.")
                return
            except ValueError as exc:
                self._redirect_with_flash(f"/jobs/{job_id}", str(exc), "error")
                return

            self._redirect_with_flash(f"/jobs/{job_id}", "Progress comment added.", "success")

        def _handle_edit_comment(self, job_id: int, comment_id: int, form: dict[str, list[str]]) -> None:
            if not self._is_admin():
                self._render_error_page(
                    403,
                    "Admin access required",
                    "Only Admin can edit a progress comment. Please unlock Admin Mode first.",
                )
                return
            body_text = self._field(form, "body")
            author = self._field(form, "author")
            try:
                with contextlib.closing(db.connect(app_state.db_path)) as conn:
                    db.update_comment(conn, job_id, comment_id, body_text, author=author, is_admin=True)
            except LookupError:
                self._render_error_page(404, "Comment not found", "This progress comment does not exist.")
                return
            except ValueError as exc:
                self._redirect_with_flash(f"/jobs/{job_id}", str(exc), "error")
                return

            self._redirect_with_flash(f"/jobs/{job_id}", "Progress comment updated.", "success")

        def _handle_delete_comment(self, job_id: int, comment_id: int) -> None:
            if not self._is_admin():
                self._render_error_page(
                    403,
                    "Admin access required",
                    "Only Admin can delete a progress comment. Please unlock Admin Mode first.",
                )
                return
            try:
                with contextlib.closing(db.connect(app_state.db_path)) as conn:
                    db.delete_comment(conn, job_id, comment_id, is_admin=True)
            except LookupError:
                self._render_error_page(404, "Comment not found", "This progress comment does not exist.")
                return

            self._redirect_with_flash(f"/jobs/{job_id}", "Progress comment deleted.", "info")

        def _handle_update_price(self, job_id: int, form: dict[str, list[str]]) -> None:
            raw_price = self._field(form, "repair_price")
            try:
                with contextlib.closing(db.connect(app_state.db_path)) as conn:
                    saved = db.update_repair_price(conn, job_id, raw_price)
            except LookupError:
                self._render_error_page(404, "Job not found", "This repair job does not exist.")
                return
            except ValueError as exc:
                self._redirect_with_flash(f"/jobs/{job_id}", str(exc), "error")
                return

            self._redirect_with_flash(f"/jobs/{job_id}", f"Repair price saved ({fmt_rm(saved)}).", "success")

        def _handle_delete_job(self, job_id: int, _form: dict[str, list[str]]) -> None:
            if not self._is_admin():
                self._render_error_page(
                    403,
                    "Admin access required",
                    "Only Admin can delete a job. Please unlock Admin Mode first.",
                )
                return
            try:
                with contextlib.closing(db.connect(app_state.db_path)) as conn:
                    job_number = db.delete_job(conn, job_id, is_admin=True)
            except LookupError:
                self._render_error_page(404, "Job not found", "This repair job does not exist.")
                return
            self._redirect_with_flash("/", f"Deleted job {job_number}.", "info")

        def _handle_admin_setup(self, form: dict[str, list[str]]) -> None:
            new_pw = self._field(form, "new_password")
            confirm_pw = self._field(form, "confirm_password")
            if new_pw != confirm_pw:
                self._redirect_with_flash("/admin", "Passwords do not match.", "error")
                return
            with contextlib.closing(db.connect(app_state.db_path)) as conn:
                if db.has_admin_password(conn):
                    self._redirect_with_flash("/admin", "Admin password is already set. Please log in.", "error")
                    return
                try:
                    db.set_admin_password(conn, new_pw)
                except ValueError as exc:
                    self._redirect_with_flash("/admin", str(exc), "error")
                    return

            token = app_state.create_admin_session()
            self._redirect(
                "/admin?" + urlencode({"msg": "Admin password saved and Admin Mode unlocked.", "kind": "success"}),
                extra_headers=[
                    ("Set-Cookie", f"{ADMIN_COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax")
                ],
            )

        def _handle_admin_login(self, form: dict[str, list[str]]) -> None:
            pw = self._field(form, "password")
            with contextlib.closing(db.connect(app_state.db_path)) as conn:
                ok = db.verify_admin_password(conn, pw)
            if not ok:
                time.sleep(0.4)
                self._redirect_with_flash("/admin", "Incorrect Admin password.", "error")
                return

            token = app_state.create_admin_session()
            self._redirect(
                "/?" + urlencode({"msg": "Admin Mode unlocked. Remember to lock when finished.", "kind": "info"}),
                extra_headers=[
                    ("Set-Cookie", f"{ADMIN_COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax")
                ],
            )

        def _handle_admin_change_password(self, form: dict[str, list[str]]) -> None:
            if not self._is_admin():
                self._redirect_with_flash("/admin", "Please unlock Admin Mode first.", "error")
                return
            current_pw = self._field(form, "current_password")
            new_pw = self._field(form, "new_password")
            confirm_pw = self._field(form, "confirm_password")
            if new_pw != confirm_pw:
                self._redirect_with_flash("/admin", "New passwords do not match.", "error")
                return
            with contextlib.closing(db.connect(app_state.db_path)) as conn:
                if not db.verify_admin_password(conn, current_pw):
                    self._redirect_with_flash("/admin", "Current password is incorrect.", "error")
                    return
                try:
                    db.set_admin_password(conn, new_pw)
                except ValueError as exc:
                    self._redirect_with_flash("/admin", str(exc), "error")
                    return
            self._redirect_with_flash("/admin", "Admin password updated.", "success")

        def _handle_admin_logout(self) -> None:
            app_state.clear_admin_session(self._get_cookie(ADMIN_COOKIE))
            self._redirect(
                "/?" + urlencode({"msg": "Admin Mode locked. Back in Staff Mode.", "kind": "info"}),
                extra_headers=[
                    ("Set-Cookie", f"{ADMIN_COOKIE}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax")
                ],
            )

    return JobsheetHandler


def run_server(host: str = "127.0.0.1", port: int = 8000) -> None:
    app_state = AppState(db.DEFAULT_DB_PATH, seed_samples=True)
    server = ThreadingHTTPServer((host, port), make_handler(app_state))
    print("JOBSHEET MZ COMPUTER CHUKAI is running!")
    print(f"Open this link in your web browser: http://{host}:{port}")
    print("Press Ctrl+C in this window to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping server...")
    finally:
        server.server_close()


if __name__ == "__main__":
    raw_port = os.environ.get("PORT", "8000")
    try:
        listen_port = int(raw_port)
    except ValueError:
        listen_port = 8000
    run_server(port=listen_port)
