#!/usr/bin/env python3
"""Static and executable tests for the reusable workflow's compiled-cache contract."""
from pathlib import Path
import os
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]
RUN = ROOT / ".github" / "workflows" / "run-diffmagic.yml"
INSTALL = ROOT / ".github" / "workflows" / "install-diffmagic.yml"


def extract_cache_guard(workflow: str) -> str:
    marker = "- name: Fail clearly if compiled-product caches are unavailable"
    start = workflow.index(marker)
    run_marker = "        run: |\n"
    run_start = workflow.index(run_marker, start) + len(run_marker)
    end = workflow.index("\n      - name:", run_start)
    lines = workflow[run_start:end].splitlines()
    return "\n".join(line[10:] if line.startswith("          ") else line for line in lines)


def extract_identity_gate(workflow: str) -> str:
    marker = "- name: Fail closed if the job workflow identity is unavailable"
    start = workflow.index(marker)
    run_marker = "        run: |\n"
    run_start = workflow.index(run_marker, start) + len(run_marker)
    end = workflow.index("\n      - name:", run_start)
    lines = workflow[run_start:end].splitlines()
    return "\n".join(line[10:] if line.startswith("          ") else line for line in lines)


def run_gate(script: str, repository: str, sha: str) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env.update({"CENTRAL_REPOSITORY": repository, "CENTRAL_SHA": sha})
    return subprocess.run(["bash", "-c", script], env=env, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


def prepare_cached_products(root: Path) -> None:
    binary = root / "Diffmagic/difftastic_for_diffmagic/target/release/difft"
    classes = root / "Diffmagic/diffmagic/diffmagicmaven/target/classes"
    cp = root / "Diffmagic/diffmagic/diffmagicmaven/cp.txt"
    dependency = root / "dependency.jar"
    binary.parent.mkdir(parents=True, exist_ok=True)
    classes.mkdir(parents=True, exist_ok=True)
    binary.write_text("#!/bin/sh\necho 'difft test binary'\n", encoding="utf-8")
    binary.chmod(0o755)
    (classes / "Main.class").write_bytes(b"compiled-class-placeholder")
    dependency.write_bytes(b"jar-placeholder")
    cp.write_text(str(dependency) + "\n", encoding="utf-8")


def run_guard(script: str, root: Path, difftastic_hit: str, maven_hit: str) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env.update({"DIFFTASTIC_HIT": difftastic_hit, "MAVEN_HIT": maven_hit})
    return subprocess.run(["bash", "-c", script], cwd=root, env=env,
                          text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


def main() -> None:
    run_workflow = RUN.read_text(encoding="utf-8")
    install_workflow = INSTALL.read_text(encoding="utf-8")
    assert "restore-keys:" not in run_workflow
    assert "DIFFMAGIC_RUNTIME_IMAGE" not in run_workflow
    assert "cargo build" not in run_workflow and "mvn package" not in run_workflow
    assert "mvn -B -q exec:java" in run_workflow
    for path in (
        "Diffmagic/difftastic_for_diffmagic/target/release/difft",
        "Diffmagic/diffmagic/diffmagicmaven/target/classes",
        "Diffmagic/diffmagic/diffmagicmaven/cp.txt",
    ):
        assert path in run_workflow and path in install_workflow, f"cache path mismatch: {path}"

    run_keys = [line.strip().split("key: ", 1)[1] for line in run_workflow.splitlines()
                if line.strip().startswith("key:")]
    install_keys = [line.strip().split("key: ", 1)[1] for line in install_workflow.splitlines()
                    if line.strip().startswith("key:")]
    normalize = lambda value: (value.replace("steps.source.outputs.difftastic_revision", "steps.source-revisions.outputs.difftastic_revision")
        .replace("steps.source.outputs.difftastic_cache_fingerprint", "steps.source-revisions.outputs.difftastic_cache_fingerprint")
        .replace("steps.source.outputs.java_revision", "steps.source-revisions.outputs.java_revision")
        .replace("steps.maven.outputs.version", "steps.maven-version.outputs.version")
        .replace(".diffmagic-central/pom.xml", "pom.xml"))
    assert len(run_keys) == 2 and len(install_keys) >= 2
    assert [normalize(x) for x in run_keys] == install_keys[:2], "compiled cache key formulas differ from install workflow"

    guard = extract_cache_guard(run_workflow)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        miss_difftastic = run_guard(guard, root, "false", "true")
        assert miss_difftastic.returncode != 0 and "Customized Difftastic cache miss" in miss_difftastic.stdout
        prepare_cached_products(root)
        miss_maven = run_guard(guard, root, "true", "false")
        assert miss_maven.returncode != 0 and "Maven compiled-output cache miss" in miss_maven.stdout
        hit = run_guard(guard, root, "true", "true")
        assert hit.returncode == 0, hit.stdout
        assert "difft test binary" in hit.stdout
    gate = extract_identity_gate(run_workflow)
    good_sha = "0123456789abcdef0123456789abcdef01234567"
    good_repo = "etbrem/diffmagic-gitflow"
    for repo, sha, message in (
        ("", good_sha, "Refusing to read central support files"),
        (good_repo, "", "Refusing to read central support files"),
        (good_repo, "abc123", "not a full 40-character lowercase hex SHA"),
        (good_repo, good_sha.upper(), "not a full 40-character lowercase hex SHA"),
        ("bad repo", good_sha, "not an OWNER/REPO"),
    ):
        result = run_gate(gate, repo, sha)
        assert result.returncode != 0 and message in result.stdout, (repo, sha, result.stdout)
    assert run_gate(gate, good_repo, good_sha).returncode == 0
    for needle in ("path: .diffmagic-central", "persist-credentials: false", "job.workflow_sha"):
        assert needle in run_workflow, needle
    for forbidden in ("github.workflow_sha", "python3 .github/scripts/", "bash .github/scripts/"):
        assert forbidden not in run_workflow, forbidden
    print("Cache contract passed: exact key formulas/paths, no restore fallback, both miss guards fail early, cache-hit validation succeeds, workflow identity gate fails closed on empty/invalid identity.")


if __name__ == "__main__":
    main()
