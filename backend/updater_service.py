"""In-app self-updater checking and pulling updates from GitHub (truitaderiu/karaoke-studio).

Preserves user data (data/) and local Python environment (.venv/) at all times.
"""

from __future__ import annotations

import hashlib
import importlib.util
import logging
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
from pathlib import Path
from typing import Any, Optional

import httpx

logger = logging.getLogger(__name__)

GITHUB_REPO = "truitaderiu/karaoke-studio"
GITHUB_BRANCH = "main"
GITHUB_REPO_URL = f"https://github.com/{GITHUB_REPO}"
GITHUB_COMMIT_API = f"https://api.github.com/repos/{GITHUB_REPO}/commits/{GITHUB_BRANCH}"
GITHUB_VERSION_URL = f"https://raw.githubusercontent.com/{GITHUB_REPO}/{GITHUB_BRANCH}/VERSION"
GITHUB_TARBALL_URL = f"https://api.github.com/repos/{GITHUB_REPO}/tarball/{GITHUB_BRANCH}"

BASE_DIR = Path(__file__).resolve().parent.parent
VERSION_FILE = BASE_DIR / "VERSION"
REQ_FILE = BASE_DIR / "requirements.txt"

_UPDATE_LOCK = threading.Lock()
_SYNC_ENTRIES = (
    "backend",
    "frontend",
    "scripts",
    "desktop_app.py",
    "start.sh",
    "install.sh",
    "setup_mac.sh",
    "requirements.txt",
    "VERSION",
    "README.md",
    "PRODUCT.md",
    "DESIGN.md",
)
_HEADERS = {
    "User-Agent": "KaraokeStudio-Updater/1.0",
    "Accept": "application/vnd.github+json",
}


def read_local_version() -> str:
    try:
        v = VERSION_FILE.read_text(encoding="utf-8").strip()
        return v or "1.0.0"
    except Exception:
        return "1.0.0"


def _git_cmd(*args: str, timeout: int = 20) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(BASE_DIR),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def get_local_info() -> dict[str, Any]:
    is_git = (BASE_DIR / ".git").exists()
    local_sha = ""
    short_sha = ""
    if is_git:
        res_full = _git_cmd("rev-parse", "HEAD")
        if res_full.returncode == 0:
            local_sha = res_full.stdout.strip()
            short_sha = local_sha[:7]
    return {
        "current_version": read_local_version(),
        "is_git_repo": is_git,
        "local_sha": local_sha,
        "local_short_sha": short_sha,
        "repo_url": GITHUB_REPO_URL,
    }


def _file_sha256(path: Path) -> str:
    if not path.exists():
        return ""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _parse_semver(ver: str) -> tuple[int, ...]:
    nums = []
    for part in (ver or "0").strip().lstrip("v").split("."):
        try:
            nums.append(int(part))
        except ValueError:
            nums.append(0)
    return tuple(nums)


async def check_app_update() -> dict[str, Any]:
    """Check GitHub for newer commits or version bumps."""
    local = get_local_info()
    latest_version = local["current_version"]
    remote_sha = ""
    remote_short = ""
    commit_message = ""
    commit_date = ""

    async with httpx.AsyncClient(timeout=12.0, headers=_HEADERS, follow_redirects=True) as client:
        resp = await client.get(GITHUB_COMMIT_API)
        if resp.status_code == 404:
            raise RuntimeError("No s'ha trobat el repositori de GitHub o és privat.")
        if resp.status_code != 200:
            raise RuntimeError(f"GitHub ha respost amb HTTP {resp.status_code}.")
        commit_data = resp.json()
        remote_sha = (commit_data.get("sha") or "").strip()
        remote_short = remote_sha[:7]
        commit_obj = commit_data.get("commit") or {}
        commit_message = (commit_obj.get("message") or "").splitlines()[0].strip()
        commit_date = ((commit_obj.get("author") or {}).get("date") or "").strip()

        try:
            v_resp = await client.get(GITHUB_VERSION_URL)
            if v_resp.status_code == 200 and v_resp.text.strip():
                latest_version = v_resp.text.strip()
        except Exception:
            pass

    if local["is_git_repo"] and local["local_sha"] and remote_sha:
        update_available = remote_sha != local["local_sha"]
    else:
        update_available = _parse_semver(latest_version) > _parse_semver(local["current_version"])

    return {
        **local,
        "latest_version": latest_version,
        "remote_sha": remote_sha,
        "remote_short_sha": remote_short,
        "commit_message": commit_message,
        "commit_date": commit_date,
        "update_available": update_available,
    }


def _copy_tarball_contents(src_root: Path) -> None:
    for entry in _SYNC_ENTRIES:
        src = src_root / entry
        if not src.exists():
            continue
        dst = BASE_DIR / entry
        if src.is_dir():
            shutil.copytree(src, dst, dirs_exist_ok=True)
        else:
            shutil.copy2(src, dst)


def _find_uv_bin() -> Optional[str]:
    found = shutil.which("uv")
    if found:
        return found
    for candidate in (Path.home() / ".local" / "bin" / "uv", Path.home() / ".cargo" / "bin" / "uv"):
        if candidate.exists():
            return str(candidate)
    return None


def _pip_install(args: list[str], timeout: int = 300) -> subprocess.CompletedProcess[str]:
    if importlib.util.find_spec("pip") is not None:
        cmd = [sys.executable, "-m", "pip", "install", *args]
    else:
        uv_bin = _find_uv_bin()
        if not uv_bin:
            raise RuntimeError("No s'ha trobat ni pip ni uv per actualitzar les dependències.")
        cmd = [uv_bin, "pip", "install", "--python", sys.executable, *args]
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def apply_app_update() -> dict[str, Any]:
    """Pull/download latest code from GitHub without touching data/ or .venv/."""
    if not _UPDATE_LOCK.acquire(blocking=False):
        raise RuntimeError("Ja hi ha una actualització en curs.")
    try:
        req_before = _file_sha256(REQ_FILE)
        version_before = _file_sha256(VERSION_FILE)
        build_script = BASE_DIR / "scripts" / "build_mac_app.py"
        build_before = _file_sha256(build_script)

        local = get_local_info()
        if local["is_git_repo"]:
            fetch_res = _git_cmd("fetch", "origin", GITHUB_BRANCH, timeout=45)
            if fetch_res.returncode != 0:
                raise RuntimeError(f"Error en git fetch: {(fetch_res.stderr or fetch_res.stdout).strip()[:300]}")
            pull_res = _git_cmd("pull", "--ff-only", "origin", GITHUB_BRANCH, timeout=45)
            if pull_res.returncode != 0:
                detail = (pull_res.stderr or pull_res.stdout).strip()[:300]
                raise RuntimeError(f"No s'ha pogut actualitzar automàticament (canvis locals?): {detail}")
        else:
            with httpx.Client(timeout=60.0, headers=_HEADERS, follow_redirects=True) as client:
                resp = client.get(GITHUB_TARBALL_URL)
                if resp.status_code != 200:
                    raise RuntimeError(f"Error descarregant l'actualització (HTTP {resp.status_code}).")
                tar_bytes = resp.content

            with tempfile.TemporaryDirectory(prefix="karaoke_upd_") as tmp_str:
                tmp_tar = Path(tmp_str) / "repo.tar.gz"
                tmp_tar.write_bytes(tar_bytes)
                extract_dir = Path(tmp_str) / "ext"
                extract_dir.mkdir(parents=True, exist_ok=True)
                with tarfile.open(tmp_tar, "r:gz") as tf:
                    tf.extractall(extract_dir)
                roots = [p for p in extract_dir.iterdir() if p.is_dir()]
                if not roots:
                    raise RuntimeError("L'arxiu d'actualització és buit.")
                _copy_tarball_contents(roots[0])

        req_after = _file_sha256(REQ_FILE)
        deps_updated = False
        if req_before != req_after and REQ_FILE.exists():
            r1 = _pip_install(["-r", str(REQ_FILE)])
            r2 = _pip_install(["--no-deps", "audio-separator>=0.45"]) if r1.returncode == 0 else r1
            deps_updated = r1.returncode == 0 and r2.returncode == 0
            if not deps_updated:
                failed = r1 if r1.returncode != 0 else r2
                logger.warning("pip install after update failed: %s", (failed.stderr or failed.stdout)[-300:])

        build_after = _file_sha256(build_script)
        version_after = _file_sha256(VERSION_FILE)
        app_rebuilt = False
        if (build_before != build_after or version_before != version_after) and build_script.exists() and sys.platform == "darwin":
            b_res = subprocess.run(
                [sys.executable, str(build_script)],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            app_rebuilt = b_res.returncode == 0

        after_info = get_local_info()
        return {
            "updated": True,
            "current_version": after_info["current_version"],
            "local_sha": after_info["local_sha"],
            "local_short_sha": after_info["local_short_sha"],
            "deps_updated": deps_updated,
            "app_rebuilt": app_rebuilt,
            "restart_required": True,
        }
    finally:
        _UPDATE_LOCK.release()
