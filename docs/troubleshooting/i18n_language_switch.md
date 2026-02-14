# Django i18n Language Switching Crash (Hop-by-hop Header)

## Root Cause
- The language switch view added a hop-by-hop header `Connection: keep-alive` to the redirect response.
- WSGI (wsgiref) forbids hop-by-hop headers and raises `AssertionError: Hop-by-hop header, 'Connection: keep-alive', not allowed`, causing a 500 error page.

## Fix
- Removed `response['Connection'] = 'keep-alive'` from the i18n switch view.
- Added defensive error handling with user-friendly messages and logging under `cabinet.i18n`.
- Ensured templates have `{% load i18n %}` and i18n context processor enabled.
- Compiled `.po` files with correct headers.

## Verification
- Unit tests confirm `/i18n/switch/<code>/` returns `302` for all configured languages and no "Broken pipe" logs.
- Accept-Language header and session language both render translated UI immediately.

## Notes
- Hop-by-hop headers (Connection, Keep-Alive, Transfer-Encoding, etc.) must not be set in application responses; they are handled by the server/proxy stack.
- If future middleware or proxies introduce such headers, remove them at application level or configure them upstream.
