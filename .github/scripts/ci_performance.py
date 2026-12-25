"""Read-only timing audit of the latest 150 CI workflow runs."""

import json
import math
import os
import subprocess
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime

BUDGETS = {
    "PR quick": 210,
    "PR full": 900,
    "Studio browser project (phone-webkit)": 810,
}


def seconds(start, end):
    return int(
        (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()
    )


def report(rows):
    samples = defaultdict(list)
    queues = defaultdict(list)
    outcomes = Counter()
    last_browser = Counter()
    for run, jobs in rows:
        if run["conclusion"] != "success" or run["run_attempt"] != 1:
            outcomes["excluded"] += 1
            continue
        outcomes["included"] += 1
        browsers = []
        for job in jobs:
            if job["conclusion"] != "success":
                continue
            name = job["name"]
            start, end = job["started_at"], job["completed_at"]
            samples[name].append(seconds(start, end))
            queues[name].append(seconds(job["created_at"], start))
            if name in ("CI", "Quick checks"):
                stage = "quick" if name == "Quick checks" else "full"
                event = "PR" if run["event"] == "pull_request" else run["event"]
                samples[f"{event} {stage}"].append(seconds(run["created_at"], end))
            if name.startswith(
                ("Studio browser project (", "Studio browser execution (")
            ):
                browsers.append((end, name))
            if name == "Studio browser project (phone-webkit)" or name.startswith("Studio browser project (phone-webkit "):
                for step in job["steps"]:
                    if step["name"].startswith("Run sharded sandbox project"):
                        samples["WebKit setup"].append(
                            seconds(start, step["started_at"])
                        )
                        samples["WebKit tests"].append(
                            seconds(step["started_at"], step["completed_at"])
                        )
        if browsers:
            last_browser[max(browsers)[1]] += 1

    lines = [
        "## CI performance",
        "",
        f"{sum(outcomes.values())} runs sampled, {outcomes['included']} first-attempt successes included.",
        "Times in seconds. Stage times include queues. Job minutes exclude queues.",
        "",
        "| Stage, job or step | Runs | p50 | p95 | Queue p95 | Job minutes | p95 budget |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    failed = False
    for name, times in sorted(samples.items(), key=lambda item: -sum(item[1])):
        times.sort()
        n = len(times)
        p50, p95 = times[(n - 1) // 2], times[math.ceil(n * 0.95) - 1]
        queue = sorted(queues[name])[math.ceil(n * 0.95) - 1] if queues[name] else "-"
        minutes = round(sum(times) / 60) if queues[name] else "-"
        budget = BUDGETS.get(name)
        status = "-"
        if budget:
            status = f"{budget} (small sample)" if n < 20 else str(budget)
            if n >= 20 and p95 > budget:
                failed = True
                status += " **over**"
        lines.append(
            f"| {name} | {n} | {p50} | {p95} | {queue} | {minutes} | {status} |"
        )
    lines.extend(["", "### Last browser job to finish", ""])
    lines.extend(
        f"- {name} in {count} runs" for name, count in last_browser.most_common()
    )
    return "\n".join(lines), failed


def api(path):
    repo = os.environ.get("GITHUB_REPOSITORY", "btxbtwn/anteroom")
    for attempt in range(3):
        result = subprocess.run(
            ["gh", "api", f"repos/{repo}/actions/{path}"],
            timeout=30,
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode == 0:
            return json.loads(result.stdout)
        if attempt == 2 or "(HTTP 5" not in result.stderr:
            raise RuntimeError(f"GitHub API failed for {path}: {result.stderr.strip()}")
        time.sleep(2**attempt)


def collect():
    seen = set()
    for page in range(1, 3):
        data = api(f"workflows/ci.yml/runs?per_page=100&page={page}")
        for run in data["workflow_runs"]:
            if run["id"] in seen:
                continue
            seen.add(run["id"])
            jobs = []
            if run["conclusion"] == "success" and run["run_attempt"] == 1:
                data = api(f"runs/{run['id']}/attempts/1/jobs?per_page=100")
                jobs = data["jobs"]
                if len(jobs) != data["total_count"]:
                    raise ValueError("Incomplete CI job list")
            yield run, jobs
            if len(seen) == 150:
                return


if __name__ == "__main__":
    summary, exceeded = report(collect())
    print(summary)
    sys.exit(int(exceeded))
