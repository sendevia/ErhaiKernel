#!/usr/bin/env python3
"""Fetch-time Droidspaces GKI patch selector and resilient applier.

Discovers GKI patches directly from a freshly cloned ravindu644/Droidspaces-OSS
repository based on the target kernel's Makefile version, picks a free
ANDROID_KABI_RESERVE triplet inside struct task_struct (when --slots auto),
tries `git apply` first, and falls back to exact struct task_struct splicing
(parsing the upstream .patch replacement lines) when vendor trees have shifted
context lines such as `#ifdef CONFIG_RV`.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

SLOT_ORDER = ("6_7_8", "3_4_5", "1_2_3")
SLOT_CHOICES = {
    "6_7_8": (6, 7, 8),
    "3_4_5": (3, 4, 5),
    "1_2_3": (1, 2, 3),
}

SYSVIPC_ORIG_RE = re.compile(
    r"^(#ifdef CONFIG_SYSVIPC\r?\n)"
    r"([ \t]+struct sysv_sem[ \t]+sysvsem;\r?\n)"
    r"([ \t]+struct sysv_shm[ \t]+sysvshm;\r?\n)"
    r"(#endif)$",
    re.MULTILINE,
)

SYSVIPC_PATCHED_RE = re.compile(
    r"^#ifdef CONFIG_SYSVIPC\r?\n"
    r"[ \t]+//[ \t]*struct sysv_sem[ \t]+sysvsem;\r?\n"
    r"[ \t]+//[ \t]*struct sysv_shm[ \t]+sysvshm;\r?\n"
    r"#endif$",
    re.MULTILINE,
)


def parse_kernel_version(kernel_dir: Path) -> tuple[int, int]:
    makefile = kernel_dir / "Makefile"
    if not makefile.is_file():
        raise RuntimeError(f"Kernel Makefile not found: {makefile}")
    text = makefile.read_text(encoding="utf-8")
    m_ver = re.search(r"^VERSION\s*=\s*(\d+)\s*$", text, re.MULTILINE)
    m_pat = re.search(r"^PATCHLEVEL\s*=\s*(\d+)\s*$", text, re.MULTILINE)
    if not m_ver or not m_pat:
        raise RuntimeError(f"Could not parse VERSION/PATCHLEVEL from {makefile}")
    return int(m_ver.group(1)), int(m_pat.group(1))


def find_task_struct_span(content: str) -> tuple[int, int]:
    """Return [start, end) character span of `struct task_struct { ... };`."""
    match = re.search(r"^struct task_struct\s*\{", content, re.MULTILINE)
    if not match:
        raise RuntimeError("Could not find 'struct task_struct {' in sched.h")

    brace_start = content.index("{", match.start())
    depth = 0
    in_line_comment = False
    in_block_comment = False
    in_string = False
    string_char = ""
    i = brace_start
    length = len(content)

    while i < length:
        ch = content[i]
        nxt = content[i + 1] if i + 1 < length else ""

        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
            i += 1
            continue
        if in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                i += 2
                continue
            i += 1
            continue
        if in_string:
            if ch == "\\":
                i += 2
                continue
            if ch == string_char:
                in_string = False
            i += 1
            continue

        if ch == "/" and nxt == "/":
            in_line_comment = True
            i += 2
            continue
        if ch == "/" and nxt == "*":
            in_block_comment = True
            i += 2
            continue
        if ch in ('"', "'"):
            in_string = True
            string_char = ch
            i += 1
            continue

        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return match.start(), i + 1
        i += 1

    raise RuntimeError("Unclosed braces while parsing 'struct task_struct'")


def make_reserve_re(slots: tuple[int, int, int]) -> re.Pattern[str]:
    a, b, c = slots
    return re.compile(
        rf"^([ \t]*)(ANDROID_KABI_RESERVE\({a}\);\r?\n)"
        rf"([ \t]*ANDROID_KABI_RESERVE\({b}\);\r?\n)"
        rf"([ \t]*ANDROID_KABI_RESERVE\({c}\);)$",
        re.MULTILINE,
    )


def make_already_patched_re(slots: tuple[int, int, int]) -> re.Pattern[str]:
    a, b, c = slots
    return re.compile(
        rf"^#ifdef CONFIG_SYSVIPC\r?\n"
        rf"[ \t]+ANDROID_KABI_USE\({a},\s*struct sysv_sem sysvsem\);\r?\n"
        rf"[ \t]+_ANDROID_KABI_REPLACE\(ANDROID_KABI_RESERVE\({b}\);\s*ANDROID_KABI_RESERVE\({c}\),\s*struct sysv_shm sysvshm\);\r?\n"
        rf"#else\r?\n"
        rf"[ \t]+ANDROID_KABI_RESERVE\({a}\);\r?\n"
        rf"[ \t]+ANDROID_KABI_RESERVE\({b}\);\r?\n"
        rf"[ \t]+ANDROID_KABI_RESERVE\({c}\);\r?\n"
        rf"#endif$",
        re.MULTILINE,
    )


def resolve_slots(sched_h: Path, requested: str) -> str:
    if requested != "auto":
        return requested

    content = sched_h.read_text(encoding="utf-8")
    start, end = find_task_struct_span(content)
    body = content[start:end]

    # Prefer an already-patched slot triplet for idempotency
    for key in SLOT_ORDER:
        if make_already_patched_re(SLOT_CHOICES[key]).search(body):
            print(f"[+] Auto-detected already-patched kABI slots: {key}")
            return key

    # Otherwise pick the first free triplet in Droidspaces recommended order
    for key in SLOT_ORDER:
        matches = list(make_reserve_re(SLOT_CHOICES[key]).finditer(body))
        if len(matches) == 1:
            print(f"[+] Auto-selected free kABI slots in struct task_struct: {key}")
            return key

    raise RuntimeError(
        f"No free consecutive ANDROID_KABI_RESERVE triplet found in struct task_struct "
        f"(tried {SLOT_ORDER})."
    )


def select_upstream_patches(
    droidspaces_dir: Path, kernel_version: tuple[int, int], slot_key: str
) -> list[Path]:
    base = droidspaces_dir / "Documentation" / "resources" / "kernel-patches" / "GKI"
    if kernel_version >= (6, 12):
        patch_dir = base / "kernel-6.12"
    else:
        patch_dir = base / "below-kernel-6.12"

    if not patch_dir.is_dir():
        raise RuntimeError(f"Droidspaces GKI patch directory not found: {patch_dir}")

    all_patches = sorted(patch_dir.glob("*.patch"))
    if not all_patches:
        raise RuntimeError(f"No .patch files found in {patch_dir}")

    selected: list[Path] = []
    sysvipc_candidates: list[Path] = []

    for patch in all_patches:
        name = patch.name.lower()
        if "fix_sysvipc_kabi" in name:
            sysvipc_candidates.append(patch)
            continue
        if "5.10_or_lower" in name and kernel_version > (5, 10):
            print(
                f"[i] Skipping {patch.name} (kernel {kernel_version[0]}.{kernel_version[1]} > 5.10)"
            )
            continue
        selected.append(patch)

    if kernel_version >= (6, 12):
        selected = sysvipc_candidates + selected
    else:
        matched = [p for p in sysvipc_candidates if slot_key in p.name]
        if len(matched) != 1:
            available = [p.name for p in sysvipc_candidates]
            raise RuntimeError(
                f"Expected exactly 1 SYSVIPC kABI patch matching slots '{slot_key}' in {patch_dir}, "
                f"found {[p.name for p in matched]} (available: {available})."
            )
        selected = matched + selected

    return selected


def run_cmd(cmd: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=cwd, text=True, capture_output=True)


def parse_sysvipc_kabi_lines_from_patch(patch_path: Path) -> tuple[bool, list[str]]:
    """Extract the exact `+` SYSVIPC kABI replacement lines from an upstream patch."""
    text = patch_path.read_text(encoding="utf-8")
    if "include/linux/sched.h" not in text:
        return False, []

    comments_sysv = bool(
        re.search(r"^\+[ \t]*//[ \t]*struct sysv_sem[ \t]+sysvsem;", text, re.MULTILINE)
        and re.search(
            r"^\+[ \t]*//[ \t]*struct sysv_shm[ \t]+sysvshm;", text, re.MULTILINE
        )
    )
    use_match = re.search(
        r"^\+([ \t]*ANDROID_KABI_USE\(\d+,\s*struct sysv_sem sysvsem\);)\s*$",
        text,
        re.MULTILINE,
    )
    replace_match = re.search(
        r"^\+([ \t]*_ANDROID_KABI_REPLACE\(ANDROID_KABI_RESERVE\(\d+\);\s*ANDROID_KABI_RESERVE\(\d+\),\s*struct sysv_shm sysvshm\);)\s*$",
        text,
        re.MULTILINE,
    )
    if comments_sysv and use_match and replace_match:
        return True, [use_match.group(1).strip(), replace_match.group(1).strip()]
    return False, []


def apply_sysvipc_in_task_struct(
    sched_h: Path, slot_key: str, upstream_kabi_lines: list[str]
) -> None:
    if not sched_h.is_file():
        raise RuntimeError(f"File not found: {sched_h}")

    slots = SLOT_CHOICES[slot_key]
    a, b, c = slots
    original = sched_h.read_text(encoding="utf-8")
    span_start, span_end = find_task_struct_span(original)
    body = original[span_start:span_end]

    # Hunk 1: comment out sysvsem / sysvshm
    orig_sysv = list(SYSVIPC_ORIG_RE.finditer(body))
    patched_sysv = list(SYSVIPC_PATCHED_RE.finditer(body))
    changed_sysv = False
    if len(orig_sysv) == 0 and len(patched_sysv) == 1:
        pass
    elif len(orig_sysv) == 1:
        m = orig_sysv[0]

        def _comment_line(line: str) -> str:
            ws_len = len(line) - len(line.lstrip(" \t"))
            return line[:ws_len] + "// " + line[ws_len:]

        replacement = (
            m.group(1)
            + _comment_line(m.group(2))
            + _comment_line(m.group(3))
            + m.group(4)
        )
        body = body[: m.start()] + replacement + body[m.end() :]
        changed_sysv = True
    else:
        raise RuntimeError(
            f"Expected exactly 1 CONFIG_SYSVIPC sysvsem/sysvshm block inside struct task_struct, "
            f"found {len(orig_sysv)} unpatched and {len(patched_sysv)} patched."
        )

    # Hunk 2: place sysvsem / sysvshm into ANDROID_KABI_RESERVE(a,b,c) using exact upstream lines
    already_re = make_already_patched_re(slots)
    reserve_re = make_reserve_re(slots)
    already_matches = list(already_re.finditer(body))
    orig_matches = list(reserve_re.finditer(body))
    changed_kabi = False

    if len(already_matches) == 1:
        pass
    elif len(orig_matches) == 1:
        m = orig_matches[0]
        eol = "\r\n" if "\r\n" in m.group(0) else "\n"
        indent = m.group(1)
        replacement = (
            f"#ifdef CONFIG_SYSVIPC{eol}"
            f"{indent}{upstream_kabi_lines[0]}{eol}"
            f"{indent}{upstream_kabi_lines[1]}{eol}"
            f"#else{eol}"
            f"{indent}ANDROID_KABI_RESERVE({a});{eol}"
            f"{indent}ANDROID_KABI_RESERVE({b});{eol}"
            f"{indent}ANDROID_KABI_RESERVE({c});{eol}"
            f"#endif"
        )
        body = body[: m.start()] + replacement + body[m.end() :]
        changed_kabi = True
    else:
        raise RuntimeError(
            f"Expected exactly 1 consecutive ANDROID_KABI_RESERVE({a},{b},{c}) block inside "
            f"struct task_struct, found {len(orig_matches)} unpatched and {len(already_matches)} patched."
        )

    if not changed_sysv and not changed_kabi:
        print(f"[+] {sched_h} is already patched for SYSVIPC kABI slots {slots}.")
        return

    updated = original[:span_start] + body + original[span_end:]
    sched_h.write_text(updated, encoding="utf-8")
    print(
        f"[+] Applied upstream SYSVIPC kABI patch cleanly inside struct task_struct "
        f"(sysvipc_fields={changed_sysv}, kabi_slots={slots}:{changed_kabi})."
    )


def apply_single_patch(kernel_dir: Path, patch_path: Path, slot_key: str) -> str:
    """Apply a patch using git apply -> task_struct splice -> patch --fuzz=2."""
    sched_h = kernel_dir / "include" / "linux" / "sched.h"

    # Strategy 1: direct git apply (exact upstream patch context)
    check = run_cmd(["git", "apply", "--check", str(patch_path)], cwd=kernel_dir)
    if check.returncode == 0:
        apply_res = run_cmd(["git", "apply", str(patch_path)], cwd=kernel_dir)
        if apply_res.returncode != 0:
            raise RuntimeError(
                f"git apply failed for {patch_path.name}: {apply_res.stderr.strip()}"
            )
        print(f"[+] Applied {patch_path.name} directly via git apply.")
        return f"{patch_path.name}(git-apply)"

    # Already applied cleanly?
    rev_check = run_cmd(
        ["git", "apply", "--reverse", "--check", str(patch_path)], cwd=kernel_dir
    )
    if rev_check.returncode == 0:
        print(f"[+] {patch_path.name} is already applied.")
        return f"{patch_path.name}(already-applied)"

    # Strategy 2: for SYSVIPC task_struct patches, splice exact upstream lines safely inside struct task_struct
    is_sysvipc, upstream_lines = parse_sysvipc_kabi_lines_from_patch(patch_path)
    if is_sysvipc:
        print(
            f"[i] Direct git apply context mismatch for {patch_path.name}; "
            f"splicing exact upstream lines inside struct task_struct (slots={slot_key})."
        )
        apply_sysvipc_in_task_struct(sched_h, slot_key, upstream_lines)
        return f"{patch_path.name}(task_struct-splice)"

    # Strategy 3: fallback to GNU patch with small fuzz for non-sched.h upstream patches
    dry = run_cmd(
        ["patch", "-p1", "--dry-run", "--fuzz=2", "--forward", "-i", str(patch_path)],
        cwd=kernel_dir,
    )
    if dry.returncode == 0:
        res = run_cmd(
            ["patch", "-p1", "--fuzz=2", "--forward", "-i", str(patch_path)],
            cwd=kernel_dir,
        )
        if res.returncode != 0:
            raise RuntimeError(
                f"patch failed for {patch_path.name}: {res.stderr.strip()}"
            )
        print(f"[+] Applied {patch_path.name} via patch --fuzz=2.")
        return f"{patch_path.name}(patch-fuzz2)"

    raise RuntimeError(
        f"Failed to apply {patch_path.name}.\n"
        f"git apply stderr:\n{check.stderr.strip()}\n"
        f"patch --fuzz=2 stderr:\n{dry.stderr.strip()}\n{dry.stdout.strip()}"
    )


def write_github_output(path: Path, applied: list[str], resolved_slots: str) -> None:
    with path.open("a", encoding="utf-8") as fh:
        fh.write(f"applied_patches={','.join(applied)}\n")
        fh.write(f"resolved_kabi_slots={resolved_slots}\n")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Apply live upstream Droidspaces GKI patches to a kernel source tree."
    )
    parser.add_argument(
        "--kernel-dir",
        type=Path,
        required=True,
        help="Path to the kernel source tree (must contain Makefile and include/linux/sched.h).",
    )
    parser.add_argument(
        "--droidspaces-dir",
        type=Path,
        help="Path to freshly cloned ravindu644/Droidspaces-OSS repository.",
    )
    parser.add_argument(
        "--patch-file",
        type=Path,
        help="Optional explicit patch file to apply instead of discovering from --droidspaces-dir.",
    )
    parser.add_argument(
        "--slots",
        choices=("auto",) + tuple(SLOT_CHOICES.keys()),
        default="auto",
        help="ANDROID_KABI_RESERVE slot triplet in struct task_struct (default: auto).",
    )
    parser.add_argument(
        "--github-output",
        type=Path,
        default=(
            Path(os.environ["GITHUB_OUTPUT"])
            if os.environ.get("GITHUB_OUTPUT")
            else None
        ),
        help="Optional path to GitHub Actions output file ($GITHUB_OUTPUT).",
    )
    args = parser.parse_args()

    kernel_dir = args.kernel_dir.resolve()
    sched_h = kernel_dir / "include" / "linux" / "sched.h"
    if not sched_h.is_file():
        raise RuntimeError(f"Kernel header not found: {sched_h}")

    kver = parse_kernel_version(kernel_dir)
    print(f"[i] Detected kernel version: {kver[0]}.{kver[1]}")

    if args.patch_file is not None:
        patch_path = args.patch_file.resolve()
        if not patch_path.is_file():
            raise RuntimeError(f"Patch file not found: {patch_path}")
        resolved_slots = args.slots
        if resolved_slots == "auto":
            # Detect triplet from filename if present, else inspect sched.h
            found = next((k for k in SLOT_ORDER if k in patch_path.name), None)
            resolved_slots = found if found else resolve_slots(sched_h, "auto")
        patches = [patch_path]
    else:
        if args.droidspaces_dir is None:
            raise RuntimeError(
                "Either --droidspaces-dir or --patch-file must be provided."
            )
        droidspaces_dir = args.droidspaces_dir.resolve()
        if kver >= (6, 12):
            resolved_slots = "upstream-6.12+"
        else:
            resolved_slots = resolve_slots(sched_h, args.slots)
        patches = select_upstream_patches(droidspaces_dir, kver, resolved_slots)

    print(
        f"[i] Selected {len(patches)} upstream Droidspaces patch(es): {[p.name for p in patches]}"
    )
    applied: list[str] = []
    for p in patches:
        applied.append(
            apply_single_patch(
                kernel_dir,
                p,
                resolved_slots if resolved_slots in SLOT_CHOICES else "6_7_8",
            )
        )

    if args.github_output is not None:
        write_github_output(args.github_output, applied, resolved_slots)

    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
