import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
ACTION_ROOT = REPO_ROOT / ".github" / "actions"
WORKFLOW_ROOT = REPO_ROOT / ".github" / "workflows"
RUNTIME_ACTION = ACTION_ROOT / "agents-schema-runtime" / "action.yml"
WORKFLOW_REFERENCE = re.compile(
    r"uses:\s+dbt-labs/agents_schema/\.github/workflows/\S+@([^\s]+)"
)


def expected_permissions(workflow_text):
    """The least privilege a reusable workflow needs, decided from what it does, not from what it declares.

    Every workflow reads the repository. Only a workflow that authenticates to Google Cloud with
    keyless Workload Identity Federation (`google-github-actions/auth`) needs an OIDC token, so only
    that one gets `id-token: write`.
    """
    permissions = {"contents": "read"}
    if "google-github-actions/auth" in workflow_text:
        permissions["id-token"] = "write"
    return permissions


class GitHubActionsTests(unittest.TestCase):
    def test_reusable_workflows_declare_least_privilege_permissions(self):
        # Each reusable workflow must declare exactly the permissions it needs: read-only contents, plus
        # `id-token: write` if and only if it authenticates with Workload Identity Federation. A missing
        # `id-token` would break keyless auth; an unneeded one hands a job a token it never uses.
        workflows = sorted(WORKFLOW_ROOT.glob("agents-schema-*.yml"))

        self.assertTrue(workflows)
        federated = [w for w in workflows if "google-github-actions/auth" in w.read_text()]
        self.assertTrue(federated, "expected at least one workflow that uses keyless Google auth")
        self.assertLess(len(federated), len(workflows), "expected at least one workflow without it")
        for workflow in workflows:
            text = workflow.read_text()
            with self.subTest(workflow=workflow.name):
                self.assertEqual(yaml.safe_load(text).get("permissions"), expected_permissions(text))

    def test_documented_callers_grant_the_permissions_the_called_workflows_request(self):
        # A called workflow cannot be granted more than its caller, so a caller that omits
        # a permission the reusable workflow requests fails at startup. Check every caller
        # shown in the setup guides and examples against the workflow it calls.
        levels = {"none": 0, "read": 1, "write": 2}
        called = re.compile(r"workflows/(agents-schema-[\w-]+)\.yml@")
        sources = [(p, p.read_text()) for p in sorted((REPO_ROOT / "examples" / "workflows").glob("*.yml"))]
        for guide in sorted(REPO_ROOT.glob("*-setup.md")):
            blocks = re.findall(r"```yaml\n(.*?)```", guide.read_text(), re.S)
            sources += [(guide, b) for b in blocks if "uses: dbt-labs/agents_schema" in b]

        checked = 0
        for path, text in sources:
            doc = yaml.safe_load(text)
            for job_name, job in doc["jobs"].items():
                match = called.search(job["uses"])
                requested = expected_permissions((WORKFLOW_ROOT / f"{match.group(1)}.yml").read_text())
                granted = job.get("permissions", doc.get("permissions")) or {}
                for scope, level in requested.items():
                    checked += 1
                    with self.subTest(source=path.name, job=job_name, scope=scope):
                        self.assertGreaterEqual(
                            levels[granted.get(scope, "none")], levels[level],
                            f"{path.name}: {job_name} must grant {scope}: {level}",
                        )
        self.assertGreater(checked, 20)

    def test_reusable_workflows_use_colocated_composite_actions(self):
        workflows = sorted(WORKFLOW_ROOT.glob("agents-schema-*.yml"))

        self.assertTrue(workflows)
        for workflow in workflows:
            contents = workflow.read_text()
            with self.subTest(workflow=workflow.name):
                self.assertIn("uses: $/.github/actions/", contents)
                self.assertNotIn(
                    "uses: dbt-labs/agents_schema/.github/actions/", contents
                )

    def test_composite_actions_run_the_bundled_cli(self):
        actions = sorted(ACTION_ROOT.glob("*/action.yml"))

        self.assertTrue(actions)
        for action in actions:
            contents = action.read_text()
            with self.subTest(action=action.parent.name):
                self.assertIn(
                    'uvx --from "$GITHUB_ACTION_PATH/../../.."', contents
                )
                self.assertNotIn('uvx --from "agents-schema==', contents)

    def test_composite_actions_do_not_create_a_python_environment(self):
        # Every reusable workflow runs the runtime-report action and then an ingestion
        # action in the same job, so `setup-uv` runs more than once per job. With
        # `python-version` set, setup-uv creates and activates `.venv`, and the second
        # invocation fails ("Activating python venv" / exit code 2) before the CLI runs.
        # `uvx --from <path>` builds its own isolated environment and needs no setup.
        actions = sorted(ACTION_ROOT.glob("*/action.yml"))

        self.assertTrue(actions)
        for action in actions:
            steps = yaml.safe_load(action.read_text())["runs"]["steps"]
            setup_uv_steps = [s for s in steps if s.get("uses", "").startswith("astral-sh/setup-uv@")]
            with self.subTest(action=action.parent.name):
                self.assertTrue(setup_uv_steps)
                for step in setup_uv_steps:
                    self.assertNotIn("python-version", step.get("with", {}))

    def test_composite_actions_pin_python_for_every_uvx_step(self):
        # Without `setup-uv`'s python-version (see the test above), uv picks the newest
        # Python it can find or download (3.14 on a real runner at the time of writing),
        # which is outside the 3.11-3.13 range this package declares. Pin the interpreter
        # on each step that runs uvx so the version stays deliberate and reproducible.
        actions = sorted(ACTION_ROOT.glob("*/action.yml"))

        self.assertTrue(actions)
        for action in actions:
            steps = yaml.safe_load(action.read_text())["runs"]["steps"]
            uvx_steps = [s for s in steps if "uvx" in s.get("run", "")]
            with self.subTest(action=action.parent.name):
                self.assertTrue(uvx_steps)
                for step in uvx_steps:
                    self.assertEqual(step.get("env", {}).get("UV_PYTHON"), "3.12", step["name"])

    def test_reusable_workflows_report_runtime_before_ingestion(self):
        workflows = sorted(WORKFLOW_ROOT.glob("agents-schema-*.yml"))
        runtime_reference = "uses: $/.github/actions/agents-schema-runtime"

        self.assertTrue(workflows)
        for workflow in workflows:
            contents = workflow.read_text()
            with self.subTest(workflow=workflow.name):
                self.assertEqual(contents.count(runtime_reference), 1)
                self.assertIn("workflow-ref: ${{ job.workflow_ref }}", contents)
                self.assertIn("workflow-sha: ${{ job.workflow_sha }}", contents)
                self.assertLess(
                    contents.index(runtime_reference),
                    contents.rindex("uses: $/.github/actions/"),
                )

    def test_dbt_action_does_not_export_an_empty_dbt_target_to_the_parse_command(self):
        # The action always sets DBT_TARGET (to "" when the `dbt-target` input is empty). dbt itself reads
        # DBT_TARGET: dbt 2 treats an empty value as a target named '' and fails, so the script must pass it
        # on only when a target was given. Run the real script with a stand-in `uvx` that records its environment.
        steps = yaml.safe_load((ACTION_ROOT / "agents-schema-dbt" / "action.yml").read_text())["runs"]["steps"]
        script = next(step["run"] for step in steps if step.get("name") == "Prepare dbt manifest")

        def target_seen_by_parse_command(dbt_target):
            with tempfile.TemporaryDirectory() as tmp:
                bin_dir = Path(tmp) / "bin"
                bin_dir.mkdir()
                seen = Path(tmp) / "seen"
                probe = bin_dir / "uvx"
                probe.write_text(f'#!/bin/bash\nprintf "%s" "${{DBT_TARGET+set:$DBT_TARGET}}" > "{seen}"\n')
                probe.chmod(0o755)
                env = {
                    "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                    "RUNNER_TEMP": tmp,
                    "AGENTS_SCHEMA_DBT_PROJECT_DIR": str(Path(tmp) / "project"),
                    "DBT_PARSE_COMMAND": "uvx dbt parse",
                    "DBT_TARGET": dbt_target,
                }
                subprocess.run(["bash", "-e", "-c", script], env=env, capture_output=True, text=True)
                return seen.read_text()

        self.assertEqual(target_seen_by_parse_command(""), "")
        self.assertEqual(target_seen_by_parse_command("prod"), "set:prod")

    def test_composite_actions_do_not_expand_expressions_inside_shell_scripts(self):
        # `${{ inputs.x }}` inside a `run:` block is pasted into the script before the shell parses it,
        # so a value containing quotes or `$(...)` would run as code. Pass inputs through `env:` instead.
        actions = sorted(ACTION_ROOT.glob("*/action.yml"))

        self.assertTrue(actions)
        for action in actions:
            steps = yaml.safe_load(action.read_text())["runs"]["steps"]
            for step in steps:
                with self.subTest(action=action.parent.name, step=step.get("name")):
                    self.assertNotIn("${{", step.get("run", ""))

    def test_workflows_do_not_expand_expressions_inside_shell_scripts_either(self):
        for workflow in sorted(WORKFLOW_ROOT.glob("*.yml")):
            jobs = yaml.safe_load(workflow.read_text()).get("jobs", {})
            for job_name, job in jobs.items():
                for step in job.get("steps", []):
                    with self.subTest(workflow=workflow.name, job=job_name, step=step.get("name")):
                        self.assertNotIn("${{", step.get("run", ""))

    def test_skills_action_hands_its_inputs_to_the_script_through_env(self):
        steps = yaml.safe_load((ACTION_ROOT / "agents-schema-skills" / "action.yml").read_text())["runs"]["steps"]
        step = next(s for s in steps if "agents-schema skills" in s.get("run", ""))

        self.assertEqual(step["env"]["AGENTS_SCHEMA_SKILLS_DIR"], "${{ inputs.skills-dir }}")
        self.assertEqual(step["env"]["AGENTS_SCHEMA_SKILLS_PROVIDER"], "${{ inputs.provider }}")
        self.assertIn('"$AGENTS_SCHEMA_SKILLS_DIR"', step["run"])
        self.assertIn('"$AGENTS_SCHEMA_SKILLS_PROVIDER"', step["run"])

    def test_runtime_action_reports_ref_commit_and_cli_version(self):
        contents = RUNTIME_ACTION.read_text()

        self.assertIn("Agents Schema workflow ref:", contents)
        self.assertIn("Agents Schema workflow commit:", contents)
        self.assertIn("Agents Schema CLI version:", contents)
        self.assertIn("::notice title=Agents Schema runtime::", contents)
        self.assertIn("escape_workflow_command", contents)
        self.assertIn('} >> "$GITHUB_STEP_SUMMARY"', contents)
        self.assertNotIn("$GITHUB_OUTPUT", contents)

    def _run_prepare_dbt_manifest(self, *, dbt_version, manifest=False, parse_command="", profiles=True, packages=False):
        """Run the dbt action's real "Prepare dbt manifest" script with a stand-in `uvx`.

        The stand-in answers the adapter-package lookup, records every other call, and writes the manifest
        when it is asked to `dbt parse`. Returns the exit status, the recorded calls, and the script output.
        """
        steps = yaml.safe_load((ACTION_ROOT / "agents-schema-dbt" / "action.yml").read_text())["runs"]["steps"]
        script = next(step["run"] for step in steps if step.get("name") == "Prepare dbt manifest")
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "bin").mkdir()
            project = tmp / "project"
            (project / "target").mkdir(parents=True)
            if manifest:
                (project / "target" / "manifest.json").write_text("{}")
            if packages:
                (project / "packages.yml").write_text("packages: []\n")
            log = tmp / "calls.log"
            uvx = tmp / "bin" / "uvx"
            uvx.write_text(
                "#!/bin/bash\n"
                f'case "$*" in *agents-schema-dbt-adapter-package*) echo dbt-snowflake; exit 0;; esac\n'
                f'echo "$*" >> "{log}"\n'
                f'case "$*" in *" dbt parse"*) echo "{{}}" > "{project}/target/manifest.json";; esac\n'
            )
            uvx.chmod(0o755)
            env = {
                "PATH": f"{tmp / 'bin'}{os.pathsep}{os.environ['PATH']}",
                "RUNNER_TEMP": str(tmp),
                "GITHUB_ACTION_PATH": str(ACTION_ROOT / "agents-schema-dbt"),
                "AGENTS_SCHEMA_DBT_PROJECT_DIR": str(project),
                "DBT_VERSION": dbt_version,
                "DBT_TARGET": "",
                "DBT_PARSE_COMMAND": parse_command,
                "DBT_PROFILE_NAME": "analytics" if profiles else "",
                "DBT_PROFILES_YML": "analytics: {}" if profiles else "",
            }
            result = subprocess.run(["bash", "-eo", "pipefail", "-c", script], env=env, capture_output=True, text=True)
            calls = log.read_text().splitlines() if log.exists() else []
            return result.returncode, calls, result.stdout + result.stderr

    def test_dbt_action_names_the_dbt_package_it_runs_for_every_version(self):
        # `uvx --with <adapter> dbt ...` resolves the PyPI package named "dbt", which is a different
        # project (2.x) from dbt-core. Both write into the same `dbt/` package directory, so the
        # environment is intermittently corrupt ("cannot import name 'ArtifactMixin'"). Every managed
        # parse therefore names its package explicitly: dbt-core for 1.x (with the adapter), dbt for 2.x
        # (which ships its adapters, so it takes none). The default is the latest of the major version.
        cases = {
            "": ("dbt-core<2", True),
            "1": ("dbt-core<2", True),
            "1.10": ("dbt-core==1.10.*", True),
            "1.10.*": ("dbt-core==1.10.*", True),
            "1.12.7": ("dbt-core==1.12.7", True),
            "2": ("dbt>=2,<3", False),
            "2.0": ("dbt==2.0.*", False),
            "2.0.13": ("dbt==2.0.13", False),
        }
        for version, (package, takes_adapter) in cases.items():
            with self.subTest(dbt_version=version):
                status, calls, output = self._run_prepare_dbt_manifest(dbt_version=version, packages=True)
                self.assertEqual(status, 0, output)
                self.assertEqual([call.split(" --project-dir")[0] for call in calls][:2], [
                    f"--from {package}" + (" --with dbt-snowflake" if takes_adapter else "") + " dbt deps",
                    f"--from {package}" + (" --with dbt-snowflake" if takes_adapter else "") + " dbt parse",
                ])
                self.assertEqual(len(calls), 2, calls)

    def test_dbt_action_skips_dbt_deps_when_the_project_has_no_packages(self):
        status, calls, output = self._run_prepare_dbt_manifest(dbt_version="2")
        self.assertEqual(status, 0, output)
        self.assertEqual(len(calls), 1)
        self.assertIn(" dbt parse ", calls[0])

    def test_dbt_action_rejects_a_dbt_version_it_cannot_map_to_a_package(self):
        # The value ends up in a package specifier, so anything but a plain version is refused before
        # any command runs, including text shaped like shell syntax or extra uvx options.
        for version in ("3", "0", "latest", "1.", "01", "1.10.x", "2.0.13.1", "1.*.3", "v1.10",
                        "1.10; echo pwned", "1.10 --with evil", "$(id)", "`id`", "1.10\nrm -rf /", ">=1.10"):
            with self.subTest(dbt_version=version):
                status, calls, output = self._run_prepare_dbt_manifest(dbt_version=version, packages=True)
                self.assertEqual(status, 1, output)
                self.assertEqual(calls, [])
                self.assertIn("Invalid dbt-version", output)

    def test_dbt_action_ignores_dbt_version_unless_it_runs_managed_parse(self):
        # An existing manifest and a custom parse command both take precedence over managed parse, so the
        # version has no effect there (and is reported, not silently dropped). A bad value is still refused.
        status, calls, output = self._run_prepare_dbt_manifest(dbt_version="2", manifest=True)
        self.assertEqual((status, calls), (0, []))
        self.assertIn("used only by managed parse", output)

        status, calls, output = self._run_prepare_dbt_manifest(
            dbt_version="2", parse_command="uvx --from my-dbt dbt parse"
        )
        self.assertEqual(status, 0, output)
        self.assertEqual([call.split(" --project-dir")[0] for call in calls], ["--from my-dbt dbt parse"])
        self.assertIn("used only by managed parse", output)

        status, _, output = self._run_prepare_dbt_manifest(dbt_version="", manifest=True)
        self.assertNotIn("used only by managed parse", output)

        status, _, output = self._run_prepare_dbt_manifest(dbt_version="nonsense", manifest=True)
        self.assertEqual(status, 1, output)

    def test_dbt_version_input_reaches_the_action_through_env_not_an_expression_in_the_script(self):
        workflow = yaml.safe_load((WORKFLOW_ROOT / "agents-schema-dbt.yml").read_text())
        declared = workflow[True]["workflow_call"]["inputs"]["dbt-version"]
        self.assertEqual((declared["type"], declared["required"], declared["default"]), ("string", False, ""))

        steps = workflow["jobs"]["ingest"]["steps"]
        ingest = next(step for step in steps if step.get("name") == "Run dbt ingestion")
        self.assertEqual(ingest["with"]["dbt-version"], "${{ inputs.dbt-version }}")

        action = yaml.safe_load((ACTION_ROOT / "agents-schema-dbt" / "action.yml").read_text())
        self.assertEqual(action["inputs"]["dbt-version"]["default"], "")
        prepare = next(step for step in action["runs"]["steps"] if step.get("name") == "Prepare dbt manifest")
        self.assertEqual(prepare["env"]["DBT_VERSION"], "${{ inputs.dbt-version }}")
        self.assertNotIn("${{", prepare["run"])

    def test_customer_workflow_references_use_v0(self):
        reference_files = [
            REPO_ROOT / "README.md",
            *sorted(REPO_ROOT.glob("*-setup.md")),
            *sorted((REPO_ROOT / "examples" / "workflows").glob("*.yml")),
        ]
        references = []

        for path in reference_files:
            for version in WORKFLOW_REFERENCE.findall(path.read_text()):
                references.append((path, version))

        self.assertTrue(references)
        for path, version in references:
            with self.subTest(path=path.relative_to(REPO_ROOT), version=version):
                self.assertEqual(version, "v0")

    def test_warehouse_writing_workflows_support_workload_identity_federation(self):
        # Warehouse authentication is a destination concern, independent of the
        # metadata source, so every source workflow must offer keyless BigQuery auth.
        sources = ("dbt", "looker", "omni", "osi", "sigma", "skills")
        auth_step = "uses: google-github-actions/auth@v2"

        for source in sources:
            contents = (WORKFLOW_ROOT / f"agents-schema-{source}.yml").read_text()
            with self.subTest(workflow=source):
                self.assertIn("      workload-identity-provider:\n", contents)
                self.assertIn("      service-account:\n", contents)
                self.assertIn("  id-token: write\n", contents)
                self.assertIn("if: inputs.workload-identity-provider != ''", contents)
                self.assertEqual(contents.count(auth_step), 1)
                self.assertLess(
                    contents.index(auth_step),
                    contents.rindex("uses: $/.github/actions/"),
                )

    def test_setup_guides_document_workload_identity_federation(self):
        for source in ("dbt", "looker", "omni", "osi", "sigma"):
            contents = (REPO_ROOT / f"{source}-setup.md").read_text()
            with self.subTest(guide=source):
                self.assertIn("### Using Workload Identity Federation", contents)
                self.assertIn("workload-identity-provider:", contents)


if __name__ == "__main__":
    unittest.main()
