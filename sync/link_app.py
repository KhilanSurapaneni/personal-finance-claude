"""Local-only web page for linking accounts with Plaid Link.

Runs on 127.0.0.1 for the length of one ``sync.cli link`` session. Defenses for
a localhost app that a browser can reach:
- **Session token.** A random per-run token is embedded in the page and must be
  sent as ``X-Link-Session`` on every API call. Other websites can't read the
  page (same-origin policy), so they can't forge requests.
- **Host check.** Requests must be addressed to ``127.0.0.1``/``localhost`` on
  our port, which blocks DNS-rebinding attacks.
- **CSP.** Scripts only from this page and Plaid's CDN.
- Responses never include access tokens; errors carry only Plaid's error code.

**Repair mode** (``sync.cli relink``): the page opens Plaid Link in *update
mode* for one existing Item, so the owner signs in again (or adds accounts).
Update mode never creates an Item; ``/link/exchange`` is refused outright in
this mode, so a repair can't spend a plan slot.
"""

from __future__ import annotations

import html
import json
import secrets as pysecrets
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from common.config import PlaidEnv
from db.models import Account, Institution, Item
from sync.linking import (
    DEFAULT_PRODUCTS,
    DuplicateItemError,
    ItemCapError,
    LinkMetadata,
    MixedEnvironmentError,
    register_linked_item,
)
from sync.plaid_client import PlaidClient, PlaidError

TEMPLATE = Path(__file__).with_name("templates") / "link.html"
PLAID_LINK_JS = "https://cdn.plaid.com/link/v2/stable/link-initialize.js"
OWNER_USER_ID = "owner"

CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' https://cdn.plaid.com; "
    "frame-src https://cdn.plaid.com https://*.plaid.com; "
    "connect-src 'self' https://*.plaid.com; "
    "img-src 'self' data: https://*.plaid.com; "
    "style-src 'self' 'unsafe-inline'; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
)


class LinkAccountMeta(BaseModel):
    """Subset of an account from Link's onSuccess metadata."""

    mask: str | None = Field(default=None, max_length=8)


@dataclass(frozen=True)
class RepairTarget:
    """The Item a repair-mode page reconnects."""

    item_id: int
    institution: str
    access_token: SecretStr
    account_selection: bool = False
    on_done: Callable[[], None] | None = None  # e.g. stop the local server


class ExchangeRequest(BaseModel):
    """Body of POST /link/exchange."""

    public_token: str = Field(min_length=10, max_length=200)
    institution_id: str | None = Field(default=None, max_length=64)
    institution_name: str | None = Field(default=None, max_length=200)
    accounts: list[LinkAccountMeta] = Field(default_factory=list, max_length=50)


def _js_string(value: str) -> str:
    """A JSON string literal that is also safe inside an HTML <script> block."""
    return json.dumps(value).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def create_app(
    plaid: PlaidClient,
    session_factory: Callable[[], Session],
    env: PlaidEnv,
    *,
    port: int,
    session_token: str | None = None,
    item_cap: int = 0,
    max_links: int | None = None,
    repair: RepairTarget | None = None,
    products: tuple[str, ...] = DEFAULT_PRODUCTS,
    optional_products: tuple[str, ...] = (),
) -> FastAPI:
    """Build the Link app. ``session_token`` is generated if not given.

    ``item_cap``: Production Item cap enforced before every exchange (0 = none).
    ``max_links``: successful links allowed in this session (Production uses 1,
    so every slot spent is a deliberate ``sync.cli link`` run).
    ``products`` / ``optional_products``: what new Items are linked with
    (``sync.cli link --investments`` for a brokerage like Fidelity).
    """
    token = session_token or pysecrets.token_urlsafe(32)
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.session_token = token
    app.state.links_done = 0
    app.state.repaired = False

    @app.middleware("http")
    async def guard(request: Request, call_next: Callable[[Request], object]) -> Response:
        if request.headers.get("host") not in allowed_hosts:
            return JSONResponse({"detail": "bad host"}, status_code=400)
        response: Response = await call_next(request)  # type: ignore[misc]
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        return response

    def require_session(x_link_session: str = Header(default="")) -> None:
        if not pysecrets.compare_digest(x_link_session, token):
            raise HTTPException(status_code=403, detail="forbidden")

    def db() -> Iterator[Session]:
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return (
            TEMPLATE.read_text()
            .replace("{{SESSION}}", html.escape(token))
            .replace("{{ENV}}", html.escape(env.value))
            .replace("{{PLAID_JS}}", PLAID_LINK_JS)
            .replace("{{MODE}}", "repair" if repair else "link")
            .replace("{{INSTITUTION_JSON}}", _js_string(repair.institution if repair else ""))
        )

    @app.post("/link/token", dependencies=[Depends(require_session)])
    def link_token() -> dict[str, str]:
        try:
            if repair is not None:
                token_ = plaid.create_update_link_token(
                    OWNER_USER_ID,
                    repair.access_token,
                    account_selection=repair.account_selection,
                )
            else:
                token_ = plaid.create_link_token(
                    OWNER_USER_ID, products, optional_products=optional_products
                )
        except PlaidError as exc:
            raise HTTPException(status_code=502, detail=exc.error_code) from None
        return {"link_token": token_}

    @app.post("/link/repaired", dependencies=[Depends(require_session)])
    def repaired() -> dict[str, object]:
        if repair is None:
            raise HTTPException(status_code=404, detail="not a repair session")
        app.state.repaired = True
        if repair.on_done is not None:
            repair.on_done()
        return {"item_id": repair.item_id, "institution": repair.institution}

    @app.post("/link/exchange", dependencies=[Depends(require_session)])
    def exchange(body: ExchangeRequest, session: Session = Depends(db)) -> dict[str, object]:  # noqa: B008
        if repair is not None:
            raise HTTPException(
                status_code=409, detail="Repair sessions never link a new institution."
            )
        if max_links is not None and app.state.links_done >= max_links:
            raise HTTPException(
                status_code=409,
                detail="This session already linked an institution. "
                "Run `sync.cli link` again to link another.",
            )
        meta = LinkMetadata(
            institution_id=body.institution_id,
            institution_name=body.institution_name,
            account_masks=frozenset(a.mask for a in body.accounts if a.mask),
        )
        try:
            linked = register_linked_item(
                session,
                plaid,
                env,
                body.public_token,
                meta,
                products + optional_products,
                item_cap=item_cap,
            )
        except (DuplicateItemError, MixedEnvironmentError, ItemCapError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        except PlaidError as exc:
            raise HTTPException(status_code=502, detail=exc.error_code) from None
        app.state.links_done += 1
        return {
            "item_id": linked.item_id,
            "institution": linked.institution_name,
            "accounts": linked.account_count,
            "more_allowed": max_links is None or app.state.links_done < max_links,
        }

    @app.get("/items", dependencies=[Depends(require_session)])
    def items(session: Session = Depends(db)) -> list[dict[str, object]]:  # noqa: B008
        rows = session.execute(
            select(Item.id, Institution.name, Item.status, func.count(Account.id))
            .join(Institution, Institution.id == Item.institution_id)
            .outerjoin(Account, Account.item_id == Item.id)
            .group_by(Item.id, Institution.name, Item.status)
            .order_by(Item.id)
        ).all()
        return [{"item_id": i, "institution": n, "status": s, "accounts": c} for i, n, s, c in rows]

    return app
