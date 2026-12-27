# ₹0 sandbox deployment

## v0.4.0 hosted diagnostic mode

Reuse only the existing ReviewPilot Render Free service and its separate Neon
Free database. Verify the workspace has no payment card and usage is below
free allowances. Deploy the merged v0.4.0 commit, and keep automatic deploys
off. Use the existing webhook and recovery secrets.

Configure the sandbox PR number for the approved diagnostic demo. Signed Issue
comment deliveries are supported when subscribed. The authenticated recovery
job also checks up to 30 recent comments on that PR without widening the
App's webhook subscriptions.
Store `GROQ_API_KEY` in the Render service as a secret from the verified Groq
Free organization. Set `REVIEWPILOT_DIAGNOSTICS=1` and
`REVIEWPILOT_GROQ_FREE_VERIFIED=1` only for that service.

A maintainer posts the exact head SHA followed by the exact base SHA:

```text
@reviewpilot-aryancodes352 review <head-sha> <base-sha>
```

The worker re-reads the comment and checks maintainer permissions and both
revisions before analysis and again before model dispatch and publication.
Opening or synchronizing a PR cannot authorize inference. The hosted worker
publishes only Ruff F821 with advisory Groq Free repair text. Postgres caps
usage at 2 requests per minute, 12 requests per day, 4,000 tokens per minute
and 12,000 tokens per day, with backpressure on provider limits. Disable
`REVIEWPILOT_GROQ_FREE_VERIFIED` for immediate configuration rollback.

## Render Free with Neon Free

The v0.2.0 scripted deployment is the rollback point. The v0.3.0 held-out
run missed both accuracy thresholds. Keep
`REVIEWPILOT_GROQ_FREE_VERIFIED=0` on scripted deployments.
[Evaluation](evaluation.md)

Use one Free web service in a Hobby workspace with no card on file and a
separate Neon Free project. Check current bandwidth, build minutes, and
instance hours in the workspace before deploying. The hourly wake schedule
uses the existing public GitHub repository and a standard GitHub-hosted runner.
Render may sleep and suspend service when the workspace hits a free limit.
Neon provides the persistent queue, publication intents, redelivery budgets,
and model quota ledger. [Render Free](https://render.com/docs/free) · [Neon plans](https://neon.com/docs/introduction/plans) · [GitHub Actions billing](https://docs.github.com/en/billing/concepts/product-billing/github-actions)

1. Select the Free web service plan and the same region as the dedicated Neon
   project. Use the build and start commands from `render.yaml` and pin the
   branch or commit. Disable automatic deploys to avoid rebuilding on doc edits.
2. Store the database URL (`postgresql+psycopg`, `sslmode=verify-full`,
   `sslrootcert=/etc/ssl/certs/ca-certificates.crt`, `channel_binding=require`),
   base64-encoded App PEM, webhook secret, and independent
   recovery token in Render's environment settings. Use the sandbox identifiers
   in `render.yaml`. Keep `REVIEWPILOT_GROQ_FREE_VERIFIED=0` for scripted testing.
3. Use `/healthz` for Render's liveness check. Use `/readyz` after deployment to
   check that migrations and scoped registration completed. The readiness check
   touches Neon, so use it for verification and troubleshooting.
4. Only after readiness, point the sandbox GitHub App to
   `https://<service>.onrender.com/webhooks/github` with SSL verification enabled.
   Store `REVIEWPILOT_RECOVERY_URL` (the HTTPS `/ops/recover` endpoint) and
   `REVIEWPILOT_RECOVERY_TOKEN` as the GitHub repository variable and Actions
   secret respectively. Run the workflow once and check GitHub's delivery page
   and the worker logs. Render starts one in-process worker to stay on Free.

GitHub times out after about ten seconds and does not retry failed webhooks by
itself. The hourly workflow wakes Render and requests bounded recovery. The
worker checks GitHub's 100 most recent delivery attempts, reserves each attempt
in Neon, and asks GitHub to re-sign and redeliver up to four eligible sandbox
events per scan. Leased work resumes after expiry. Recovery depends on GitHub's
delivery history, scheduled workflow availability, and free capacity on both
services. Resolve missing history or signature errors through the GitHub App
dashboard. Keep the app on the public sandbox PR. [Failed delivery handling](https://docs.github.com/en/webhooks/using-webhooks/handling-failed-webhook-deliveries) · [GitHub Actions schedule](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)

For rollback, suspend the ReviewPilot service and set the prior callback in
the GitHub App. Remove the ReviewPilot recovery URL variable to disable its
scheduled requests. Retain the dedicated Neon database so the queue can resume.

## Local fallback for development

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
