-- Allow "upload" as the source of an import log row (screenshot / PDF imports).
-- Run once in the Supabase SQL Editor. Safe to run again.
ALTER TABLE public.email_imports
    DROP CONSTRAINT IF EXISTS email_imports_source_check;
ALTER TABLE public.email_imports
    ADD CONSTRAINT email_imports_source_check
    CHECK (source IN ('email', 'admin_paste', 'upload'));
