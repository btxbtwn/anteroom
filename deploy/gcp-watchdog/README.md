# Anteroom external hosted watchdog (GCP)

Runs completely outside Fly.io on Google Cloud (**Cloud Run Job** + **Cloud Scheduler** + **Cloud Monitoring Uptime Checks**) so Fly outages, kernel OOM kills (`#1816`, `#2377`), stopped worker Machines, and broken email delivery reach the operator within 5 minutes (`#2373`).

## What it watches

1. **Fly Machines API (read-only)** every 5 minutes:
   - `oom_kill` (`act_now`): Machine `exit` event with `oom_killed: true` and `requested_stop: false`.
   - `unexpected_exit` (`act_now`): Machine `exit` event with `requested_stop: false`.
   - `health_check_failing` / `not_running`: `watch` on first snapshot; escalates to `act_now` once persisting across snapshots for at least 2 minutes.
2. **External endpoint probes**:
   - **Google Cloud Monitoring Uptime Check** on `https://myanteroom.com/api/ready` every 5 minutes from multiple global regions, alerting through Google Cloud's own email notification channel (independent of Fly, Resend, and GitHub).
   - In-job probes of `https://myanteroom.com/api/health` and `https://myanteroom.com/api/ready` (escalating to `act_now` after 2 minutes).
3. **Daily alert-delivery heartbeat**:
   - Sends one short heartbeat email via Resend every 24 hours if no alert email was delivered in that window.
   - If Resend fails on any alert or heartbeat, opens/updates a deduplicated GitHub issue (`alert_delivery_broken:watchdog`) and exits non-zero so GCP Cloud Monitoring's job-failure alert also fires.

## Least privilege

No credential in this job can modify production capacity, restart Machines, read Postgres, or act on listings:
- `FLY_READONLY_TOKEN`: read-only Fly token (`fly tokens create readonly --app peaceful-meadowstone-6944`).
- `RESEND_API_KEY`: send-only Resend key for `myanteroom.com`.
- `GITHUB_TOKEN`: fine-grained PAT with **Issues: Read and write** only on `btxbtwn/anteroom`.

## Provisioning

```sh
cat > /tmp/watchdog-config.json <<'EOF'
{
  "FLY_READONLY_TOKEN": "FlyV1 ...",
  "RESEND_API_KEY": "re_...",
  "GITHUB_TOKEN": "github_pat_..."
}
EOF

GCP_PROJECT_ID="<your-gcp-project-id>" \
CONFIG_JSON_FILE="/tmp/watchdog-config.json" \
  bash deploy/gcp-watchdog/deploy.sh

rm -f /tmp/watchdog-config.json
```

Verify with one execution:

```sh
gcloud run jobs execute anteroom-hosted-watchdog \
  --region=us-west1 --project="<your-gcp-project-id>" --wait
```
