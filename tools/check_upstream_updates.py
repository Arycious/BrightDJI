# SPDX-License-Identifier: GPL-3.0-or-later
"""CLI runner for BrightDJI's 21-repo Multi-Goggles Upstream Update Radar.

Usage examples:
  python tools/check_upstream_updates.py
  python tools/check_upstream_updates.py --goggle goggles_3
  python tools/check_upstream_updates.py --adoptable-only
  python tools/check_upstream_updates.py --ack LAP87/OpenDJI --sha 7b137975819f
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from openn3display.ecosystem_radar import (  # noqa: E402
    acknowledge_repo_baseline,
    check_ecosystem_updates,
    format_radar_summary,
)


def _find_gh_cli() -> str:
    plugin_gh = Path.home() / ".gemini" / "config" / "plugins" / "github" / "skills" / "github" / "scripts" / "gh.cmd"
    if plugin_gh.is_file():
        return str(plugin_gh)
    return shutil.which("gh") or ""


def _make_gh_or_https_fetcher() -> Any:
    gh = _find_gh_cli()
    if not gh:
        return None

    def _fetch(endpoint: str) -> Any:
        # Split query string into `-f/-F key=val` flags so Windows cmd.exe (`gh.cmd`) never splits on `&`
        if "?" in endpoint:
            path_part, qs = endpoint.split("?", 1)
            flags: list[str] = []
            for pair in qs.split("&"):
                if "=" in pair:
                    k, v = pair.split("=", 1)
                    flags.extend(["-F" if v.isdigit() else "-f", f"{k}={v}"])
        else:
            path_part, flags = endpoint, []
        r = subprocess.run(
            [gh, "api", "-X", "GET", path_part, *flags],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=12.0,
        )
        if r.returncode != 0:
            raise RuntimeError((r.stderr or r.stdout or f"gh exit {r.returncode}").strip()[:160])
        return json.loads(r.stdout)

    return _fetch


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Check all tracked DJI Goggles upstream repos for improvements.")
    ap.add_argument("--goggle", default="", help="Filter by goggle family (n3, goggles_3, goggles_2, integra, goggles_v2)")
    ap.add_argument("--subsystem", default="", help="Filter by subsystem (e.g. walksnail, ofdm, cevax_dsp, analog_sdr)")
    ap.add_argument("--adoptable-only", action="store_true", help="Skip AGPL-3.0 watch-only repositories")
    ap.add_argument("--json", action="store_true", help="Emit full JSON report")
    ap.add_argument("--ack", default="", help="Repo ID or owner/name to mark reviewed in tools/upstream_repos.json")
    ap.add_argument("--sha", default="", help="New baseline SHA for --ack (if omitted, uses live latest SHA)")
    args = ap.parse_args(argv)

    fetcher = _make_gh_or_https_fetcher()

    if args.ack:
        target_sha = args.sha.strip()
        target_date = ""
        if not target_sha:
            reps = check_ecosystem_updates(per_repo_commits=1, fetcher=fetcher)
            hit = next(
                (
                    r
                    for r in reps
                    if r.tracked.repo_id.lower() == args.ack.lower() or r.tracked.repo.lower() == args.ack.lower()
                ),
                None,
            )
            if hit is None or not hit.latest_sha:
                print(f"Could not resolve latest SHA for {args.ack!r}", file=sys.stderr)
                return 1
            target_sha = hit.latest_sha
            target_date = hit.latest_date
        ok = acknowledge_repo_baseline(args.ack, target_sha, target_date)
        if not ok:
            print(f"Unknown repo {args.ack!r} in tools/upstream_repos.json", file=sys.stderr)
            return 1
        print(f"Updated baseline for {args.ack} -> {target_sha[:12]}")
        return 0

    reports = check_ecosystem_updates(
        goggle_filter=args.goggle,
        subsystem_filter=args.subsystem,
        only_adoptable=args.adoptable_only,
        fetcher=fetcher,
    )
    if args.json:
        out = [
            {
                "id": r.tracked.repo_id,
                "repo": r.tracked.repo,
                "license": r.tracked.license_spdx,
                "policy": r.tracked.policy,
                "goggles": list(r.tracked.goggles),
                "status": r.status,
                "baseline_sha": r.tracked.baseline_sha,
                "latest_sha": r.latest_sha,
                "latest_date": r.latest_date,
                "recommendation": r.recommendation,
                "error": r.error,
                "new_commits": [
                    {
                        "sha": c.sha,
                        "date": c.date,
                        "title": c.title,
                        "high_impact": c.high_impact,
                        "topics": list(c.matched_topics),
                    }
                    for c in r.new_commits
                ],
            }
            for r in reports
        ]
        print(json.dumps(out, indent=2))
        return 0

    print(format_radar_summary(reports))
    for r in reports:
        if r.status == "updates_available":
            print(f"\n=== {r.tracked.repo} [{r.tracked.license_spdx}] ({', '.join(r.tracked.goggles)}) ===")
            print(f"  Baseline: {r.tracked.baseline_sha} -> Latest: {r.latest_sha} ({r.latest_date})")
            print(f"  Our Stand: {r.tracked.our_baseline}")
            print(f"  Action:    {r.recommendation}")
            for c in r.new_commits:
                star = "★" if c.high_impact else "·"
                print(f"    {star} {c.sha} ({c.date}) {c.title}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
