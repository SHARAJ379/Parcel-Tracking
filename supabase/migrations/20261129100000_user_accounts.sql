-- User accounts: one profile per signed-up user, and an owner on import log rows.
-- Run once in the Supabase SQL Editor after the 20261128 migration.
-- It only creates one table, adds one nullable column and creates indexes. It
-- does not change, delete or reseed any existing row.

-- 1. One profile per Supabase Auth user. forward_tag is the random "+tag" of the
-- user's personal forwarding address (abc123+<tag>@cloudmailin.net). email is the
-- address the user signed up with; forwarded mail must come from it.
CREATE TABLE IF NOT EXISTS public.profiles (
    user_id uuid PRIMARY KEY REFERENCES auth.users (id) ON DELETE CASCADE,
    email text NOT NULL CHECK (length(email) BETWEEN 3 AND 254),
    forward_tag text NOT NULL UNIQUE CHECK (forward_tag ~ '^[a-f0-9]{16}$'),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS profiles_email_unique
    ON public.profiles (lower(email));

-- Only the server (service role) reads or writes profiles. The browser never
-- talks to the database directly.
ALTER TABLE public.profiles ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.profiles FROM anon, authenticated;
GRANT ALL ON TABLE public.profiles TO service_role;

-- 2. Which user an import log row belongs to. NULL means the admin / no user,
-- which is what every existing row is, so nothing existing is touched.
ALTER TABLE public.email_imports
    ADD COLUMN IF NOT EXISTS owner_id uuid;

CREATE INDEX IF NOT EXISTS email_imports_owner_received_idx
    ON public.email_imports (owner_id, received_at DESC)
    WHERE owner_id IS NOT NULL;
