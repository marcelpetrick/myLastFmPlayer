"""Build the CycloneDX 1.6 and SPDX 2.3 software bills of materials of a built wheel.

The wheel is installed into an empty temporary environment, so the documents list exactly
the runtime packages. Nothing is written unless both documents pass every check.

Usage: python tools/build_sbom.py --wheel PATH --output-dir DIR
       [--commit SHA] [--generated-at ISO]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from importlib.metadata import distributions
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from cyclonedx.schema import SchemaVersion
from cyclonedx.validation.json import JsonStrictValidator
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from spdx_tools.spdx.parser.error import SPDXParsingError
from spdx_tools.spdx.parser.jsonlikedict.json_like_dict_parser import JsonLikeDictParser
from spdx_tools.spdx.validation.document_validator import validate_full_spdx_document

type Json = dict[str, Any]

REPO_ROOT = Path(__file__).resolve().parents[1]
PROJECT = "my-lastfm-player"
REPOSITORY_URL = "https://github.com/marcelpetrick/myLastFmPlayer"
PYPI_DOWNLOAD_HOST = "files.pythonhosted.org"
NOASSERTION = "NOASSERTION"
LOCAL_PATH = re.compile(
    r"file:/|(?<![\w.:/-])/(?:home|Users|root|tmp|private|var|opt|mnt)/", re.IGNORECASE
)


class SbomError(Exception):
    """The SBOM could not be built or failed a check."""


@dataclass(frozen=True)
class Package:
    """An installed distribution, read from its own metadata."""

    name: str
    version: str
    requires: tuple[str, ...] = ()
    license_text: str = ""
    download_url: str = ""
    sha256: str = ""


@dataclass
class Environment:
    """The packages of the clean environment by normalised name, and their raw CycloneDX."""

    packages: dict[str, Package]
    cyclonedx: Json = field(default_factory=dict)


def _run(command: Sequence[str]) -> None:
    # PYTHONPATH and friends would leak packages into the clean environment.
    env = {key: value for key, value in os.environ.items() if not key.startswith("PYTHON")}
    result = subprocess.run(command, env=env, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        details = (result.stderr or result.stdout).strip()
        raise SbomError(f"command failed: {' '.join(command)}\n{details}")


def read_packages(site_packages: Path, pip_report: Json) -> dict[str, Package]:
    """Read the installed packages; pip's report adds where each one was downloaded."""
    downloads: dict[str, Json] = {
        canonicalize_name(item["metadata"]["name"]): item["download_info"]
        for item in pip_report["install"]
    }
    packages: dict[str, Package] = {}
    for dist in distributions(path=[str(site_packages)]):
        name = dist.metadata["Name"]
        download = downloads.get(canonicalize_name(name), {})
        url = download.get("url", "")
        packages[canonicalize_name(name)] = Package(
            name=name,
            version=dist.version,
            requires=tuple(dist.requires or ()),
            license_text=(dist.metadata.get("License") or "").strip(),
            # Any other host may be a private mirror or a local path.
            download_url=url if urlsplit(url).hostname == PYPI_DOWNLOAD_HOST else "",
            sha256=download.get("archive_info", {}).get("hashes", {}).get("sha256", ""),
        )
    return packages


def inspect_wheel(wheel: Path, work_dir: Path) -> Environment:
    """Install the wheel into an empty environment without pip and describe the result."""
    venv = work_dir / "venv"
    python = str(venv / "bin/python")
    report = work_dir / "pip-report.json"
    bom = work_dir / "bom.json"
    _run([sys.executable, "-m", "venv", "--without-pip", str(venv)])
    _run(
        [sys.executable, "-m", "pip", "--python", python, "--disable-pip-version-check"]
        + ["install", "--quiet", "--report", str(report), str(wheel)]
    )
    _run(
        [sys.executable, "-m", "cyclonedx_py", "environment"]
        + ["--pyproject", str(REPO_ROOT / "pyproject.toml"), "--mc-type", "application"]
        + ["--sv", "1.6", "--of", "JSON", "--output-reproducible", "-o", str(bom), python]
    )
    site_packages = next(venv.glob("lib/python*/site-packages"))
    return Environment(
        read_packages(site_packages, json.loads(report.read_text(encoding="utf-8"))),
        json.loads(bom.read_text(encoding="utf-8")),
    )


def _required(package: Package, extras: Iterable[str]) -> Iterator[Requirement]:
    for line in package.requires:
        requirement = Requirement(line)
        marker = requirement.marker
        if marker is None or any(marker.evaluate({"extra": extra}) for extra in ("", *extras)):
            yield requirement


def resolve_dependencies(packages: dict[str, Package]) -> dict[str, set[str]]:
    """Map every package needed at runtime to its installed direct dependencies.

    cyclonedx-py ignores environment markers and follows extras nobody requested, so its
    own graph would present development tools as dependencies.
    """
    extras: dict[str, set[str]] = {PROJECT: set()}
    graph: dict[str, set[str]] = {}
    queue = [PROJECT]
    while queue:
        name = queue.pop()
        graph[name] = set()
        for requirement in _required(packages[name], extras[name]):
            target = canonicalize_name(requirement.name)
            if target not in packages:
                continue
            graph[name].add(target)
            known = extras.setdefault(target, set())
            if target not in graph or not requirement.extras <= known:
                known |= requirement.extras
                queue.append(target)
    return graph


def build_cyclonedx(
    environment: Environment, wheel_sha256: str, commit: str, generated_at: str, serial: str
) -> Json:
    """Complete the raw CycloneDX document and remove what is only true on this machine."""
    packages = environment.packages
    bom: Json = json.loads(json.dumps(environment.cyclonedx))
    main = bom["metadata"]["component"]
    version = packages[PROJECT].version
    owner_and_name = urlsplit(REPOSITORY_URL).path.lower()
    main |= {
        "version": version,
        # Not a PyPI URL: the project is only published on GitHub.
        "purl": f"pkg:github{owner_and_name}@v{version}",
        "hashes": [{"alg": "SHA-256", "content": wheel_sha256}],
    }
    if commit:
        main.setdefault("externalReferences", []).append(
            {"type": "vcs", "url": REPOSITORY_URL, "comment": f"commit {commit}"}
        )
    bom["serialNumber"] = f"urn:uuid:{serial}"
    bom["metadata"]["timestamp"] = generated_at
    # Only holds the claim that the document has no timestamp and no serial number.
    bom["metadata"].pop("properties", None)

    components = bom.setdefault("components", [])
    for component in components:
        package = packages[canonicalize_name(component["name"])]
        if package.sha256:
            component["hashes"] = [{"alg": "SHA-256", "content": package.sha256}]
        if package.download_url:
            component.setdefault("externalReferences", []).append(
                {"type": "distribution", "url": package.download_url}
            )
        # cyclonedx-py drops a licence field that is not an SPDX identifier.
        if not component.get("licenses") and package.license_text:
            component["licenses"] = [
                {"license": {"name": package.license_text, "acknowledgement": "declared"}}
            ]
    for component in (main, *components):
        references = component.get("externalReferences", [])
        component["externalReferences"] = [
            reference for reference in references if not LOCAL_PATH.search(reference["url"])
        ]

    refs: dict[str, str] = {
        canonicalize_name(item["name"]): item["bom-ref"] for item in (main, *components)
    }
    bom["dependencies"] = [
        {
            "ref": refs[name],
            "dependsOn": sorted(refs[target] for target in targets if target in refs),
        }
        for name, targets in sorted(resolve_dependencies(packages).items())
        if name in refs
    ]
    return bom


def declared_license(component: Json) -> tuple[str, str]:
    """Return the SPDX licence of a component and the text behind a LicenseRef, if any.

    Only identifiers and expressions are taken over. Classifiers such as "BSD License" are
    too vague to add to an identifier; several licences without a stated relation
    (AND or OR) are not combined.
    """
    entries = component.get("licenses", [])
    expressions = {entry["expression"] for entry in entries if "expression" in entry}
    licenses = [entry["license"] for entry in entries if "license" in entry]
    known = expressions | {item["id"] for item in licenses if "id" in item}
    names = {item["name"] for item in licenses if "name" in item}
    specific = {name for name in names if not name.startswith("License ::")}
    if len(known) == 1 and not specific:
        return known.pop(), ""
    texts = specific or names
    if not known and len(texts) == 1:
        return f"LicenseRef-{_spdx_id(component['name'])}", texts.pop()
    return NOASSERTION, ""


def _spdx_id(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9.-]+", "-", name)


def _spdx_package(component: Json, download_location: str, license_id: str) -> Json:
    package: Json = {
        "SPDXID": f"SPDXRef-Package-{_spdx_id(component['name'])}",
        "name": component["name"],
        "versionInfo": component.get("version", ""),
        "downloadLocation": download_location or NOASSERTION,
        "filesAnalyzed": False,
        "licenseConcluded": NOASSERTION,
        "licenseDeclared": license_id,
        "copyrightText": NOASSERTION,
        "externalRefs": [
            {
                "referenceCategory": "PACKAGE-MANAGER",
                "referenceType": "purl",
                "referenceLocator": component.get("purl", ""),
            }
        ],
    }
    if hashes := component.get("hashes"):
        package["checksums"] = [{"algorithm": "SHA256", "checksumValue": hashes[0]["content"]}]
    return package


def build_spdx(bom: Json, packages: dict[str, Package], commit: str) -> Json:
    """Derive the SPDX document from the CycloneDX one, so both list the same packages."""
    main = bom["metadata"]["component"]
    document_name = f"{main['name']}-{main['version']}"
    ids: dict[str, str] = {}
    spdx_packages = []
    extracted = []
    for component in (main, *bom["components"]):
        if component is main:
            location = f"git+{REPOSITORY_URL}@{commit}" if commit else ""
        else:
            location = packages[canonicalize_name(component["name"])].download_url
        license_id, text = declared_license(component)
        if text:
            extracted.append(
                {
                    "licenseId": license_id,
                    "name": f"Licence declared by {component['name']}",
                    "extractedText": text,
                }
            )
        package = _spdx_package(component, location, license_id)
        ids[component["bom-ref"]] = package["SPDXID"]
        spdx_packages.append(package)
    spdx_packages[0]["primaryPackagePurpose"] = "APPLICATION"

    relationships = [("SPDXRef-DOCUMENT", "DESCRIBES", ids[main["bom-ref"]])]
    for dependency in bom["dependencies"]:
        for target in dependency["dependsOn"]:
            relationships.append((ids[dependency["ref"]], "DEPENDS_ON", ids[target]))
    serial = bom["serialNumber"].removeprefix("urn:uuid:")
    return {
        "spdxVersion": "SPDX-2.3",
        "dataLicense": "CC0-1.0",
        "SPDXID": "SPDXRef-DOCUMENT",
        "name": document_name,
        "documentNamespace": f"{REPOSITORY_URL}/spdx/{document_name}-{serial}",
        "creationInfo": {
            "created": bom["metadata"]["timestamp"],
            "creators": [f"Tool: {PROJECT}-build_sbom"],
        },
        "packages": spdx_packages,
        "hasExtractedLicensingInfos": extracted,
        "relationships": [
            {"spdxElementId": source, "relationshipType": kind, "relatedSpdxElement": target}
            for source, kind, target in relationships
        ],
    }


def cyclonedx_errors(bom: Json) -> list[str]:
    validator = JsonStrictValidator(SchemaVersion.V1_6)
    errors = validator.validate_str(json.dumps(bom), all_errors=True) or ()
    return [f"CycloneDX schema: {str(error.data.message)[:300]}" for error in errors]


def spdx_errors(document: Json) -> list[str]:
    try:
        parsed = JsonLikeDictParser().parse(document)  # type: ignore[no-untyped-call]
    except SPDXParsingError as error:
        messages = error.get_messages()  # type: ignore[no-untyped-call]
        return [f"SPDX: {message}" for message in messages]
    return [
        f"SPDX: {message.validation_message}" for message in validate_full_spdx_document(parsed)
    ]


def content_errors(
    bom: Json, spdx: Json, packages: dict[str, Package], wheel_version: str
) -> list[str]:
    """Check what the schemas cannot know: versions, completeness, and scope."""
    errors = []
    main = bom["metadata"]["component"]
    components = [main, *bom["components"]]
    if main.get("version") != wheel_version:
        errors.append(f"main component is {main.get('version')}, the wheel is {wheel_version}")
    for component in components:
        for key in ("version", "purl"):
            if not component.get(key):
                errors.append(f"{component['name']} has no {key}")

    in_cyclonedx = {(canonicalize_name(c["name"]), c.get("version", "")) for c in components}
    in_spdx = {(canonicalize_name(p["name"]), p["versionInfo"]) for p in spdx["packages"]}
    if difference := in_cyclonedx ^ in_spdx:
        names = ", ".join(sorted(f"{name} {version}" for name, version in difference))
        errors.append(f"package sets differ: {names}")

    listed = {name for name, _version in in_cyclonedx}
    for requirement in _required(packages[PROJECT], ()):
        if canonicalize_name(requirement.name) not in listed:
            errors.append(f"direct dependency {requirement.name} is missing")
    for name in sorted(listed - resolve_dependencies(packages).keys()):
        errors.append(f"{name} is not a runtime dependency")

    for label, document in (("CycloneDX", bom), ("SPDX", spdx)):
        for text in _strings(document):
            if LOCAL_PATH.search(text) or str(Path.home()) + "/" in text:
                errors.append(f"{label} contains a local path: {text[:200]}")
    return errors


def _strings(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def build_sbom(wheel: Path, output_dir: Path, commit: str, generated_at: str) -> str:
    """Write both documents and return the summary line; raise SbomError on any problem."""
    if not wheel.is_file() or wheel.name.count("-") < 4:
        raise SbomError(f"not a wheel file: {wheel}")
    wheel_version = wheel.name.split("-")[1]
    wheel_sha256 = hashlib.sha256(wheel.read_bytes()).hexdigest()
    with tempfile.TemporaryDirectory(prefix="sbom-") as work_dir:
        environment = inspect_wheel(wheel.resolve(), Path(work_dir))

    packages = environment.packages
    bom = build_cyclonedx(environment, wheel_sha256, commit, generated_at, str(uuid4()))
    spdx = build_spdx(bom, packages, commit)
    errors = content_errors(bom, spdx, packages, wheel_version)
    errors += cyclonedx_errors(bom) + spdx_errors(spdx)
    if errors:
        raise SbomError("\n".join(errors))

    for package in spdx["packages"]:
        if package["licenseDeclared"] == NOASSERTION:
            print(f"[WARN] {package['name']}: no clear licence, NOASSERTION", file=sys.stderr)
    output_dir.mkdir(parents=True, exist_ok=True)
    for suffix, document in (("cdx", bom), ("spdx", spdx)):
        path = output_dir / f"{PROJECT}-{wheel_version}.{suffix}.json"
        path.write_text(
            json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    count = len(spdx["packages"])
    return f"SBOM: {count} packages; CycloneDX 1.6 and SPDX 2.3 valid"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the CycloneDX and SPDX SBOMs of a wheel.")
    parser.add_argument("--wheel", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--commit", default="")
    parser.add_argument("--generated-at", default=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"))
    args = parser.parse_args(argv)
    try:
        print(build_sbom(args.wheel, args.output_dir, args.commit, args.generated_at))
    except SbomError as error:
        for line in str(error).splitlines():
            print(f"[ERROR] {line}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
