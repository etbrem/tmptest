#!/usr/bin/env python3
"""Integration tests for the deterministic Diffmagic artifact staging helper."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / ".github/scripts/stage-diffmagic-artifact.sh"
OUTPUTS = (
    "lhs.json",
    "rhs.json",
    "result.txt",
    "log.txt",
    "diff_components.json",
    "diff_nodes.json",
    "precomputed_diffs.json",
)


def git_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "Artifact Tests"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "artifact-tests@example.invalid"], check=True)
    (path / "revision-marker.txt").write_text(path.name + "\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-qm", "fixture revision"], check=True)


def run_helper(base: Path, files: Path, prefix: str = "", label: str = "run") -> tuple[subprocess.CompletedProcess, Path, dict]:
    output_file = base / f"{label}.outputs"
    stage_parent = base / f"staging-{label}"
    inputs_file = base / f"{label}.inputs.json"
    inputs_file.write_text(json.dumps({"mode": "directory-pair", "selectors": {"lhs": "https://github.com/acme/a/tree/main/src", "rhs": "https://github.com/acme/b/tree/main/src"}, "statistics": {"lhs_files": 2, "rhs_files": 2}}), encoding="utf-8")
    env = os.environ.copy()
    env.update({
        "FILES_DIR": str(files),
        "DIFFMAGIC_ROOT": str(base / "Diffmagic"),
        "FIXTURE_ROOT": str(base / "change_viewer-examples"),
        "PROVENANCE_FILE": str(base / "installation-provenance.txt"),
        "MATERIALIZATION_FILE": str(inputs_file),
        "DIFFTASTIC_REVISION": "d" * 40,
        "JAVA_REVISION": "j" * 40,
        "ARTIFACT_PREFIX": prefix,
        "STAGING_PARENT": str(stage_parent),
        "GITHUB_OUTPUT": str(output_file),
        "GITHUB_WORKSPACE": str(base),
        "GITHUB_REPOSITORY": "etbrem/diffmagic-gitflow",
        "GITHUB_SHA": "a" * 40,
        "GITHUB_REF": "refs/heads/artifact-tests",
        "GITHUB_RUN_ID": "123456",
        "GITHUB_SERVER_URL": "https://github.com",
    })
    result = subprocess.run(["bash", str(HELPER)], cwd=ROOT, env=env, text=True, capture_output=True)
    outputs = {}
    if output_file.exists():
        for line in output_file.read_text(encoding="utf-8").splitlines():
            key, value = line.split("=", 1)
            outputs[key] = value
    return result, stage_parent, outputs


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="diffmagic-artifact-test-") as temp:
        base = Path(temp)
        umbrella = base / "Diffmagic"
        git_repo(umbrella)
        git_repo(umbrella / "diffmagic")
        git_repo(umbrella / "difftastic_for_diffmagic")
        fixture = base / "change_viewer-examples"
        git_repo(fixture)
        provenance = base / "installation-provenance.txt"
        provenance.write_text("test toolchain provenance\n", encoding="utf-8")

        files = umbrella / "difftastic_for_diffmagic" / "Files"
        (files / "lhs/src").mkdir(parents=True)
        (files / "rhs/src").mkdir(parents=True)
        (files / "lhs/src/Main.java").write_text("class Main { int value = 1; }\n", encoding="utf-8")
        (files / "rhs/src/Main.java").write_text("class Main { int value = 2; }\n", encoding="utf-8")
        examples = files / "Examples/complexWithGenerics"
        examples.mkdir(parents=True)
        (examples / "rhs.json").write_text("STALE EXAMPLE RHS\n", encoding="utf-8")
        (examples / "log.txt").write_text("STALE EXAMPLE LOG\n", encoding="utf-8")
        # A stale unrelated root file must never enter the curated artifact.
        (files / "unrelated-stale.json").write_text("unrelated stale file\n", encoding="utf-8")
        for name in OUTPUTS:
            (files / name).write_text(f"ROOT OUTPUT: {name}\n", encoding="utf-8")

        first, first_parent, first_outputs = run_helper(base, files, label="default")
        assert first.returncode == 0, first.stderr
        name = first_outputs["artifact_name"]
        assert name.startswith("diffmagic-") and len(name.rsplit("-", 1)[1]) == 16, name
        first_artifact = Path(first_outputs["artifact_path"])
        manifest = json.loads((first_artifact / "manifest.json").read_text(encoding="utf-8"))
        full_hash = manifest["identity"]["full_hash"]
        assert manifest["input_references"]["mode"] == "directory-pair"
        assert manifest["input_references"]["selectors"]["lhs"].endswith("/src")
        assert manifest["source_revisions"]["difftastic_source_sha"] == "d" * 40
        assert manifest["source_revisions"]["java_source_sha"] == "j" * 40
        assert len(full_hash) == 64 and name.endswith(full_hash[:16])
        patch_bytes = (first_artifact / "input-diff.patch").read_bytes()
        assert hashlib.sha256(patch_bytes).hexdigest() == full_hash
        assert "lhs/src/Main.java" in patch_bytes.decode()
        assert "rhs/src/Main.java" in patch_bytes.decode()
        assert (first_artifact / "outputs/rhs.json").read_text(encoding="utf-8") == "ROOT OUTPUT: rhs.json\n"
        assert (first_artifact / "outputs/log.txt").read_text(encoding="utf-8") == "ROOT OUTPUT: log.txt\n"
        assert not (first_artifact / "Examples").exists()
        assert not (first_artifact / "outputs/unrelated-stale.json").exists()
        assert set(manifest["file_checksums_sha256"]) == {
            *(f"outputs/{name}" for name in OUTPUTS), "input-diff.patch", "provenance.txt"
        }

        same, _, same_outputs = run_helper(base, files, label="same")
        assert same.returncode == 0, same.stderr
        assert same_outputs["artifact_name"] == name, (same_outputs["artifact_name"], name)

        # GNU diff status 0 (identical input trees) is also a valid hash input.
        rhs_source = files / "rhs/src/Main.java"
        original_rhs = rhs_source.read_text(encoding="utf-8")
        rhs_source.write_text((files / "lhs/src/Main.java").read_text(encoding="utf-8"), encoding="utf-8")
        identical, _, identical_outputs = run_helper(base, files, label="identical")
        assert identical.returncode == 0, identical.stderr
        identical_manifest = json.loads((Path(identical_outputs["artifact_path"]) / "manifest.json").read_text(encoding="utf-8"))
        assert identical_manifest["identity"]["full_hash"] == hashlib.sha256(b"").hexdigest()
        rhs_source.write_text(original_rhs, encoding="utf-8")

        prefixed, _, prefixed_outputs = run_helper(base, files, prefix="Kafka", label="prefix")
        assert prefixed.returncode == 0, prefixed.stderr
        assert prefixed_outputs["artifact_name"] == "kafka-" + full_hash[:16]

        invalid, invalid_parent, _ = run_helper(base, files, prefix="../unsafe", label="invalid")
        assert invalid.returncode != 0
        assert not invalid_parent.exists()

        (files / "rhs/src/Main.java").write_text("class Main { int value = 3; }\n", encoding="utf-8")
        different, _, different_outputs = run_helper(base, files, label="different")
        assert different.returncode == 0, different.stderr
        assert different_outputs["artifact_name"] != name

        # Missing a genuinely required output still fails closed.
        (files / "diff_nodes.json").unlink()
        missing, missing_parent, _ = run_helper(base, files, label="missing")
        assert missing.returncode != 0
        assert "Required Diffmagic output is missing or empty" in missing.stdout
        assert not missing_parent.exists()

    print("Artifact staging tests passed: seven required outputs, stale-file exclusion, default/prefixed naming, stable diff identity, exact-root staging, and fail-closed validation.")


if __name__ == "__main__":
    main()
