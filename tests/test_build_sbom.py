"""The SBOM tool, offline: the subprocesses are replaced by the files they would write."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from tools import build_sbom
from tools.build_sbom import Environment, Package, SbomError

REPO_ROOT = Path(__file__).resolve().parents[1]
COMMIT = "a" * 40
CREATED = "2026-01-02T03:04:05Z"
SERIAL = "3e671687-395b-41f5-a30f-a58921a69b79"
WHEEL_NAME = "my_lastfm_player-1.2.3-py3-none-any.whl"
REQUESTS_URL = "https://files.pythonhosted.org/packages/ab/requests-2.0-py3-none-any.whl"
APACHE_CLASSIFIER = "License :: OSI Approved :: Apache Software License"


def _packages() -> dict[str, Package]:
    return {
        "my-lastfm-player": Package(
            "my-lastfm-player",
            "1.2.3",
            ("requests==2.0", "PyQt6-Qt6==6.1", 'pytest==9.0; extra == "dev"'),
        ),
        "requests": Package(
            "requests",
            "2.0",
            ("typing_extensions>=4", 'pytest; extra == "tests"', 'tomli; python_version < "3"'),
            download_url=REQUESTS_URL,
            sha256="b" * 64,
        ),
        "pyqt6-qt6": Package("PyQt6-Qt6", "6.1", license_text="LGPL v3"),
        "typing-extensions": Package("typing_extensions", "4.1"),
    }


def _component(name: str, version: str, *licenses: dict[str, str]) -> dict[str, Any]:
    return {
        "type": "library",
        "bom-ref": f"{name}=={version}",
        "name": name,
        "version": version,
        "purl": f"pkg:pypi/{name.lower().replace('_', '-')}@{version}",
        "licenses": [{"license": item} for item in licenses],
    }


def _raw_cyclonedx() -> dict[str, Any]:
    requests = _component("requests", "2.0", {"id": "Apache-2.0"}, {"name": APACHE_CLASSIFIER})
    requests["externalReferences"] = [
        {"type": "distribution", "url": "file:///home/someone/requests.whl"},
        {"type": "website", "url": "https://example.org/home/requests"},
    ]
    return {
        "$schema": "http://cyclonedx.org/schema/bom-1.6.schema.json",
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "version": 1,
        "metadata": {
            "component": {
                "type": "application",
                "bom-ref": "root-component",
                "name": "my-lastfm-player",
                "licenses": [{"license": {"id": "GPL-3.0-or-later"}}],
                "externalReferences": [{"type": "other", "url": "file:///tmp/build/x.whl"}],
            },
            "properties": [{"name": "cdx:reproducible", "value": "true"}],
        },
        "components": [
            requests,
            _component("PyQt6-Qt6", "6.1"),
            _component("typing_extensions", "4.1", {"id": "PSF-2.0"}),
        ],
        # As cyclonedx-py reports it: extras and markers are ignored.
        "dependencies": [{"ref": "root-component", "dependsOn": ["requests==2.0"]}],
    }


def _documents() -> tuple[dict[str, Any], dict[str, Any], dict[str, Package]]:
    packages = _packages()
    environment = Environment(packages, _raw_cyclonedx())
    bom = build_sbom.build_cyclonedx(environment, "c" * 64, COMMIT, CREATED, SERIAL)
    return bom, build_sbom.build_spdx(bom, packages, COMMIT), packages


def _content_errors(bom: Any, spdx: Any, packages: Any, version: str = "1.2.3") -> list[str]:
    return build_sbom.content_errors(bom, spdx, packages, version)


def test_both_documents_of_a_complete_environment_are_valid() -> None:
    bom, spdx, packages = _documents()

    assert _content_errors(bom, spdx, packages) == []
    assert build_sbom.cyclonedx_errors(bom) == []
    assert build_sbom.spdx_errors(spdx) == []


def test_main_component_identifies_the_wheel_in_both_documents() -> None:
    bom, spdx, _ = _documents()
    main = bom["metadata"]["component"]
    package = spdx["packages"][0]

    assert (main["name"], main["version"]) == ("my-lastfm-player", "1.2.3")
    assert main["purl"] == "pkg:github/marcelpetrick/mylastfmplayer@v1.2.3"
    assert main["hashes"] == [{"alg": "SHA-256", "content": "c" * 64}]
    assert package["checksums"] == [{"algorithm": "SHA256", "checksumValue": "c" * 64}]
    assert package["licenseDeclared"] == "GPL-3.0-or-later"
    assert package["downloadLocation"].endswith(f"myLastFmPlayer@{COMMIT}")
    assert "properties" not in bom["metadata"]


def test_spdx_package_carries_the_cyclonedx_data() -> None:
    _, spdx, _ = _documents()

    assert spdx["packages"][1] == {
        "SPDXID": "SPDXRef-Package-requests",
        "name": "requests",
        "versionInfo": "2.0",
        "downloadLocation": REQUESTS_URL,
        "filesAnalyzed": False,
        "licenseConcluded": "NOASSERTION",
        "licenseDeclared": "Apache-2.0",
        "copyrightText": "NOASSERTION",
        "externalRefs": [
            {
                "referenceCategory": "PACKAGE-MANAGER",
                "referenceType": "purl",
                "referenceLocator": "pkg:pypi/requests@2.0",
            }
        ],
        "checksums": [{"algorithm": "SHA256", "checksumValue": "b" * 64}],
    }
    assert spdx["packages"][2]["downloadLocation"] == "NOASSERTION"
    assert spdx["documentNamespace"] == (
        f"https://github.com/marcelpetrick/myLastFmPlayer/spdx/my-lastfm-player-1.2.3-{SERIAL}"
    )


def test_relationships_ignore_unrequested_extras_and_false_markers() -> None:
    _, spdx, _ = _documents()
    prefix = "SPDXRef-Package-"

    assert {
        (item["spdxElementId"], item["relationshipType"], item["relatedSpdxElement"])
        for item in spdx["relationships"]
    } == {
        ("SPDXRef-DOCUMENT", "DESCRIBES", f"{prefix}my-lastfm-player"),
        (f"{prefix}my-lastfm-player", "DEPENDS_ON", f"{prefix}requests"),
        (f"{prefix}my-lastfm-player", "DEPENDS_ON", f"{prefix}PyQt6-Qt6"),
        (f"{prefix}requests", "DEPENDS_ON", f"{prefix}typing-extensions"),
    }


def test_requested_extras_are_followed_even_when_the_package_was_seen_without_them() -> None:
    packages = {
        "my-lastfm-player": Package("my-lastfm-player", "1", ("a", "b")),
        "a": Package("a", "1", ('c; extra == "x"',)),
        "b": Package("b", "1", ("a[x]",)),
        "c": Package("c", "1"),
    }

    assert build_sbom.resolve_dependencies(packages) == {
        "my-lastfm-player": {"a", "b"},
        "a": {"c"},
        "b": {"a"},
        "c": set(),
    }


def test_ambiguous_licence_text_is_kept_as_a_license_ref() -> None:
    bom, spdx, _ = _documents()

    assert bom["components"][1]["licenses"][0]["license"]["name"] == "LGPL v3"
    assert spdx["packages"][2]["licenseDeclared"] == "LicenseRef-PyQt6-Qt6"
    assert spdx["hasExtractedLicensingInfos"] == [
        {
            "licenseId": "LicenseRef-PyQt6-Qt6",
            "name": "Licence declared by PyQt6-Qt6",
            "extractedText": "LGPL v3",
        }
    ]


@pytest.mark.parametrize(
    ("licenses", "expected"),
    [
        ([], ("NOASSERTION", "")),
        ([{"license": {"id": "MIT"}}], ("MIT", "")),
        ([{"expression": "MIT OR Apache-2.0"}], ("MIT OR Apache-2.0", "")),
        ([{"license": {"id": "MIT"}}, {"license": {"id": "PSF-2.0"}}], ("NOASSERTION", "")),
        ([{"license": {"id": "MIT"}}, {"license": {"name": "Custom"}}], ("NOASSERTION", "")),
        ([{"license": {"name": "One"}}, {"license": {"name": "Two"}}], ("NOASSERTION", "")),
        (
            [{"license": {"name": "License :: OSI Approved :: BSD License"}}],
            ("LicenseRef-some-lib", "License :: OSI Approved :: BSD License"),
        ),
    ],
)
def test_declared_license_never_guesses(licenses: list[Any], expected: tuple[str, str]) -> None:
    assert build_sbom.declared_license({"name": "some_lib", "licenses": licenses}) == expected


def test_local_references_are_removed_and_public_ones_kept() -> None:
    bom, spdx, _ = _documents()
    text = json.dumps([bom, spdx])

    assert "file:" not in text
    assert "/home/someone" not in text
    assert "https://example.org/home/requests" in text


@pytest.mark.parametrize(
    "leak",
    ["file:///x.whl", "/home/someone/x.whl", "built in /tmp/sbom-1", f"{Path.home()}/x"],
)
@pytest.mark.parametrize("target", ["CycloneDX", "SPDX"])
def test_a_remaining_local_path_is_an_error(leak: str, target: str) -> None:
    bom, spdx, packages = _documents()
    if target == "CycloneDX":
        bom["components"][0]["description"] = leak
    else:
        spdx["packages"][1]["comment"] = leak

    errors = _content_errors(bom, spdx, packages)

    assert errors == [f"{target} contains a local path: {leak}"]


def test_version_mismatch_with_the_wheel_is_an_error() -> None:
    assert _content_errors(*_documents(), version="1.2.4") == [
        "main component is 1.2.3, the wheel is 1.2.4"
    ]


@pytest.mark.parametrize("key", ["version", "purl"])
def test_component_without_version_or_purl_is_an_error(key: str) -> None:
    bom, spdx, packages = _documents()
    del bom["components"][0][key]

    assert f"requests has no {key}" in _content_errors(bom, spdx, packages)


def test_different_package_sets_are_an_error() -> None:
    bom, spdx, packages = _documents()
    del spdx["packages"][-1]

    assert _content_errors(bom, spdx, packages) == ["package sets differ: typing-extensions 4.1"]


def test_missing_direct_dependency_is_an_error() -> None:
    bom, spdx, packages = _documents()
    del bom["components"][0]
    del spdx["packages"][1]

    assert _content_errors(bom, spdx, packages) == ["direct dependency requests is missing"]


@pytest.mark.parametrize("name", ["pytest", "pip", "setuptools"])
def test_development_tool_is_an_error_unless_needed_at_runtime(name: str) -> None:
    raw = _raw_cyclonedx()
    raw["components"].append(_component(name, "9.0", {"id": "MIT"}))
    packages = _packages() | {name: Package(name, "9.0")}

    def errors() -> list[str]:
        environment = Environment(packages, raw)
        bom = build_sbom.build_cyclonedx(environment, "c" * 64, "", CREATED, SERIAL)
        return _content_errors(bom, build_sbom.build_spdx(bom, packages, ""), packages)

    assert errors() == [f"{name} is not a runtime dependency"]
    packages["typing-extensions"] = Package("typing_extensions", "4.1", (name,))
    assert errors() == []


def test_schema_violations_are_reported_for_both_formats() -> None:
    bom, spdx, _ = _documents()
    unknown_property = copy.deepcopy(bom) | {"unknown": 1}
    bad_license = copy.deepcopy(spdx)
    bad_license["packages"][1]["licenseDeclared"] = "LicenseRef-undefined"
    unparsable = copy.deepcopy(spdx)
    del unparsable["creationInfo"]

    assert build_sbom.cyclonedx_errors(unknown_property)[0].startswith("CycloneDX schema: ")
    assert "LicenseRef-undefined" in build_sbom.spdx_errors(bad_license)[0]
    assert build_sbom.spdx_errors(unparsable)[0].startswith("SPDX: ")


@pytest.fixture
def wheel(tmp_path: Path) -> Path:
    path = tmp_path / WHEEL_NAME
    path.write_bytes(b"wheel content")
    return path


@pytest.fixture
def commands(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Replace venv, pip, and cyclonedx-py by the files they leave behind."""
    calls: list[list[str]] = []

    def fake_run(command: list[str]) -> None:
        calls.append(list(command))
        if "venv" in command:
            Path(command[-1], "lib/python3.14/site-packages").mkdir(parents=True)
        elif "pip" in command:
            _fake_install(Path(command[command.index("--report") + 1]))
        else:
            output = Path(command[command.index("-o") + 1])
            output.write_text(json.dumps(_raw_cyclonedx()), encoding="utf-8")

    monkeypatch.setattr(build_sbom, "_run", fake_run)
    return calls


def _fake_install(report: Path) -> None:
    site_packages = report.parent / "venv/lib/python3.14/site-packages"
    for package in _packages().values():
        lines = [f"Name: {package.name}", f"Version: {package.version}"]
        lines += [f"Requires-Dist: {requirement}" for requirement in package.requires]
        if package.license_text:
            lines.append(f"License: {package.license_text}")
        info = site_packages / f"{package.name}-{package.version}.dist-info"
        info.mkdir()
        (info / "METADATA").write_text("\n".join(lines) + "\n", encoding="utf-8")
    downloads = {
        "requests": {"url": REQUESTS_URL, "archive_info": {"hashes": {"sha256": "b" * 64}}},
        "PyQt6_Qt6": {"url": "https://user:secret@mirror.example/q.whl", "archive_info": {}},
    }
    install = [
        {"metadata": {"name": name}, "download_info": info} for name, info in downloads.items()
    ]
    report.write_text(json.dumps({"install": install}), encoding="utf-8")


def _arguments(wheel: Path, output: Path) -> list[str]:
    return ["--wheel", str(wheel), "--output-dir", str(output), "--generated-at", CREATED]


def test_main_writes_both_files_from_an_environment_without_pip(
    wheel: Path, tmp_path: Path, commands: list[list[str]], capsys: pytest.CaptureFixture[str]
) -> None:
    output = tmp_path / "sbom"

    assert build_sbom.main([*_arguments(wheel, output), "--commit", COMMIT]) == 0

    captured = capsys.readouterr()
    assert captured.out == "SBOM: 4 packages; CycloneDX 1.6 and SPDX 2.3 valid\n"
    assert captured.err == ""
    assert "--without-pip" in commands[0]
    assert sorted(path.name for path in output.iterdir()) == [
        "my-lastfm-player-1.2.3.cdx.json",
        "my-lastfm-player-1.2.3.spdx.json",
    ]
    bom = json.loads((output / "my-lastfm-player-1.2.3.cdx.json").read_text(encoding="utf-8"))
    spdx_text = (output / "my-lastfm-player-1.2.3.spdx.json").read_text(encoding="utf-8")
    digest = hashlib.sha256(b"wheel content").hexdigest()
    assert bom["metadata"]["component"]["hashes"][0]["content"] == digest
    assert digest in spdx_text
    assert bom["metadata"]["timestamp"] == json.loads(spdx_text)["creationInfo"]["created"]
    assert REQUESTS_URL in spdx_text
    assert "mirror.example" not in spdx_text + json.dumps(bom)


def test_every_run_gets_its_own_namespace(
    wheel: Path, tmp_path: Path, commands: list[list[str]]
) -> None:
    namespaces = set()
    for _ in range(2):
        assert build_sbom.main(_arguments(wheel, tmp_path)) == 0
        spdx = json.loads((tmp_path / "my-lastfm-player-1.2.3.spdx.json").read_text("utf-8"))
        namespaces.add(spdx["documentNamespace"])

    assert len(namespaces) == 2


def test_missing_licence_is_reported_with_the_package_name(
    wheel: Path,
    tmp_path: Path,
    commands: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    raw = _raw_cyclonedx()
    del raw["components"][2]["licenses"]
    environment = Environment(_packages(), raw)
    monkeypatch.setattr(build_sbom, "inspect_wheel", lambda *_: environment)

    assert build_sbom.main(_arguments(wheel, tmp_path / "sbom")) == 0

    warning = "[WARN] typing_extensions: no clear licence, NOASSERTION\n"
    assert capsys.readouterr().err == warning


def test_failed_check_exits_with_1_and_writes_nothing(
    tmp_path: Path, commands: list[list[str]], capsys: pytest.CaptureFixture[str]
) -> None:
    other_version = tmp_path / WHEEL_NAME.replace("1.2.3", "1.2.4")
    other_version.write_bytes(b"")
    output = tmp_path / "sbom"

    assert build_sbom.main(_arguments(other_version, output)) == 1

    captured = capsys.readouterr()
    assert captured.err == "[ERROR] main component is 1.2.3, the wheel is 1.2.4\n"
    assert captured.out == ""
    assert not output.exists()


@pytest.mark.parametrize("name", [WHEEL_NAME, "existing.whl"])
def test_missing_or_misnamed_wheel_exits_with_1(
    name: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "existing.whl").write_bytes(b"")

    assert build_sbom.main(_arguments(tmp_path / name, tmp_path / "sbom")) == 1
    assert "[ERROR] not a wheel file" in capsys.readouterr().err


def test_failing_command_reports_its_output_and_hides_python_variables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_subprocess(command: list[str], **options: Any) -> Any:
        assert not any(key.startswith("PYTHON") for key in options["env"])
        return build_sbom.subprocess.CompletedProcess(command, 1, "", "no such package\n")

    monkeypatch.setenv("PYTHONPATH", "/somewhere")
    monkeypatch.setattr(build_sbom.subprocess, "run", fake_subprocess)

    with pytest.raises(SbomError, match="command failed: pip install x\nno such package"):
        build_sbom._run(["pip", "install", "x"])


def test_release_workflow_publishes_both_sboms() -> None:
    workflow = (REPO_ROOT / ".github/workflows/manual-release.yml").read_text(encoding="utf-8")

    for suffix in ("cdx", "spdx"):
        assert f'"sbom/my-lastfm-player-${{VERSION}}.{suffix}.json"' in workflow
        assert f'"release-assets/${{PREFIX}}.{suffix}.json#SBOM, ' in workflow
        assert f"(.{suffix}.json) |" in workflow


def test_pipeline_runs_the_sbom_stage_as_mandatory() -> None:
    script = (REPO_ROOT / "localPipeline.sh").read_text(encoding="utf-8")

    assert "tools/build_sbom.py" in script
    assert '"${SBOM_OK}" -eq 1 ]]; then\n        exit_code=0' in script
