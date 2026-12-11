"""Update the Claude Desktop bundle: find the newest release, check it, hand it over.

Desktop updates only the extensions from its own directory, so a bundle installed
from a file stays on its version until someone installs a newer file. This does
the fetching and leaves the installing to Desktop: the checked file is opened as
if double-clicked, and Desktop shows its usual dialog. It never writes into the
extension's own folder, which Desktop manages and which holds the interpreter
this code is running on.
"""
from __future__ import annotations

import json
import os
import plistlib
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from collections.abc import Callable
from pathlib import Path

import httpx

from archicad_mcp.ask import Answer, ConfirmStep, Outcome, declined_reply, mark
from archicad_mcp.tapir_install.release import (
    Asset,
    InstallError,
    certificate_advice,
    download,
    make_client,
    verify,
)

RELEASES_URL = "https://github.com/alesdev88/Archicad-MCP/releases"
LATEST_API_URL = "https://api.github.com/repos/alesdev88/Archicad-MCP/releases/latest"
# The names scripts/build_bundle.py gives its targets. An Intel Mac has no bundle
# to be running from, so the machine type does not need asking.
_TARGETS = {"darwin": "darwin-arm64", "win32": "win32"}


@dataclass(frozen=True)
class _Latest:
    version: str
    page: str
    asset: Asset


def bundle_version(prefix: Path | None = None) -> str | None:
    """The installed bundle's version, or None when not running from a bundle.

    A bundle runs on its own interpreter at <bundle>/runtime, beside the manifest
    Desktop installed. The folder name matters: a dev checkout also has a
    manifest.json next to its .venv, and that one says nothing about what is
    installed.
    """
    prefix = Path(prefix or sys.prefix)
    manifest = prefix.parent / "manifest.json"
    if prefix.name != "runtime" or not manifest.is_file():
        return None
    return json.loads(manifest.read_text(encoding="utf-8"))["version"]


def _version_key(version: str) -> tuple[int, ...]:
    if re.fullmatch(r"\d+\.\d+\.\d+", version) is None:
        raise InstallError(f"Cannot compare version '{version}' with another: it is not "
                           f"x.y.z. Releases are listed at {RELEASES_URL}.")
    return tuple(int(part) for part in version.split("."))


def _fetch_latest(client: httpx.Client, platform: str) -> _Latest:
    try:
        response = client.get(LATEST_API_URL,
                              headers={"Accept": "application/vnd.github+json"})
        response.raise_for_status()
        data = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise InstallError(f"Could not read the latest release from GitHub ({exc}). "
                           f"Releases are listed at {RELEASES_URL}."
                           f"{certificate_advice(exc)}") from exc
    version = data["tag_name"].removeprefix("v")
    _version_key(version)
    page = data["html_url"]
    name = f"archicad-mcp-{version}-{_TARGETS[platform]}.mcpb"
    raw = next((a for a in data["assets"] if a["name"] == name), None)
    if raw is None:
        raise InstallError(f"Release {version} has no {name} yet. "
                           f"Check again later, or see {page}.")
    digest = raw.get("digest") or ""
    if not digest.startswith("sha256:"):
        raise InstallError(f"GitHub gives no sha256 digest for {name}, so a download could "
                           f"not be checked. Install it by hand from {page}.")
    return _Latest(version, page, Asset(name, raw["size"], digest.removeprefix("sha256:"),
                                        raw["browser_download_url"]))


def _clear(folder: Path) -> None:
    for old in folder.glob("*.mcpb"):
        old.unlink(missing_ok=True)


def _fetch_bundle(asset: Asset, folder: Path, client: httpx.Client) -> Path:
    """The checked file in folder, which then holds nothing else of ours."""
    try:
        folder.mkdir(parents=True, exist_ok=True)
        _clear(folder)
        path = download(asset, folder, client)
        verify(path, asset)
    except InstallError:
        _clear(folder)
        raise
    except OSError as exc:
        raise InstallError(f"Could not save {asset.name} in {folder}: {exc}. "
                           "Nothing was installed.") from exc
    return path


DESKTOP_BUNDLE_ID = "com.anthropic.claudefordesktop"
# Far more parents than a server has; it is what ends a process table that loops.
_MAX_PARENTS = 16


def _parent(pid: int) -> tuple[int, str] | None:
    """The parent's pid and this process's executable, as ps tells them on macOS."""
    try:
        done = subprocess.run(["ps", "-o", "ppid=,comm=", "-p", str(pid)],
                              check=False, capture_output=True, text=True)
    except (OSError, subprocess.SubprocessError):
        return None
    ppid, _, executable = (done.stdout or "").strip().partition(" ")
    if not ppid.isdigit() or not executable.strip():
        return None
    return int(ppid), executable.strip()


def _bundle_id(app: Path) -> str | None:
    try:
        with (app / "Contents" / "Info.plist").open("rb") as f:
            return plistlib.load(f).get("CFBundleIdentifier")
    except (OSError, ValueError, plistlib.InvalidFileException):
        return None


def host_app(pid: int | None = None, *,
             parent: Callable[[int], tuple[int, str] | None] = _parent) -> Path | None:
    """The Claude Desktop app this server runs in, on macOS; None when it cannot be told.

    Two installs of Claude Desktop (a personal and a work one) are the same
    application to macOS, so a plain open of an .mcpb goes to whichever is the
    default handler, and the update lands in the other Claude. The server is a
    child of the app that started it, so the app is read from its parents. An
    .app that is not Claude Desktop is passed over: Claude Code is one, and so
    is a terminal.
    """
    pid = os.getpid() if pid is None else pid
    for _ in range(_MAX_PARENTS):
        found = parent(pid)
        if found is None:
            return None
        pid, executable = found
        head, marker, _ = executable.partition(".app/Contents/")
        if marker:
            app = Path(head + ".app")
            if _bundle_id(app) == DESKTOP_BUNDLE_ID:
                return app
        if pid <= 1:
            return None
    return None


def open_bundle(path: Path, platform: str) -> Path | None:
    """Open the file for Claude Desktop to install; the app it went to, when known.

    On macOS that is the app this server runs in. Without one, or when it will
    not take the file, and on Windows, the file goes to its system handler, the
    same as double-clicking it, and the answer is None.
    """
    if platform == "win32":
        os.startfile(str(path))
        return None
    app = host_app()
    if app is not None:
        try:
            subprocess.run(["open", "-a", str(app), str(path)], check=True,
                           capture_output=True)
            return app
        except (OSError, subprocess.SubprocessError):
            pass
    subprocess.run(["open", str(path)], check=True, capture_output=True)
    return None


def run(confirm: bool = False, *, ask: ConfirmStep | None = None, prefix: Path | None = None,
        client: httpx.Client | None = None, platform: str | None = None,
        folder: Path | None = None) -> dict:
    """Report what an update would do; with confirm, fetch it and open Desktop's dialog."""
    installed = bundle_version(prefix)
    if installed is None:
        return {"installed_as_bundle": False,
                "next_step": ("This server was not installed as a Claude Desktop bundle, so "
                              "there is nothing to open. If uv installed it, run: "
                              "uv tool upgrade archicad-mcp-server")}
    platform = platform or sys.platform
    # A fixed folder, so the 60 MB file stays in one place and the next run clears
    # it. It has to outlive this call, because Desktop reads the file after it.
    # The temp folder belongs to the user on both platforms a bundle runs on.
    folder = folder or Path(tempfile.gettempdir()) / "archicad-mcp-update"
    own_client = client is None
    client = client or make_client()
    try:
        latest = _fetch_latest(client, platform)
        result = {"installed_as_bundle": True, "installed_version": installed,
                  "latest_version": latest.version, "release_page": latest.page,
                  "dry_run": not confirm,
                  "update_available": _version_key(latest.version) > _version_key(installed)}
        if not result["update_available"]:
            return {**result, "next_step": "Nothing to update."}
        result |= {"bundle_file": latest.asset.name,
                   "size_mb": round(latest.asset.size / 1_000_000, 1)}
        if not confirm:
            return {**result, "next_step": (
                "Call again with confirm=true to download it, check its sha256 and open "
                "Claude Desktop's install dialog.")}
        answer = (ask(lambda: (
            f"Update the Archicad MCP extension from {installed} to {latest.version} "
            f"({result['size_mb']} MB)? Claude Desktop then shows its install dialog; "
            "nothing is installed until you accept it there."))
            if ask is not None else Answer(Outcome.UNAVAILABLE))
        if not answer.proceeds:
            return declined_reply(answer)
        path = _fetch_bundle(latest.asset, folder, client)
    finally:
        if own_client:
            client.close()
    result |= {"sha256_checked": True, "downloaded_to": str(path)}
    try:
        app = open_bundle(path, platform)
    except (OSError, subprocess.SubprocessError) as exc:
        return {**result, "opened": False, "next_step": (
            f"The file is downloaded and checked, but opening it failed ({exc}). Double-click "
            f"{path}, or drag it onto Claude Desktop's extensions page (Settings > Desktop app > "
            "Manage next to Extensions; Settings > Extensions in older versions).")}
    if app is not None:
        result["opened_in"] = str(app)
    return mark({**result, "opened": True, "next_step": (
        f"{app.stem if app is not None else 'Claude Desktop'} should now show its install "
        "dialog. Nothing is installed until you accept it there. Afterwards, check that "
        "the Office rules folder is still set.")}, answer)
