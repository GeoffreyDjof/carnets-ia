"""Workflows : permissions minimales, clés limitées à l'étape qui en a besoin, jamais de push sur main."""
import re
import subprocess
import sys
import unittest

import yaml

import carnets

WORKFLOWS = carnets.ROOT / ".github" / "workflows"
PINNED = re.compile(r"^[\w.-]+/[\w.-]+@[0-9a-f]{40}$")


def load(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def triggers(workflow: dict) -> dict:
    return workflow.get("on", workflow.get(True))  # YAML 1.1 lit la clé `on` comme un booléen


def steps(workflow: dict):
    for job_id, job in workflow["jobs"].items():
        for step in job["steps"]:
            yield job_id, job, step


class Workflows(unittest.TestCase):
    def setUp(self):
        self.all = {path.name: load(path.name) for path in WORKFLOWS.glob("*.yml")}

    def test_expected_workflows_exist_with_schedules(self):
        self.assertLessEqual({"check.yml", "veille.yml", "evaluation.yml"}, set(self.all))
        for name in ("veille.yml", "evaluation.yml"):
            on = triggers(self.all[name])
            self.assertIn("schedule", on)
            self.assertIn("workflow_dispatch", on)
        self.assertIn("workflow_dispatch", triggers(self.all["check.yml"]), "la veille relance la CI sur sa branche")

    def test_permissions_are_minimal_and_secrets_never_meet_write_access(self):
        for name in ("veille.yml", "evaluation.yml"):
            self.assertEqual(self.all[name]["permissions"], {}, name)
        for name, workflow in self.all.items():
            for job_id, job in workflow["jobs"].items():
                with self.subTest(workflow=name, job=job_id):
                    perms = job.get("permissions", workflow.get("permissions"))
                    self.assertIsInstance(perms, dict, "permissions explicites")
                    writes = {k for k, v in perms.items() if v == "write"}
                    uses_secrets = "secrets." in yaml.safe_dump(job)
                    self.assertFalse(writes and uses_secrets, "un job qui écrit ne voit aucune clé d'API")
                    if writes:
                        self.assertLessEqual(writes, {"contents", "pull-requests", "actions"})
                        installs = " ".join(s.get("run", "") for s in job["steps"])
                        self.assertNotIn("pip install", installs, "le job qui écrit n'installe rien")

    def test_secrets_only_in_step_env(self):
        for name, workflow in self.all.items():
            self.assertNotIn("secrets.", yaml.safe_dump(workflow.get("env", {})), name)
            for job_id, job in workflow["jobs"].items():
                self.assertNotIn("secrets.", yaml.safe_dump(job.get("env", {})), f"{name}:{job_id}")

    def test_scheduled_llm_jobs_are_opt_in(self):
        for name in ("veille.yml", "evaluation.yml"):
            first = next(iter(self.all[name]["jobs"].values()))
            self.assertIn("vars.VEILLE_ACTIVE == 'true'", first["if"], name)

    def test_daily_job_forwards_every_documented_setting(self):
        from agent.config import BUDGET_ENV
        env = self.all["veille.yml"]["jobs"]["collecter"]["env"]
        for name in [*BUDGET_ENV.values(), "VEILLE_TRACE_CONTENU", "OTEL_EXPORTER_OTLP_ENDPOINT"]:
            self.assertEqual(env.get(name), f"${{{{ vars.{name} }}}}", name)

    def test_only_a_run_from_main_proposes_an_edition(self):
        condition = self.all["veille.yml"]["jobs"]["proposer"]["if"]
        self.assertTrue(condition.startswith("github.ref == 'refs/heads/main' && "), condition)

    def test_never_pushes_to_main_and_opens_a_pull_request(self):
        script = "\n".join(s.get("run", "") for _, _, s in steps(self.all["veille.yml"]))
        self.assertNotRegex(script, r"git push[^\n]*\bmain\b")
        self.assertIn('branch="veille/', script)
        self.assertIn("gh pr create --base main", script)
        self.assertNotIn("gh pr merge", script)

    def test_actions_are_pinned_and_scripts_take_no_inline_expressions(self):
        for name, workflow in self.all.items():
            for job_id, _, step in steps(workflow):
                with self.subTest(workflow=name, job=job_id, step=step.get("name", step.get("uses"))):
                    if "uses" in step:
                        self.assertRegex(step["uses"], PINNED)
                    self.assertNotIn("${{", step.get("run", ""), "passer par env: contre l'injection de script")
                    if "pip install" in step.get("run", ""):
                        self.assertIn("--require-hashes", step["run"])

    def test_publish_path_imports_no_third_party_package(self):
        code = "import agent.publish, agent.__main__"
        done = subprocess.run([sys.executable, "-S", "-c", code], cwd=carnets.ROOT, capture_output=True, text=True,
                              check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
