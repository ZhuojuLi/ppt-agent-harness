"""Optional downloader for the full Font Awesome Free 5.15.1 SVG icon bundle with SHA-256 verification."""
from __future__ import annotations

import argparse
import hashlib
import sys
import urllib.request
from pathlib import Path

EXPECTED_SHA256 = "20a3ef6979bbe5e4de1afaecc703e1d34cbc5e3ceab36d378539506327692d72"
DEFAULT_URLS = (
    "https://use.fontawesome.com/releases/v5.15.1/js/all.js",
    "https://cdnjs.cloudflare.com/ajax/libs/font-awesome/5.15.1/js/all.min.js",
)
DEFAULT_DEST = Path(__file__).resolve().parents[1] / "ppt_agent" / "pptd_backend" / "fontawesome.all.min.js"


def sha256_bytes(data: bytes) -> str:
    """Return hex SHA-256 digest for raw bytes."""
    return hashlib.sha256(data).hexdigest()


def fetch_verified_bundle(urls: tuple[str, ...], expected_sha256: str, timeout: float = 30.0) -> bytes:
    """Download bundle from candidate URLs and verify exact SHA-256 match."""
    errors: list[str] = []
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "ppt-agent-harness-asset-fetcher/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = resp.read()
            digest = sha256_bytes(payload)
            if digest == expected_sha256.lower():
                return payload
            errors.append(f"{url}: sha256 mismatch (got {digest}, expected {expected_sha256})")
        except OSError as exc:
            errors.append(f"{url}: {type(exc).__name__}: {exc}")
    raise RuntimeError("Could not download verified Font Awesome bundle:\n  " + "\n  ".join(errors))


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for downloading or inspecting the Font Awesome icon bundle."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dest", type=Path, default=DEFAULT_DEST, help="Destination bundle path")
    parser.add_argument("--url", action="append", help="Override candidate download URL (repeatable)")
    parser.add_argument("--sha256", default=EXPECTED_SHA256, help="Expected SHA-256 hex digest")
    parser.add_argument("--timeout", type=float, default=30.0, help="HTTP request timeout in seconds")
    parser.add_argument(
        "--check-existing",
        action="store_true",
        help="Only check whether destination exists and report subset vs full SHA-256 status",
    )
    args = parser.parse_args(argv)

    dest: Path = args.dest.resolve()
    if args.check_existing:
        if not dest.is_file():
            print(f"missing: {dest}", file=sys.stderr)
            return 1
        data = dest.read_bytes()
        digest = sha256_bytes(data)
        kind = "full-verified" if digest == args.sha256.lower() else "compact-offline-subset"
        print(f"{dest}: {len(data)} bytes, sha256={digest} ({kind})")
        return 0

    urls = tuple(args.url) if args.url else DEFAULT_URLS
    payload = fetch_verified_bundle(urls, expected_sha256=args.sha256, timeout=args.timeout)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".js.tmp")
    tmp.write_bytes(payload)
    tmp.replace(dest)
    print(f"Installed verified full Font Awesome bundle ({len(payload)} bytes) -> {dest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
