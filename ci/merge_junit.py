#!/usr/bin/env python3
"""Merge the JUnit XML files of the backend's test splits into one.

Every <testsuite> of every input goes under one <testsuites>, whose `time` is
the longest input: the splits run side by side, so that is how long the tests
took. ci/pr_report.py sums the counts over the suites and prefers that time.

    python3 ci/merge_junit.py junit-split-1.xml junit-split-2.xml > junit.xml

An unreadable input is named on stderr and skipped; with no usable input the
exit code is 1, so a job that merges nothing does not look green.
"""

from __future__ import annotations

import sys
import xml.etree.ElementTree as ElementTree


def merge(paths: list[str]) -> ElementTree.Element | None:
    merged = ElementTree.Element("testsuites")
    longest = 0.0
    used = 0
    for path in paths:
        try:
            root = ElementTree.parse(path).getroot()
        except (OSError, ElementTree.ParseError) as exc:
            print(f"merge_junit: skipping {path}: {exc}", file=sys.stderr)
            continue
        suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
        if not suites:
            print(f"merge_junit: skipping {path}: no testsuite element", file=sys.stderr)
            continue
        merged.extend(suites)
        used += 1
        longest = max(longest, sum(float(s.get("time", 0)) for s in suites))
    if not used:
        return None
    merged.set("time", f"{longest:.3f}")
    return merged


def main(argv: list[str]) -> int:
    merged = merge(argv)
    if merged is None:
        print("merge_junit: no usable input", file=sys.stderr)
        return 1
    ElementTree.indent(merged)
    sys.stdout.write(ElementTree.tostring(merged, encoding="unicode") + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
