"""Plain-text output for the terminal."""

from .models import Finding, Report


def render(report: Report) -> str:
    lines: list[str] = []
    for f in report.findings:
        lines += _finding(f)
    if not report.findings:
        lines.append(
            "INCOMPLETE: no faults found, but some checks could not run."
            if report.blind_spots
            else "No active faults found by the rules that ran."
        )
    lines.append(
        f"Rules run: {', '.join(report.rules_run) or 'none'}. Other faults are not checked."
    )
    if report.blind_spots:
        lines += ["", "COULD NOT CHECK", *(f"  ! {b}" for b in report.blind_spots)]
    return "\n".join(lines)


def _finding(f: Finding) -> list[str]:
    out = [
        "=" * 72,
        f"{f.severity.name}  {f.target}",
        f"Customer: {f.customer}   Server IP: {f.address}",
        f"{f.summary}",
        f"Why {f.severity.name}: {f.why_severity}",
        "",
        "EVIDENCE (measured)",
    ]
    for e in f.evidence:
        out += [f"  + {e.fact}", f"      {e.query}"]
    if f.ruled_out:
        out += ["", "RULED OUT"]
        for e in f.ruled_out:
            out += [f"  - {e.fact}", f"      {e.query}"]
    out += ["", "POSSIBLE CAUSES (not confirmed)"]
    for h in f.hypotheses:
        out += [f"  ? {h.cause}", f"      test: {h.test}"]
    out += ["", "STILL UNKNOWN", *(f"  ? {u}" for u in f.unknown)]
    out += ["", "NEXT COMMANDS (run on the real node; the engine never runs them)"]
    for c in f.commands:
        flag = "  [DISRUPTIVE: drain the node and get approval first]" if c.disruptive else ""
        out += [f"  $ {c.run}{flag}", f"      {c.purpose}"]
    out += ["", "FIXED WHEN", *(f"  * {v}" for v in f.validation), ""]
    return out
