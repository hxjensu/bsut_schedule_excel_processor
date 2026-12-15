#!/usr/bin/env python3
"""Fail on new or severity-escalated High/Critical Trivy findings."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

SEVERITY = {"LOW": 1, "MEDIUM": 2, "HIGH": 3, "CRITICAL": 4}
REQUIRED_ENTRY = ("vulnerability_id", "package", "ecosystem", "severity", "rationale", "risk", "remediation", "expires_on")


def key(vulnerability_id: str, package: str, ecosystem: str) -> tuple[str, str, str]:
    return vulnerability_id, package, ecosystem


def load(path: Path):
    with path.open(encoding="utf-8") as stream:
        return json.load(stream)


def compare(
    report: dict,
    baseline: dict,
    today: dt.date | None = None,
    expected_image: str | None = None,
) -> list[dict]:
    today = today or dt.date.today()
    if not isinstance(report.get("Results"), list) or "Metadata" not in report:
        raise ValueError("Trivy report is missing Results or image Metadata")
    entries = baseline.get("entries")
    image = baseline.get("image")
    if baseline.get("schema_version") != 1 or not isinstance(entries, list) or not image or not baseline.get("source_commit"):
        raise ValueError("Baseline must identify image, source_commit, and entries")
    if expected_image and image != expected_image:
        raise ValueError(f"Baseline image mismatch: expected {expected_image}, found {image}")
    baseline_expiry = dt.date.fromisoformat(baseline.get("expires_on", ""))
    if baseline_expiry < today:
        raise ValueError("Expired baseline")

    approved: dict[tuple[str, str, str], dict] = {}
    for entry in entries:
        missing = [field for field in REQUIRED_ENTRY if not entry.get(field)]
        if missing:
            raise ValueError(f"Baseline entry missing required fields: {', '.join(missing)}")
        if entry["severity"] not in ("HIGH", "CRITICAL"):
            raise ValueError("Only High/Critical entries may be baselined")
        expires = dt.date.fromisoformat(entry["expires_on"])
        if expires < today:
            raise ValueError(f"Expired baseline entry: {entry['vulnerability_id']} / {entry['package']}")
        k = key(entry["vulnerability_id"], entry["package"], entry["ecosystem"])
        if k in approved:
            raise ValueError(f"Duplicate baseline entry: {k}")
        approved[k] = entry

    findings = []
    for result in report["Results"]:
        for vulnerability in result.get("Vulnerabilities") or []:
            severity = vulnerability.get("Severity", "UNKNOWN").upper()
            if severity not in ("HIGH", "CRITICAL"):
                continue
            vuln_id = vulnerability.get("VulnerabilityID")
            package = vulnerability.get("PkgName")
            ecosystem = vulnerability.get("PkgType") or result.get("Type") or "unknown"
            if not vuln_id or not package:
                raise ValueError("High/Critical result is missing vulnerability ID or package name")
            current = {"vulnerability_id": vuln_id, "package": package, "ecosystem": ecosystem, "severity": severity,
                       "installed_version": vulnerability.get("InstalledVersion"),
                       "fixed_version": vulnerability.get("FixedVersion")}
            prior = approved.get(key(vuln_id, package, ecosystem))
            if prior is None or SEVERITY[severity] > SEVERITY[prior["severity"]]:
                current["reason"] = "new finding" if prior is None else f"severity increased from {prior['severity']}"
                findings.append(current)
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--expected-image", required=True, help="repository identity from the build matrix")
    parser.add_argument("baseline", type=Path)
    args = parser.parse_args()
    try:
        report, baseline = load(args.report), load(args.baseline)
        new = compare(report, baseline, expected_image=args.expected_image)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"Trivy baseline check failed: {exc}", file=sys.stderr)
        return 2
    if new:
        print(f"Trivy baseline check failed: {len(new)} new/escalated High/Critical finding(s)")
        for finding in new:
            print("{severity} {vulnerability_id} {ecosystem}/{package} {installed_version} -> {fixed_version}: {reason}".format(**finding))
        return 1
    print(f"Trivy baseline check passed for {baseline['image']}: {len(baseline['entries'])} known High/Critical package findings; no new or escalated findings")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
