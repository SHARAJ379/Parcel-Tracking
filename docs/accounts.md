# User accounts and privacy

Each person can sign up, see only their own parcels, ask the chatbot about
them, and forward emails to a personal address. The code is in
[`accounts.py`](../accounts.py) and the account routes in `app.py`.

## How sign-in works

```
browser ──email + password──► /login ──► Supabase Auth checks the password
                                              │
   signed httpOnly cookie  ◄── our app sets it (user id, email, CSRF, 24 h)
```

- **Supabase Auth** stores and checks the password (`auth.users`). The app
  calls it with supabase-py, using a throwaway client for each call.
- **The session is our own signed cookie**, built the same way as the admin
  one: base64 JSON plus an HMAC-SHA256 signature made with `SESSION_SECRET`.
  It is `httpOnly`, `SameSite=Lax` and `Secure` when `COOKIE_SECURE=true`. It
  holds the user's id, email, a CSRF token and an expiry. Supabase tokens are
  never sent to the browser. Signing out deletes the cookie; it does not
  revoke anything at Supabase, so a copied cookie would work until it expires.
- The user's Supabase id (`auth.users.id`) is their `owner_id` on parcels.
- **Admin is separate.** The admin cookie has a different name and no
  `kind: "user"`, so it cannot be used as a user session, and the other way
  round. Tests check both.
- **CSRF.** Sign-in and sign-up forms set a random token in a cookie and put a
  keyed hash of it in the form (nobody has a session yet). Sign-out uses the
  CSRF token inside the session.
- **Rate limits** (per minute, in the existing `rate_limits` table): sign-in 10
  per IP and 5 per email, sign-up 5 per IP, forwarded emails 5 per user.
  Supabase also limits its own endpoints.

Routes: `GET/POST /signup`, `GET/POST /login`, `POST /logout`, `GET /parcels`
(My parcels), `GET /account` (forwarding address and import log).

## Email confirmation (known limitation)

"Confirm email" is **turned off** in Supabase for the demo. Supabase's built-in
mailer on the free plan sends 2 auth emails an hour for the whole project and
only to addresses of the project team, so confirmation mail would not reach
reviewers. Consequences:

- Anyone can create an account with any email address, including one that is
  not theirs, and a stranger could register your address first.
- This does **not** let anyone read your parcels or import mail as you. Parcels
  belong to the account, and a forwarded email is accepted only when it is sent
  from the account's email address **and** the sending server passes SPF.
- There is no password reset, because it also needs email.

For real use, set up custom SMTP in Supabase and turn "Confirm email" on. The
app already handles that setting: sign-up then shows "check your email" and
does not sign the user in until they confirm.

## Who can see which parcel

| Visitor | Full details and chat | Status, ETA and last update only |
|---|---|---|
| Signed out | Demo parcels (`DEMO-PARCEL-*`) | Any parcel, found by tracking ID |
| Signed in | Own parcels, and demo parcels | Any other parcel, found by tracking ID |

- A parcel that is not yours never shows destination, items, courier, order ID,
  AWB or timeline. In the chat it looks exactly like a parcel that does not
  exist.
- The public lookup uses the tracking ID column only, never the order ID or
  AWB. An email-imported parcel whose tracking ID is an `EM-` reference is
  therefore found by that reference, not by its AWB.
- The owner check is made in Python before anything reaches Gemini, so
  prompt injection cannot widen it. `find_parcels` and `load_parcel` require an
  `owner_id`, so a forgotten filter is an error instead of "all parcels".
- A demo parcel is one whose tracking ID starts with `DEMO-PARCEL-` and which is
  owned by the admin owner (`SAMPLE_OWNER_ID`). It is decided in code; no
  database row was changed.
- The API (`/api/v1`) is unchanged: API keys are scoped to their own owner.

## Per-user forwarding address

`GET /account` shows `<base>+<tag>@cloudmailin.net`, where `<base>` is the
CloudMailin address (`CLOUDMAILIN_ADDRESS`) and `<tag>` is 16 random hex
characters stored in `profiles.forward_tag`. CloudMailin's free plan accepts
the `+tag`, and the full recipient arrives in `envelope.to`.

An email is imported for a user only if **all** of these hold:

1. the tag, read from `envelope.to` (then `envelope.recipients`, then the `To`
   header), belongs to a user;
2. the envelope sender equals that user's registered email;
3. SPF is `pass` (always, for user addresses).

Otherwise it is refused with 403 (`unknown_recipient`, `sender_not_allowed` or
`spf_not_passed`). The envelope comes first because it is what the mail server
delivered to; the header is written by the sender and is only a fallback.
The tag is not a password: it only says whose address this is.

Imported parcels belong to that user. A user's email cannot update another
user's parcel: lookups are filtered by owner, and a tracking number that
already belongs to someone else is skipped with `tracking_number_in_use`.

A mail without a tag keeps the earlier rule: sender in `ALLOWED_EMAIL_SENDERS`,
parcels owned by the admin owner. See [inbound-email.md](./inbound-email.md).

Limits: Gmail's automatic forwarding can change the envelope sender, so forward
by hand from the registered address. Parcels imported earlier stay owned by the
admin owner and are not shown in anyone's My parcels.

## Setup

1. Run `supabase/migrations/20261129100000_user_accounts.sql` in the Supabase
   SQL Editor (see [database.md](./database.md)).
2. In Supabase, Authentication, turn "Confirm email" off for the demo.
3. Add `CLOUDMAILIN_ADDRESS` (your CloudMailin address without a `+tag`) to
   `.env.local` and the Vercel project settings, then redeploy.
