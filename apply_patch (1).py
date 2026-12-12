#!/usr/bin/env python3
"""
Apply a unified diff patch file to a target file (supports `patch -p1 <target> <patchfile>` style invocation)
with configurable fuzz matching (`-F <n>`).
"""

import argparse
import re
import sys
from pathlib import Path


HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def parse_unified_diff(patch_text: str):
    lines = patch_text.splitlines(keepends=True)
    hunks = []
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i]
        m = HUNK_HEADER_RE.match(line.rstrip("\r\n"))
        if m:
            old_start = int(m.group(1))
            old_count = int(m.group(2)) if m.group(2) is not None else 1
            new_start = int(m.group(3))
            new_count = int(m.group(4)) if m.group(4) is not None else 1
            i += 1

            entries = []
            seen_old = 0
            seen_new = 0
            while i < n and not (seen_old >= old_count and seen_new >= new_count):
                hline = lines[i]
                if hline.startswith("\ No newline at end of file"):
                    if entries:
                        prev_op, prev_text = entries[-1]
                        entries[-1] = (prev_op, prev_text.rstrip("\r\n"))
                    i += 1
                    continue

                if not hline:
                    break

                prefix = hline[0]
                content = hline[1:]
                if prefix == " ":
                    entries.append((" ", content))
                    seen_old += 1
                    seen_new += 1
                elif prefix == "-":
                    entries.append(("-", content))
                    seen_old += 1
                elif prefix == "+":
                    entries.append(("+", content))
                    seen_new += 1
                else:
                    break
                i += 1

            hunks.append({
                "old_start": old_start,
                "old_count": old_count,
                "new_start": new_start,
                "new_count": new_count,
                "entries": entries,
            })
        else:
            i += 1

    return hunks


def _trim_context_entries(entries: list[tuple[str, str]], fuzz: int):
    """
    Trim up to `fuzz` leading and trailing context (" ") lines from the hunk,
    returning (active_entries, dropped_leading, dropped_trailing).
    """
    if fuzz <= 0:
        return entries, [], []

    start = 0
    end = len(entries)
    max_trim = min(fuzz, end)

    for _ in range(max_trim):
        if start < end and entries[start][0] == " ":
            start += 1
        else:
            break

    for _ in range(max_trim):
        if end > start and entries[end - 1][0] == " ":
            end -= 1
        else:
            break

    return entries[start:end], entries[:start], entries[end:]


def _lines_match(actual_line: str, expected_line: str, ignore_whitespace: bool = False) -> bool:
    a = actual_line.rstrip("\r\n")
    b = expected_line.rstrip("\r\n")
    if ignore_whitespace:
        return " ".join(a.split()) == " ".join(b.split())
    return a == b


def apply_hunks(
    target_lines: list[str],
    hunks: list[dict],
    fuzz: int = 0,
    search_radius: int = 50,
    ignore_whitespace: bool = False,
) -> tuple[list[str], list[str]]:
    result = list(target_lines)
    offset = 0
    warnings = []

    for idx, hunk in enumerate(hunks, start=1):
        matched_pos = None
        used_fuzz = 0
        final_expected = None
        final_replacement = None

        for f in range(0, max(0, fuzz) + 1):
            active_entries, dropped_lead, dropped_trail = _trim_context_entries(hunk["entries"], f)
            expected_lines = [text for op, text in active_entries if op in (" ", "-")]
            replacement_lines = [text for op, text in active_entries if op in (" ", "+")]

            lead_ctx_count = sum(1 for op, _ in dropped_lead if op in (" ", "-"))
            base_idx = max(0, hunk["old_start"] - 1 + offset + lead_ctx_count)

            search_order = [base_idx]
            for delta in range(1, search_radius + 1):
                if base_idx - delta >= 0:
                    search_order.append(base_idx - delta)
                if base_idx + delta <= len(result):
                    search_order.append(base_idx + delta)

            for pos in search_order:
                window = result[pos : pos + len(expected_lines)]
                if len(window) == len(expected_lines) and all(
                    _lines_match(a, b, ignore_whitespace=ignore_whitespace)
                    for a, b in zip(window, expected_lines)
                ):
                    matched_pos = pos
                    used_fuzz = f
                    final_expected = expected_lines
                    final_replacement = replacement_lines
                    break

            if matched_pos is not None:
                break

        if matched_pos is None or final_expected is None or final_replacement is None:
            raise ValueError(
                f"Hunk #{idx} (around line {hunk['old_start']}) did not match target file "
                f"(fuzz={fuzz}, radius={search_radius})."
            )

        if used_fuzz > 0:
            warnings.append(
                f"Hunk #{idx} succeeded with fuzz={used_fuzz} at line {matched_pos + 1}."
            )

        result[matched_pos : matched_pos + len(final_expected)] = final_replacement
        offset += len(final_replacement) - len(final_expected)

    return result, warnings


def main():
    parser = argparse.ArgumentParser(
        description="Apply a unified diff patch to a target file with fuzz support."
    )
    parser.add_argument(
        "-p",
        type=int,
        default=1,
        help="Strip number of leading slash components from diff paths (default: 1, accepted for patch compatibility).",
    )
    parser.add_argument(
        "-F",
        "--fuzz",
        type=int,
        default=0,
        help="Number of leading/trailing context lines to ignore when matching a hunk (default: 0).",
    )
    parser.add_argument(
        "-r",
        "--radius",
        type=int,
        default=50,
        help="Line offset search radius around expected hunk position (default: 50).",
    )
    parser.add_argument(
        "-w",
        "--ignore-whitespace",
        action="store_true",
        help="Ignore horizontal/repeated whitespace differences during hunk matching.",
    )
    parser.add_argument(
        "target",
        help="Path to the target file to patch.",
    )
    parser.add_argument(
        "patchfile",
        nargs="?",
        help="Path to the unified diff patch file (reads stdin if omitted).",
    )
    args = parser.parse_args()

    target_path = Path(args.target)
    if not target_path.is_file():
        print(f"Error: target file not found: {target_path}", file=sys.stderr)
        sys.exit(1)

    if args.patchfile:
        patch_text = Path(args.patchfile).read_text(encoding="utf-8")
    else:
        patch_text = sys.stdin.read()

    hunks = parse_unified_diff(patch_text)
    if not hunks:
        print("Error: no valid unified diff hunks found in patch input.", file=sys.stderr)
        sys.exit(1)

    original_text = target_path.read_text(encoding="utf-8")
    original_lines = original_text.splitlines(keepends=True)

    try:
        patched_lines, warnings = apply_hunks(
            original_lines,
            hunks,
            fuzz=args.fuzz,
            search_radius=args.radius,
            ignore_whitespace=args.ignore_whitespace,
        )
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    for w in warnings:
        print(f"Warning: {w}", file=sys.stderr)

    patched_text = "".join(patched_lines)
    if original_text.endswith("\n") and patched_text and not patched_text.endswith("\n"):
        patched_text += "\n"

    target_path.write_text(patched_text, encoding="utf-8")
    print(f"Successfully applied {len(hunks)} hunk(s) to {target_path}")


if __name__ == "__main__":
    main()
