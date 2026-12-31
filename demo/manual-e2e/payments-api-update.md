# Acme Payments API — Release Addendum (v2026-02)

Used in manual acceptance Test 11 (Stale Invalidation) to simulate an upstream specification update after an integration plan was approved.

## Rate Limiting & Retry Constraints
- Maximum burst rate limit: `60 requests per minute` per workspace API key.
- Clients must retry HTTP `429` and `503` responses with exponential backoff obeying the `Retry-After` response header.
- Endpoint addition planned: `POST /v1/disputes/{id}/evidence` requires `BearerAuth`.
