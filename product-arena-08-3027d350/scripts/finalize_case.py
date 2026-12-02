#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Finalize an already parsed case from edited answers.json/evidence.json."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--work-dir", default="/app/work")
    ap.add_argument("--output-dir", default="/app/output")
    ap.add_argument("--input-dir", default="/input")
    ap.add_argument("--status", choices=["success", "partial", "failed", "unanswerable"])
    ap.add_argument("--status-reason", default="")
    args = ap.parse_args()
    work, output = Path(args.work_dir), Path(args.output_dir)
    manifest = json.loads((work / "input_manifest.json").read_text(encoding="utf-8"))
    parse_path = work / "parse.json"
    parsed = json.loads(parse_path.read_text(encoding="utf-8"))
    answers = json.loads((work / "answers.json").read_text(encoding="utf-8"))
    if not isinstance(answers, dict):
        raise SystemExit("answers.json must be a JSON object")
    missing = [k for k, v in answers.items() if v in (None, "", [])]
    status = args.status or ("partial" if missing else "success")
    if status == "success" and missing:
        raise SystemExit("refusing success with empty answers: " + ", ".join(missing))
    if not parsed.get("stats", {}).get("characters") and status == "success":
        raise SystemExit("refusing success: no text was extracted")
    reason = args.status_reason
    if not reason:
        reason = ("all requested fields answered with evidence" if status == "success"
                  else "unanswered or unreadable items remain: " + (", ".join(missing) or "see uncertainty"))
    cmd = [sys.executable, str(HERE / "build_result.py"),
           "--parse", str(parse_path), "--case-id", str(manifest["case_id"]),
           "--out", str(output / "result.json"), "--status", status,
           "--status-reason", reason, "--extra", str(work / "answers.json"),
           "--evidence", str(work / "evidence.json"),
           "--note", "finalized after semantic review and evidence mapping"]
    subprocess.run(cmd, check=True)
    validate = [sys.executable, str(HERE / "validate_result.py"),
                "--result", str(output / "result.json"), "--input-dir", args.input_dir,
                "--parse", str(parse_path)]
    return subprocess.run(validate).returncode


if __name__ == "__main__":
    raise SystemExit(main())
