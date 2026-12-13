# Bunivera Estimation Workspace

# Bunivera Estimation Workspace

The static app is served by Docker Compose on port `38502`; the local estimation API listens on port `8001`. The private customer workspace is `/knowledge.html`.

The workspace accepts a personal access key once to create a 12-hour tenant-bound browser session. The API stores only a hash of the random session token; the browser receives it in an HttpOnly, SameSite=Strict cookie and keeps the per-session CSRF token in tab-scoped storage. Mutating requests send the CSRF token. Existing API-key clients remain supported. Do not put customer access keys in URLs or local storage.

On loopback, the workspace chooses the API host matching the page host so the session cookie stays same-site. For customer deployments, serve the workspace and API over HTTPS, set explicit `CUSTOMER_UI_ORIGINS`, and keep `CUSTOMER_MODE` enabled only after the documented legacy-route and tenancy gates pass. The login key is still provisioned and shared out of band; password login, account recovery, and SSO are not implemented.
