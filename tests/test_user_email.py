"""Tests for per-user forwarding addresses and the My account page.

An address looks like <base>+<tag>@<domain>. The tag picks the user; the
sender must also be that user's registered email, with SPF passing. The fake
database and Gemini come from test_email_import.py.
"""

import json

import pytest
from fastapi import HTTPException

import accounts
import app as app_module
import email_import
from test_email_import import (  # noqa: F401 - fixtures are used by name
    AUTH,
    OWNER_ID,
    cloudmailin_payload,
    email_client,
    env,
    gemini_reply,
    post_email,
    shipment,
)
from test_app import FakeDatabase  # noqa: F401

BASE = "abc123@cloudmailin.example"
ALICE = accounts.AccountUser(id="40000000-0000-4000-8000-000000000001", email="alice@example.com")
BOB = accounts.AccountUser(id="30000000-0000-4000-8000-000000000001", email="bob@example.com")
ALICE_TAG = "aaaa1111bbbb2222"
BOB_TAG = "cccc3333dddd4444"
ALICE_ADDRESS = f"abc123+{ALICE_TAG}@cloudmailin.example"
BOB_ADDRESS = f"abc123+{BOB_TAG}@cloudmailin.example"
SHIPPED = "Your shipment with Waybill No. 81234567890 is out for delivery to MYSURU. Blue Dart"
SECRET = "test-session-secret-0123456789"


@pytest.fixture
def ctx(email_client, monkeypatch):
    monkeypatch.setenv("CLOUDMAILIN_ADDRESS", BASE)
    email_client.db.tables["profiles"] = [
        {"user_id": ALICE.id, "email": ALICE.email, "forward_tag": ALICE_TAG},
        {"user_id": BOB.id, "email": BOB.email, "forward_tag": BOB_TAG},
    ]
    return email_client


def payload_to(address, sender=ALICE.email, **kwargs):
    """A CloudMailin payload whose envelope.to is `address`."""
    payload = cloudmailin_payload(plain=SHIPPED, sender=sender, **kwargs)
    payload["envelope"]["to"] = address
    return payload


def reply_with_shipment(ctx):
    ctx.gemini.replies.append(
        gemini_reply(
            shipment(
                courier="Blue Dart",
                tracking_number="81234567890",
                status="out_for_delivery",
                destination_city="MYSURU",
            )
        )
    )


def import_rows(ctx):
    return ctx.db.tables["email_imports"]


# ---------- Where the tag is read from ----------


def test_tag_in_envelope_to_imports_the_parcel_for_that_user(ctx) -> None:
    reply_with_shipment(ctx)

    response = post_email(ctx, payload_to(ALICE_ADDRESS))

    assert response.status_code == 200
    assert response.json()["data"]["result"] == "imported"
    assert ctx.db.parcel("81234567890")["owner_id"] == ALICE.id
    assert import_rows(ctx)[-1]["owner_id"] == ALICE.id


def test_tag_falls_back_to_envelope_recipients(ctx) -> None:
    reply_with_shipment(ctx)
    payload = payload_to(BASE)  # envelope.to has no tag
    payload["envelope"]["recipients"] = ["someone@elsewhere.example", ALICE_ADDRESS]

    response = post_email(ctx, payload)

    assert response.status_code == 200
    assert ctx.db.parcel("81234567890")["owner_id"] == ALICE.id


@pytest.mark.parametrize(
    "header_to",
    [f"Parcels <{ALICE_ADDRESS}>", [f"Parcels <{ALICE_ADDRESS}>"], f"x@y.example, {ALICE_ADDRESS.upper()}"],
)
def test_tag_falls_back_to_the_to_header(ctx, header_to) -> None:
    reply_with_shipment(ctx)
    payload = payload_to(BASE)
    payload["envelope"].pop("recipients", None)
    payload["headers"]["to"] = header_to

    response = post_email(ctx, payload)

    assert response.status_code == 200
    assert ctx.db.parcel("81234567890")["owner_id"] == ALICE.id


def test_the_envelope_wins_over_a_forged_to_header(ctx) -> None:
    reply_with_shipment(ctx)
    payload = payload_to(ALICE_ADDRESS)
    payload["headers"]["to"] = BOB_ADDRESS

    assert post_email(ctx, payload).status_code == 200
    assert ctx.db.parcel("81234567890")["owner_id"] == ALICE.id


def test_recipient_tag_ignores_other_domains_and_bases() -> None:
    base = ("abc123", "cloudmailin.example")

    def tag(address):
        email = email_import.InboundEmail.model_validate(
            {"envelope": {"from": "a@b.example", "to": address}}
        )
        return email_import.recipient_tag(email, base)

    assert tag(ALICE_ADDRESS) == ALICE_TAG
    assert tag("ABC123+AaAa1111BbBb2222@CloudMailin.Example") == ALICE_TAG
    assert tag(BASE) is None
    assert tag("other+tag@cloudmailin.example") is None
    assert tag("abc123+tag@evil.example") is None
    assert tag(None) is None


# ---------- Rejections ----------


def test_unknown_tag_is_rejected_without_calling_gemini(ctx) -> None:
    response = post_email(ctx, payload_to("abc123+0000000000000000@cloudmailin.example"))

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "unknown_recipient"
    assert ctx.gemini.calls == []
    assert ctx.db.tables["parcels"] == []
    assert import_rows(ctx)[-1]["reason"] == "unknown_recipient"


def test_sender_must_be_the_registered_email_of_the_tag_owner(ctx) -> None:
    # Bob writes to Alice's address, even though Bob is a registered user.
    response = post_email(ctx, payload_to(ALICE_ADDRESS, sender=BOB.email))

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "sender_not_allowed"
    assert ctx.gemini.calls == [] and ctx.db.tables["parcels"] == []
    # The refusal shows up in Alice's own log, with the sender's domain only.
    assert import_rows(ctx)[-1]["owner_id"] == ALICE.id
    assert "bob@" not in json.dumps(import_rows(ctx))


def test_spf_must_pass_for_a_user_address_even_if_the_global_switch_is_off(ctx, monkeypatch) -> None:
    monkeypatch.setenv("INBOUND_REQUIRE_SPF", "false")

    response = post_email(ctx, payload_to(ALICE_ADDRESS, spf="fail"))

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "spf_not_passed"
    assert ctx.gemini.calls == []


def test_sender_match_ignores_case_and_display_name(ctx) -> None:
    reply_with_shipment(ctx)

    response = post_email(ctx, payload_to(ALICE_ADDRESS, sender="Alice A <ALICE@Example.com>"))

    assert response.status_code == 200


def test_secret_is_still_required_for_user_addresses(ctx) -> None:
    assert post_email(ctx, payload_to(ALICE_ADDRESS), headers={}).status_code == 401


def test_untagged_address_keeps_the_admin_rules_for_unregistered_senders(ctx) -> None:
    # Neither registered nor on the admin allowlist: refused.
    refused = post_email(ctx, payload_to(BASE, sender="stranger@example.com"))
    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "sender_not_allowed"

    # On the allowlist and not a registered user: admin behaviour, admin owner.
    ctx.gemini.replies.append(gemini_reply(shipment(tracking_number="81234567890", status="in_transit")))
    allowed = post_email(ctx, payload_to(BASE, sender="test.customer@example.com"))
    assert allowed.status_code == 200
    assert ctx.db.parcel("81234567890")["owner_id"] == OWNER_ID


# ---------- One shared address for everyone ----------


def test_shared_address_imports_into_the_senders_own_account(ctx) -> None:
    reply_with_shipment(ctx)

    response = post_email(ctx, payload_to(BASE, sender=ALICE.email))

    assert response.status_code == 200
    assert response.json()["data"]["result"] == "imported"
    assert ctx.db.parcel("81234567890")["owner_id"] == ALICE.id
    assert import_rows(ctx)[-1]["owner_id"] == ALICE.id


def test_shared_address_sends_each_user_to_their_own_account(ctx) -> None:
    reply_with_shipment(ctx)
    post_email(ctx, payload_to(BASE, sender=ALICE.email))
    ctx.gemini.replies.append(
        gemini_reply(shipment(courier="Amazon", order_id="402-1234567-7654321", status="created"))
    )

    bobs_mail = payload_to(BASE, sender=BOB.email)
    bobs_mail["plain"] = "Thanks for your order. Amazon order 402-1234567-7654321 is confirmed."
    post_email(ctx, bobs_mail)

    assert ctx.db.parcel("81234567890")["owner_id"] == ALICE.id
    bobs = [p for p in ctx.db.tables["parcels"] if p["owner_id"] == BOB.id]
    assert len(bobs) == 1 and bobs[0].get("order_id") == "402-1234567-7654321"


def test_shared_address_matches_sender_ignoring_case_and_display_name(ctx) -> None:
    reply_with_shipment(ctx)
    sender = f"Alice <{ALICE.email.upper()}>"

    response = post_email(ctx, payload_to(BASE, sender=sender))

    assert response.status_code == 200
    assert ctx.db.parcel("81234567890")["owner_id"] == ALICE.id


def test_shared_address_requires_spf_for_registered_senders(ctx, monkeypatch) -> None:
    monkeypatch.setenv("INBOUND_REQUIRE_SPF", "false")

    response = post_email(ctx, payload_to(BASE, sender=ALICE.email, spf="fail"))

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "spf_not_passed"
    assert ctx.gemini.replies == []  # rejected before Gemini was called


def test_registered_user_on_the_admin_allowlist_still_goes_to_their_own_account(ctx, monkeypatch) -> None:
    monkeypatch.setenv("ALLOWED_EMAIL_SENDERS", ALICE.email)
    reply_with_shipment(ctx)

    post_email(ctx, payload_to(BASE, sender=ALICE.email))

    assert ctx.db.parcel("81234567890")["owner_id"] == ALICE.id  # not the admin owner


def test_shared_address_works_even_without_cloudmailin_address_setting(ctx, monkeypatch) -> None:
    monkeypatch.delenv("CLOUDMAILIN_ADDRESS")
    reply_with_shipment(ctx)

    response = post_email(ctx, payload_to(BASE, sender=ALICE.email))

    assert response.status_code == 200
    assert ctx.db.parcel("81234567890")["owner_id"] == ALICE.id


def test_tags_are_ignored_when_the_base_address_is_not_configured(ctx, monkeypatch) -> None:
    monkeypatch.delenv("CLOUDMAILIN_ADDRESS")

    # A stranger using a tag: the tag means nothing, so the admin rule applies.
    response = post_email(ctx, payload_to(ALICE_ADDRESS, sender="stranger@example.com"))

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "sender_not_allowed"  # the admin rule


# ---------- Users stay apart ----------


def test_a_user_cannot_change_another_users_parcel(ctx) -> None:
    ctx.db.add_parcel(
        tracking_id="81234567890", awb_number="81234567890", owner_id=BOB.id,
        status="in_transit", source="email",
    )
    reply_with_shipment(ctx)  # Alice forwards an email naming Bob's tracking number

    response = post_email(ctx, payload_to(ALICE_ADDRESS))

    assert response.status_code == 200
    assert response.json()["data"]["reason"] == "tracking_number_in_use"
    assert ctx.db.parcel("81234567890")["status"] == "in_transit"
    assert ctx.db.parcel("81234567890")["owner_id"] == BOB.id
    assert len([p for p in ctx.db.tables["parcels"] if p["tracking_id"] == "81234567890"]) == 1


def test_each_user_has_a_separate_import_limit(ctx, monkeypatch) -> None:
    monkeypatch.setattr(app_module, "consume_email_import_limit", lambda db: None)
    ctx.db.rate_limit_allowed = False  # only the per-user counter is checked now

    tagged = post_email(ctx, payload_to(ALICE_ADDRESS))

    assert tagged.status_code == 429
    assert ctx.gemini.calls == []
    with pytest.raises(HTTPException):
        app_module.consume_user_import_limit(ctx.db, ALICE.id)


# ---------- Profiles ----------


def test_profile_is_created_once_with_a_random_tag(ctx) -> None:
    carol = accounts.AccountUser(id="60000000-0000-4000-8000-000000000001", email="carol@example.com")

    first = accounts.get_or_create_profile(ctx.db, carol.id, carol.email)
    second = accounts.get_or_create_profile(ctx.db, carol.id, carol.email)

    assert first == second
    assert len(first["forward_tag"]) == 16 and int(first["forward_tag"], 16) >= 0
    assert first["forward_tag"] not in (ALICE_TAG, BOB_TAG)
    assert len([p for p in ctx.db.tables["profiles"] if p["user_id"] == carol.id]) == 1
    assert accounts.new_forward_tag() != accounts.new_forward_tag()


def test_profile_lookup_returns_none_when_the_table_is_unusable(ctx, monkeypatch) -> None:
    def broken(name):
        raise RuntimeError("relation profiles does not exist")

    monkeypatch.setattr(ctx.db, "table", broken)

    assert accounts.get_or_create_profile(ctx.db, ALICE.id, ALICE.email) is None


# ---------- My account page ----------


def sign_in(ctx, user):
    ctx.client.cookies.clear()
    ctx.client.cookies.set(accounts.USER_COOKIE, accounts.encode_user_session(user, SECRET))


def test_account_page_needs_sign_in(ctx) -> None:
    response = ctx.client.get("/account", follow_redirects=False)

    assert response.status_code == 303 and response.headers["location"] == "/login"


def test_account_page_shows_only_the_users_own_address_and_log(ctx) -> None:
    reply_with_shipment(ctx)
    post_email(ctx, payload_to(ALICE_ADDRESS))
    ctx.db.tables["email_imports"].append(
        {"id": "x", "received_at": "2026-11-29T10:00:00+00:00", "source": "email", "result": "imported",
         "reason": "BOBS-ONLY-REASON", "sender_domain": "bob.example", "tracking_ids": ["BOBS-PARCEL-9"],
         "owner_id": BOB.id}
    )

    sign_in(ctx, ALICE)
    page = ctx.client.get("/account")

    assert page.status_code == 200
    assert ALICE_ADDRESS in page.text and BOB_TAG not in page.text
    assert "81234567890" in page.text
    assert "BOBS-ONLY-REASON" not in page.text and "BOBS-PARCEL-9" not in page.text
    assert 'href="/account"' in page.text


def test_account_page_creates_the_profile_on_first_visit(ctx) -> None:
    carol = accounts.AccountUser(id="60000000-0000-4000-8000-000000000001", email="carol@example.com")
    sign_in(ctx, carol)

    page = ctx.client.get("/account")

    created = next(p for p in ctx.db.tables["profiles"] if p["user_id"] == carol.id)
    assert f"abc123+{created['forward_tag']}@cloudmailin.example" in page.text
    assert carol.email in page.text


def test_account_page_still_loads_without_the_migration(ctx, monkeypatch) -> None:
    sign_in(ctx, ALICE)
    real_table = ctx.db.table

    def table(name):
        if name in ("profiles", "email_imports"):
            raise RuntimeError("relation does not exist")
        return real_table(name)

    monkeypatch.setattr(ctx.db, "table", table)

    page = ctx.client.get("/account")

    assert page.status_code == 200
    assert "not available right now" in page.text


# ---------- Logs that explain how an email was routed ----------


def test_logs_say_whether_the_address_was_personal(ctx, caplog) -> None:
    reply_with_shipment(ctx)
    with caplog.at_level("INFO", logger="app"):
        post_email(ctx, payload_to(ALICE_ADDRESS))
    assert "addressed to a personal address" in caplog.text
    assert ALICE_TAG not in caplog.text  # the tag itself is never logged


def test_logs_warn_when_the_base_address_is_missing(ctx, monkeypatch, caplog) -> None:
    monkeypatch.delenv("CLOUDMAILIN_ADDRESS")
    with caplog.at_level("INFO", logger="app"):
        post_email(ctx, payload_to(ALICE_ADDRESS, sender="stranger@example.com"))
    assert "CLOUDMAILIN_ADDRESS is missing or empty" in caplog.text
    assert "addressed to a shared address" in caplog.text


# ---------- The CLOUDMAILIN_ADDRESS setting is forgiving ----------


@pytest.mark.parametrize(
    "configured",
    [
        "abc123@cloudmailin.net",
        "ABC123@CloudMailin.net",
        "abc123+test@cloudmailin.net",  # a tagged address copied by mistake
        '"abc123@cloudmailin.net"',  # quotes pasted into Vercel
        "  abc123@cloudmailin.net  ",
        "abc123",  # local part only
    ],
)
def test_base_address_accepts_common_ways_of_writing_it(monkeypatch, configured) -> None:
    monkeypatch.setenv("CLOUDMAILIN_ADDRESS", configured)

    assert email_import.plus_base_address() == ("abc123", "cloudmailin.net")


@pytest.mark.parametrize("configured", ["", "   ", '""', "@cloudmailin.net"])
def test_base_address_is_off_only_when_empty(monkeypatch, configured) -> None:
    monkeypatch.setenv("CLOUDMAILIN_ADDRESS", configured)

    assert email_import.plus_base_address() is None


def test_missing_profiles_table_returns_a_retryable_503(ctx, monkeypatch) -> None:
    def broken(tag):
        raise RuntimeError("relation profiles does not exist")

    monkeypatch.setattr(accounts, "find_profile_by_tag", lambda db, tag: broken(tag))

    response = post_email(ctx, payload_to(ALICE_ADDRESS))

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "profiles_unavailable"
    assert ctx.gemini.calls == []


# ---------- The forwarding box (home page, My parcels, My account) ----------


@pytest.mark.parametrize("path", ["/", "/parcels", "/account"])
def test_signed_in_pages_show_the_shared_address_and_the_users_email(ctx, path) -> None:
    sign_in(ctx, ALICE)

    page = ctx.client.get(path).text

    assert "abc123@cloudmailin.example" in page  # the plain shared address
    assert ALICE.email in page
    if path != "/account":  # the account page words it differently
        assert "Forward your Amazon, Flipkart or Blue Dart emails to this address" in page
        assert f"from {ALICE.email}" in page
    assert BOB.email not in page  # never another user's email


def test_the_forwarding_box_is_hidden_when_signed_out_or_not_configured(ctx, monkeypatch) -> None:
    ctx.client.cookies.clear()
    assert "abc123@cloudmailin.example" not in ctx.client.get("/").text

    sign_in(ctx, ALICE)
    monkeypatch.delenv("CLOUDMAILIN_ADDRESS")
    assert "Forward your order emails" not in ctx.client.get("/").text


def test_signing_in_creates_the_profile_the_shared_address_needs(ctx, monkeypatch) -> None:
    carol = accounts.AccountUser(id="60000000-0000-4000-8000-000000000001", email="carol@example.com")
    monkeypatch.setattr(accounts, "check_password", lambda email, password: carol)
    assert not any(p["user_id"] == carol.id for p in ctx.db.tables["profiles"])

    page = ctx.client.get("/login")
    token = page.text.split('name="form_token" value="')[1].split('"')[0]
    response = ctx.client.post(
        "/login",
        data={"form_token": token, "email": carol.email, "password": "long-enough-1"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert any(p["user_id"] == carol.id and p["email"] == carol.email for p in ctx.db.tables["profiles"])
    # ...so mail from carol to the shared address is now recognised as hers.
    ctx.gemini.replies.append(
        gemini_reply(shipment(tracking_number="81234567890", status="in_transit"))
    )
    imported = post_email(ctx, payload_to(BASE, sender=carol.email))
    assert imported.status_code == 200
    assert ctx.db.parcel("81234567890")["owner_id"] == carol.id
