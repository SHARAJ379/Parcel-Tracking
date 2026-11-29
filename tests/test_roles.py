"""Tests for the three roles: visitor, customer and admin.

- the navigation shows each role only its own links;
- a signed-in customer cannot reach any admin page or action, by URL or by form
  post, and cannot read or change another customer's data.

The server decides every case below; hiding a link is never the protection.
"""

import base64
import json
import re
import uuid

import pytest
from fastapi.testclient import TestClient

import accounts
import app as app_module
from app import app, get_gemini_client, get_supabase_client
from test_app import OWNER_ID, FakeDatabase, FakeTable
from test_email_import import (  # noqa: F401 - fixtures are used by name
    MemoryDatabase,
    email_client,
    env,
)

SECRET = "test-session-secret-0123456789"
ALICE = accounts.AccountUser(id="40000000-0000-4000-8000-000000000001", email="alice@example.com")
BOB = accounts.AccountUser(id="30000000-0000-4000-8000-000000000001", email="bob@example.com")
BOB_PARCEL = "PRIVATE-PARCEL-002"


class RecordingTable(FakeTable):
    def execute(self):
        if self.operation != "select":
            self.database.writes.append((self.name, self.operation))
        return super().execute()


class RecordingDatabase(FakeDatabase):
    """Remembers every write, so a test can prove an attack changed nothing."""

    def __init__(self):
        super().__init__()
        self.writes = []
        self.other_owner_parcel.update(tracking_id=BOB_PARCEL, destination="Secret Street 12")

    def table(self, name):
        return RecordingTable(self, name)

    def rpc(self, name, params):
        if name != "consume_rate_limit":
            self.writes.append(("rpc", name))
        return super().rpc(name, params)


@pytest.fixture
def ctx(monkeypatch):
    monkeypatch.setenv("SESSION_SECRET", SECRET)
    monkeypatch.setenv("SAMPLE_OWNER_ID", OWNER_ID)
    monkeypatch.setenv("GEMINI_MODEL", "test-model")
    monkeypatch.setenv("ADMIN_USERNAME", "test-admin")
    monkeypatch.setenv("ADMIN_PASSWORD", "test-admin-password")
    monkeypatch.setenv("INBOUND_EMAIL_SECRET", "x" * 32)
    database = RecordingDatabase()
    app.dependency_overrides[get_supabase_client] = lambda: database
    app.dependency_overrides[get_gemini_client] = lambda: database.gemini
    with TestClient(app, follow_redirects=False) as client:
        yield client, database
    app.dependency_overrides.clear()


def user_cookie(user):
    return accounts.encode_user_session(user, SECRET)


def sign_in(client, user):
    client.cookies.clear()
    client.cookies.set(accounts.USER_COOKIE, user_cookie(user))
    return accounts.decode_user_session(user_cookie(user), SECRET)["csrf"]


def nav_labels(html: str) -> list[str]:
    nav = re.search(r'<nav class="site-nav".*?</nav>', html, re.S).group(0)
    return [t.strip() for t in re.findall(r"<(?:a|button)\b[^>]*>([^<]+)</(?:a|button)>", nav)]


def footer(html: str) -> str:
    return re.search(r'<footer class="site-footer">.*?</footer>', html, re.S).group(0)


# ---------- Navigation ----------


@pytest.mark.parametrize("path", ["/", "/privacy", "/docs-guide", "/login", "/signup"])
def test_visitors_see_assistant_sign_in_and_api_guide_only(ctx, path) -> None:
    client, _ = ctx

    page = client.get(path)

    assert nav_labels(page.text) == ["Assistant", "Sign in", "API guide"]
    assert 'href="/docs-guide">API guide' in footer(page.text)


@pytest.mark.parametrize("path", ["/", "/parcels", "/account", "/privacy", "/docs-guide"])
def test_customers_see_assistant_parcels_account_and_sign_out_only(ctx, path) -> None:
    client, _ = ctx
    sign_in(client, ALICE)

    page = client.get(path)

    assert page.status_code == 200
    assert nav_labels(page.text) == ["Assistant", "Parcels", "Account", "Sign out"]
    assert "/admin" not in re.search(r'<nav class="site-nav".*?</nav>', page.text, re.S).group(0)
    assert 'href="/docs-guide">API guide' in footer(page.text)  # still in the footer


def test_customer_nav_has_no_admin_link_on_error_pages_either(ctx) -> None:
    client, _ = ctx
    sign_in(client, ALICE)

    missing = client.get("/no-such-page", headers={"accept": "text/html"})

    assert missing.status_code == 404
    assert "Admin" not in nav_labels(missing.text)


def test_only_a_signed_in_admin_sees_the_admin_link(ctx) -> None:
    client, _ = ctx
    client.cookies.set(app_module.ADMIN_SESSION_COOKIE, app_module.encode_admin_session("csrf"))

    page = client.get("/admin")

    assert page.status_code == 200
    assert "Admin" in nav_labels(page.text)
    assert "Admin" in nav_labels(client.get("/").text)
    # A forged admin cookie does not make the link appear.
    client.cookies.clear()
    client.cookies.set(app_module.ADMIN_SESSION_COOKIE, "forged.cookie")
    assert "Admin" not in nav_labels(client.get("/").text)


# ---------- A customer cannot reach admin ----------

CUSTOMER_FORMS = {
    ("GET", "/admin"): {},
    ("POST", "/admin/parcels"): {"tracking_id": "HACK-001", "destination": "Nowhere", "eta": ""},
    ("POST", "/admin/parcels/{tracking_id}/status"): {"status": "delivered", "location": "X"},
    ("POST", "/admin/email-imports"): {"email_text": "Waybill No. 81234567890 delivered"},
    ("POST", "/admin/api-keys"): {"name": "evil", "scopes": "read,write"},
    ("POST", "/admin/api-keys/{key_id}/revoke"): {},
    ("POST", "/admin/logout"): {},
}
PUBLIC_ADMIN_ROUTES = {("GET", "/admin/login"), ("POST", "/admin/login")}


def test_the_admin_route_list_is_fully_covered_by_these_tests() -> None:
    """A new /admin route fails here until it is added to CUSTOMER_FORMS."""
    found = {
        (method, route.path)
        for route in app.routes
        if getattr(route, "path", "").startswith("/admin")
        for method in getattr(route, "methods", set())
        if method not in {"HEAD", "OPTIONS"}
    }

    assert found - PUBLIC_ADMIN_ROUTES == set(CUSTOMER_FORMS)


def attempts(csrf: str):
    for (method, path), fields in CUSTOMER_FORMS.items():
        url = path.format(tracking_id="DEMO-PARCEL-001", key_id=str(uuid.uuid4()))
        yield method, url, {"csrf_token": csrf, **fields} if method == "POST" else None


def other_identities(client):
    """Ways someone without the admin password might try to look like the admin."""
    csrf_of_customer = sign_in(client, ALICE)
    yield "customer session", csrf_of_customer
    # The customer cookie copied into the admin cookie's name.
    client.cookies.set(app_module.ADMIN_SESSION_COOKIE, user_cookie(ALICE))
    yield "customer cookie as admin cookie", csrf_of_customer
    # A well-formed admin cookie signed with the wrong secret.
    client.cookies.clear()
    client.cookies.set(
        app_module.ADMIN_SESSION_COOKIE,
        accounts._sign({"authenticated": True, "csrf": "c", "exp": 4_000_000_000}, "not-the-secret"),
    )
    yield "admin cookie with a wrong signature", "c"
    client.cookies.clear()
    yield "signed out", "anything"


def test_customers_and_forgers_are_turned_away_from_every_admin_route(ctx) -> None:
    client, db = ctx

    for identity, csrf in other_identities(client):
        for method, url, data in attempts(csrf):
            response = client.get(url) if method == "GET" else client.post(url, data=data)
            where = f"{identity}: {method} {url}"
            assert response.status_code == 303, where
            assert response.headers["location"] == "/admin/login", where
            assert "Create a parcel" not in response.text, where
    assert db.writes == []  # nothing was created, changed or revoked
    assert db.gemini.models.calls == []  # and no email import reached Gemini


def test_customer_password_does_not_open_the_admin_login(ctx, monkeypatch) -> None:
    client, _ = ctx
    sign_in(client, ALICE)

    page = client.get("/admin/login")  # reachable, but it does not sign anyone in
    wrong = client.post(
        "/admin/login", data={"username": ALICE.email, "password": "alice-password"}
    )

    assert page.status_code == 200 and "Admin sign in" in page.text
    assert wrong.status_code == 401
    assert app_module.ADMIN_SESSION_COOKIE not in wrong.headers.get("set-cookie", "")
    assert client.get("/admin").status_code == 303


def test_the_admin_password_still_opens_admin(ctx) -> None:
    client, _ = ctx

    login = client.post(
        "/admin/login", data={"username": "test-admin", "password": "test-admin-password"}
    )

    assert login.status_code == 303 and login.headers["location"] == "/admin"
    assert client.get("/admin").status_code == 200


# ---------- A customer cannot reach another customer's data ----------


def test_parcels_page_ignores_attempts_to_name_another_user(ctx) -> None:
    client, db = ctx
    sign_in(client, ALICE)

    page = client.get(f"/parcels?owner_id={BOB.id}&user_id={BOB.id}&uid={BOB.id}")

    assert page.status_code == 200
    assert BOB_PARCEL not in page.text and "Secret Street 12" not in page.text
    assert db.last_parcel_filters["owner_id"] == ALICE.id


def test_a_cookie_edited_to_another_user_is_not_accepted(ctx) -> None:
    client, _ = ctx
    value = user_cookie(ALICE)
    body, signature = value.rsplit(".", 1)
    payload = json.loads(base64.urlsafe_b64decode(body))
    payload["uid"] = BOB.id  # change the user, keep the old signature
    edited = base64.urlsafe_b64encode(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
    ).decode()
    forged_with_wrong_key = accounts.encode_user_session(BOB, "attacker-secret")

    for cookie in (f"{edited}.{signature}", forged_with_wrong_key):
        client.cookies.clear()
        client.cookies.set(accounts.USER_COOKIE, cookie)
        response = client.get("/parcels")
        assert response.status_code == 303 and response.headers["location"] == "/login"


def test_chat_and_lookup_cannot_reach_another_users_parcel(ctx) -> None:
    client, db = ctx
    sign_in(client, ALICE)

    by_message = client.post("/ui/assistant", json={"question": f"Status of {BOB_PARCEL}?"})
    by_field = client.post(
        "/ui/assistant", json={"question": "Status?", "tracking_id": BOB_PARCEL}
    )
    owner_override = client.post(
        "/ui/assistant", json={"question": "Status?", "owner_id": BOB.id}
    )
    page = client.get(f"/?tracking_id={BOB_PARCEL}")

    assert by_message.status_code == by_field.status_code == 404
    assert owner_override.status_code == 400  # unknown fields are refused
    assert db.gemini.models.calls == []
    assert "Only the status is public" in page.text
    assert "Secret Street 12" not in page.text and "Parcel is moving" not in page.text


def test_another_customers_csrf_token_cannot_sign_you_out(ctx) -> None:
    client, _ = ctx
    bobs_csrf = accounts.decode_user_session(user_cookie(BOB), SECRET)["csrf"]
    sign_in(client, ALICE)

    response = client.post("/logout", data={"csrf_token": bobs_csrf})

    assert response.status_code == 400
    assert client.get("/parcels").status_code == 200  # still signed in


def test_a_customer_session_is_not_an_api_key(ctx) -> None:
    client, db = ctx
    sign_in(client, ALICE)
    secret_header = {"Authorization": "Bearer wrong"}

    responses = [
        client.get("/api/v1/parcels/DEMO-PARCEL-001"),
        client.post("/api/v1/assistant", json={"question": "Where is DEMO-PARCEL-001?"}),
        client.post("/api/v1/parcels", json={"tracking_id": "HACK-001", "destination": "X"}),
        client.patch("/api/v1/parcels/DEMO-PARCEL-001/status", json={"status": "delivered"}),
        client.get("/api/v1/webhooks"),
    ]

    assert [r.status_code for r in responses] == [401] * 5
    assert {r.json()["error"]["code"] for r in responses} == {"missing_api_key"}
    inbound = client.post("/api/v1/inbound-email", headers=secret_header, json={})
    assert inbound.status_code == 401
    assert db.writes == []


def test_account_page_shows_only_the_signed_in_users_data(email_client, monkeypatch) -> None:
    """Uses the in-memory database, which stores profiles and the import log."""
    monkeypatch.setenv("CLOUDMAILIN_ADDRESS", "abc123@cloudmailin.example")
    monkeypatch.setenv("SESSION_SECRET", SECRET)
    db = email_client.db
    db.tables["profiles"] = [
        {"user_id": ALICE.id, "email": ALICE.email, "forward_tag": "aaaa1111bbbb2222"},
        {"user_id": BOB.id, "email": BOB.email, "forward_tag": "cccc3333dddd4444"},
    ]
    db.tables["email_imports"] = [
        {"id": "1", "received_at": "2026-11-29T10:00:00+00:00", "source": "email", "result": "imported",
         "reason": "ALICES-ROW", "sender_domain": "example.com", "tracking_ids": [], "owner_id": ALICE.id},
        {"id": "2", "received_at": "2026-11-29T10:01:00+00:00", "source": "email", "result": "imported",
         "reason": "BOBS-ROW", "sender_domain": "example.com", "tracking_ids": [], "owner_id": BOB.id},
    ]
    email_client.client.cookies.set(accounts.USER_COOKIE, user_cookie(ALICE))

    page = email_client.client.get(f"/account?owner_id={BOB.id}&user_id={BOB.id}")

    assert "aaaa1111bbbb2222" in page.text and "cccc3333dddd4444" not in page.text
    assert "ALICES-ROW" in page.text and "BOBS-ROW" not in page.text
