#!/usr/bin/env python3
"""Verify Odoo Apps Store metadata, module boundaries, and leak-free localization files."""

import ast
import re
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

LOCALIZATION_MODULES = (
    "l10n_do_fiscal",
    "l10n_do_dgii_reports",
    "l10n_do_dgii_reports_enterprise",
    "l10n_do_pos",
    "l10n_do_pos_self_order",
)

EXPECTED_SUPPORT_EMAIL = "hello@indexa.do"
ALLOWED_ECF_APP_URL = "https://apps.odoo.com/apps/modules/20.0/l10n_do_timbro"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
BINARY_SUFFIXES = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".ico",
    ".webp",
    ".woff",
    ".woff2",
    ".ttf",
    ".pdf",
    ".zip",
    ".gpg",
}
IGNORED_DIRS = {".git", "node_modules", ".venv", "__pycache__", ".pytest_cache"}

FORBIDDEN_REGEX = re.compile(
    "|".join(
        [
            r"BEGIN [A-Z ]*PRIVATE KEY",
            r"ghp_",
            r"gho_",
            r"github_pat_",
            r"xoxb-",
            r"railway",
            r"attachment_object_storage",
            r"atiende_commerce",
            r"pos_outside_order_print",
        ]
    ),
    re.IGNORECASE,
)
TIMBRO_REGEX = re.compile(r"timbro", re.IGNORECASE)


class StoreCheckError(RuntimeError):
    """Raised when the repository fails Apps Store or boundary verification."""


def _check_icon(icon_path: Path, module: str) -> None:
    if not icon_path.is_file():
        raise StoreCheckError(f"{module}: missing static/description/icon.png")
    data = icon_path.read_bytes()
    if len(data) < 24 or not data.startswith(PNG_SIGNATURE):
        raise StoreCheckError(f"{module}: static/description/icon.png is not a valid PNG")
    width, height = struct.unpack(">II", data[16:24])
    if (width, height) != (256, 256):
        raise StoreCheckError(f"{module}: icon.png must be 256x256, found {width}x{height}")


def _check_store_html(index_path: Path, module: str) -> None:
    if not index_path.is_file():
        raise StoreCheckError(f"{module}: missing static/description/index.html")
    html = index_path.read_text(encoding="utf-8")
    if re.search(r"<script\b", html, re.IGNORECASE):
        raise StoreCheckError(f"{module}: static/description/index.html must not contain <script>")
    if re.search(r"https?://", html, re.IGNORECASE):
        raise StoreCheckError(f"{module}: static/description/index.html must not contain external http(s) links")
    expected_mailto = f"mailto:{EXPECTED_SUPPORT_EMAIL}"
    if expected_mailto.lower() not in html.lower():
        raise StoreCheckError(f"{module}: static/description/index.html must include {expected_mailto}")


def _check_manifest(manifest_path: Path, module: str) -> dict:
    manifest = ast.literal_eval(manifest_path.read_text(encoding="utf-8"))
    name = manifest.get("name", "")
    if not isinstance(name, str) or not name or len(name) > 25:
        raise StoreCheckError(f"{module}: manifest name must be 1-25 characters, got {name!r}")
    if not name.isascii() or re.search(r"indexa|odoo", name, re.IGNORECASE):
        raise StoreCheckError(f"{module}: manifest name breaks Odoo Apps Store rules: {name!r}")

    version = manifest.get("version", "")
    if not isinstance(version, str) or not version.startswith("20.0."):
        raise StoreCheckError(f"{module}: manifest version must start with '20.0.', got {version!r}")
    if manifest.get("license") != "LGPL-3":
        raise StoreCheckError(f"{module}: manifest license must be 'LGPL-3', got {manifest.get('license')!r}")
    if manifest.get("installable") is not True:
        raise StoreCheckError(f"{module}: manifest installable must be True")

    depends = manifest.get("depends", [])
    forbidden_deps = sorted(dep for dep in depends if TIMBRO_REGEX.search(dep) or FORBIDDEN_REGEX.search(dep))
    if forbidden_deps:
        raise StoreCheckError(f"{module}: forbidden dependencies {forbidden_deps}")
    return manifest


def _scan_text_files(root: Path) -> None:
    self_rel = Path("tools/check_store.py")
    for path in sorted(root.rglob("*")):
        if any(part in IGNORED_DIRS for part in path.parts):
            continue
        if path.is_symlink():
            raise StoreCheckError(f"Symlink is not allowed in repository: {path.relative_to(root)}")
        if not path.is_file():
            continue
        if path.suffix.lower() in BINARY_SUFFIXES:
            continue
        raw = path.read_bytes()
        if b"\x00" in raw:
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise StoreCheckError(f"Unexpected non-UTF-8 file: {path.relative_to(root)}") from exc

        rel = path.relative_to(root)
        if rel == self_rel:
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            sanitized = line.replace(ALLOWED_ECF_APP_URL, "")
            match = FORBIDDEN_REGEX.search(sanitized)
            if match:
                raise StoreCheckError(f"Forbidden pattern {match.group(0)!r} in {rel}:{lineno}")
            timbro_match = TIMBRO_REGEX.search(sanitized)
            if timbro_match:
                raise StoreCheckError(f"Forbidden reference {timbro_match.group(0)!r} in {rel}:{lineno}")


def verify_repository(root: Path = ROOT) -> None:
    found_modules = sorted(path.parent.name for path in root.glob("*/__manifest__.py"))
    if found_modules != sorted(LOCALIZATION_MODULES):
        raise StoreCheckError(f"Module set mismatch: expected {sorted(LOCALIZATION_MODULES)}, got {found_modules}")

    for module in LOCALIZATION_MODULES:
        mod_dir = root / module
        _check_manifest(mod_dir / "__manifest__.py", module)
        _check_icon(mod_dir / "static/description/icon.png", module)
        _check_store_html(mod_dir / "static/description/index.html", module)

    for required in ("Dockerfile", ".dockerignore", "README.md", "README.es.md", "LICENSE", ".gitignore"):
        if not (root / required).is_file():
            raise StoreCheckError(f"Repository is missing required file: {required}")

    _scan_text_files(root)


def main() -> int:
    try:
        verify_repository()
    except StoreCheckError as exc:
        print(f"Store check failed: {exc}", file=sys.stderr)
        return 1
    print("Store checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
