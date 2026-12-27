#!/usr/bin/env python3
"""Query LineageOS download API for the latest official build of a device."""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, cast

DEFAULT_DEVICE = "erhai"
API_URL_TEMPLATE = "https://download.lineageos.org/api/v2/devices/{device}/builds"
REQUIRED_IMAGES = ("boot.img", "init_boot.img")


def _parse_builds_payload(raw_data: object, source: str) -> list[dict[str, Any]]:
    payload: object = raw_data
    if isinstance(raw_data, dict):
        raw_dict = cast(dict[str, Any], raw_data)
        if "response" in raw_dict:
            payload = raw_dict["response"]

    if not isinstance(payload, list):
        raise RuntimeError(
            f"Unexpected JSON response type from {source}: {type(payload).__name__}"
        )

    result: list[dict[str, Any]] = []
    for item in cast(list[object], payload):
        if not isinstance(item, dict):
            raise RuntimeError(
                f"Unexpected build entry type from {source}: {type(item).__name__}"
            )
        result.append(cast(dict[str, Any], item))
    return result


def fetch_builds(device: str, timeout: int = 30) -> list[dict[str, Any]]:
    url = API_URL_TEMPLATE.format(device=device)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "ErhaiKernel-Builder/1.0 (+https://github.com)",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw: str = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"LineageOS API HTTP {exc.code} for {url}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"LineageOS API request failed for {url}: {exc}") from exc

    return _parse_builds_payload(json.loads(raw), url)


def load_builds_from_file(path: Path) -> list[dict[str, Any]]:
    return _parse_builds_payload(
        json.loads(path.read_text(encoding="utf-8")), str(path)
    )


def select_latest_build(builds: list[dict[str, Any]]) -> dict[str, Any]:
    if not builds:
        raise RuntimeError("No LineageOS builds returned by API")
    return max(builds, key=lambda b: int(b.get("datetime", 0)))


def find_image(files: list[dict[str, Any]], filename: str) -> dict[str, Any]:
    for entry in files:
        if entry.get("filename") == filename:
            url = entry.get("url")
            sha256 = entry.get("sha256")
            if not url or not sha256:
                raise RuntimeError(
                    f"Entry for {filename} is missing url or sha256: {entry}"
                )
            return {
                "filename": filename,
                "url": str(url),
                "sha256": str(sha256).lower(),
                "size": int(entry.get("size", 0)),
            }
    available = [str(f.get("filename", "")) for f in files]
    raise RuntimeError(
        f"Required image '{filename}' not found in build files. Available: {available}"
    )


def extract_metadata(
    device: str, build: dict[str, Any], append_datetime: bool = False
) -> dict[str, Any]:
    version = str(build.get("version", "")).strip()
    date = str(build.get("date", "")).strip()
    dt = int(build.get("datetime", 0))
    build_type = str(build.get("type", "")).strip()
    raw_files: object = build.get("files")
    files: list[dict[str, Any]] = []
    if raw_files is not None:
        if not isinstance(raw_files, list):
            raise RuntimeError(
                f"Unexpected 'files' type in build entry: {type(raw_files).__name__}"
            )
        for item in cast(list[object], raw_files):
            if not isinstance(item, dict):
                raise RuntimeError(
                    f"Unexpected file entry type in build entry: {type(item).__name__}"
                )
            files.append(cast(dict[str, Any], item))
    raw_patch: object = build.get("os_patch_level") or next(
        (entry.get("os_patch_level") for entry in files if entry.get("os_patch_level")),
        "",
    )
    os_patch_level = str(raw_patch).strip()

    if not version or not date or not dt:
        raise RuntimeError(f"Build entry missing version/date/datetime: {build}")

    date_compact = date.replace("-", "")
    if len(date_compact) != 8 or not date_compact.isdigit():
        raise RuntimeError(f"Unexpected build date format: {date!r}")

    boot_img = find_image(files, "boot.img")
    init_boot_img = find_image(files, "init_boot.img")

    kernel_branch = f"lineage-{version}"
    build_id = f"{version}-{date_compact}-{dt}"
    release_tag = f"{device}-los-{version}-{date_compact}"
    if append_datetime:
        release_tag = f"{release_tag}-{dt}"

    return {
        "device": device,
        "version": version,
        "date": date,
        "date_compact": date_compact,
        "datetime": dt,
        "type": build_type,
        "os_patch_level": os_patch_level,
        "kernel_branch": kernel_branch,
        "build_id": build_id,
        "release_tag": release_tag,
        "boot_img": boot_img,
        "init_boot_img": init_boot_img,
    }


def write_github_outputs(path: Path, meta: dict[str, Any]) -> None:
    lines = [
        f"device={meta['device']}",
        f"los_version={meta['version']}",
        f"los_date={meta['date']}",
        f"los_date_compact={meta['date_compact']}",
        f"los_datetime={meta['datetime']}",
        f"los_type={meta['type']}",
        f"os_patch_level={meta['os_patch_level']}",
        f"kernel_branch={meta['kernel_branch']}",
        f"build_id={meta['build_id']}",
        f"release_tag={meta['release_tag']}",
        f"boot_url={meta['boot_img']['url']}",
        f"boot_sha256={meta['boot_img']['sha256']}",
        f"boot_size={meta['boot_img']['size']}",
        f"init_boot_url={meta['init_boot_img']['url']}",
        f"init_boot_sha256={meta['init_boot_img']['sha256']}",
        f"init_boot_size={meta['init_boot_img']['size']}",
    ]
    with path.open("a", encoding="utf-8") as fh:
        for line in lines:
            if "\n" in line or "\r" in line:
                raise RuntimeError(
                    f"Unexpected newline in GitHub output line: {line!r}"
                )
            fh.write(line + "\n")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Fetch latest LineageOS build metadata for a target device."
    )
    parser.add_argument(
        "--device",
        default=DEFAULT_DEVICE,
        help=f"LineageOS device codename (default: {DEFAULT_DEVICE})",
    )
    parser.add_argument(
        "--input-json",
        type=Path,
        help="Read API JSON payload from a local file instead of fetching from network.",
    )
    parser.add_argument(
        "--github-output",
        type=Path,
        default=(
            Path(os.environ["GITHUB_OUTPUT"])
            if os.environ.get("GITHUB_OUTPUT")
            else None
        ),
        help="Path to GitHub Actions output file ($GITHUB_OUTPUT).",
    )
    parser.add_argument(
        "--metadata-out",
        type=Path,
        help="Write normalized metadata JSON to this path.",
    )
    parser.add_argument(
        "--append-datetime",
        action="store_true",
        help="Append build datetime to release_tag (useful for same-date rebuilds).",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=30,
        help="HTTP request timeout in seconds (default: 30).",
    )
    args = parser.parse_args()

    builds = (
        load_builds_from_file(args.input_json)
        if args.input_json is not None
        else fetch_builds(args.device, timeout=args.timeout)
    )
    latest = select_latest_build(builds)
    meta = extract_metadata(args.device, latest, append_datetime=args.append_datetime)

    if args.metadata_out is not None:
        args.metadata_out.parent.mkdir(parents=True, exist_ok=True)
        args.metadata_out.write_text(
            json.dumps(meta, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    if args.github_output is not None:
        write_github_outputs(args.github_output, meta)

    print(json.dumps(meta, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
