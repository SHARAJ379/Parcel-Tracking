# Parcels from a screenshot or PDF

On **My parcels**, a signed-in user can upload an order or shipping page as a
PNG, JPEG or PDF. The parcel is added to that user's account only.

## How it works

1. `POST /parcels/upload` (session cookie + `csrf_token`, multipart `file`).
2. `upload_import.check_upload` checks the file: not empty, at most 4 MB (the
   Vercel request limit is 4.5 MB) and the **real type from the first bytes**
   (`\x89PNG`, `\xff\xd8\xff`, `%PDF-`). The file name and the browser's
   Content-Type are ignored.
3. Rate limits: the shared import limit plus 3 uploads per user per minute
   (each upload makes two Gemini calls). A refused upload does not call Gemini.
4. Gemini reads the file and returns its text (`Part.from_bytes`). The prompt
   says the file is data, to ignore instructions in it and to skip personal data.
5. That text goes through the same code as a forwarded email in
   `email_import.py`: redaction, structured extraction, validation, grounding
   (every tracking ID, order ID, city and item must appear in the text read
   from the file) and the duplicate and ownership rules. Only that code writes
   to the database, always with the signed-in user's ID as owner.
6. The result is logged in `email_imports` with source `upload` and no content.

The file is held in memory for one request. It is not stored, logged or kept.

## Limits to know

- Grounding compares values with the text Gemini read, so it protects against
  invented values in the second step but not against a misread in the first.
- The image itself reaches Gemini before redaction (redaction works on text),
  which is why the prompt asks Gemini to leave personal data out. The privacy
  page says so.
- A PDF is limited by size only, not page count.
- Free-tier quotas depend on the model in `GEMINI_MODEL`; a 429 shows
  "busy or over its quota".

## Setup

Run `supabase/migrations/20261130100000_upload_import_source.sql` once in the
Supabase SQL Editor. Without it the import still works, but the log row is
refused by the database (the error is logged, the user sees no problem).

## Notices on the page

`upload_imported`, `upload_updated`, `upload_unchanged`, `upload_no_shipment`,
`upload_failed`, `upload_empty`, `upload_too_large`, `upload_bad_type`,
`upload_rate_limited`, `upload_retry`.
