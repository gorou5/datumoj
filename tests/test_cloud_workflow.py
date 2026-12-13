"""Static checks on the public writer workflow; no Actions execution or network."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github/workflows"
SHA256 = "9f9ff52b8297d6e40904f22bac09eac587a05111762bf278359621fbdb53dbb9"
SECRETS = {"R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_ENDPOINT", "DATUMOJ_S3_BUCKET", "DATUMOJ_S3_PREFIX", "ESTAT_APP_ID"}


@pytest.fixture(params=["run", "embed"])
def workflow_path(request):
    return WORKFLOWS / f"cloud-{request.param}.yml"


def load(workflow_path):
    return yaml.safe_load(workflow_path.read_text())


def test_triggers_concurrency_permissions_and_timeout(workflow_path):
    workflow = load(workflow_path)
    if workflow_path.stem == "cloud-run":
        assert set(workflow["on"]) == {"workflow_dispatch", "schedule"}
        assert workflow["on"]["schedule"] == [{"cron": "17 0-23/3 * * *"}]
    else:
        assert set(workflow["on"]) == {"workflow_dispatch"}
    assert workflow["concurrency"] == {"group": "rikolto-cloud-run", "cancel-in-progress": False}
    expected = {"contents": "read", "issues": "write"} if workflow_path.stem == "cloud-run" else {"contents": "read"}
    assert workflow["permissions"] == expected
    assert set(workflow["jobs"]) == {"run"}
    job = workflow["jobs"]["run"]
    assert job["if"] == "github.repository == 'gorou5/datumoj'"
    if workflow_path.stem == "cloud-run":
        assert 0 < job["timeout-minutes"] <= 90
    else:
        assert job["timeout-minutes"] == 150
    assert "permissions" not in job
    text = workflow_path.read_text()
    assert "pull_request" not in text and "pull_request_target" not in text


def test_secrets_are_only_env_references_and_no_public_storage_vars(workflow_path):
    secrets = SECRETS | {"COMTRADE_API_KEY"} if workflow_path.stem == "cloud-run" else SECRETS - {"ESTAT_APP_ID"}
    workflow = load(workflow_path)
    references = []

    def walk(value, path=()):
        if isinstance(value, dict):
            for key, item in value.items():
                walk(item, (*path, key))
        elif isinstance(value, list):
            for index, item in enumerate(value):
                walk(item, (*path, index))
        elif isinstance(value, str):
            assert "vars." not in value
            if "secrets." in value:
                assert path[-2] == "env"
                assert path[-1] in secrets
                assert value == '${{ secrets.' + path[-1] + ' }}'
                references.append(path[-1])

    walk(workflow)
    assert set(references) == secrets and len(references) == len(secrets)


def test_actions_pinned_dependencies_frozen_model_cached_and_no_data_artifacts(workflow_path):
    steps = load(workflow_path)["jobs"]["run"]["steps"]
    for step in steps:
        if "uses" in step:
            assert re.fullmatch(r"[\w-]+/[\w-]+(?:/[\w-]+)?@[a-f0-9]{40}", step["uses"])
            assert "upload-artifact" not in step["uses"]
        script = step.get("run", "")
        assert not re.search(r"(?m)^\s*(?:env|printenv|set\s+-x|export\s+-p)\s*(?:$|[|;])", script)
        assert not re.search(r"(?:echo|printf).*\$(?:\{|)(?:R2_|DATUMOJ_S3_|ESTAT_)", script)
        assert not re.search(r"toJSON\s*\(\s*(?:env|secrets|vars)\s*\)", script)
    assert any(s.get("run") == "uv sync --frozen --python 3.12" for s in steps)
    setup = next(s for s in steps if s.get("uses", "").startswith("astral-sh/setup-uv@"))
    assert re.fullmatch(r"\d+\.\d+\.\d+", setup["with"]["version"])
    cache = next(s for s in steps if s.get("uses", "").startswith("actions/cache@"))
    assert cache["with"]["path"] == "~/.ollama/models"
    assert "bge-m3" in cache["with"]["key"]
    assert any("ollama pull bge-m3" in s.get("run", "") for s in steps)
    subcommand = "run" if workflow_path.stem == "cloud-run" else "embed"
    command = next(s for s in steps if f"rikolto cloud {subcommand}" in s.get("run", ""))
    if subcommand == "embed":
        assert command["run"] == "uv run --frozen rikolto cloud embed --max-minutes 100 --reserve-minutes 15"
    assert "uv run --frozen" in command["run"]
    assert command["env"]["DATUMOJ_RAW_BACKEND"] == "s3"


def test_ollama_fixed_release_checksum_checked_before_install(workflow_path):
    script = next(s["run"] for s in load(workflow_path)["jobs"]["run"]["steps"] if s.get("name") == "Install verified Ollama")
    assert "set -euo pipefail" in script
    assert "releases/download/v0.6.8/ollama-linux-amd64.tgz" in script
    assert SHA256 in script and "sha256sum --check --status" in script
    assert script.index(SHA256) < script.index("sudo tar")


def test_workflows_share_concurrency_and_identical_setup():
    run = load(WORKFLOWS / "cloud-run.yml")
    embed = load(WORKFLOWS / "cloud-embed.yml")
    assert run["concurrency"] == embed["concurrency"]
    assert run["jobs"]["run"]["steps"][:-2] == embed["jobs"]["run"]["steps"][:-1]


def test_source_issues_follow_publication_are_nonblocking_and_use_temporary_result():
    steps = load(WORKFLOWS / "cloud-run.yml")["jobs"]["run"]["steps"]
    run = next(step for step in steps if step.get("name") == "Run due sources and publish")
    issues = next(step for step in steps if step.get("name") == "Sync source health issues")
    assert steps.index(issues) > steps.index(run)
    assert run["shell"] == "bash" and "set -euo pipefail" in run["run"]
    assert '| tee "$RUNNER_TEMP/cloud-result.json"' in run["run"]
    assert issues["if"] == "always()" and issues["continue-on-error"] is True
    assert '[ -f "$RUNNER_TEMP/cloud-result.json" ]' in issues["run"]
    assert 'scripts/source_issues.py "$RUNNER_TEMP/cloud-result.json"' in issues["run"]
    assert issues["env"] == {"GH_REPO": "${{ github.repository }}", "GH_TOKEN": "${{ github.token }}"}


def test_only_retention_switches_are_repository_variables(workflow_path):
    steps = load(workflow_path)["jobs"]["run"]["steps"]
    command = next(step for step in steps if "rikolto cloud " in step.get("run", ""))
    assert command["env"]["R2_CLEANUP"] == "${{ vars['R2_CLEANUP'] }}"
    assert command["env"]["R2_RAW_CLEANUP"] == "${{ vars['R2_RAW_CLEANUP'] }}"


def test_state_blocks_are_never_stored_in_actions_cache(workflow_path):
    steps = load(workflow_path)['jobs']['run']['steps']
    assert not any(s.get('name') in {'Restore state blocks', 'Save state blocks'} for s in steps)
    for step in steps:
        if step.get('uses', '').startswith('actions/cache'):
            assert 'rikolto-blocks' not in str(step)
            assert 'rikolto-state-' not in str(step)


def test_secrets_stay_on_the_writer_step(workflow_path):
    job = load(workflow_path)['jobs']['run']
    assert 'env' not in job
    writer = next(s for s in job['steps'] if 'rikolto cloud ' in s.get('run', ''))
    assert 'R2_SECRET_ACCESS_KEY' in writer['env']
    assert not any('secrets.' in str(s) for s in job['steps'] if s is not writer)


def test_source_issue_step_preserves_unpublished_failure_and_writes_safe_summary(tmp_path):
    steps = load(WORKFLOWS / "cloud-run.yml")["jobs"]["run"]["steps"]
    step = next(step for step in steps if step.get("name") == "Sync source health issues")
    (tmp_path / "cloud-result.json").write_text(json.dumps({
        "status": "failed", "exit_status": 1, "generation": None, "reason": "maintenance_failed",
        "source_health": [{"source_id": "jp-synthetic", "status": "ok", "phase": None,
                           "categories": {}, "consecutive_failures": 0, "first_failure_at": None}],
        "sources": [{"error": "synthetic-secret"}],
    }))
    uv = tmp_path / "uv"
    uv.write_text(f"#!{sys.executable}\nimport os, sys\n"
                  'assert sys.argv[1:4] == ["run", "--frozen", "python"]\n'
                  'os.execv(sys.executable, [sys.executable, *sys.argv[4:]])\n')
    uv.chmod(0o755)
    gh = tmp_path / "gh"
    gh.write_text(f"#!{sys.executable}\nfrom pathlib import Path\n"
                  f"Path({str(tmp_path / 'gh-called')!r}).touch()\nraise SystemExit(97)\n")
    gh.chmod(0o755)
    summary = tmp_path / "summary.md"
    env = {**os.environ, "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"],
           "RUNNER_TEMP": str(tmp_path), "GITHUB_STEP_SUMMARY": str(summary),
           "GH_REPO": "synthetic/repository", "GH_TOKEN": "synthetic-secret"}
    response = subprocess.run(["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", step["run"]],
                              cwd=WORKFLOWS.parent.parent, env=env, capture_output=True, text=True, check=False)
    assert response.returncode == 1 and response.stderr == ""
    assert "::warning::" in response.stdout and "reason=unpublished_result" in response.stdout
    assert "reason=unpublished_result" in summary.read_text()
    assert "synthetic-secret" not in response.stdout + summary.read_text()
    assert not (tmp_path / "gh-called").exists()


def _run_enable(tmp_path, enable, run_now=None):
    steps = load(WORKFLOWS / "cloud-run.yml")["jobs"]["run"]["steps"]
    step = next(s for s in steps if s.get("name") == "Run due sources and publish")
    uv = tmp_path / "uv"
    uv.write_text(f"#!{sys.executable}\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\n")
    uv.chmod(0o755)
    env = {**os.environ, "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"],
           "RUNNER_TEMP": str(tmp_path), **({} if enable is None else {"ENABLE": enable}),
           **({} if run_now is None else {"RUN_NOW": run_now})}
    return subprocess.run(["bash", "--noprofile", "--norc", "-c", step["run"]], cwd=tmp_path,
                          env=env, capture_output=True, text=True, check=False)


BASE = ["run", "--frozen", "rikolto", "cloud", "run", "--max-embed", "1000", "--max-minutes", "40",
        "--reserve-minutes", "25"]


@pytest.mark.parametrize("enable,extra", [
    (None, []), ("", []),
    ("intl-imf-weo,intl-oecd,intl-wdi",
     ["--enable", "intl-imf-weo", "--enable", "intl-oecd", "--enable", "intl-wdi"]),
])
def test_run_enable_input_becomes_enable_options(tmp_path, enable, extra):
    response = _run_enable(tmp_path, enable)
    assert response.returncode == 0 and response.stderr == ""
    assert json.loads(response.stdout) == [*BASE, *extra]


@pytest.mark.parametrize("enable", ["intl oecd", "intl-oecd;touch injected", "$(touch injected)", "a,b c", "a,,b"])
def test_run_enable_input_rejects_unsafe_characters(tmp_path, enable):
    response = _run_enable(tmp_path, enable)
    assert response.returncode != 0 and response.stdout == ""
    assert not (tmp_path / "injected").exists()


@pytest.mark.parametrize("enable,run_now,extra", [
    ("", "intl-wdi,intl-imf-weo", ["--run-now", "intl-wdi", "--run-now", "intl-imf-weo"]),
    ("intl-oecd", "intl-wdi", ["--enable", "intl-oecd", "--run-now", "intl-wdi"]),
])
def test_run_now_input_becomes_run_now_options(tmp_path, enable, run_now, extra):
    response = _run_enable(tmp_path, enable, run_now)
    assert response.returncode == 0 and response.stderr == ""
    assert json.loads(response.stdout) == [*BASE, *extra]


@pytest.mark.parametrize("run_now", ["intl wdi", "intl-wdi;touch injected", "$(touch injected)", "a,,b"])
def test_run_now_input_rejects_unsafe_characters(tmp_path, run_now):
    response = _run_enable(tmp_path, "", run_now)
    assert response.returncode != 0 and response.stdout == ""
    assert not (tmp_path / "injected").exists()


def test_comtrade_key_comes_only_from_the_secret_on_the_writer_step():
    steps = load(WORKFLOWS / "cloud-run.yml")["jobs"]["run"]["steps"]
    step = next(s for s in steps if s.get("name") == "Run due sources and publish")
    assert step["env"]["COMTRADE_API_KEY"] == "${{ secrets.COMTRADE_API_KEY }}"
    # The script never touches the value: the crawler reads the environment variable itself.
    assert "COMTRADE" not in step["run"]
    assert not any("COMTRADE" in str(s) for s in steps if s is not step)


def test_run_enable_is_an_env_input_and_schedule_has_no_inputs():
    workflow = load(WORKFLOWS / "cloud-run.yml")
    inputs = workflow["on"]["workflow_dispatch"]["inputs"]
    assert set(inputs) == {"enable", "run_now"}
    assert all(inputs[name]["type"] == "string" and inputs[name]["default"] == "" for name in inputs)
    step = next(s for s in workflow["jobs"]["run"]["steps"] if s.get("name") == "Run due sources and publish")
    assert step["env"]["ENABLE"] == "${{ inputs.enable }}" and step["env"]["RUN_NOW"] == "${{ inputs.run_now }}"
    assert "${{" not in step["run"]


def test_cleanup_workflow_is_manual_dry_run_and_reuses_writer_protection():
    workflow = load(WORKFLOWS / "cloud-cleanup.yml")
    embed = load(WORKFLOWS / "cloud-embed.yml")
    assert set(workflow["on"]) == {"workflow_dispatch"}
    inputs = workflow["on"]["workflow_dispatch"]["inputs"]
    assert set(inputs) == {"delete"}
    assert inputs["delete"]["type"] == "boolean" and inputs["delete"]["default"] is False
    assert workflow["concurrency"] == embed["concurrency"]
    assert workflow["permissions"] == {"contents": "read"}
    job = workflow["jobs"]["run"]
    assert job["if"] == "github.repository == 'gorou5/datumoj'"
    assert "permissions" not in job and "env" not in job
    assert job["steps"][:3] == embed["jobs"]["run"]["steps"][:3]
    assert len(job["steps"]) == 4
    command = job["steps"][-1]
    assert command["shell"] == "bash" and "set -euo pipefail" in command["run"]
    assert "${{" not in command["run"]
    assert '"$CLEANUP_DELETE" = "true"' in command["run"]
    assert command["env"]["CLEANUP_DELETE"] == "${{ inputs.delete }}"
    expected_env = embed["jobs"]["run"]["steps"][-1]["env"]
    assert {k: v for k, v in command["env"].items() if k not in {"CLEANUP_DELETE", "R2_ORPHAN_RAW_CLEANUP"}} == expected_env
    assert "ollama" not in json.dumps(workflow).lower()
    assert "schedule" not in workflow["on"]


@pytest.mark.parametrize("delete,extra", [("false", []), ("true", ["--delete"]),
                                         ('$(touch injected); true', [])])
def test_cleanup_shell_passes_delete_only_via_env(tmp_path, delete, extra):
    step = load(WORKFLOWS / "cloud-cleanup.yml")["jobs"]["run"]["steps"][-1]
    uv = tmp_path / "uv"
    uv.write_text(f"#!{sys.executable}\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\n")
    uv.chmod(0o755)
    env = {**os.environ, "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"], "CLEANUP_DELETE": delete}
    response = subprocess.run(["bash", "--noprofile", "--norc", "-c", step["run"]],
                              cwd=tmp_path, env=env, capture_output=True, text=True, check=False)
    assert response.returncode == 0 and response.stderr == ""
    assert json.loads(response.stdout) == [
        "run", "--frozen", "rikolto", "cloud", "cleanup", "--max-minutes", "100", *extra,
    ]
    assert not (tmp_path / "injected").exists()


@pytest.mark.parametrize("name", ["run", "cleanup"])
def test_orphan_raw_cleanup_uses_repository_variable(name):
    steps = load(WORKFLOWS / f"cloud-{name}.yml")["jobs"]["run"]["steps"]
    environments = [step["env"] for step in steps if "R2_ORPHAN_RAW_CLEANUP" in step.get("env", {})]
    assert len(environments) == 1
    assert environments[0]["R2_ORPHAN_RAW_CLEANUP"] == "${{ vars['R2_ORPHAN_RAW_CLEANUP'] }}"


def test_qa_is_manual_read_only_pinned_and_uploads_only_short_lived_answers():
    workflow = load(WORKFLOWS / "cloud-qa.yml")
    run = load(WORKFLOWS / "cloud-run.yml")
    assert set(workflow["on"]) == {"workflow_dispatch"}
    inputs = workflow["on"]["workflow_dispatch"]["inputs"]
    assert inputs["questions"]["default"] == "eval/acceptance/v0.3.0-maple-h5.yaml"
    assert inputs["questions"]["type"] == "string" and inputs["questions"]["required"] is True
    assert workflow["concurrency"] == run["concurrency"]
    assert workflow["permissions"] == {"contents": "read"}
    assert set(workflow["jobs"]) == {"run"}
    job = workflow["jobs"]["run"]
    assert job["if"] == "github.repository == 'gorou5/datumoj'" and job["timeout-minutes"] == 90
    assert "env" not in job and "permissions" not in job
    steps = job["steps"]
    assert steps[:-2] == run["jobs"]["run"]["steps"][:-2]
    for step in steps:
        if "uses" in step:
            assert re.fullmatch(r"[\w-]+/[\w-]+@[a-f0-9]{40}", step["uses"])
    command, upload = steps[-2:]
    assert command["shell"] == "bash" and "set -euo pipefail" in command["run"]
    assert "${{" not in command["run"] and '"$QUESTION_LIST"' in command["run"]
    assert command["env"]["QUESTION_LIST"] == "${{ inputs.questions }}"
    assert command["env"]["DATUMOJ_VECTORS"] == "on" and command["env"]["DATUMOJ_RAW_BACKEND"] == "s3"
    for key in SECRETS - {"ESTAT_APP_ID"}:
        assert command["env"][key] == "${{ secrets." + key + " }}"
    assert not any("secrets." in str(step) for step in steps if step is not command)
    assert "scripts/cloud_qa.py" in command["run"] and "uv run --frozen" in command["run"]
    assert upload["uses"] == "actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02"
    assert upload["with"]["retention-days"] == 7 and upload["with"]["if-no-files-found"] == "error"
    assert upload["with"]["path"].splitlines() == [
        "${{ runner.temp }}/cloud-qa-answers/answers.json", "${{ runner.temp }}/cloud-qa-answers/answers.md",
    ]
    assert "pull_request" not in (WORKFLOWS / "cloud-qa.yml").read_text()


def test_qa_question_path_is_passed_literally_via_environment(tmp_path):
    step = load(WORKFLOWS / "cloud-qa.yml")["jobs"]["run"]["steps"][-2]
    uv = tmp_path / "uv"
    uv.write_text(f"#!{sys.executable}\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\n")
    uv.chmod(0o755)
    path = 'eval/acceptance/$(touch injected); "list".yaml'
    env = {**os.environ, "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"],
           "RUNNER_TEMP": str(tmp_path), "QUESTION_LIST": path}
    response = subprocess.run(["bash", "--noprofile", "--norc", "-c", step["run"]], cwd=tmp_path,
                              env=env, capture_output=True, text=True, check=False)
    assert response.returncode == 0 and response.stderr == ""
    assert json.loads(response.stdout) == ["run", "--frozen", "python", "scripts/cloud_qa.py",
                                           str(tmp_path / "cloud-qa-data"), path, str(tmp_path / "cloud-qa-answers")]
    assert not (tmp_path / "injected").exists()


def _eltiro_step():
    return next(s for s in load(WORKFLOWS / "eltiro-run.yml")["jobs"]["run"]["steps"]
                if s.get("name", "").startswith("Run Eltiro"))


def _run_eltiro(tmp_path, demands, bindings=None, mode=None, status=0):
    uv = tmp_path / "uv"
    uv.write_text(f"#!{sys.executable}\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\nsys.exit({status})\n")
    uv.chmod(0o755)
    env = {**{k: v for k, v in os.environ.items() if k != "MODE"},
           "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"], "RUNNER_TEMP": str(tmp_path),
           "DEMANDS": demands, **({} if bindings is None else {"BINDINGS": bindings}),
           **({} if mode is None else {"MODE": mode})}
    return subprocess.run(["bash", "--noprofile", "--norc", "-c", _eltiro_step()["run"]], cwd=tmp_path,
                          env=env, capture_output=True, text=True, check=False)


ELTIRO = ["run", "--frozen", "python", "scripts/eltiro_cloud.py"]


def test_eltiro_run_is_manual_read_only_and_shares_the_cloud_concurrency_group():
    workflow = load(WORKFLOWS / "eltiro-run.yml")
    assert set(workflow["on"]) == {"workflow_dispatch"} and "schedule" not in workflow["on"]
    inputs = workflow["on"]["workflow_dispatch"]["inputs"]
    assert set(inputs) == {"demands", "bindings", "mode"}
    assert inputs["demands"]["default"] == "three-gdp-reconciliation" and inputs["demands"]["type"] == "string"
    assert inputs["bindings"]["default"] == "" and inputs["bindings"]["type"] == "string"
    assert inputs["mode"]["default"] == "run" and inputs["mode"]["type"] == "choice"
    assert inputs["mode"]["options"] == ["run", "refresh"]
    assert workflow["concurrency"] == load(WORKFLOWS / "cloud-run.yml")["concurrency"]
    assert workflow["permissions"] == {"contents": "read"}
    job = workflow["jobs"]["run"]
    assert set(workflow["jobs"]) == {"run"} and job["if"] == "github.repository == 'gorou5/datumoj'"
    assert job["timeout-minutes"] == 330 and "permissions" not in job and "env" not in job
    text = (WORKFLOWS / "eltiro-run.yml").read_text()
    assert "pull_request" not in text and "ollama" not in text.lower()


def test_eltiro_run_secrets_are_read_r2_env_only_on_the_script_step():
    steps = load(WORKFLOWS / "eltiro-run.yml")["jobs"]["run"]["steps"]
    command = next(s for s in steps if s.get("name", "").startswith("Run Eltiro"))
    for key in SECRETS - {"ESTAT_APP_ID"}:
        assert command["env"][key] == "${{ secrets." + key + " }}"
    assert not any("secrets." in str(s) for s in steps if s is not command)
    assert "ESTAT_APP_ID" not in str(steps) and "vars." not in str(steps)
    assert command["env"]["DATUMOJ_RAW_BACKEND"] == "s3" and command["env"]["DATUMOJ_VECTORS"] == "off"
    assert command["env"]["DEMANDS"] == "${{ inputs.demands }}" and command["env"]["BINDINGS"] == "${{ inputs.bindings }}"
    assert command["env"]["MODE"] == "${{ inputs.mode }}"
    assert command["shell"] == "bash" and "set -euo pipefail" in command["run"] and "${{" not in command["run"]
    assert "scripts/eltiro_cloud.py" in command["run"] and "uv run --frozen" in command["run"]
    for step in steps:
        if "uses" in step:
            assert re.fullmatch(r"[\w-]+/[\w-]+@[a-f0-9]{40}", step["uses"])
    assert steps[:3] == load(WORKFLOWS / "cloud-qa.yml")["jobs"]["run"]["steps"][:3]


def test_eltiro_run_uploads_only_the_output_directory_for_seven_days():
    upload = load(WORKFLOWS / "eltiro-run.yml")["jobs"]["run"]["steps"][-1]
    assert upload["uses"] == "actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02"
    assert upload["with"]["path"] == "${{ runner.temp }}/eltiro-output"
    assert upload["with"]["retention-days"] == 7 and upload["with"]["if-no-files-found"] == "error"
    assert "eltiro-data" not in str(upload)


def test_eltiro_run_uploads_only_when_the_script_step_before_it_succeeded():
    # A failed summary check ends the script with exit status 1 and no output directory: the upload step must not run.
    steps = load(WORKFLOWS / "eltiro-run.yml")["jobs"]["run"]["steps"]
    command, upload = _eltiro_step(), steps[-1]
    assert steps.index(upload) == steps.index(command) + 1
    assert upload["if"] == "success()"
    for step in (command, upload):
        assert "continue-on-error" not in step
    text = (WORKFLOWS / "eltiro-run.yml").read_text()
    assert not [word for word in ("always()", "failure()", "cancelled()", "|| true", "||true") if word in text]
    last = [line.strip() for line in command["run"].splitlines() if line.strip()][-1]
    assert last.startswith("uv run --frozen python scripts/eltiro_cloud.py") and "|" not in last and "&&" not in last


def test_eltiro_run_step_fails_when_the_script_fails(tmp_path):
    response = _run_eltiro(tmp_path, "three-gdp-reconciliation", status=1)
    assert response.returncode == 1
    assert _run_eltiro(tmp_path, "three-gdp-reconciliation", status=0).returncode == 0


@pytest.mark.parametrize("demands,bindings,extra", [
    ("three-gdp-reconciliation", None, []),
    ("three-gdp-reconciliation", "", []),
    ("a1,b-2", "sample-list.v1.yaml", ["--bindings=eval/eltiro/bindings/sample-list.v1.yaml"]),
])
def test_eltiro_run_inputs_become_literal_arguments(tmp_path, demands, bindings, extra):
    response = _run_eltiro(tmp_path, demands, bindings)
    assert response.returncode == 0 and response.stderr == ""
    assert json.loads(response.stdout) == [*ELTIRO, str(tmp_path / "eltiro-data"), str(tmp_path / "eltiro-output"),
                                           f"--demands={demands}", *extra]


@pytest.mark.parametrize("mode,extra", [("run", []), ("refresh", ["--mode=refresh"])])
def test_eltiro_run_mode_input_accepts_run_and_refresh(tmp_path, mode, extra):
    response = _run_eltiro(tmp_path, "a1", "list.yaml", mode)
    assert response.returncode == 0 and response.stderr == ""
    assert json.loads(response.stdout) == [*ELTIRO, str(tmp_path / "eltiro-data"), str(tmp_path / "eltiro-output"),
                                           "--demands=a1", "--bindings=eval/eltiro/bindings/list.yaml", *extra]


@pytest.mark.parametrize("mode", [
    "", "Run", "REFRESH", "refresh ", " run", "run\n", "run,refresh", "other", "*", "r*", "--mode=refresh",
    "refresh;touch injected", "$(touch injected)", "refresh`touch injected`",
])
def test_eltiro_run_rejects_any_other_mode(tmp_path, mode):
    response = _run_eltiro(tmp_path, "three-gdp-reconciliation", mode=mode)
    assert response.returncode != 0 and response.stdout == ""
    assert not (tmp_path / "injected").exists()


@pytest.mark.parametrize("demands", [
    "", "a b", "a;touch injected", "$(touch injected)", "a$b", "../x", "a/b", "-x", "a,,b", ",a", "a,", "A",
    "a\nb", "a`touch injected`", "a,b c",
])
def test_eltiro_run_rejects_unsafe_demand_inputs(tmp_path, demands):
    response = _run_eltiro(tmp_path, demands)
    assert response.returncode != 0 and response.stdout == ""
    assert not (tmp_path / "injected").exists()


@pytest.mark.parametrize("bindings", [
    "a b.yaml", "a;b.yaml", "$x.yaml", "../x.yaml", "a/b.yaml", "..yaml", "a..b.yaml", ".hidden.yaml", "list.yml",
    "list.txt", "list", "list.yaml\n", "$(touch injected).yaml", "-x.yaml", "ü.yaml",
])
def test_eltiro_run_rejects_unsafe_bindings_inputs(tmp_path, bindings):
    response = _run_eltiro(tmp_path, "three-gdp-reconciliation", bindings)
    assert response.returncode != 0 and response.stdout == ""
    assert not (tmp_path / "injected").exists()
