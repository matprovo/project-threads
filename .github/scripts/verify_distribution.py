"""Validate the exact Project Threads package before publishing it."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

ASSETS = (
    "dashboard/manifest.json",
    "dashboard/plugin_api.py",
    "desktop/plugin.js",
    "plugin.yaml",
    "scripts/project-inbox.py",
)
MAX_FILE_BYTES = 2 * 1024 * 1024
FORBIDDEN_NAMES = {".env", ".env.local", ".npmrc", "inbox.token", "state.db", "id_rsa", "id_ed25519"}
FORBIDDEN_SUFFIXES = {".pem", ".pfx", ".key", ".sqlite", ".sqlite3", ".db"}
TOKEN_PATTERNS = (
    re.compile(r"-{5}BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-{5}"),
    re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-(?:proj-|ant-api\d+-)?[A-Za-z0-9_-]{25,}|xox[baprs]-[A-Za-z0-9-]{20,}|AKIA[A-Z0-9]{16})\b"),
    re.compile(r"(?i)https?://[^\s/:]+:[^\s/@]+@"),
)

def tracked(raw: bytes) -> list[tuple[str, str]]:
    return [(entry.split(b"\t", 1)[0].decode().split()[0], entry.split(b"\t", 1)[1].decode())
            for entry in raw.split(b"\0") if entry]

def verify(root: Path, index: bytes) -> tuple[str, str]:
    texts: dict[str, str] = {}
    hashes: dict[str, str] = {}
    for mode, rel in tracked(index):
        p = root / rel
        if mode not in {"100644", "100755"} or not p.is_file() or p.is_symlink() or not p.resolve().is_relative_to(root):
            raise ValueError(f"Expected a regular source file: {rel}")
        if p.name.lower() in FORBIDDEN_NAMES or p.suffix.lower() in FORBIDDEN_SUFFIXES:
            raise ValueError(f"Local secret or data file in distribution: {rel}")
        if p.stat().st_size > MAX_FILE_BYTES:
            raise ValueError(f"Unexpected file size: {rel}")
        raw = p.read_bytes()
        text = raw.decode("utf-8")
        if any(rule.search(text) for rule in TOKEN_PATTERNS):
            raise ValueError(f"Credential-like content in {rel}")
        if rel in ASSETS:
            texts[rel] = text
            hashes[rel] = hashlib.sha256(raw).hexdigest()
    missing = set(ASSETS) - texts.keys()
    if missing:
        raise ValueError("Missing release assets: " + ", ".join(sorted(missing)))
    plugin = texts["plugin.yaml"]
    ver = re.findall(r"^version:[ \t]*([0-9]+\.[0-9]+\.[0-9]+)[ \t]*$", plugin, re.M)
    if len(ver) != 1 or not re.search(r"^name:[ \t]*hermes-projects[ \t]*$", plugin, re.M):
        raise ValueError("Expected one semantic version and the existing Hermes plugin identifier")
    desktop_version = re.findall(r"^export const VERSION = '([0-9]+\.[0-9]+\.[0-9]+)'", texts["desktop/plugin.js"], re.M)
    if desktop_version != ver:
        raise ValueError("Desktop version differs from plugin.yaml")
    dash = json.loads(texts["dashboard/manifest.json"])
    if dash.get("name") != "hermes-projects":
        raise ValueError("Dashboard plugin identifier changed")
    if re.search(r"^update_url:", plugin, re.M) or "update_url" in dash:
        raise ValueError("Expected native tracked Git updates for this distribution")
    return ver[0], "".join(f"{hashes[rel]}  {Path(rel).name}\n" for rel in ASSETS)

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--checksums", type=Path)
    args = ap.parse_args()
    ver, manifest = verify(Path.cwd().resolve(), sys.stdin.buffer.read())
    if args.checksums:
        args.checksums.write_text(manifest, encoding="utf-8")
    print(ver)

if __name__ == "__main__":
    main()
