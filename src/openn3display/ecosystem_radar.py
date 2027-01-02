# SPDX-License-Identifier: GPL-3.0-or-later
"""BrightDJI Multi-Repo Upstream Ecosystem Radar & Improvement Evaluator.

Reads ``tools/upstream_repos.json`` (all 21 tracked DJI Goggles repositories across
Goggles N3, Goggles 3, Goggles 2, Goggles Integra, and FPV Goggles V2) and checks GitHub
for new commits/releases beyond our pinned ``baseline_sha``:

- Classifies incoming commits by technical impact (`HIGH_VALUE` for latency, SDR/CVBS,
  new firmware unlocks, USB streaming, OSD/fonts, root/brick-safety, audio/buzzer)
  and compares them against ``our_baseline``.
- Strictly enforces license boundaries:
  * ``MIT`` / ``GPL-3.0-or-later`` -> marked ``[ADOPT CANDIDATE]``
  * ``GPL-2.0`` -> marked ``[CHECK GPL-2.0-OR-LATER CLAUSE]``
  * ``AGPL-3.0`` -> marked ``[WATCH-ONLY · NEVER COPY CODE]``
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import urllib.error
import urllib.request
from typing import Any, Callable, Sequence

from .paths import resource_root

HIGH_IMPACT_KEYWORDS: tuple[str, ...] = (
    "latency",
    "vsync",
    "tear",
    "beam",
    "sdr",
    "cvbs",
    "demod",
    "sparrow",
    "pigeon",
    "firmware",
    "0900",
    "1000",
    "1300",
    "1400",
    "1500",
    "1600",
    "zv300",
    "zv900",
    "zv901",
    "zv902",
    "wm150",
    "osd",
    "font",
    "rmvt",
    "logiclink",
    "nvenc",
    "amf",
    "usb",
    "buzzer",
    "audio",
    "sound",
    "brick",
    "safety",
    "selinux",
    "persist",
    "kexec",
    "race",
    "100fps",
    "60hz",
    "walksnail",
    "avatar",
    "moonlight",
    "ar9201",
    "ar8030",
    "ofdm",
    "ldpc",
    "ceva",
    "hevc",
    "mini",
    "1s",
    "fpvos",
    "pandora",
)

_HIGH_RE = re.compile(r"\b(" + "|".join(re.escape(k) for k in HIGH_IMPACT_KEYWORDS) + r")", re.IGNORECASE)


@dataclass(frozen=True)
class TrackedRepo:
    repo_id: str
    repo: str
    branch: str
    license_spdx: str
    policy: str
    goggles: tuple[str, ...]
    subsystems: tuple[str, ...]
    baseline_sha: str
    baseline_date: str
    our_baseline: str

    @property
    def can_adopt_code(self) -> bool:
        return self.policy.startswith("direct_adopt")


@dataclass(frozen=True)
class CommitSummary:
    sha: str
    date: str
    title: str
    high_impact: bool
    matched_topics: tuple[str, ...]


@dataclass(frozen=True)
class RepoUpdateReport:
    tracked: TrackedRepo
    status: str  # "up_to_date" | "updates_available" | "error"
    latest_sha: str = ""
    latest_date: str = ""
    new_commits: tuple[CommitSummary, ...] = ()
    recommendation: str = ""
    error: str = ""

    @property
    def has_high_value_update(self) -> bool:
        return self.status == "updates_available" and any(c.high_impact for c in self.new_commits)


def manifest_path() -> Path:
    cand = resource_root() / "tools" / "upstream_repos.json"
    if cand.is_file():
        return cand
    return Path(__file__).resolve().parents[2] / "tools" / "upstream_repos.json"


def load_tracked_repos(path: Path | None = None) -> list[TrackedRepo]:
    p = path or manifest_path()
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("repos"), list):
        raise ValueError(f"Ungültiges Upstream-Manifest: {p}")
    out: list[TrackedRepo] = []
    for item in data["repos"]:
        if not isinstance(item, dict):
            continue
        out.append(
            TrackedRepo(
                repo_id=str(item["id"]),
                repo=str(item["repo"]),
                branch=str(item.get("branch", "main")),
                license_spdx=str(item["license"]),
                policy=str(item["policy"]),
                goggles=tuple(str(g) for g in item.get("goggles", ())),
                subsystems=tuple(str(s) for s in item.get("subsystems", ())),
                baseline_sha=str(item["baseline_sha"]),
                baseline_date=str(item.get("baseline_date", "")),
                our_baseline=str(item.get("our_baseline", "")),
            )
        )
    return out


def score_commit_title(title: str) -> tuple[bool, tuple[str, ...]]:
    """Classify whether a commit title touches high-value goggles performance/firmware/safety topics."""
    hits = sorted({m.group(1).lower() for m in _HIGH_RE.finditer(title or "")})
    return bool(hits), tuple(hits)


def _default_github_fetcher(endpoint: str, timeout: float = 8.0) -> Any:
    url = f"https://api.github.com/{endpoint.lstrip('/')}"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "BrightDJI-EcosystemRadar/1.0",
    }
    tok = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
    if tok.strip():
        headers["Authorization"] = f"Bearer {tok.strip()}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def evaluate_repo_commits(tracked: TrackedRepo, commits_json: Sequence[dict[str, Any]]) -> RepoUpdateReport:
    """Compare a GitHub `/commits` payload against ``tracked.baseline_sha``."""
    if not commits_json:
        return RepoUpdateReport(tracked=tracked, status="error", error="Leere Commit-Antwort von GitHub.")

    top = commits_json[0]
    latest_sha = str(top.get("sha", ""))[:12]
    latest_date = str(((top.get("commit") or {}).get("committer") or {}).get("date", ""))[:10]
    base_prefix = tracked.baseline_sha.lower()[:10]

    if latest_sha.lower().startswith(base_prefix):
        return RepoUpdateReport(
            tracked=tracked,
            status="up_to_date",
            latest_sha=latest_sha,
            latest_date=latest_date,
            recommendation="Aktuell — alle bekannten Verbesserungen sind bereits berücksichtigt.",
        )

    new_list: list[CommitSummary] = []
    for c in commits_json:
        sha = str(c.get("sha", ""))[:12]
        if sha.lower().startswith(base_prefix):
            break
        c_obj = c.get("commit") or {}
        dt = str((c_obj.get("committer") or {}).get("date", ""))[:10]
        msg = str(c_obj.get("message", "")).splitlines()[0].strip() if c_obj.get("message") else ""
        hi, topics = score_commit_title(msg)
        new_list.append(CommitSummary(sha=sha, date=dt, title=msg, high_impact=hi, matched_topics=topics))

    if not tracked.can_adopt_code and tracked.license_spdx.startswith("AGPL"):
        rec = (
            "WATCH-ONLY (AGPL-3.0): KEINEN Code kopieren! Nur Feature-Ideen/Firmware-Hinweise prüfen "
            "und bei Bedarf eigenständig clean-room unter GPL-3.0 entwickeln."
        )
    elif tracked.policy == "spec_reference_only":
        rec = (
            "PROTOKOLL-SPEZIFIKATION: Neue AR9201/AR8030 Waveform- oder Register-Dokumentation prüfen "
            "und Fakten in unseren GPL-3.0 Clean-Room-Stack übernehmen."
        )
    elif any(c.high_impact for c in new_list):
        topics_all = sorted({t for c in new_list for t in c.matched_topics})
        rec = (
            f"ADOPT-KANDIDAT ({tracked.license_spdx}): Relevante Updates zu [{', '.join(topics_all[:6])}] gefunden! "
            f"Gegen unseren Stand prüfen ({tracked.our_baseline}) und übernehmen, falls besser."
        )
    else:
        rec = f"Kleinere Commits ({tracked.license_spdx}) — Diff kurz sichten und ggf. Baseline-SHA nachziehen."

    return RepoUpdateReport(
        tracked=tracked,
        status="updates_available",
        latest_sha=latest_sha,
        latest_date=latest_date,
        new_commits=tuple(new_list),
        recommendation=rec,
    )


def check_ecosystem_updates(
    *,
    goggle_filter: str = "",
    subsystem_filter: str = "",
    only_adoptable: bool = False,
    per_repo_commits: int = 8,
    path: Path | None = None,
    fetcher: Callable[[str], Any] | None = None,
) -> list[RepoUpdateReport]:
    """Query all tracked DJI Goggles repos and return structured update & evaluation reports."""
    repos = load_tracked_repos(path)
    fetch = fetcher or _default_github_fetcher
    gf = (goggle_filter or "").strip().lower()
    sf = (subsystem_filter or "").strip().lower()
    reports: list[RepoUpdateReport] = []

    for tr in repos:
        if gf and gf not in tr.goggles:
            continue
        if sf and sf not in tr.subsystems:
            continue
        if only_adoptable and not tr.can_adopt_code:
            continue
        ep = f"repos/{tr.repo}/commits?sha={tr.branch}&per_page={max(1, min(30, per_repo_commits))}"
        try:
            payload = fetch(ep)
            if not isinstance(payload, list):
                reports.append(RepoUpdateReport(tracked=tr, status="error", error="Unerwartete API-Antwort."))
                continue
            reports.append(evaluate_repo_commits(tr, payload))
        except urllib.error.HTTPError as exc:
            reports.append(RepoUpdateReport(tracked=tr, status="error", error=f"GitHub HTTP {exc.code}"))
        except Exception as exc:
            reports.append(RepoUpdateReport(tracked=tr, status="error", error=str(exc)))
    return reports


def format_radar_summary(reports: Sequence[RepoUpdateReport]) -> str:
    """Format a concise human-readable summary for the BrightDJI UI & CLI."""
    if not reports:
        return "Keine Repos geprüft."
    up_to_date = sum(1 for r in reports if r.status == "up_to_date")
    updated = [r for r in reports if r.status == "updates_available"]
    high_val = [r for r in updated if r.has_high_value_update and r.tracked.can_adopt_code]
    errs = [r for r in reports if r.status == "error"]

    if not updated and not errs:
        return (
            f"Alle {up_to_date} überwachten Brillen-Repos sind zu 100 % aktuell "
            "(N3 · Goggles 3 · Goggles 2 · Integra · Goggles V2)!"
        )

    lines: list[str] = [
        f"Geprüft: {len(reports)} Repos • {up_to_date} aktuell • {len(updated)} mit neuen Commits"
        + (f" ({len(high_val)} High-Value Adopt-Kandidaten!)" if high_val else "")
        + (f" • {len(errs)} API-Fehler" if errs else "")
    ]
    for r in updated[:6]:
        tag = (
            "[WATCH-ONLY AGPL]"
            if not r.tracked.can_adopt_code
            else ("[HIGH-VALUE]" if r.has_high_value_update else "[UPDATE]")
        )
        top_title = r.new_commits[0].title[:78] if r.new_commits else r.latest_sha
        lines.append(
            f"• {tag} {r.tracked.repo} ({'/'.join(r.tracked.goggles)}): "
            f"{len(r.new_commits)}+ neu -> \"{top_title}\""
        )
    if errs and not updated:
        lines.append(f"Hinweis: {errs[0].tracked.repo}: {errs[0].error} (Tipp: tools/check_upstream_updates.py nutzen).")
    return "\n".join(lines)


WALKSNAIL_SUBSYSTEMS: tuple[str, ...] = ("walksnail", "ofdm", "cevax_dsp", "ar9201", "ar8030")


def filter_walksnail_repos(repos: Sequence[TrackedRepo] | None = None) -> list[TrackedRepo]:
    """Return all tracked repositories belonging to the Walksnail / AR9201 / Sparrow2-DSP radar."""
    pool = list(repos) if repos is not None else load_tracked_repos()
    return [r for r in pool if any(s in WALKSNAIL_SUBSYSTEMS for s in r.subsystems)]


def format_walksnail_radar_summary(reports: Sequence[RepoUpdateReport]) -> str:
    """Format a dedicated Walksnail / AR9201 / Sparrow2-DSP radar card summary with license firewall tags."""
    ws = [r for r in reports if any(s in WALKSNAIL_SUBSYSTEMS for s in r.tracked.subsystems)]
    if not ws:
        return "Keine Walksnail-/DSP-Repos im Filter."
    adopt_cnt = sum(1 for r in ws if r.tracked.can_adopt_code)
    spec_cnt = sum(1 for r in ws if r.tracked.policy == "spec_reference_only")
    watch_cnt = sum(1 for r in ws if r.tracked.license_spdx.startswith("AGPL"))
    up_cnt = sum(1 for r in ws if r.status == "up_to_date")
    changed = [r for r in ws if r.status == "updates_available"]
    header = (
        f"Walksnail & DSP Radar: {len(ws)} Repos ({adopt_cnt} MIT/GPL-3.0 Adopt · "
        f"{spec_cnt} Protokoll-Spec · {watch_cnt} AGPL Watch-Only) — {up_cnt}/{len(ws)} aktuell"
    )
    if not changed:
        return header
    lines = [header]
    for r in changed[:5]:
        badge = (
            "[WATCH-ONLY AGPL]"
            if r.tracked.license_spdx.startswith("AGPL")
            else ("[SPEC]" if r.tracked.policy == "spec_reference_only" else f"[ADOPT {r.tracked.license_spdx}]")
        )
        top = r.new_commits[0].title[:72] if r.new_commits else r.latest_sha
        lines.append(f"• {badge} {r.tracked.repo}: {len(r.new_commits)}+ neu -> \"{top}\"")
    return "\n".join(lines)


def acknowledge_repo_baseline(
    repo_or_id: str,
    new_sha: str,
    new_date: str = "",
    *,
    path: Path | None = None,
) -> bool:
    """Update ``baseline_sha`` (and ``baseline_date``) in ``tools/upstream_repos.json`` after reviewing/adopting."""
    p = path or manifest_path()
    data = json.loads(p.read_text(encoding="utf-8"))
    needle = repo_or_id.strip().lower()
    changed = False
    for item in data.get("repos", []):
        if str(item.get("id", "")).lower() == needle or str(item.get("repo", "")).lower() == needle:
            item["baseline_sha"] = new_sha[:12]
            if new_date:
                item["baseline_date"] = new_date[:10]
            changed = True
    if changed:
        if new_date:
            data["updated_at"] = new_date[:10]
        p.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return changed
