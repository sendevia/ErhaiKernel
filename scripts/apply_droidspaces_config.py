#!/usr/bin/env python3
"""Apply and verify Droidspaces GKI (5.4+) kernel configuration options.

Can parse the live `## GKI kernels (5.4 and newer)` section directly from a
freshly cloned `ravindu644/Droidspaces-OSS` `Documentation/Kernel-Configuration.md`
so option updates upstream are picked up automatically on every build.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

FALLBACK_REQUIRED_OPTIONS = (
    # IPC
    "CONFIG_SYSVIPC",
    "CONFIG_POSIX_MQUEUE",
    # Namespaces
    "CONFIG_IPC_NS",
    "CONFIG_PID_NS",
    # Hardware access
    "CONFIG_DEVTMPFS",
    # NAT mode
    "CONFIG_NETFILTER_XT_MATCH_ADDRTYPE",
)

FALLBACK_OPTIONAL_OPTIONS = (
    # Unprivileged containers, Allow Sandboxing and Docker
    "CONFIG_USER_NS",
    # IPv6 in NAT mode
    "CONFIG_IP6_NF_NAT",
    "CONFIG_IP6_NF_TARGET_MASQUERADE",
    # Macvlan mode
    "CONFIG_MACVLAN",
    # UFW
    "CONFIG_IP_NF_TARGET_REJECT",
    "CONFIG_IP6_NF_TARGET_REJECT",
    "CONFIG_NETFILTER_XT_TARGET_LOG",
    "CONFIG_NETFILTER_XT_MATCH_RECENT",
    # Fail2Ban
    "CONFIG_IP_SET",
    "CONFIG_IP_SET_HASH_IP",
    "CONFIG_IP_SET_HASH_NET",
    "CONFIG_NETFILTER_XT_SET",
    # NixOS
    "CONFIG_TMPFS_POSIX_ACL",
    "CONFIG_TMPFS_XATTR",
)

HARD_FORBIDDEN_OPTIONS = (
    # Break GKI kABI unless all vendor_boot/vendor_dlkm/system_dlkm modules are rebuilt
    "CONFIG_CFS_BANDWIDTH",
    "CONFIG_CGROUP_PIDS",
)

SANITY_CORE_REQUIRED = {
    "CONFIG_SYSVIPC",
    "CONFIG_POSIX_MQUEUE",
    "CONFIG_IPC_NS",
    "CONFIG_PID_NS",
    "CONFIG_DEVTMPFS",
}

BASELINE_REQUIRED_OPTIONS = (
    "CONFIG_MODVERSIONS",
    "CONFIG_KPROBES",
    "CONFIG_KALLSYMS_ALL",
)

KSU_BUILTIN_OPTIONS = (
    "CONFIG_KSU",
    "CONFIG_KPM",
)


def _dedupe(items: list[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return tuple(out)


def _extract_fenced_blocks(section: str) -> list[str]:
    """Extract all top-level fenced code blocks cleanly line-by-line."""
    blocks: list[str] = []
    in_fence = False
    current: list[str] = []
    for raw_line in section.splitlines():
        stripped = raw_line.strip()
        if stripped.startswith("```"):
            if in_fence:
                blocks.append("\n".join(current))
                current = []
                in_fence = False
            else:
                in_fence = True
            continue
        if in_fence:
            current.append(raw_line)
    return blocks


def parse_droidspaces_gki_doc(
    doc_path: Path,
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """Parse required, optional, and forbidden GKI config symbols from Kernel-Configuration.md."""
    if not doc_path.is_file():
        raise RuntimeError(f"Droidspaces doc not found: {doc_path}")

    text = doc_path.read_text(encoding="utf-8")
    sec_match = re.search(r"^##\s+GKI kernels.*$", text, re.MULTILINE)
    if not sec_match:
        raise RuntimeError(f"Could not locate '## GKI kernels' section in {doc_path}")

    rest = text[sec_match.end() :]
    next_sec = re.search(r"^##\s+", rest, re.MULTILINE)
    section = rest[: next_sec.start()] if next_sec else rest

    # Locate the fenced code block containing the GKI options
    blocks: list[str] = _extract_fenced_blocks(section)
    target_block: str | None = None
    for block in blocks:
        if "CONFIG_SYSVIPC=y" in block and "CONFIG_PID_NS=y" in block:
            target_block = block
            break

    if target_block is None:
        raise RuntimeError(
            f"Could not locate GKI config options code block in {doc_path}."
        )

    required: list[str] = []
    optional: list[str] = []
    forbidden: list[str] = list(HARD_FORBIDDEN_OPTIONS)
    mode = "required"

    for raw in target_block.splitlines():
        line = raw.strip()
        if not line:
            continue
        if re.search(r"^#\s*everything below is optional", line, re.IGNORECASE):
            mode = "optional"
            continue

        m_enabled = re.match(r"^(CONFIG_[A-Z0-9_]+)=y$", line)
        if m_enabled:
            sym = m_enabled.group(1)
            if mode == "required":
                required.append(sym)
            else:
                optional.append(sym)
            continue

        m_commented = re.match(r"^#\s*(CONFIG_[A-Z0-9_]+)=y$", line)
        if m_commented:
            forbidden.append(m_commented.group(1))

    missing_core = SANITY_CORE_REQUIRED.difference(required)
    if missing_core:
        raise RuntimeError(
            f"Parsed Droidspaces GKI doc is missing core required options: {sorted(missing_core)}"
        )

    return _dedupe(required), _dedupe(optional), _dedupe(forbidden)


def parse_extra_configs(raw: str | None) -> list[tuple[str, str]]:
    """Parse space/comma-separated CONFIG_FOO=y|m|n overrides."""
    if not raw or not raw.strip():
        return []
    pairs: list[tuple[str, str]] = []
    for token in re.split(r"[\s,]+", raw.strip()):
        if not token:
            continue
        m = re.match(r"^(CONFIG_[A-Z0-9_]+)=([ymn])$", token)
        if not m:
            raise RuntimeError(
                f"Invalid extra config token '{token}'. Expected format CONFIG_NAME=y|m|n."
            )
        pairs.append((m.group(1), m.group(2)))
    return pairs


def set_config_value(
    lines: list[str], symbol: str, value: str
) -> tuple[list[str], str]:
    """Ensure `symbol=value` (or `# symbol is not set` for 'n'). Returns (updated_lines, action)."""
    pattern_set = re.compile(rf"^{re.escape(symbol)}=(.*)$")
    pattern_unset = re.compile(rf"^# {re.escape(symbol)} is not set$")

    new_lines: list[str] = []
    found = False
    action = "added"

    def _fmt(val: str, eol: str) -> str:
        if val == "n":
            return f"# {symbol} is not set{eol}"
        return f"{symbol}={val}{eol}"

    for line in lines:
        stripped = line.rstrip("\r\n")
        eol = line[len(stripped) :]
        m_set = pattern_set.match(stripped)
        m_unset = pattern_unset.match(stripped)

        if m_set:
            if not found:
                old_val = m_set.group(1)
                if old_val == value:
                    action = "unchanged"
                    new_lines.append(line)
                else:
                    action = f"changed({old_val}->{value})"
                    new_lines.append(_fmt(value, eol))
                found = True
        elif m_unset:
            if not found:
                if value == "n":
                    action = "unchanged"
                    new_lines.append(line)
                else:
                    action = f"enabled(unset->{value})"
                    new_lines.append(_fmt(value, eol))
                found = True
        else:
            new_lines.append(line)

    return new_lines, action


def load_option_sets(
    doc_path: Path | None,
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], str]:
    if doc_path is not None:
        req, opt, forb = parse_droidspaces_gki_doc(doc_path)
        return req, opt, forb, str(doc_path)
    return (
        FALLBACK_REQUIRED_OPTIONS,
        FALLBACK_OPTIONAL_OPTIONS,
        HARD_FORBIDDEN_OPTIONS,
        "built-in fallback",
    )


def apply_defconfig(
    defconfig: Path,
    doc_path: Path | None,
    include_optional: bool,
    enable_ksu_builtin: bool,
    extra_configs_raw: str | None,
) -> None:
    if not defconfig.is_file():
        raise RuntimeError(f"Defconfig not found: {defconfig}")

    required_opts, optional_opts, forbidden_opts, source_label = load_option_sets(
        doc_path
    )
    print(f"[i] Loaded Droidspaces GKI options from: {source_label}")
    print(
        f"[i] Counts: required={len(required_opts)}, optional={len(optional_opts)}, "
        f"forbidden={len(forbidden_opts)}"
    )

    content = defconfig.read_text(encoding="utf-8")
    lines = content.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"

    desired: dict[str, str] = {}
    for sym in required_opts:
        desired[sym] = "y"
    if include_optional:
        for sym in optional_opts:
            desired[sym] = "y"
    if enable_ksu_builtin:
        for sym in KSU_BUILTIN_OPTIONS:
            desired[sym] = "y"

    for sym, val in parse_extra_configs(extra_configs_raw):
        desired[sym] = val

    # Guard: never allow kABI-breaking options to be set to =y
    bad = sorted(sym for sym in forbidden_opts if desired.get(sym) == "y")
    if bad:
        raise RuntimeError(f"Refusing to enable kABI-breaking options: {bad}")

    added: list[tuple[str, str]] = []
    for sym, val in desired.items():
        lines, action = set_config_value(lines, sym, val)
        print(f"  {sym}={val}: {action}")
        if action == "added":
            added.append((sym, val))

    if added:
        lines.append("\n# Droidspaces GKI options (applied in-place)\n")
        for sym, val in added:
            if val == "n":
                lines.append(f"# {sym} is not set\n")
            else:
                lines.append(f"{sym}={val}\n")

    defconfig.write_text("".join(lines), encoding="utf-8")
    print(
        f"[+] Updated {defconfig} ({len(desired)} options ensured, {len(added)} appended)."
    )


def parse_config_values(config_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in config_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("# ") and line.endswith(" is not set"):
            sym = line[2 : -len(" is not set")]
            values[sym] = "n"
        elif line.startswith("#"):
            continue
        elif "=" in line:
            sym, val = line.split("=", 1)
            values[sym] = val
    return values


def verify_config(
    config_path: Path,
    doc_path: Path | None,
    include_optional: bool,
    expect_ksu_builtin: bool,
    extra_configs_raw: str | None,
) -> None:
    if not config_path.is_file():
        raise RuntimeError(f"Config file not found: {config_path}")

    required_opts, optional_opts, forbidden_opts, source_label = load_option_sets(
        doc_path
    )
    values = parse_config_values(config_path)

    expected: dict[str, str] = {}
    for sym in required_opts:
        expected[sym] = "y"
    for sym in BASELINE_REQUIRED_OPTIONS:
        expected[sym] = "y"
    if include_optional:
        for sym in optional_opts:
            expected[sym] = "y"
    if expect_ksu_builtin:
        for sym in KSU_BUILTIN_OPTIONS:
            expected[sym] = "y"
    for sym, val in parse_extra_configs(extra_configs_raw):
        expected[sym] = val

    mismatched: list[str] = []
    for sym, want in expected.items():
        actual = values.get(sym, "n" if want == "n" else "<unset>")
        if actual != want:
            mismatched.append(f"{sym} (want {want}, got {actual})")

    forbidden_enabled: list[str] = []
    for sym in forbidden_opts:
        if values.get(sym, "n") == "y":
            forbidden_enabled.append(f"{sym}=y")

    if mismatched or forbidden_enabled:
        if mismatched:
            print(
                "ERROR: Config options do not match expected values:", file=sys.stderr
            )
            for item in mismatched:
                print(f"  - {item}", file=sys.stderr)
        if forbidden_enabled:
            print(
                "ERROR: kABI-breaking config options MUST remain disabled:",
                file=sys.stderr,
            )
            for item in forbidden_enabled:
                print(f"  - {item}", file=sys.stderr)
        sys.exit(1)

    print(
        f"[+] Verified {config_path} (source: {source_label}): all {len(expected)} expected "
        f"options match, and {len(forbidden_opts)} kABI-breaking options are disabled."
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Apply or verify Droidspaces GKI options in defconfig / .config."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_apply = sub.add_parser("apply", help="Edit gki_defconfig in place.")
    p_apply.add_argument("--defconfig", type=Path, required=True)
    p_apply.add_argument(
        "--droidspaces-doc",
        type=Path,
        help="Path to live Droidspaces Documentation/Kernel-Configuration.md.",
    )
    p_apply.add_argument("--no-optional", action="store_true")
    p_apply.add_argument("--enable-ksu-builtin", action="store_true")
    p_apply.add_argument(
        "--extra-configs",
        help="Space/comma-separated extra CONFIG_FOO=y|m|n overrides.",
    )

    p_verify = sub.add_parser("verify", help="Verify final merged .config.")
    p_verify.add_argument("--config", type=Path, required=True)
    p_verify.add_argument(
        "--droidspaces-doc",
        type=Path,
        help="Path to live Droidspaces Documentation/Kernel-Configuration.md.",
    )
    p_verify.add_argument("--no-optional", action="store_true")
    p_verify.add_argument("--expect-ksu-builtin", action="store_true")
    p_verify.add_argument(
        "--extra-configs",
        help="Space/comma-separated extra CONFIG_FOO=y|m|n overrides to verify.",
    )

    args = parser.parse_args()
    if args.command == "apply":
        apply_defconfig(
            args.defconfig,
            doc_path=args.droidspaces_doc,
            include_optional=not args.no_optional,
            enable_ksu_builtin=args.enable_ksu_builtin,
            extra_configs_raw=args.extra_configs,
        )
    elif args.command == "verify":
        verify_config(
            args.config,
            doc_path=args.droidspaces_doc,
            include_optional=not args.no_optional,
            expect_ksu_builtin=args.expect_ksu_builtin,
            extra_configs_raw=args.extra_configs,
        )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
