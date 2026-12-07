"""The dashboard's web app: JSON under ``/api/*`` plus the built PWA (CLAUDE.md §13).

Read-only by construction:

- The database connection is the read-only engine (``PRAGMA query_only``), the
  same one the MCP server reads with. This package never imports ``sync``
  (no Plaid, no secrets) or ``mcp_server``.
- Only ``GET`` and ``HEAD`` are accepted, plus (Phase 5) ``POST`` to the few
  action paths (approve/reject a fact, decide a transfer). Actions run on a
  separate narrow writer (``db.session.make_dashboard_engine``), must come from
  the dashboard's own page (``Origin`` matches ``Host``) with the
  ``X-Finance-Action`` header and a small JSON body, so a plain form or another
  site can't trigger them; each is audit-logged with caller ``dashboard``.
  Anything else is 405.

Reachable only over Tailscale: the server binds 127.0.0.1 and ``tailscale
serve`` forwards the tailnet hostname to it. As a second line of defense the
``Host`` header must be localhost or one of ``DASHBOARD_HOSTS`` (blocks DNS
rebinding); anything else gets a bare 400.

Every response carries a strict CSP and no-sniff/no-referrer/no-framing
headers. The built page boots from one small inline script; rather than allow
inline scripts in general, the page's own CSP lists that script's SHA-256
hash, computed from the built file. API responses are never cached by the browser here; the PWA's
service worker (Phase 4, chunk 28) decides what to keep for offline use.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import re
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from sqlalchemy.orm import Session, sessionmaker

from api import accounts, actions, investments, overview, plan, profile, spending, transfers
from db import profile as profile_db
from db.queries import ledger, status
from db.queries import setup as setup_q
from db.queries import transfers as transfers_q

Clock = Callable[[], dt.datetime]  # aware "now" in the owner's time zone

LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "[::1]"})
READ_METHODS = frozenset({"GET", "HEAD"})
ACTION_PATH = re.compile(r"^/api/(?:facts/\d{1,9}/(?:approve|reject)|transfers/decide)$")
ACTION_HEADER = "x-finance-action"
MAX_ACTION_BYTES = 4096
CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "font-src 'self'; "
    "connect-src 'self'; "
    "manifest-src 'self'; "
    "worker-src 'self'; "
    "object-src 'none'; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
)
SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
    "Cross-Origin-Opener-Policy": "same-origin",
}


SPA_PAGES = ("index.html", "200.html")  # adapter-static writes 200.html as the SPA fallback
_INLINE_SCRIPT = re.compile(
    r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", re.DOTALL | re.IGNORECASE
)


def page_csp(html: str) -> str:
    """The CSP for one HTML page: ``CSP`` plus a hash for each of its inline scripts."""
    hashes = [
        "'sha256-" + base64.b64encode(hashlib.sha256(body.encode()).digest()).decode() + "'"
        for body in _INLINE_SCRIPT.findall(html)
    ]
    if not hashes:
        return CSP
    return CSP.replace("script-src 'self'", "script-src 'self' " + " ".join(hashes), 1)


def _host(request: Request) -> str:
    """The Host header without its port, lower-cased."""
    raw = request.headers.get("host", "").strip().lower()
    if raw.startswith("["):  # IPv6 literal, e.g. [::1]:8766
        return raw.split("]", 1)[0] + "]"
    return raw.rsplit(":", 1)[0] if ":" in raw else raw


def meta(session: Session, now: dt.datetime) -> dict[str, Any]:
    """``as_of`` and ``data_quality``, the same freshness notes Claude gets (§8.1)."""
    fresh = status.as_of(status.item_health(session))
    return {
        "as_of": fresh.astimezone(now.tzinfo).isoformat(timespec="minutes") if fresh else None,
        "data_quality": status.data_quality(session, now),
    }


def to_review(session: Session, today: dt.date) -> dict[str, int]:
    """Counts of things waiting for the owner (badges in the navigation)."""
    return {
        "facts": profile_db.pending_count(session),
        "transfers": transfers_q.review_queue(session, today, limit=1).total,
    }


def _same_origin(request: Request) -> bool:
    """The request comes from the dashboard's own page (``Origin`` = this ``Host``)."""
    origin = request.headers.get("origin", "")
    parts = urlsplit(origin)
    host = request.headers.get("host", "").strip().lower()
    return parts.scheme in ("http", "https") and bool(host) and parts.netloc.lower() == host


def action_refusal(request: Request) -> Response | None:
    """Why a POST isn't accepted as a dashboard action, or None."""
    if not _same_origin(request) or request.headers.get(ACTION_HEADER) != "1":
        return Response(status_code=403)
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
        return Response(status_code=415)
    length = request.headers.get("content-length")
    if length is None or not length.isdigit() or int(length) > MAX_ACTION_BYTES:
        return Response(status_code=413 if length and length.isdigit() else 411)
    return None


def create_app(
    session_factory: sessionmaker[Session],
    now: Clock,
    *,
    hosts: frozenset[str] = frozenset(),
    web_dir: Path | None = None,
    demo: bool = False,
    db_file: Path | None = None,
    writer: sessionmaker[Session] | None = None,
    plaid_env: str = "sandbox",
    in_container: bool = False,
) -> FastAPI:
    """Build the dashboard app.

    ``session_factory`` must be read-only (``api.__main__`` passes the
    read-only engine). ``hosts``: extra Host names to accept besides
    localhost. ``web_dir``: the built PWA (``web/build``) to serve, if any.
    ``db_file``: the SQLite file, to report its last nightly backup.
    ``writer``: the dashboard's narrow writer (``make_dashboard_engine``); without
    it there are no actions and every ``POST`` is 405.
    ``plaid_env`` / ``in_container``: for the setup steps a fresh install shows.
    """
    allowed = LOCAL_HOSTS | {h.lower() for h in hosts}
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.session_factory = session_factory

    @app.middleware("http")
    async def guard(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if _host(request) not in allowed:
            response: Response = Response(status_code=400)
        elif request.method in READ_METHODS:
            response = await call_next(request)
        elif (
            request.method == "POST" and writer is not None and ACTION_PATH.match(request.url.path)
        ):
            response = action_refusal(request) or await call_next(request)
        else:
            response = Response(status_code=405, headers={"Allow": "GET, HEAD"})
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)  # an HTML page may set its own CSP
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    def db() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    def setup_of(session: Session) -> setup_q.Setup:
        return setup_q.setup_progress(session, plaid_env, in_container=in_container)

    @app.get("/api/health")
    def health(session: Session = Depends(db)) -> dict[str, Any]:  # noqa: B008
        """Liveness, data freshness and how many things wait for review; no financial figures."""
        return {
            "status": "ok",
            "mode": "demo" if demo else "real",
            "setup": setup_of(session).as_dict(),
            "to_review": to_review(session, now().date()),
            **meta(session, now()),
        }

    @app.get("/api/status")
    def get_status(session: Session = Depends(db)) -> dict[str, Any]:  # noqa: B008
        """Setup progress: keys stored, database ready, a bank linked, first sync done."""
        return {
            "mode": "demo" if demo else "real",
            **setup_of(session).as_dict(),
            **meta(session, now()),
        }

    @app.get("/api/overview")
    def get_overview(session: Session = Depends(db)) -> dict[str, Any]:  # noqa: B008
        """Balances now and month-to-date spending (matches Claude's get_overview)."""
        today = now()
        return {**overview.overview_payload(session, today.date()), **meta(session, today)}

    @app.get("/api/net-worth")
    def get_net_worth(
        range: overview.Range = "12m",
        session: Session = Depends(db),  # noqa: B008
    ) -> dict[str, Any]:
        """Daily net worth trend for the chart."""
        today = now()
        return {
            **overview.net_worth_payload(session, today.date(), range),
            **meta(session, today),
        }

    @app.get("/api/spending/months")
    def get_spending_months(
        months: int = Query(6, ge=1, le=24),
        session: Session = Depends(db),  # noqa: B008
    ) -> dict[str, Any]:
        """Spend by Plaid category per month (totals match Claude's cash_flow)."""
        today = now()
        return {**spending.months_payload(session, today.date(), months), **meta(session, today)}

    @app.get("/api/transactions", response_model=None)
    def get_transactions(
        start: dt.date | None = None,
        end: dt.date | None = None,
        q: str | None = Query(None, max_length=200),
        category: str | None = Query(None, max_length=64, pattern=r"^[A-Za-z_]+$"),
        account_id: int | None = None,
        min_cents: int | None = Query(None, ge=0),
        max_cents: int | None = Query(None, ge=0),
        spend_only: bool = False,
        limit: int = Query(spending.DEFAULT_LIMIT, ge=1, le=ledger.HARD_LIMIT),
        session: Session = Depends(db),  # noqa: B008
    ) -> dict[str, Any] | JSONResponse:
        """Transactions matching filters (transfers excluded, like search_transactions)."""
        today = now()
        last = end or today.date()
        first = start or last - dt.timedelta(days=29)
        if first > last:
            return JSONResponse({"detail": "start is after end"}, status_code=422)
        f = ledger.TxnFilter(
            start=first,
            end=last,
            query=(q or "").strip()[: spending.MAX_QUERY_LEN] or None,
            plaid_category=category,
            account_id=account_id,
            min_cents=min_cents,
            max_cents=max_cents,
            spend_only=spend_only,
        )
        return {
            "filters": {"start": first.isoformat(), "end": last.isoformat()},
            **spending.transactions_payload(session, f, limit),
            **meta(session, today),
        }

    @app.get("/api/recurring")
    def get_recurring(session: Session = Depends(db)) -> dict[str, Any]:  # noqa: B008
        """Active subscriptions and bills (matches Claude's recurring_charges)."""
        today = now()
        return {**spending.recurring_payload(session, today.date()), **meta(session, today)}

    @app.get("/api/accounts")
    def get_accounts(session: Session = Depends(db)) -> dict[str, Any]:  # noqa: B008
        """Balances per account and each connection's sync health (view only)."""
        today = now()
        return {**accounts.accounts_payload(session, today, db_file), **meta(session, today)}

    @app.get("/api/profile")
    def get_profile(session: Session = Depends(db)) -> dict[str, Any]:  # noqa: B008
        """Active facts (as Claude's get_profile) and pending proposals, view only."""
        today = now()
        return {**profile.profile_payload(session, today), **meta(session, today)}

    @app.get("/api/investments")
    def get_investments(
        account_id: int | None = None,
        session: Session = Depends(db),  # noqa: B008
    ) -> dict[str, Any]:
        """Portfolio value, gain, allocation, positions and activity (as get_holdings)."""
        today = now()
        return {
            **investments.investments_payload(session, today.date(), account_id),
            **meta(session, today),
        }

    @app.get("/api/forecast", response_model=None)
    def get_forecast(
        days: int = Query(plan.DEFAULT_DAYS, ge=1, le=plan.MAX_DAYS),
        purchase_cents: int | None = Query(None, ge=1, le=10**11),
        purchase_date: dt.date | None = None,
        session: Session = Depends(db),  # noqa: B008
    ) -> dict[str, Any] | JSONResponse:
        """Day-by-day cash and "can I afford it" (matches Claude's forecast_cash)."""
        today = now()
        if purchase_date is not None:
            if purchase_cents is None:
                return JSONResponse({"detail": "purchase_date needs purchase_cents"}, 422)
            if not today.date() <= purchase_date <= today.date() + dt.timedelta(days=days):
                return JSONResponse({"detail": "purchase_date is outside the forecast"}, 422)
        payload = plan.forecast_payload(
            session, today, days, purchase_cents=purchase_cents, purchase_date=purchase_date
        )
        return {**payload, **meta(session, today)}

    @app.get("/api/upcoming")
    def get_upcoming(
        days: int = Query(plan.UPCOMING_DEFAULT_DAYS, ge=1, le=plan.MAX_DAYS),
        session: Session = Depends(db),  # noqa: B008
    ) -> dict[str, Any]:
        """Dated bills, card payments and income (matches Claude's upcoming_obligations)."""
        today = now()
        return {**plan.upcoming_payload(session, today.date(), days), **meta(session, today)}

    @app.get("/api/transfers/review")
    def get_transfer_review(
        limit: int = Query(transfers.DEFAULT_LIMIT, ge=1, le=transfers.MAX_LIMIT),
        session: Session = Depends(db),  # noqa: B008
    ) -> dict[str, Any]:
        """Transfers to check (matches Claude's transfer_review_queue)."""
        today = now()
        return {
            **transfers.review_payload(session, today.date(), limit),
            **meta(session, today),
        }

    def write_db() -> Iterator[Session]:
        if writer is None:  # the guard already refuses; belt and braces
            raise RuntimeError("no dashboard writer")
        with writer() as session:
            yield session

    async def action_body(request: Request) -> dict[str, Any]:
        raw = await request.body()
        if len(raw) > MAX_ACTION_BYTES:
            raise ValueError("body too large")
        try:
            body = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            raise ValueError("body must be JSON") from None
        if not isinstance(body, dict):
            raise ValueError("body must be a JSON object")
        return body

    def refused(exc: Exception) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.post("/api/facts/{fact_id}/{action}")
    async def post_fact(
        fact_id: int,
        action: str,
        request: Request,
        session: Session = Depends(write_db),  # noqa: B008
    ) -> JSONResponse:
        """Approve (as the owner) or reject a profile fact."""
        try:
            await action_body(request)
            return JSONResponse(actions.fact_status(session, fact_id, action, now()))
        except (ValueError, actions.ActionError) as exc:
            session.rollback()
            return refused(exc)

    @app.post("/api/transfers/decide")
    async def post_transfer(
        request: Request,
        session: Session = Depends(write_db),  # noqa: B008
    ) -> JSONResponse:
        """The owner's decision about an item in the transfer review queue."""
        try:
            body = await action_body(request)
            return JSONResponse(actions.transfer(session, body, now()))
        except (ValueError, actions.ActionError) as exc:
            session.rollback()
            return refused(exc)

    @app.get("/api/{rest:path}")
    def api_not_found(rest: str) -> JSONResponse:
        return JSONResponse({"detail": "not found"}, status_code=404)

    root = web_dir.resolve() if web_dir is not None else None

    def spa_page() -> Path | None:
        if root is None:
            return None
        return next((root / n for n in SPA_PAGES if (root / n).is_file()), None)

    def html_response(file: Path) -> Response:
        html = file.read_text(encoding="utf-8")
        return Response(
            html,
            media_type="text/html; charset=utf-8",
            headers={"Cache-Control": "no-cache", "Content-Security-Policy": page_csp(html)},
        )

    @app.get("/{path:path}", response_model=None)
    def web(path: str) -> Response:
        """The built PWA. Unknown paths get the app's page (client-side routing)."""
        page = spa_page()
        if root is None or page is None:
            return JSONResponse(
                {"detail": "dashboard not built yet; run `pnpm build` in web/"}, status_code=404
            )
        target = (root / path).resolve()
        if path and target.is_file() and target.is_relative_to(root):
            if target.suffix == ".html":
                return html_response(target)
            immutable = "/_app/immutable/" in f"/{path}"
            cache = "public, max-age=31536000, immutable" if immutable else "no-cache"
            return FileResponse(target, headers={"Cache-Control": cache})
        return html_response(page)

    return app
