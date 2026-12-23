#!/usr/bin/env python3
"""Verify the source-manifest integrity of this benchmark repository.

This is a file-integrity / metadata consistency check: it recomputes SHA-256
hashes against source-manifest.json and checks the license text. It is NOT an
authorship attestation — see justification.md for the origin/licensing
statement.

Checks:
  1. every file listed in source-manifest.json exists and its SHA-256 and size match;
  2. no authored file exists on disk that is not listed (generated evidence and
     local artefacts are excluded by the manifest's `excluded_from_manifest` list);
  3. the LICENSE is the MIT text; manifest metadata (origin, license, provenance)
     is present and consistent;
  4. a small secret-pattern scan over all text files is clean;
  5. every manifest path is relative (no absolute paths / parent traversal).

Usage:
    python verify_sources.py                # verify (exit 0 = OK)
    python verify_sources.py --write        # regenerate source-manifest.json
    python verify_sources.py --verbose

Exit code: 0 when everything checks out, 1 otherwise.
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MANIFEST = ROOT / "source-manifest.json"
LICENSE = ROOT / "LICENSE"

# Generated evidence is not part of the source manifest (it is produced by the
# commands recorded in verification-log.txt and can be regenerated).
DEFAULT_EXCLUDED = [
    "source-manifest.json",
    "verification-log.txt",
    "verification-artifacts/*",
    "matrix-results.json",
]

EXCLUDED_DIR_PREFIXES = (".git", ".venv", ".pgdata", ".scratch", "__pycache__", ".pytest_cache")
EXCLUDED_FILE_SUFFIXES = (".pyc", ".pyo", ".DS_Store")

SECRET_PATTERNS = [
    ("aws-access-key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("github-token", re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}")),
    ("private-key-block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("openai-style-key", re.compile(r"\bsk-[A-Za-z0-9]{20,}")),
    ("slack-token", re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}")),
]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def is_excluded(rel: str, patterns) -> bool:
    if rel == MANIFEST.name:
        return True
    parts = rel.split("/")
    dirs = parts[:-1]  # directory components only: `.gitignore` is a file, not `.git`
    if any(d == p or p.startswith(d) for p in dirs for d in EXCLUDED_DIR_PREFIXES):
        return True
    if rel.endswith(EXCLUDED_FILE_SUFFIXES) or rel.endswith(".DS_Store"):
        return True
    return any(fnmatch.fnmatch(rel, pat) for pat in patterns)


def iter_authored_files(excluded_patterns):
    out = []
    for path in sorted(ROOT.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(ROOT).as_posix()
        if is_excluded(rel, excluded_patterns):
            continue
        out.append(rel)
    return out


def role_for(rel: str) -> str:
    if rel.startswith("initial/"):
        return "starter-workspace"
    if rel.startswith("solution/"):
        return "reference-solution"
    if rel.startswith("variants/"):
        return "variant"
    if rel.startswith("verifier/"):
        return "verifier"
    if rel.startswith("scripts/"):
        return "tooling"
    if rel.startswith("verification-artifacts/"):
        return "evidence"
    return "docs"


def build_manifest() -> dict:
    excluded = DEFAULT_EXCLUDED + [
        "verification-artifacts/*",
        "matrix-results.json",
    ]
    seen = sorted(set(excluded))
    files = []
    for rel in iter_authored_files(seen):
        p = ROOT / rel
        files.append(
            {"path": rel, "sha256": sha256_file(p), "size": p.stat().st_size, "role": role_for(rel)}
        )
    return {
        "schema": "refundflow-source-manifest/1",
        "project": "clawhunt-19464-refundflow",
        "problem": "ClawHunt #19464 — Django + PostgreSQL multi-tenant refund approval bug fix",
        "repository": "https://github.com/723827783-stack/refundflow-django-benchmark",
        "generated_at": "2026-12-23T01:45:00Z",
        "license": "MIT",
        "license_file": "LICENSE",
        "copyright": "Copyright (c) 2026 RefundFlow Benchmark Authors",
        "origin": "original-synthetic",
        "provenance": (
            "All source code, tests, documentation and synthetic data in this repository were "
            "written from scratch for this benchmark item (ClawHunt #19464). No third-party "
            "code or data was copied or vendored. No real production data, personal data, "
            "credentials or private information is included. Released under the MIT License."
        ),
        "excluded_from_manifest": {
            "patterns": seen,
            "reason": (
                "source-manifest.json is the manifest itself; verification-log.txt, "
                "verification-artifacts/*.json and matrix-results.json are generated evidence "
                "reproducible via scripts/run_matrix.py; .git/.venv*/.pgdata/.scratch/__pycache__ "
                "are local environment artefacts."
            ),
        },
        "file_count": len(files),
        "total_bytes": sum(f["size"] for f in files),
        "files": files,
    }


def verify(verbose: bool = False) -> int:
    errors = []
    if not MANIFEST.exists():
        print("FAIL: source-manifest.json is missing (run: python verify_sources.py --write)")
        return 1

    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    excluded = list(DEFAULT_EXCLUDED) + list(
        manifest.get("excluded_from_manifest", {}).get("patterns", [])
    )

    # --- metadata ---------------------------------------------------------
    for key in ("schema", "project", "license", "origin", "provenance", "files"):
        if not manifest.get(key):
            errors.append(f"manifest metadata missing: {key}")
    if manifest.get("license") != "MIT":
        errors.append(f"manifest license is {manifest.get('license')!r}, expected 'MIT'")
    if manifest.get("origin") != "original-synthetic":
        errors.append(f"manifest origin is {manifest.get('origin')!r}")

    # --- LICENSE ----------------------------------------------------------
    if not LICENSE.exists():
        errors.append("LICENSE file is missing")
    else:
        text = LICENSE.read_text(encoding="utf-8")
        for needle in ("MIT License", "Permission is hereby granted", "Copyright (c)"):
            if needle not in text:
                errors.append(f"LICENSE does not look like the MIT text (missing {needle!r})")

    # --- files ------------------------------------------------------------
    entries = manifest.get("files", [])
    if not entries:
        errors.append("manifest has no files")
    listed = {}
    for e in entries:
        rel = e.get("path", "")
        if not rel or rel.startswith("/") or ".." in rel.split("/"):
            errors.append(f"unsafe manifest path: {rel!r}")
            continue
        listed[rel] = e
        p = ROOT / rel
        if not p.is_file():
            errors.append(f"missing file listed in manifest: {rel}")
            continue
        digest = sha256_file(p)
        size = p.stat().st_size
        if digest != e.get("sha256"):
            errors.append(f"sha256 mismatch: {rel} (manifest {e.get('sha256')[:12]}…, disk {digest[:12]}…)")
        if size != e.get("size"):
            errors.append(f"size mismatch: {rel} (manifest {e.get('size')}, disk {size})")

    on_disk = iter_authored_files(excluded)
    unlisted = sorted(set(on_disk) - set(listed))
    for rel in unlisted:
        errors.append(f"file on disk is not in the manifest: {rel}")

    # --- secret scan ------------------------------------------------------
    scanned = 0
    for rel in on_disk:
        p = ROOT / rel
        try:
            content = p.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        scanned += 1
        for name, pattern in SECRET_PATTERNS:
            m = pattern.search(content)
            if m:
                errors.append(f"possible secret ({name}) in {rel}: {m.group(0)[:24]!r}")

    if verbose or errors:
        for e in errors:
            print("  ERROR:", e)

    print("=" * 66)
    print("verify_sources.py — source manifest integrity check (sha256)")
    print("=" * 66)
    print("(file-integrity check only; not an authorship attestation)")
    print(f"manifest files:        {len(entries)}")
    print(f"files on disk:         {len(on_disk)}")
    print(f"bytes hashed:          {manifest.get('total_bytes', 0)}")
    print(f"sha256 verified:       {max(0, len(entries) - len([e for e in errors if 'mismatch' in e or 'missing' in e]))}/{len(entries)}")
    print(f"license:               {'MIT (ok)' if not any('LICENSE' in e for e in errors) else 'ERROR'}")
    print(f"secret scan:           {scanned} text files scanned, {len([e for e in errors if 'secret' in e])} findings")
    print(f"manifest origin tag:   {manifest.get('origin')}")
    if errors:
        print(f"RESULT: FAIL ({len(errors)} error(s))")
        return 1
    print("RESULT: OK — manifest hashes match; LICENSE is MIT; no secret patterns found")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--write", action="store_true", help="regenerate source-manifest.json from disk")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args(argv)

    if args.write:
        manifest = build_manifest()
        MANIFEST.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        print(f"wrote {MANIFEST.name}: {manifest['file_count']} files, {manifest['total_bytes']} bytes")
        return 0
    return verify(verbose=args.verbose)


if __name__ == "__main__":
    raise SystemExit(main())
