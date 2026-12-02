""".github/scripts/chrome-web-store.py: what goes into the store package and when a version is submitted."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import zipfile
from pathlib import Path

import pytest

from anteroom.services.chrome_bridge import EXTENSION_SKIP

ROOT = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location("chrome_web_store", ROOT / ".github" / "scripts" / "chrome-web-store.py")
assert SPEC and SPEC.loader
store = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(store)


def status(published: str | None = None, submitted: str | None = None, state: str = "PENDING_REVIEW") -> dict:
    result: dict = {}
    if published:
        result["publishedItemRevisionStatus"] = {"state": "PUBLISHED", "distributionChannels": [{"crxVersion": published}]}
    if submitted:
        result["submittedItemRevisionStatus"] = {"state": state, "distributionChannels": [{"crxVersion": submitted}]}
    return result


def test_store_package_skips_what_the_mac_app_skips():
    assert store.SKIP == EXTENSION_SKIP


def test_package_holds_every_file_the_bridge_loads_and_no_developer_files(tmp_path):
    out = tmp_path / "bridge.zip"
    version = store.package(out)
    manifest = json.loads((ROOT / "anteroom-extension" / "manifest.json").read_text(encoding="utf-8"))
    assert version == manifest["version"]
    names = set(zipfile.ZipFile(out).namelist())
    assert store.referenced_files(ROOT / "anteroom-extension") <= names
    assert "content-scripts/cloud-connection.js" in names
    assert not any(name.split("/")[0] in EXTENSION_SKIP for name in names)
    assert json.loads(zipfile.ZipFile(out).read("manifest.json"))["version"] == version


def test_package_excludes_oxlintrc_and_dotfiles(tmp_path):
    out = tmp_path / "bridge.zip"
    store.package(out)
    names = set(zipfile.ZipFile(out).namelist())
    assert ".oxlintrc.json" not in names
    assert not any(part.startswith(".") for name in names for part in name.split("/"))

    repo = tmp_path / "repo"
    source = repo / "anteroom-extension"
    (source / ".hidden-dir").mkdir(parents=True)
    (source / "background").mkdir(parents=True)
    (source / "manifest.json").write_text(json.dumps({"version": "1.0.0", "background": {"service_worker": "background.js"}}))
    (source / "background.js").write_text("console.log('ok');\n")
    (source / ".oxlintrc.json").write_text("{}\n")
    (source / ".hidden-dir" / "ignored.js").write_text("console.log('no');\n")
    (source / "background" / ".dotfile.json").write_text("{}\n")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    synthetic_out = tmp_path / "synthetic.zip"
    store.package(synthetic_out, repo)
    assert set(zipfile.ZipFile(synthetic_out).namelist()) == {"manifest.json", "background.js"}


def test_package_carries_no_developer_page_inspection(tmp_path):
    # Page inspection read open marketplace tabs for protocol investigation, a
    # developer feature no seller can start. Chrome Web Store policy allows web
    # browsing data only for features sellers use, so it stays out of the Bridge
    # (tools/marketplace-inspect/ keeps it as a DevTools snippet).
    out = tmp_path / "bridge.zip"
    store.package(out)
    with zipfile.ZipFile(out) as archive:
        assert not [name for name in archive.namelist() if "inspect" in name]
        for name in archive.namelist():
            if name.endswith(".js"):
                text = archive.read(name).decode()
                assert "marketplace.inspect" not in text, name
                assert "inspectMarketplaceDocument" not in text, name


def test_package_refuses_when_a_loaded_file_is_not_tracked(tmp_path):
    repo = tmp_path / "repo"
    source = repo / "anteroom-extension"
    source.mkdir(parents=True)
    (source / "manifest.json").write_text(json.dumps({"version": "1.0.0", "background": {"service_worker": "background.js"}}))
    (source / "background.js").write_text("try { importScripts('studio-build.js'); } catch {}\nimportScripts('background/gone.js');\n")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    with pytest.raises(store.StoreError, match="background/gone.js"):
        store.package(tmp_path / "bridge.zip", repo)


@pytest.mark.parametrize(("current", "expected"), [
    (status(), "submit"),
    (status(published="0.2.70"), "submit"),
    (status(published="0.2.71"), "skip"),
    (status(published="0.2.72"), "skip"),
    (status(published="0.2.69", submitted="0.2.71"), "skip"),
    (status(published="0.2.69", submitted="0.2.70"), "wait_review"),
    (status(published="0.2.69", submitted="0.2.70", state="REJECTED"), "submit"),
    (status(published="0.2.9"), "submit"),
])
def test_only_a_version_newer_than_the_store_is_submitted(current, expected):
    assert store.plan("0.2.71", current) == expected


def test_release_waits_while_an_older_submission_is_still_in_review(tmp_path, monkeypatch):
    calls = []

    def fake(method, url, **kwargs):
        calls.append((method, url.rsplit("/", 1)[1], kwargs.get("headers", {}).get("Content-Type")))
        return status(published="0.2.69", submitted="0.2.70")

    monkeypatch.setattr(store, "_call", fake)
    zip_path = tmp_path / "bridge.zip"
    zip_path.write_bytes(b"zip")
    assert store.release(zip_path, "0.2.71", token="t", publisher="pub") == "wait_review"
    assert store.ITEM_ID == "pdpgcemeaaldpbncpaejkoebenjfdofe"
    assert calls == [("GET", f"{store.ITEM_ID}:fetchStatus", None)]


def test_release_uploads_and_submits_when_no_review_is_pending(tmp_path, monkeypatch):
    calls = []
    replies = {":fetchStatus": status(published="0.2.69", submitted="0.2.70", state="REJECTED"),
               ":upload": {"uploadState": "SUCCEEDED", "crxVersion": "0.2.71"}, ":publish": {"state": "PENDING_REVIEW"}}

    def fake(method, url, **kwargs):
        calls.append((method, url.rsplit("/", 1)[1], kwargs.get("headers", {}).get("Content-Type")))
        return replies[url[url.rindex(":"):]]

    monkeypatch.setattr(store, "_call", fake)
    zip_path = tmp_path / "bridge.zip"
    zip_path.write_bytes(b"zip")
    assert store.release(zip_path, "0.2.71", token="t", publisher="pub") == "PENDING_REVIEW"
    item = store.ITEM_ID
    assert calls == [("GET", f"{item}:fetchStatus", None),
                     ("POST", f"{item}:upload", "application/zip"), ("POST", f"{item}:publish", "application/json")]


def test_release_stops_when_the_store_already_has_the_version(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(store, "_call", lambda method, url, **_: calls.append(url) or status(published="0.2.71"))
    assert store.release(tmp_path / "unused.zip", "0.2.71", token="t", publisher="pub") == "skip"
    assert len(calls) == 1


def test_release_fails_when_the_upload_is_refused(tmp_path, monkeypatch):
    replies = {":fetchStatus": status(published="0.2.69"), ":upload": {"uploadState": "FAILED"}}
    monkeypatch.setattr(store, "_call", lambda method, url, **_: replies[url[url.rindex(":"):]])
    zip_path = tmp_path / "bridge.zip"
    zip_path.write_bytes(b"zip")
    with pytest.raises(store.StoreError, match="FAILED"):
        store.release(zip_path, "0.2.71", token="t", publisher="pub")


def test_sign_in_sends_a_service_account_assertion_google_can_verify(monkeypatch):
    import base64
    import urllib.parse

    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding, rsa

    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()).decode()
    sent = {}

    def fake(method, url, **kwargs):
        sent.update(method=method, url=url, form=urllib.parse.parse_qs(kwargs["data"].decode()))
        return {"access_token": "token"}

    monkeypatch.setattr(store, "_call", fake)
    key = json.dumps({"client_email": "bridge@example.iam.gserviceaccount.com", "private_key": pem})
    assert store.access_token(key) == "token"
    assert (sent["method"], sent["url"]) == ("POST", store.TOKEN_URL)
    assert sent["form"]["grant_type"] == ["urn:ietf:params:oauth:grant-type:jwt-bearer"]
    head, body, signature = sent["form"]["assertion"][0].split(".")

    def decode(part: str) -> bytes:
        return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))

    private.public_key().verify(decode(signature), f"{head}.{body}".encode(), padding.PKCS1v15(), hashes.SHA256())
    claims = json.loads(decode(body))
    assert json.loads(decode(head))["alg"] == "RS256"
    assert claims["iss"] == "bridge@example.iam.gserviceaccount.com"
    assert (claims["scope"], claims["aud"]) == (store.SCOPE, store.TOKEN_URL)
    assert 0 < claims["exp"] - claims["iat"] <= 3600


@pytest.mark.parametrize("state", [None, "REJECTED", "CANCELLED", "ITEM_STATE_UNSPECIFIED", "unknown"])
def test_release_fails_closed_without_confirmed_submission(tmp_path, monkeypatch, state):
    replies = {":fetchStatus": status(), ":upload": {"uploadState": "SUCCEEDED"},
               ":publish": {} if state is None else {"state": state}}
    monkeypatch.setattr(store, "_call", lambda method, url, **_: replies[url[url.rindex(":"):]])
    zip_path = tmp_path / "bridge.zip"
    zip_path.write_bytes(b"zip")
    with pytest.raises(store.StoreError, match="did not confirm submission"):
        store.release(zip_path, "0.2.71", token="t", publisher="pub")


@pytest.mark.parametrize("state", ["PENDING_REVIEW", "STAGED", "PUBLISHED", "PUBLISHED_TO_TESTERS"])
def test_release_accepts_only_documented_success_states(tmp_path, monkeypatch, state):
    replies = {":fetchStatus": status(), ":upload": {"uploadState": "SUCCEEDED"},
               ":publish": {"state": state}}
    monkeypatch.setattr(store, "_call", lambda method, url, **_: replies[url[url.rindex(":"):]])
    zip_path = tmp_path / "bridge.zip"
    zip_path.write_bytes(b"zip")
    assert store.release(zip_path, "0.2.71", token="t", publisher="pub") == state


def ci_run(**changes):
    return {"id": 1, "head_sha": "abc", "head_branch": "main", "event": "push",
            "path": ".github/workflows/ci.yml", "status": "completed", "conclusion": "success", **changes}


@pytest.mark.parametrize("runs", [
    [], [ci_run(head_sha="other")], [ci_run(head_branch="feature")],
    [ci_run(event="pull_request")], [ci_run(path=".github/workflows/other.yml")],
    [ci_run(status="in_progress")], [ci_run(conclusion="failure")],
    [ci_run(), ci_run(id=2, conclusion="failure")],
])
def test_ci_gate_rejects_unverified_commit(monkeypatch, runs):
    monkeypatch.setattr(store.subprocess, "run", lambda *_args, **_kwargs:
                        subprocess.CompletedProcess([], 0, stdout=json.dumps({"workflow_runs": runs})))
    with pytest.raises(store.StoreError, match="exact commit"):
        store.verify_ci("owner/repo", "abc")


def test_ci_gate_accepts_exact_main_success_and_checks_ancestry(monkeypatch):
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, stdout=json.dumps({"workflow_runs": [ci_run()]}))

    monkeypatch.setattr(store.subprocess, "run", run)
    store.verify_ci("owner/repo", "abc")
    assert calls[0] == ["git", "merge-base", "--is-ancestor", "abc", "origin/main"]
    assert calls[1][:3] == ["gh", "api", "repos/owner/repo/actions/workflows/ci.yml/runs"]


def test_ci_gate_rejects_commit_outside_main_before_api(monkeypatch):
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        raise subprocess.CalledProcessError(1, args)

    monkeypatch.setattr(store.subprocess, "run", run)
    with pytest.raises(subprocess.CalledProcessError):
        store.verify_ci("owner/repo", "abc")
    assert len(calls) == 1


def test_missing_credentials_fail_before_any_network_request(tmp_path, monkeypatch):
    archive = tmp_path / "bridge.zip"
    with zipfile.ZipFile(archive, "w") as package:
        package.writestr("manifest.json", json.dumps({"version": "1.0.0"}))
    monkeypatch.delenv("CHROME_WEB_STORE_SERVICE_ACCOUNT", raising=False)
    monkeypatch.delenv("CHROME_WEB_STORE_PUBLISHER_ID", raising=False)
    monkeypatch.setattr(store, "_call", lambda *_args, **_kwargs: pytest.fail("must not access network"))
    assert store.main(["release", "--package", str(archive)]) == 1


def test_workflow_checks_out_and_gates_the_same_commit_before_credentials():
    workflow = (ROOT / ".github/workflows/chrome-web-store.yml").read_text()
    assert "github.ref == 'refs/heads/main'" in workflow
    assert "schedule:" in workflow
    assert "github.event_name == 'schedule'" in workflow
    assert "github.event.workflow_run.event == 'push'" in workflow
    assert "github.event.workflow_run.head_repository.full_name == github.repository" in workflow
    assert "ref: ${{ github.event.workflow_run.head_sha || github.sha }}" in workflow
    assert "TARGET_SHA: ${{ github.event.workflow_run.head_sha || github.sha }}" in workflow
    assert workflow.index("verify-ci --repo") < workflow.index("CHROME_WEB_STORE_SERVICE_ACCOUNT:")
    assert "chrome-web-store.py changed --sha" in workflow
    assert "needs.check.outputs.run == 'true'" in workflow
    # Server-only runs must filter out before joining the submit concurrency group.
    assert workflow.index("chrome-web-store.py changed --sha") < workflow.index("group: chrome-web-store")


def test_extension_changed_detects_only_packaged_extension_edits(tmp_path):
    repo = tmp_path / "repo"
    (repo / "anteroom-extension" / "tests").mkdir(parents=True)
    (repo / "anteroom").mkdir()
    (repo / "anteroom-extension" / "manifest.json").write_text(json.dumps({"version": "1.0.0"}))
    (repo / "anteroom-extension" / "legacy.js").write_text("console.log('legacy');\n")
    (repo / "anteroom-extension" / "README.md").write_text("docs\n")
    (repo / "anteroom" / "app.py").write_text("x = 1\n")

    def git(*args):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)

    git("init", "-q")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    git("config", "commit.gpgsign", "false")
    git("add", ".")
    git("commit", "-q", "-m", "initial")
    root_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()
    assert store.extension_changed(root_sha, repo) is True

    (repo / "anteroom" / "app.py").write_text("x = 2\n")
    git("commit", "-qam", "server only")
    server_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()
    assert store.extension_changed(server_sha, repo) is False

    (repo / "anteroom-extension" / "README.md").write_text("docs updated\n")
    git("commit", "-qam", "extension readme only")
    docs_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()
    assert store.extension_changed(docs_sha, repo) is False

    # Moving a packaged file into an excluded folder removes it from the ZIP and must trigger a submit.
    git("mv", "anteroom-extension/legacy.js", "anteroom-extension/tests/legacy.js")
    git("commit", "-qm", "move packaged file into tests")
    move_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()
    assert store.extension_changed(move_sha, repo) is True

    (repo / "anteroom-extension" / "manifest.json").write_text(json.dumps({"version": "1.0.1"}))
    git("commit", "-qam", "bump extension")
    ext_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()
    assert store.extension_changed(ext_sha, repo) is True

