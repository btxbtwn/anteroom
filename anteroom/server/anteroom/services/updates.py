from __future__ import annotations

import os
import re
import shutil
import logging
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime
import sys
import threading
import time
from pathlib import Path

from anteroom.config import BASE_DIR, is_packaged

REMOTE = os.environ.get("ANTEROOM_UPDATE_REMOTE", "origin")
REF = os.environ.get("ANTEROOM_UPDATE_REF", "main")
DEFAULT_REMOTE_URL = "https://github.com/btxbtwn/anteroom.git"
FETCH_TIMEOUT_S = 30
GIT_TIMEOUT_S = 60
BUILD_TIMEOUT_S = 180
CLONE_TIMEOUT_S = 180
INSTALL_PRESERVE = (
    "anteroom/data",
    "anteroom/.venv",
    "anteroom/server/anteroom/desktop.py",
)
# dist/ is deliberately absent: carrying the old bundle into a new checkout is
# how the app ended up serving a stale UI under a current version number. A
# missing bundle is rebuilt on launch, which is the outcome we want anyway.


log = logging.getLogger("anteroom.updates")

_operation_lock = threading.Lock()
_operation_state: dict = {
    "status": "idle",
    "download_percent": None,
    "sha": None,
    "error": None,
}
_prepared_result: dict | None = None


class UpdateBlocked(Exception):
    pass


def _set_operation_state(**changes) -> dict:
    with _operation_lock:
        _operation_state.update(changes)
        return dict(_operation_state)


def update_progress() -> dict:
    with _operation_lock:
        return dict(_operation_state)


def _is_dev() -> bool:
    return os.environ.get("ANTEROOM_DEV", "") == "1"


def remote_url() -> str:
    return os.environ.get("ANTEROOM_UPDATE_URL", DEFAULT_REMOTE_URL)


def _git_env() -> dict[str, str]:
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def _run(args: list[str], cwd: Path, timeout: int = GIT_TIMEOUT_S) -> str:
    result = subprocess.run(
        args,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=timeout,
        env=_git_env(),
    )
    if result.returncode != 0:
        err = (result.stderr or result.stdout or f"exit {result.returncode}").strip()
        raise UpdateBlocked(err.splitlines()[-1] if err else f"{args[0]} failed")
    return (result.stdout or "").strip()


def repo_root() -> Path:
    return Path(_run(["git", "rev-parse", "--show-toplevel"], BASE_DIR))


def current_branch(root: Path) -> str:
    return _run(["git", "rev-parse", "--abbrev-ref", "HEAD"], root)


def dirty_files(root: Path) -> list[str]:
    out = _run(["git", "status", "--porcelain"], root)
    if not out:
        return []
    names: list[str] = []
    for line in out.splitlines():
        if not line.strip() or line.startswith("??"):
            continue
        path = line[2:].strip()
        if path.startswith('"') and path.endswith('"'):
            path = path[1:-1]
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        names.append(path)
    return names


def is_linked_worktree(root: Path) -> bool:
    return (root / ".git").is_file()


def _normalize_git_url(url: str) -> str:
    return url.strip().rstrip("/").removesuffix(".git")


def _ensure_origin_url(root: Path) -> None:
    url = remote_url()
    try:
        current = _run(["git", "remote", "get-url", "origin"], root)
    except UpdateBlocked:
        _run(["git", "remote", "add", "origin", url], root)
        return
    if _normalize_git_url(current) != _normalize_git_url(url):
        _run(["git", "remote", "set-url", "origin", url], root)


def fetch(root: Path) -> None:
    if _is_dev():
        _run(["git", "fetch", REMOTE, REF], root, timeout=FETCH_TIMEOUT_S)
        return
    _ensure_origin_url(root)
    _run(
        ["git", "fetch", remote_url(), f"{REF}:refs/remotes/{REMOTE}/{REF}"],
        root,
        timeout=FETCH_TIMEOUT_S,
    )


def rev_parse(root: Path, name: str) -> str:
    return _run(["git", "rev-parse", name], root)


def commit_subject(root: Path, sha: str) -> str:
    return _run(["git", "log", "-1", "--format=%s", sha], root)


def recent_log(root: Path, local: str, remote: str, limit: int = 5) -> list[str]:
    out = _run(["git", "log", "--oneline", f"{local}..{remote}", f"-{limit}"], root)
    return [line for line in out.splitlines() if line.strip()]


def _remote_ref() -> str:
    return f"{REMOTE}/{REF}"


def _in_sync_with_remote(root: Path, remote_ref: str) -> bool:
    return current_branch(root) == REF and rev_parse(root, "HEAD") == rev_parse(root, remote_ref)


def pin_to_remote(root: Path, remote_ref: str) -> None:
    _run(["git", "checkout", "--force", "-B", REF, remote_ref], root)


def _copy_preserved(src_root: Path, dest_root: Path) -> None:
    for rel in INSTALL_PRESERVE:
        src = src_root / rel
        dest = dest_root / rel
        if not src.exists():
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            if dest.exists():
                shutil.rmtree(dest)
            shutil.copytree(src, dest, symlinks=True)
        else:
            shutil.copy2(src, dest)


def ensure_standalone_clone(root: Path) -> Path:
    """Replace a linked git worktree with an independent clone of the GitHub repo.

    Callers must check ``dirty_files`` first: this moves the existing tree
    aside wholesale, so anything uncommitted in it stops being reachable from
    the repo it belonged to.
    """
    if _is_dev() or not is_linked_worktree(root):
        if not _is_dev():
            _ensure_origin_url(root)
        return root

    parent = root.parent
    staging = parent / f".{root.name}.remote-clone"
    backup = parent / f".{root.name}.worktree-old"
    if staging.exists():
        shutil.rmtree(staging)
    _run(
        ["git", "clone", "--branch", REF, "--single-branch", remote_url(), str(staging)],
        parent,
        timeout=CLONE_TIMEOUT_S,
    )
    _copy_preserved(root, staging)
    if backup.exists():
        shutil.rmtree(backup)
    root.rename(backup)
    staging.rename(root)
    try:
        _run(["git", "worktree", "prune"], backup)
    except UpdateBlocked:
        pass
    return root


def check_for_updates() -> dict:
    if is_packaged():
        from anteroom.services.packaged_updates import PackagedUpdateError, check_for_packaged_update

        try:
            return check_for_packaged_update()
        except PackagedUpdateError as exc:
            return {"available": False, "packaged": True, "error": str(exc)}
    try:
        return check_for_updates_at(repo_root())
    except (UpdateBlocked, subprocess.TimeoutExpired, FileNotFoundError) as exc:
        return {"available": False, "error": str(exc) or "git is unavailable"}


def check_for_updates_at(root: Path) -> dict:
    try:
        fetch(root)
    except (UpdateBlocked, subprocess.TimeoutExpired) as exc:
        return {
            "available": False,
            "branch": current_branch(root),
            "error": f"Could not fetch {remote_url()} {REF}: {exc}",
        }

    remote_ref = _remote_ref()
    local_sha = rev_parse(root, "HEAD")
    remote_sha = rev_parse(root, remote_ref)
    behind = int(_run(["git", "rev-list", "--count", f"HEAD..{remote_ref}"], root) or "0")
    ahead = int(_run(["git", "rev-list", "--count", f"{remote_ref}..HEAD"], root) or "0")
    on_ref = current_branch(root) == REF
    available = not _in_sync_with_remote(root, remote_ref)
    log = recent_log(root, "HEAD", remote_ref) if behind else []

    return {
        "available": available,
        "behind": behind,
        "ahead": ahead,
        "branch": current_branch(root),
        "local_sha": local_sha,
        "remote_sha": remote_sha,
        "remote_ref": remote_ref,
        "summary": commit_subject(root, remote_sha) if available else "",
        "commits": log,
        "dirty": dirty_files(root) if _is_dev() else [],
        "error": None,
        "on_ref": on_ref,
        "remote_url": remote_url() if not _is_dev() else None,
    }


def _run_update(operation: Callable[[], dict], *, prepare: bool = False) -> dict:
    global _prepared_result

    with _operation_lock:
        if _operation_state["status"] in {"downloading", "installing"}:
            raise UpdateBlocked("An update is already in progress.")
        _operation_state.update(
            status="downloading",
            download_percent=0,
            sha=None,
            error=None,
        )
    try:
        result = operation()
        with _operation_lock:
            updated = result.get("updated")
            _prepared_result = result if prepare and updated else None
            _operation_state.update(
                status=("downloaded" if prepare else "installing") if updated else "idle",
                download_percent=100 if updated else None,
                sha=result.get("sha"),
                error=None,
            )
        return result
    except Exception as exc:
        with _operation_lock:
            _prepared_result = None
            _operation_state.update(status="error", download_percent=None, error=str(exc))
        raise


def apply_update() -> dict:
    return _run_update(_apply_update)


def _apply_update() -> dict:
    # Snapshot before the code changes underneath the database. The git path
    # copies data/ wholesale into a fresh clone while the server is still
    # writing, and a packaged update swaps the app out from under it; either
    # way this is the last moment the old state is definitely intact.
    from anteroom.services.backups import snapshot_quietly

    snapshot_quietly("pre-update")

    if is_packaged():
        from anteroom.services.packaged_updates import PackagedUpdateError, apply_packaged_update

        try:
            return apply_packaged_update()
        except PackagedUpdateError as exc:
            raise UpdateBlocked(str(exc)) from exc
    try:
        return apply_update_at(repo_root())
    except subprocess.TimeoutExpired as exc:
        raise UpdateBlocked("Timed out talking to git.") from exc


def prepare_update() -> dict:
    """Fetch and prepare an update, leaving restart as a separate user action."""
    return _run_update(_prepare_update, prepare=True)


def _prepare_update() -> dict:
    from anteroom.services.backups import snapshot_quietly

    snapshot_quietly("pre-update")
    if is_packaged():
        from anteroom.services.packaged_updates import (
            PackagedUpdateError,
            prepare_packaged_update,
        )

        try:
            result = prepare_packaged_update(
                progress_callback=lambda percent: _set_operation_state(download_percent=percent)
            )
        except PackagedUpdateError as exc:
            raise UpdateBlocked(str(exc)) from exc
    else:
        try:
            result = apply_update_at(repo_root())
        except subprocess.TimeoutExpired as exc:
            raise UpdateBlocked("Timed out talking to git.") from exc
    return result


def install_prepared_update() -> dict:
    """Begin installing the prepared update; the route schedules the restart."""
    global _prepared_result

    with _operation_lock:
        if _operation_state["status"] != "downloaded" or not _prepared_result:
            raise UpdateBlocked("Download the update before restarting to install it.")
        prepared = _prepared_result
        _operation_state.update(status="installing", error=None)
    try:
        if is_packaged():
            from anteroom.services.packaged_updates import (
                PackagedUpdateError,
                install_prepared_packaged_update,
            )

            try:
                result = install_prepared_packaged_update()
            except PackagedUpdateError as exc:
                raise UpdateBlocked(str(exc)) from exc
        else:
            result = dict(prepared)
        with _operation_lock:
            _prepared_result = None
        return result
    except Exception as exc:
        _set_operation_state(status="downloaded", error=str(exc))
        raise


def reinstall_app() -> dict:
    if not is_packaged():
        raise UpdateBlocked("Reinstall is only available in the Mac app.")
    return _run_update(_reinstall_app)


def _reinstall_app() -> dict:
    from anteroom.services.packaged_updates import PackagedUpdateError, reinstall_packaged_app

    try:
        return reinstall_packaged_app()
    except PackagedUpdateError as exc:
        raise UpdateBlocked(str(exc)) from exc


def list_versions() -> dict:
    """Builds still published under their own tag, for going back to one."""
    from anteroom.services.packaged_updates import PackagedUpdateError, list_published_versions

    try:
        return {"packaged": is_packaged(), "versions": list_published_versions(), "error": None}
    except PackagedUpdateError as exc:
        return {"packaged": is_packaged(), "versions": [], "error": str(exc)}


# First packaged Mac release that opens anteroom.db (after #1669 renamed the
# SQLite file from vendoo_studio.db). Earlier builds ignore anteroom.db and
# anteroom-* backups, so rolling back to them would open an empty inventory.
_DATABASE_RENAME_MIN_VERSION = (0, 1, 1054)
_PRE_RENAME_ROLLBACK_REASON = (
    "Versions before 0.1.1054 used an older database file name and cannot open "
    "your current inventory. Choose 0.1.1054 or newer."
)


def _version_tuple(version: str | None) -> tuple[int, ...] | None:
    if not version:
        return None
    match = re.match(r"^\s*v?(\d+(?:\.\d+)*)", str(version))
    if not match:
        return None
    return tuple(int(part) for part in match.group(1).split("."))


def _pre_rename_rollback_reason(tag: str, remote: dict) -> str | None:
    from anteroom.services.packaged_updates import _parse_versioned_tag

    parsed_tag = _parse_versioned_tag(tag)
    candidates = [remote.get("version"), parsed_tag[0] if parsed_tag else None]
    for candidate in candidates:
        parsed = _version_tuple(candidate)
        if parsed is not None and parsed < _DATABASE_RENAME_MIN_VERSION:
            return _PRE_RENAME_ROLLBACK_REASON
    return None


def version_plan(tag: str) -> dict:
    """What installing the build under ``tag`` would do, before doing it."""
    from anteroom.services.packaged_updates import PackagedUpdateError, fetch_version_build_info
    from anteroom.services.schema_migrations import rollback_plan

    try:
        remote = fetch_version_build_info(tag)
    except PackagedUpdateError as exc:
        raise UpdateBlocked(str(exc)) from exc
    blocked_reason = _pre_rename_rollback_reason(tag, remote)
    if blocked_reason:
        return {
            "tag": tag,
            "version": remote.get("version"),
            "title": remote.get("title"),
            "action": "blocked",
            "reason": blocked_reason,
        }
    return {
        "tag": tag,
        "version": remote.get("version"),
        "title": remote.get("title"),
        **rollback_plan(remote.get("schema_revision")),
    }


def install_version(tag: str, snapshot_name: str | None = None) -> dict:
    """Replace the app with the build under ``tag``, restoring ``snapshot_name`` when it needs one.

    A build with an older database layout cannot open this database, so the
    snapshot named by ``version_plan`` is unpacked, checked, and moved into
    place once the app has quit. The current database is snapshotted first so
    going forward again is possible.
    """
    if not is_packaged():
        raise UpdateBlocked("Earlier versions can only be installed in the Mac app.")
    from anteroom.database import engine
    from anteroom.services.backups import (
        BackupError,
        database_revision,
        list_snapshots,
        snapshot_quietly,
        stage_restore,
        take_snapshot,
    )
    from anteroom.services.packaged_updates import (
        PackagedUpdateError,
        fetch_version_build_info,
        install_packaged_version,
    )
    from anteroom.services.schema_migrations import SchemaError, database_path, needs_older_database

    with _operation_lock:
        if _operation_state["status"] in {"downloading", "installing"}:
            raise UpdateBlocked("An update is already in progress.")
        _operation_state.update(status="downloading", download_percent=0, sha=None, error=None)
    staged: Path | None = None
    try:
        try:
            remote = fetch_version_build_info(tag)
            blocked_reason = _pre_rename_rollback_reason(tag, remote)
            if blocked_reason:
                raise UpdateBlocked(blocked_reason)
            older = needs_older_database(remote.get("schema_revision"), engine)
        except (PackagedUpdateError, SchemaError) as exc:
            raise UpdateBlocked(str(exc)) from exc
        restore = None
        if older:
            snapshot = next((item for item in list_snapshots() if item.path.name == snapshot_name), None)
            if snapshot is None:
                raise UpdateBlocked("That version needs an earlier backup of your data. Choose it again to review which one.")
            database = database_path(engine)
            try:
                staged = stage_restore(snapshot, database)
                if database_revision(staged) != remote.get("schema_revision"):
                    raise UpdateBlocked(f"{snapshot.path.name} is not in that version's database layout.")
                take_snapshot("pre-rollback")
            except (BackupError, OSError) as exc:
                raise UpdateBlocked(f"Your data was left as it is: {exc}") from exc
            restore = (staged, database)
        else:
            snapshot_quietly("pre-rollback")
        try:
            result = install_packaged_version(
                tag,
                remote,
                restore_database=restore,
                progress_callback=lambda percent: _set_operation_state(download_percent=percent),
            )
        except PackagedUpdateError as exc:
            raise UpdateBlocked(str(exc)) from exc
        _set_operation_state(status="installing", download_percent=100, sha=result.get("sha"), error=None)
        return result
    except Exception as exc:
        if staged is not None:
            staged.unlink(missing_ok=True)
        _set_operation_state(status="error", download_percent=None, error=str(exc))
        raise


def preserve_dirty_tree(root: Path) -> Path | None:
    """Write uncommitted changes to a patch before an update discards them.

    Returns the patch path, or None when the tree was clean. Failing to write
    it is not worth blocking an update over, but it is worth logging.
    """
    try:
        dirty = dirty_files(root)
    except Exception:  # noqa: BLE001 - a tree we cannot read has nothing to save
        return None
    if not dirty:
        return None
    try:
        from anteroom.config import DATA_DIR

        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        target = Path(DATA_DIR) / "discarded-changes" / f"{root.name}-{stamp}.patch"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(_run(["git", "diff", "HEAD"], root) + "\n", encoding="utf-8")
        log.warning(
            "update discarding %s uncommitted file(s) in %s; saved to %s",
            len(dirty), root, target,
        )
        return target
    except Exception:  # noqa: BLE001
        log.warning("could not preserve uncommitted changes in %s", root, exc_info=True)
        return None


def apply_update_at(root: Path) -> dict:
    # An update is a hard reset onto the remote, and discarding local dirt is
    # the point. But it has taken a branch's worth of unpushed work with it, so
    # keep a copy first: the update still proceeds, and nothing is unrecoverable.
    preserved = preserve_dirty_tree(root)
    if not _is_dev():
        root = ensure_standalone_clone(root)
    fetch(root)
    remote_ref = _remote_ref()
    if _in_sync_with_remote(root, remote_ref):
        return {"ok": True, "updated": False, "sha": rev_parse(root, "HEAD")}
    pin_to_remote(root, remote_ref)
    sha = rev_parse(root, "HEAD")
    rebuilt = _rebuild_frontend(root)
    out = {"ok": True, "updated": True, "sha": sha, "rebuilt": rebuilt}
    if preserved:
        out["preserved_patch"] = str(preserved)
    return out


def _rebuild_frontend(root: Path) -> bool:
    """Rebuild the UI for the freshly pinned source.

    A failure here must not abort the update: the reset has already landed, and
    raising used to leave the install wedged — new backend, old bundle, and git
    in sync so no later update would ever retry the build. The bundle's stamp is
    now out of date instead, so the next launch rebuilds it.
    """
    studio = root / "anteroom"
    try:
        _run(["npm", "run", "build"], studio, timeout=BUILD_TIMEOUT_S)
        return True
    except (UpdateBlocked, subprocess.TimeoutExpired, OSError):
        log.warning("frontend rebuild failed after update; retrying at next launch", exc_info=True)
        return False


def schedule_restart(*, force: bool = False) -> None:
    if not force and _is_dev() and not is_packaged():
        return

    def _restart() -> None:
        time.sleep(1.0)
        if is_packaged():
            os._exit(0)
        os.execv(sys.executable, [sys.executable, *sys.argv])

    threading.Thread(target=_restart, daemon=True).start()
