# Automatic GitHub Updates

RepoHub can update tracked repositories automatically when GitHub sends webhook events. The API persists the event, refreshes repository/developer metrics, sends a `repository_updated` WebSocket event to connected users, and queues source-code indexing for pushes.

## One-time backend configuration

Set `GITHUB_WEBHOOK_SECRET` in the backend environment to a long random secret. Use the same value in every GitHub webhook configuration. Keep it out of source control. Restart/redeploy the backend after setting it.

The backend must be publicly reachable over HTTPS at:

```text
https://<your-api-host>/api/v1/webhooks/github
```

## Subscribe a repository or organization

In GitHub, open **Settings → Webhooks → Add webhook** (for an organization-wide subscription, use the organization’s webhook settings). Set:

- **Payload URL:** the HTTPS URL above
- **Content type:** `application/json`
- **Secret:** the same value as `GITHUB_WEBHOOK_SECRET`
- **Events:** `Pushes`, `Pull requests`, `Issues`, `Issue comments`, and `Pull request reviews`
- **Active:** enabled

GitHub sends `X-Hub-Signature-256` for validation. RepoHub deduplicates deliveries by `X-GitHub-Delivery`. The endpoint works without a connected browser; WebSocket events refresh dashboards when users are online, and query data reloads when they return.

## Runtime requirements

Run the API and a Celery worker for durable background code indexing. If no worker is available, RepoHub falls back to a local background thread; that fallback is suitable for development but can be interrupted by a process restart. Redis is required for WebSocket fan-out across multiple API instances.

GitHub webhook subscriptions are separate from the existing OAuth authorization. RepoHub’s current OAuth permissions do not manage webhook settings automatically, so a repository or organization administrator must add the subscription once.
