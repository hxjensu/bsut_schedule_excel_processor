#!/usr/bin/env python3
"""Generate an image-scoped VEX statement only when vulnerable Perl code is absent."""

import argparse
import datetime as dt
import json
import re
import subprocess
from pathlib import Path
from urllib.parse import quote


AUTHOR = "Milk Schedule security review"
CVE = "CVE-2026-148636"
MODULE_CHECK = (
    'for my $dir (@INC) { '
    'my $path = "$dir/CPAN/Meta/YAML.pm"; '
    'if (-f $path) { print "$path\\n"; exit 0; } '
    "}"
)


def run(command):
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode:
        raise RuntimeError("Container package inspection failed; output suppressed")
    return result.stdout.strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True, help="already-built local image reference")
    parser.add_argument("--output", required=True, type=Path, help="directory for generated OpenVEX")
    args = parser.parse_args()

    match = re.fullmatch(r"(?P<repo>[a-z0-9./_-]+):(?P<tag>[A-Za-z0-9._-]+)", args.image)
    if not match:
        raise SystemExit("Image reference must be repository:tag; output suppressed")

    digest = run(["docker", "image", "inspect", "--format", "{{.Id}}", args.image])
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise RuntimeError("Unable to identify the inspected image digest")

    version = run([
        "docker", "run", "--rm", "--network", "none", "--read-only",
        "--entrypoint", "sh", args.image, "-c",
        "dpkg-query -W -f='${Version}' perl-base 2>/dev/null || true",
    ])
    if not version:
        print("No perl-base package found; no Perl VEX statement generated.")
        args.output.mkdir(mode=0o700, parents=True, exist_ok=True)
        return 0

    os_release = run([
        "docker", "run", "--rm", "--network", "none", "--read-only",
        "--entrypoint", "sh", args.image, "-c",
        '. /etc/os-release; printf "%s\\t%s\\t%s" "$ID" "$VERSION_CODENAME" "$VERSION_ID"',
    ])
    try:
        os_name, os_distro, os_version = os_release.split("\t")
    except ValueError:
        raise RuntimeError("Unable to identify the image's operating system") from None
    if os_name != "debian":
        print("Image is not Debian; no Debian Perl VEX statement generated.")
        args.output.mkdir(mode=0o700, parents=True, exist_ok=True)
        return 0

    module_path = run([
        "docker", "run", "--rm", "--network", "none", "--read-only",
        "--entrypoint", "perl", args.image, "-e", MODULE_CHECK,
    ])
    if module_path:
        print("CPAN::Meta::YAML is present; no VEX statement generated.")
        args.output.mkdir(mode=0o700, parents=True, exist_ok=True)
        return 0

    timestamp = dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")
    # Docker Scout may ignore tag-based VEX for images with attested SBOMs.
    # Bind this assessment to the exact image content inspected by the script.
    product = f"pkg:docker/{match.group('repo')}@{digest}"
    component = (
        "pkg:deb/debian/perl@"
        f"{quote(version, safe='.-~')}?os_distro={quote(os_distro)}"
        f"&os_name=debian&os_version={quote(os_version)}"
    )
    document = {
        "@context": "https://openvex.dev/ns/v0.2.0",
        "@id": f"urn:milk-schedule:vex:{CVE}:{match.group('tag')}",
        "author": AUTHOR,
        "timestamp": timestamp,
        "version": 1,
        "statements": [{
            "vulnerability": {"name": CVE},
            "timestamp": timestamp,
            "products": [{"@id": product, "subcomponents": [{"@id": component}]}],
            "status": "not_affected",
            "justification": "vulnerable_code_not_present",
            "impact_statement": (
                "The image contains perl-base but not CPAN::Meta::YAML, the module "
                "identified by the advisory as vulnerable. The statement is scoped "
                "to this image tag and the Debian perl package version inspected above."
            ),
        }],
    }
    args.output.mkdir(mode=0o700, parents=True, exist_ok=True)
    output = args.output / f"{CVE}.vex.json"
    output.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    print(f"Generated scoped VEX for {CVE}; vulnerable module absent; values suppressed.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except RuntimeError as error:
        raise SystemExit(f"VEX generation failed: {error}") from None
