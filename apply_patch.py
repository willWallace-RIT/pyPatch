#!/usr/bin/env python3
"""
Apply a unified diff patch file to a target file (supports `patch -p1 <target> <patchfile>` style invocation).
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


def apply_hunks(target_lines: list[str], hunks: list[dict]) -> list[str]:
    result = list(target_lines)
    offset = 0

    for idx, hunk in enumerate(hunks, start=1):
        expected_lines = [text for op, text in hunk["entries"] if op in (" ", "-")]
        replacement_lines = [text for op, text in hunk["entries"] if op in (" ", "+")]

        base_idx = max(0, hunk["old_start"] - 1 + offset)
        search_order = [base_idx]
        for delta in range(1, 25):
            if base_idx - delta >= 0:
                search_order.append(base_idx - delta)
            if base_idx + delta <= len(result):
                search_order.append(base_idx + delta)

        matched_pos = None
        for pos in search_order:
            window = result[pos : pos + len(expected_lines)]
            if len(window) == len(expected_lines) and all(
                a.rstrip("\r\n") == b.rstrip("\r\n") for a, b in zip(window, expected_lines)
            ):
                matched_pos = pos
                break

        if matched_pos is None:
            raise ValueError(
                f"Hunk #{idx} (around line {hunk['old_start']}) did not match target file."
            )

        result[matched_pos : matched_pos + len(expected_lines)] = replacement_lines
        offset += len(replacement_lines) - len(expected_lines)

    return result


def main():
    parser = argparse.ArgumentParser(
        description="Apply a unified diff patch to a target file."
    )
    parser.add_argument(
        "-p",
        type=int,
        default=1,
        help="Strip number of leading slash components from diff paths (default: 1, accepted for patch compatibility).",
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
        patched_lines = apply_hunks(original_lines, hunks)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    patched_text = "".join(patched_lines)
    if original_text.endswith("\n") and patched_text and not patched_text.endswith("\n"):
        patched_text += "\n"

    target_path.write_text(patched_text, encoding="utf-8")
    print(f"Successfully applied {len(hunks)} hunk(s) to {target_path}")


if __name__ == "__main__":
    main()
