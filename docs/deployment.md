# ₹0 sandbox deployment

This runbook uses an existing workstation, local PostgreSQL, a GitHub App on one
public test repository, and a temporary Cloudflare Quick Tunnel. The scripted
demo makes zero inference calls. Keep this a time-boxed preview with human review.
Quick Tunnel URLs change across sessions and Cloudflare documents the service
as a testing tool. [Cloudflare Quick Tunnels](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/)

## Prepare the local processes

Create a scratch database and apply the schema using the README setup. Use a
dedicated local role and keep PostgreSQL bound to loopback. Store the App PEM
and a unique webhook secret in local files with access limited to your user.
Use selected-repository installation for your public `reviewpilot-sandbox`
only. Give the App Contents read and Pull requests write. Enable Pull request
events. Also enable Issue comment and Pull request review comment events if
the demo uses webhooks for commands. Use the same database URL in the API and
worker shells. [Local setup](../README.md#run-locally)

```powershell
$env:REVIEWPILOT_GITHUB_PRIVATE_KEY_FILE = (Resolve-Path .local/github-app.pem).Path
$env:REVIEWPILOT_WEBHOOK_SECRET = (Get-Content -Raw .local/github-webhook-secret.txt).Trim()
# Set REVIEWPILOT_GITHUB_APP_ID locally or put the numeric ID in .local/github-app-id.txt.
$repo = 'YOUR-OWNER/reviewpilot-sandbox'
uv run --no-sync reviewpilot-worker --repository $repo --pr 1
uv run --no-sync reviewpilot-worker --repository $repo --pr 1 --allow-sandbox
```

Confirm the first command reports the expected public repository, installation,
PR and `"publish": false`. Register the sandbox only after that check. Start
the API in one shell with the database URL and webhook secret configured.

```powershell
Remove-Item Env:REVIEWPILOT_LOOPBACK_HTTP -ErrorAction SilentlyContinue
uv run --no-sync uvicorn reviewpilot.api:create_app --factory --host 127.0.0.1 --port 8000 --proxy-headers --forwarded-allow-ips 127.0.0.1
```

In another shell, start the tunnel and use its temporary HTTPS URL plus
`/webhooks/github` as the App callback. Keep GitHub SSL verification enabled.
Enter the webhook secret into App settings from the local file. The trusted
proxy setting is specific to a tunnel connector on the same host.

```powershell
cloudflared tunnel --url http://127.0.0.1:8000 --protocol http2 --no-autoupdate
```

## Verify a delivery

Use the approved synthetic PR. Check `/healthz`, then trigger or redeliver a
real GitHub PR event. In the App’s Recent Deliveries screen, confirm HTTP 202
and compare the delivery and queue records in PostgreSQL. Redelivery of the
same delivery ID should leave one job. HTTP 202 verifies reception. Check the
job separately for a terminal state. [GitHub webhook deliveries](https://docs.github.com/en/webhooks/testing-and-troubleshooting-webhooks/viewing-webhook-deliveries)

Only run the publishing worker after confirming authorization for the demo PR.
Use the exact synthetic cart fixture for its one-click suggestion.

```powershell
uv run --no-sync reviewpilot-worker --repository $repo --pr 1 --synthetic-cart --publish
```

Keep the hosted inference option off for this demo. A separate live evaluation
requires an independently confirmed Groq Free organization, approval for all
submitted public sources, and headroom under the provider and local quota
limits. [Groq rate limits](https://console.groq.com/docs/rate-limits)

## End the demo

Stop the worker, disable the App webhook or restore its previous callback, then
stop the tunnel and API. Leave the App installed only on the intended test
repository. Preserve benchmark checkpoints and keep logs and credentials local.
