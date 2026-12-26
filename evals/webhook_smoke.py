"""Replay one real sandbox event through GitHub, PostgreSQL, and the worker."""

import json
import os
import re
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

import sqlalchemy as sa

from reviewpilot.github.client import GitHubApp, Repository
from reviewpilot.jobs.cli import analyzer
from reviewpilot.jobs.queue import Queue
from reviewpilot.jobs.worker import Worker
from reviewpilot.storage import deliveries, jobs

LOCAL = Path(".local")
SCOPE = Repository(1510448884, 197071473, "AryanCodes352", "reviewpilot-sandbox")
PR = 1


def launch(stack, command, log, env=None):
    output = stack.enter_context(log.open("wb"))
    process = subprocess.Popen(command, env=env, stdout=output, stderr=output)
    stack.callback(stop, process)
    return process


def stop(process):
    if process.poll() is None:
        process.terminate()
        process.wait(timeout=10)


def find_event(app):
    for row in app.app_request("GET", "/app/hook/deliveries?per_page=30"):
        if row["event"] != "pull_request" or row["action"] != "ready_for_review":
            continue
        record = app.app_request("GET", f"/app/hook/deliveries/{row['id']}")
        payload = record["request"]["payload"]
        if isinstance(payload, str):
            payload = json.loads(payload)
        if (
            payload["repository"]["id"],
            payload["installation"]["id"],
            payload["pull_request"]["number"],
        ) == (SCOPE.repo_id, SCOPE.installation_id, PR):
            return row
    raise ValueError("No real ready-for-review event found for the sandbox")


def redeliver(app, event):
    known = {row["id"] for row in app.app_request("GET", "/app/hook/deliveries?per_page=30")}
    app.app_request("POST", f"/app/hook/deliveries/{event['id']}/attempts")
    for _ in range(22):
        rows = app.app_request("GET", "/app/hook/deliveries?per_page=15")
        for row in rows:
            if row["id"] not in known and row["guid"] == event["guid"] and row["redelivery"]:
                if row["status_code"] != 202:
                    raise ValueError(f"GitHub received HTTP {row['status_code']}")
                return {"id": row["id"], "http_status": 202, "duration_seconds": row["duration"]}
        time.sleep(2)
    raise TimeoutError("GitHub did not confirm the redelivery")


def read_job(engine, guid):
    with engine.connect() as conn:
        return conn.execute(
            sa.select(jobs.c.id, jobs.c.state, deliveries.c.outcome)
            .join(
                deliveries,
                jobs.c.source_delivery_id == deliveries.c.delivery_id,
            )
            .where(
                deliveries.c.delivery_id == guid,
                jobs.c.pr_number == PR,
                jobs.c.repo_id == SCOPE.repo_id,
                jobs.c.installation_id == SCOPE.installation_id,
            )
        ).one()


def main():
    app = GitHubApp(6381849, (LOCAL / "github-app.pem").read_bytes())
    event = find_event(app)
    print("Recorded real GitHub event", event["id"], event["status_code"], flush=True)
    engine = sa.create_engine(os.environ["REVIEWPILOT_DATABASE_URL"])
    secret = (LOCAL / "github-webhook-secret.txt").read_text().strip()
    env = os.environ | {"REVIEWPILOT_WEBHOOK_SECRET": secret, "REVIEWPILOT_LOOPBACK_HTTP": "1"}
    with ExitStack() as stack:
        launch(
            stack,
            [
                sys.executable,
                "-m",
                "uvicorn",
                "reviewpilot.api:create_app",
                "--factory",
                "--host",
                "127.0.0.1",
                "--port",
                "55438",
            ],
            LOCAL / "m5-webhook-redelivery-api.log",
            env,
        )
        tunnel_log = LOCAL / "m5-webhook-redelivery-tunnel.log"
        launch(
            stack,
            [
                str((LOCAL / "cloudflared.exe").resolve()),
                "tunnel",
                "--url",
                "http://127.0.0.1:55438",
                "--protocol",
                "http2",
                "--no-autoupdate",
            ],
            tunnel_log,
        )
        for _ in range(35):
            text = tunnel_log.read_text(errors="replace")
            match = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", text)
            if match and "Registered tunnel connection" in text:
                break
            time.sleep(1)
        else:
            raise TimeoutError("The free HTTPS tunnel did not start")
        app.app_request(
            "PATCH",
            "/app/hook/config",
            {
                "url": match[0] + "/webhooks/github",
                "content_type": "json",
                "insecure_ssl": "0",
                "secret": secret,
            },
        )
        first = redeliver(app, event)
        job = read_job(engine, event["guid"])
        second = redeliver(app, event)
        assert job.id == read_job(engine, event["guid"]).id
        worker = Worker(
            Queue(engine),
            app,
            analyzer(
                SimpleNamespace(
                    groq_free=False,
                    synthetic_cart=True,
                )
            ),
        )
        for _ in range(5):
            if read_job(engine, event["guid"]).state == "done":
                break
            worker.run_once(SCOPE.repo_id, SCOPE.installation_id, PR)
        final = read_job(engine, event["guid"])
        assert final.state == "done"
        record = {
            "repo": f"{SCOPE.owner}/{SCOPE.name}",
            "pr": PR,
            "event": event["event"],
            "action": event["action"],
            "guid": event["guid"],
            "original": {"id": event["id"], "http_status": event["status_code"]},
            "redeliveries": [first, second],
            "durable_job_count": 1,
            "worker_state": final.state,
            "cost_inr": 0,
        }
        (LOCAL / "m5-webhook-result.json").write_text(json.dumps(record, indent=2) + "\n")
        print(json.dumps(record, indent=2), flush=True)
    engine.dispose()


if __name__ == "__main__":
    main()
