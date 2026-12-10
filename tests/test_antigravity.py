#!/usr/bin/env python3
"""Behavioral tests for the Antigravity handoff.py command-line interface."""

import json
import os
from pathlib import Path
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import unittest


TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parent
HANDOFF = REPO_ROOT / "skills" / "handoff-to-antigravity" / "scripts" / "handoff.py"
FAKE_AGY = TESTS_DIR / "fake-agy"
METADATA_DELIMITER = "--- handoff metadata ---"
SESSION_ID = "11111111-2222-3333-4444-555555555555"
CHAT_SETTINGS = json.dumps({"permissions": {"deny": ["write_file(*)"]}}, separators=(",", ":"))
ENV_VARS = (
    "GEMINI_API_KEY",
    "AGY_ADC_AUTH",
)
FAKE_VARS = (
    "FAKE_AGY_TEXT",
    "FAKE_AGY_SESSION",
    "FAKE_AGY_EXIT",
    "FAKE_AGY_STDERR",
    "FAKE_AGY_STATUS",
    "FAKE_AGY_ERROR",
    "FAKE_AGY_TURNS",
    "FAKE_AGY_USAGE",
    "FAKE_AGY_RAW_STDOUT",
    "FAKE_AGY_SLEEP",
    "FAKE_AGY_SIGNAL",
    "FAKE_AGY_PID_FILE",
    "FAKE_AGY_SIGNAL_LOG",
    "FAKE_AGY_IGNORE_STOP",
    "FAKE_AGY_USAGE_JSON",
    "FAKE_AGY_USAGE_STDERR",
    "FAKE_AGY_USAGE_EXIT",
)


class AntigravityHandoffTestCase(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.work = self.root / "work"
        self.state = self.root / "state"
        self.argv_log = self.root / "argv.json"
        self.env_log = self.root / "env.json"
        self.work.mkdir()
        self.job_groups = set()

        self.env = os.environ.copy()
        for name in ENV_VARS + FAKE_VARS:
            self.env.pop(name, None)
        self.env.update(
            {
                "XDG_STATE_HOME": str(self.state),
                "HANDOFF_AGY_BIN": str(FAKE_AGY),
                "FAKE_AGY_ARGV_LOG": str(self.argv_log),
                "FAKE_AGY_ENV_LOG": str(self.env_log),
            }
        )

    def tearDown(self):
        for pgid in self.job_groups:
            try:
                os.killpg(pgid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        self.tempdir.cleanup()

    def handoff(self, *args, input_text=None, cwd=None, env=None):
        run_env = self.env.copy()
        if env:
            run_env.update(env)
        run_cwd = Path(cwd or self.work)
        run_env["PWD"] = str(run_cwd)
        return subprocess.run(
            [sys.executable, str(HANDOFF), *args],
            cwd=run_cwd,
            env=run_env,
            input=input_text,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )

    def assert_success(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)

    def argv(self):
        return json.loads(self.argv_log.read_text(encoding="utf-8"))

    def child_env(self):
        return json.loads(self.env_log.read_text(encoding="utf-8"))

    def assert_argv_pair(self, flag, value):
        args = self.argv()
        self.assertTrue(
            any(pair == (flag, value) for pair in zip(args, args[1:])),
            "{} is not followed by {!r} in {!r}".format(flag, value, args),
        )

    @staticmethod
    def field(output, name):
        match = re.search(r"^{}: (.+)$".format(re.escape(name)), output, re.MULTILINE)
        return match.group(1) if match else ""

    @staticmethod
    def project_slug(path):
        return re.sub(r"[^A-Za-z0-9]", "-", str(path)).lstrip("-")

    def job_dir(self, job_id):
        matches = list(self.state.rglob(job_id))
        self.assertEqual(
            len(matches), 1, "expected one directory for {}".format(job_id)
        )
        return matches[0]

    def remember_job_group(self, job_id):
        pgid = int((self.job_dir(job_id) / "pgid").read_text(encoding="utf-8"))
        self.job_groups.add(pgid)
        return pgid

    def start_like_a_harness(self, *args):
        """Start the wrapper the way a background-shell tool does: bash -c."""
        run_env = self.env.copy()
        run_env["PWD"] = str(self.work)
        command = shlex.join([sys.executable, str(HANDOFF), *args])
        proc = subprocess.Popen(
            ["bash", "-c", command],
            cwd=self.work,
            env=run_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        self.addCleanup(self.reap, proc)
        return proc

    @staticmethod
    def reap(proc):
        if proc.poll() is None:
            proc.kill()
        proc.communicate()

    def fake_agy_pid(self, pid_file, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                pid = int(pid_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                time.sleep(0.05)
                continue
            self.addCleanup(self.kill_quietly, pid)
            return pid
        self.fail("fake agy never wrote {}".format(pid_file))

    @staticmethod
    def kill_quietly(pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    @staticmethod
    def pid_alive(pid):
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False

    def stoppable_fake_agy(self):
        """A fake agy that sleeps until signalled; returns (pid file, log)."""
        pid_file = self.root / "agy.pid"
        signal_log = self.root / "signals.log"
        self.env["FAKE_AGY_SLEEP"] = "300"
        self.env["FAKE_AGY_PID_FILE"] = str(pid_file)
        self.env["FAKE_AGY_SIGNAL_LOG"] = str(signal_log)
        return pid_file, signal_log

    @staticmethod
    def group_size(pgid):
        result = subprocess.run(
            ["ps", "-eo", "pgid=,pid="],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            check=True,
        )
        return sum(
            1
            for line in result.stdout.splitlines()
            if line.split() and int(line.split()[0]) == pgid
        )

    def test_command_composition_and_validation(self):
        result = self.handoff("chat", "hello")
        self.assert_success(result)
        args = self.argv()
        self.assert_argv_pair("--mode", "auto")
        self.assert_argv_pair("--settings", CHAT_SETTINGS)
        self.assert_argv_pair("--output-format", "json")
        self.assertEqual(args[-1], "-p=hello")
        self.assertNotIn("plan", args)
        self.assertNotIn("--disable-slash-commands", args)
        self.assertNotIn("--tools", args)

        self.assert_success(self.handoff("agent", "do the thing"))
        args = self.argv()
        self.assert_argv_pair("--mode", "auto")
        self.assertNotIn("--settings", args)
        self.assertEqual(args[-1], "-p=do the thing")

        self.assert_success(self.handoff("agent", "--yolo", "risky"))
        args = self.argv()
        self.assertIn("--dangerously-skip-permissions", args)
        self.assertNotIn("--mode", args)
        self.assertNotIn("--settings", args)

        self.assert_success(self.handoff("chat", "--yolo", "look without editing"))
        args = self.argv()
        self.assertIn("--dangerously-skip-permissions", args)
        self.assertNotIn("--mode", args)
        self.assert_argv_pair("--settings", CHAT_SETTINGS)

        self.assert_success(
            self.handoff("chat", "--model", "gemini-4-hydrogen-xhigh", "hi")
        )
        self.assert_argv_pair("--model", "gemini-4-hydrogen-xhigh")

        self.assert_success(
            self.handoff(
                "agent",
                "--",
                "--add-dir",
                "/tmp",
                "--effort",
                "high",
                "task",
            )
        )
        self.assert_argv_pair("--add-dir", "/tmp")
        self.assert_argv_pair("--effort", "high")
        self.assertEqual(self.argv()[-1], "-p=task")

        result = self.handoff("chat", "-", input_text="from stdin")
        self.assert_success(result)
        self.assertIn(METADATA_DELIMITER, result.stdout)
        self.assertEqual(self.argv()[-1], "-p=from stdin")

        result = self.handoff("agent", "-", input_text="- a bullet of a task")
        self.assert_success(result)
        self.assertEqual(self.argv()[-1], "-p=- a bullet of a task")

        result = self.handoff("chat", "--", "- bullet")
        self.assert_success(result)
        self.assertEqual(self.argv()[-1], "-p=- bullet")

        for expected_msg, bad_args in (
            (
                "--settings cannot be passed",
                ("chat", "--", "--settings", '{"permissions":{"allow":["write_file(*)"]}}', "x"),
            ),
            (
                "--settings cannot be passed",
                ("chat", "--", "--settings=/tmp/override.json", "x"),
            ),
            (
                "--output-format is managed",
                ("chat", "--", "--output-format", "stream-json", "x"),
            ),
            (
                "--output-format is managed",
                ("agent", "--", "--output-format=text", "x"),
            ),
        ):
            result = self.handoff(*bad_args)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(expected_msg, result.stderr)

        self.assert_success(
            self.handoff("agent", "--", "--settings", '{"effort":"high"}', "x")
        )
        self.assert_argv_pair("--settings", '{"effort":"high"}')

        result = self.handoff("chat", "--session", "abc", "--continue", "x")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("mutually exclusive", result.stderr)

        result = self.handoff("chat", "--no-auth-check", "x")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unknown option", result.stderr)

        result = self.handoff("frobnicate")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unknown command", result.stderr)

    def test_auth_environment_left_untouched(self):
        result = self.handoff(
            "chat",
            "hi",
            env={"GEMINI_API_KEY": "gm-test-key", "AGY_ADC_AUTH": "true"},
        )
        self.assert_success(result)
        self.assertEqual(self.child_env()["GEMINI_API_KEY"], "gm-test-key")
        self.assertEqual(self.child_env()["AGY_ADC_AUTH"], "true")

    def test_chat_output_and_metadata_footer(self):
        answer = """# Title

Some *markdown* with `code` and a | pipe |.

```python
print("hi")
```"""
        self.env["FAKE_AGY_TEXT"] = answer
        self.env["FAKE_AGY_STDERR"] = "warning: --mode auto is not available for this account"

        result = self.handoff("chat", "explain")
        self.assert_success(result)
        # Success does not forward stderr diagnostics.
        self.assertEqual(result.stderr, "")
        relayed = result.stdout.split("\n\n" + METADATA_DELIMITER, 1)[0]
        self.assertEqual(relayed, answer)
        self.assertIn(METADATA_DELIMITER, result.stdout)
        self.assertEqual(self.field(result.stdout, "session"), SESSION_ID)
        self.assertEqual(self.field(result.stdout, "model"), "(user default)")
        self.assertEqual(self.field(result.stdout, "turns"), "1")
        self.assertEqual(
            self.field(result.stdout, "tokens"),
            "in=10 out=5 think=2 cache_read=8 total=15",
        )
        self.assertNotIn("cost_usd:", result.stdout)

        result = self.handoff(
            "chat",
            "--model",
            "gemini-4-hydrogen-medium",
            "explain",
            env={"FAKE_AGY_TURNS": "3", "FAKE_AGY_USAGE": "{}"},
        )
        self.assert_success(result)
        self.assertEqual(self.field(result.stdout, "model"), "gemini-4-hydrogen-medium")
        self.assertEqual(self.field(result.stdout, "turns"), "3")
        self.assertEqual(self.field(result.stdout, "tokens"), "n/a")

        result = self.handoff(
            "chat",
            "raw",
            env={"FAKE_AGY_RAW_STDOUT": "plain fallback output"},
        )
        self.assert_success(result)
        self.assertIn("could not parse agy's JSON output", result.stderr)
        self.assertIn("plain fallback output", result.stdout)

    def test_sessions_and_utf8_ledger(self):
        result = self.handoff("chat", "first turn")
        self.assert_success(result)
        session_id = self.field(result.stdout, "session")
        self.assertEqual(session_id, SESSION_ID)

        self.assert_success(
            self.handoff("chat", "--session", session_id, "second turn")
        )
        self.assert_argv_pair("--conversation", session_id)
        self.assertNotIn("--resume", self.argv())

        self.assert_success(self.handoff("chat", "--continue", "third turn"))
        self.assertIn("--continue", self.argv())
        self.assertNotIn("--conversation", self.argv())

        ledger = (
            self.state
            / "handoff-to-antigravity"
            / self.project_slug(self.work)
            / "sessions.tsv"
        )
        self.assertTrue(ledger.is_file())
        self.assertIn("first turn", ledger.read_text(encoding="utf-8"))

        result = self.handoff("sessions")
        self.assert_success(result)
        self.assertIn(session_id, result.stdout)

        prompt = (
            "让 antigravity cli 帮我把这个解析器重构一下然后运行所有的测试"
            "确保没有任何问题最后再提交代码好吗谢谢你"
        )
        self.assert_success(self.handoff("chat", prompt, env={"LC_ALL": "C"}))
        ledger.read_text(encoding="utf-8", errors="strict")

    def test_doctor_checks_binary_and_usage(self):
        result = self.handoff(
            "doctor",
            env={"GEMINI_API_KEY": "gm-key", "AGY_ADC_AUTH": "true"},
        )
        self.assert_success(result)
        self.assertIn("1.5.25 (Fake Agy)", result.stdout)
        self.assertIn("auth: authenticated", result.stdout)
        self.assertIn("quota: Gemini Models - Weekly Limit Remaining: 82% remaining", result.stdout)
        self.assertIn("quota: Gemini Models - Five Hour Limit Remaining: 91% remaining", result.stdout)
        self.assertIn("env: AGY_ADC_AUTH is set", result.stdout)
        self.assertIn("env: GEMINI_API_KEY is set", result.stdout)

        result = self.handoff(
            "doctor",
            env={
                "FAKE_AGY_USAGE_EXIT": "1",
                "FAKE_AGY_USAGE_STDERR": "agy usage is not available when using a Gemini API key",
            },
        )
        self.assert_success(result)
        self.assertIn("Gemini API key mode active", result.stdout)

        result = self.handoff(
            "doctor",
            env={
                "FAKE_AGY_USAGE_EXIT": "1",
                "FAKE_AGY_USAGE_STDERR": (
                    "the GEMINI_API_KEY environment variable is not set."
                ),
            },
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("GEMINI_API_KEY is missing", result.stdout)
        self.assertNotIn("Gemini API key mode active", result.stdout)

        result = self.handoff(
            "doctor",
            env={
                "FAKE_AGY_USAGE_EXIT": "1",
                "FAKE_AGY_USAGE_STDERR": "authentication required",
            },
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("not authenticated", result.stdout)

        result = self.handoff(
            "doctor",
            env={"HANDOFF_AGY_BIN": str(self.root / "missing-agy")},
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("NOT FOUND", result.stdout)

    def test_directory_scoping(self):
        other = self.root / "other-project"
        other.mkdir()

        result = self.handoff("chat", "--dir", str(other), "a thread over there")
        self.assert_success(result)
        self.assertEqual(self.field(result.stdout, "session"), SESSION_ID)
        self.assertEqual(self.child_env()["PWD"], str(other))

        result = self.handoff("sessions")
        self.assert_success(result)
        self.assertIn("no recorded threads", result.stdout)

        result = self.handoff("sessions", "--dir", str(other))
        self.assert_success(result)
        self.assertIn("a thread over there", result.stdout)

        here = self.handoff("doctor")
        there = self.handoff("doctor", "--dir", str(other))
        self.assertNotEqual(
            self.field(here.stdout, "state_dir"),
            self.field(there.stdout, "state_dir"),
        )

        result = self.handoff(
            "agent",
            "--dir",
            str(other),
            "--background",
            "work over there",
        )
        self.assert_success(result)
        job_id = self.field(result.stdout, "job")
        self.remember_job_group(job_id)
        self.assertIn("--dir " + str(other), result.stdout)

        result = self.handoff("wait", job_id, "--dir", str(other), "--timeout", "30")
        self.assert_success(result)
        self.assertEqual(self.child_env()["PWD"], str(other))

        result = self.handoff("status", "--dir", str(other), job_id)
        self.assert_success(result)
        self.assertIn("status: done", result.stdout)

        result = self.handoff("status", job_id)
        self.assert_success(result)
        self.assertIn("status: done", result.stdout)

        result = self.handoff("tail", "--dir", str(other), job_id, "-n", "6")
        self.assert_success(result)
        self.assertIn("session:", result.stdout)

        result = self.handoff("sessions", "--dir", str(self.root / "nope"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not a directory", result.stderr)

        result = self.handoff("tail", "--dir", str(other), job_id, "-n", "xyz")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("whole number of lines", result.stderr)

    def test_relative_agy_bin_and_quoted_status_cmd(self):
        tools_dir = self.work / "tools"
        tools_dir.mkdir()
        rel_bin = tools_dir / "agy"
        rel_bin.symlink_to(FAKE_AGY)

        spaced_dir = self.root / "My Project"
        spaced_dir.mkdir()

        rel_env = {"HANDOFF_AGY_BIN": "./tools/agy"}
        self.assert_success(
            self.handoff("doctor", "--dir", str(spaced_dir), env=rel_env)
        )
        self.assert_success(
            self.handoff("chat", "--dir", str(spaced_dir), "hi", env=rel_env)
        )

        bg = self.handoff(
            "agent",
            "--dir",
            str(spaced_dir),
            "--background",
            "bg with space",
            env=rel_env,
        )
        self.assert_success(bg)
        job_id = self.field(bg.stdout, "job")
        self.remember_job_group(job_id)

        status_cmd = self.field(bg.stdout, "status_cmd")
        self.assertIn(shlex.quote(str(spaced_dir)), status_cmd)
        status_res = subprocess.run(
            ["bash", "-c", status_cmd],
            cwd=self.work,
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(status_res.returncode, 0, status_res.stderr)
        self.assertIn("job: " + job_id, status_res.stdout)

        self.assert_success(
            self.handoff("wait", job_id, "--dir", str(spaced_dir), "--timeout", "30")
        )

    def test_relative_directory_preserves_logical_symlink_path(self):
        real = self.root / "real" / "work"
        linked = self.root / "linked-work"
        real.mkdir(parents=True)
        linked.symlink_to(real, target_is_directory=True)

        default = self.handoff("doctor", cwd=linked)
        explicit = self.handoff("doctor", "--dir", ".", cwd=linked)
        self.assert_success(default)
        self.assert_success(explicit)
        self.assertEqual(
            self.field(default.stdout, "state_dir"),
            self.field(explicit.stdout, "state_dir"),
        )

        prompt = "thread through a logical symlink"
        result = self.handoff("chat", "--dir", ".", prompt, cwd=linked)
        self.assert_success(result)
        self.assertEqual(self.field(result.stdout, "dir"), str(linked))
        self.assertEqual(self.child_env()["PWD"], str(linked))

        result = self.handoff("sessions", cwd=linked)
        self.assert_success(result)
        self.assertIn(prompt, result.stdout)

    def test_background_job_lifecycle_and_argument_round_trip(self):
        self.env["FAKE_AGY_SLEEP"] = "2"

        result = self.handoff("agent", "--background", "long task")
        self.assert_success(result)
        job_id = self.field(result.stdout, "job")
        self.assertIn("job-", job_id)
        self.remember_job_group(job_id)

        result = self.handoff("status", job_id)
        self.assert_success(result)
        self.assertIn("status: running", result.stdout)

        result = self.handoff("wait", job_id, "--timeout", "30")
        self.assert_success(result)
        self.assertIn(METADATA_DELIMITER, result.stdout)

        result = self.handoff("status", job_id)
        self.assert_success(result)
        self.assertIn("status: done", result.stdout)
        self.assertIn("exit_code: 0", result.stdout)

        result = self.handoff("tail", job_id, "-n", "6")
        self.assert_success(result)
        self.assertIn("session:", result.stdout)

        self.env.pop("FAKE_AGY_SLEEP")
        self.env["FAKE_AGY_EXIT"] = "3"
        result = self.handoff("agent", "--background", "doomed")
        self.assert_success(result)
        failed_job = self.field(result.stdout, "job")
        self.remember_job_group(failed_job)
        result = self.handoff("wait", failed_job, "--timeout", "30")
        self.assertEqual(result.returncode, 3)
        result = self.handoff("status", failed_job)
        self.assert_success(result)
        self.assertIn("status: failed", result.stdout)

        self.env.pop("FAKE_AGY_EXIT")
        result = self.handoff(
            "agent",
            "--background",
            "--",
            "--effort",
            "high",
            "--add-dir",
            "/tmp",
            "passthrough task",
        )
        self.assert_success(result)
        passthrough_job = self.field(result.stdout, "job")
        self.remember_job_group(passthrough_job)
        self.assert_success(self.handoff("wait", passthrough_job, "--timeout", "30"))
        self.assert_argv_pair("--effort", "high")
        self.assert_argv_pair("--add-dir", "/tmp")
        self.assertEqual(self.argv()[-1], "-p=passthrough task")

        prompt = "- Refactor the parser\n- Run the tests\n"
        result = self.handoff("agent", "--background", "-", input_text=prompt)
        self.assert_success(result)
        stdin_job = self.field(result.stdout, "job")
        self.remember_job_group(stdin_job)
        self.assert_success(self.handoff("wait", stdin_job, "--timeout", "30"))
        self.assertEqual(self.argv()[-1], "-p=" + prompt.rstrip("\n"))

        result = self.handoff("wait", stdin_job, "--timeout", "abc")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("whole number of seconds", result.stderr)

    def test_kill_stops_the_entire_process_group(self):
        self.env["FAKE_AGY_SLEEP"] = "300"

        result = self.handoff("agent", "--background", "a job that hangs")
        self.assert_success(result)
        job_id = self.field(result.stdout, "job")
        pgid = self.remember_job_group(job_id)
        time.sleep(1)

        result = subprocess.run(
            ["ps", "-o", "pgid=", "-p", str(pgid)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(result.stdout.strip(), str(pgid))
        self.assertGreaterEqual(self.group_size(pgid), 2)

        result = self.handoff("kill", job_id)
        self.assert_success(result)
        self.assertEqual(self.group_size(pgid), 0)
        self.job_groups.discard(pgid)

        result = self.handoff("status", job_id)
        self.assert_success(result)
        self.assertIn("status: killed", result.stdout)
        self.assertIn("exit_code: {}".format(128 + signal.SIGTERM), result.stdout)

        self.assert_success(self.handoff("kill", job_id))

        result = self.handoff("agent", "--background", "another hang")
        self.assert_success(result)
        hard_killed_job = self.field(result.stdout, "job")
        hard_killed_pgid = self.remember_job_group(hard_killed_job)
        time.sleep(1)
        os.killpg(hard_killed_pgid, signal.SIGKILL)
        time.sleep(1)

        result = self.handoff("wait", hard_killed_job, "--timeout", "20")
        self.assertEqual(result.returncode, 1)
        result = self.handoff("status", hard_killed_job)
        self.assert_success(result)
        self.assertIn("status: died", result.stdout)

    def test_signal_exit_codes_are_normalized(self):
        self.env["FAKE_AGY_SIGNAL"] = str(signal.SIGTERM)

        result = self.handoff("chat", "terminate")
        self.assertEqual(result.returncode, 128 + signal.SIGTERM)
        self.assertIn(
            "agy exited with status {}".format(128 + signal.SIGTERM),
            result.stderr,
        )
        self.assertNotIn("interrupted by", result.stderr)

        result = self.handoff("agent", "--background", "terminate in background")
        self.assert_success(result)
        job_id = self.field(result.stdout, "job")
        self.remember_job_group(job_id)

        result = self.handoff("wait", job_id, "--timeout", "30")
        self.assertEqual(result.returncode, 128 + signal.SIGTERM)

        result = self.handoff("status", job_id)
        self.assert_success(result)
        self.assertIn("status: killed", result.stdout)
        self.assertIn(
            "exit_code: {}".format(128 + signal.SIGTERM),
            result.stdout,
        )

        self.env["FAKE_AGY_SIGNAL"] = str(signal.SIGKILL)
        result = self.handoff("agent", "--background", "killed in background")
        self.assert_success(result)
        job_id = self.field(result.stdout, "job")
        self.remember_job_group(job_id)

        result = self.handoff("wait", job_id, "--timeout", "30")
        self.assertEqual(result.returncode, 128 + signal.SIGKILL)

        result = self.handoff("status", job_id)
        self.assert_success(result)
        self.assertIn("status: failed", result.stdout)
        self.assertIn(
            "exit_code: {}".format(128 + signal.SIGKILL),
            result.stdout,
        )

    def test_foreground_forwards_stop_signals_to_agy(self):
        pid_file, signal_log = self.stoppable_fake_agy()

        for signum in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signal=signum.name):
                pid_file.unlink(missing_ok=True)
                signal_log.unlink(missing_ok=True)
                wrapper = self.start_like_a_harness("chat", "hi")
                agy_pid = self.fake_agy_pid(pid_file)

                wrapper.send_signal(signum)
                _stdout, stderr = wrapper.communicate(timeout=10)

                self.assertEqual(wrapper.returncode, 128 + signum, stderr)
                self.assertEqual(
                    signal_log.read_text(encoding="utf-8").split(), [signum.name]
                )
                self.assertFalse(self.pid_alive(agy_pid))
                self.assertIn("interrupted by " + signum.name, stderr)

    def test_agy_is_killed_after_the_grace_period(self):
        pid_file, _signal_log = self.stoppable_fake_agy()
        self.env["FAKE_AGY_IGNORE_STOP"] = "1"

        wrapper = self.start_like_a_harness("agent", "hi")
        agy_pid = self.fake_agy_pid(pid_file)
        stopped_at = time.monotonic()
        wrapper.send_signal(signal.SIGTERM)
        time.sleep(0.5)
        wrapper.send_signal(signal.SIGHUP)

        time.sleep(2.5 - (time.monotonic() - stopped_at))
        self.assertTrue(self.pid_alive(agy_pid))
        self.assertIsNone(wrapper.poll())

        _stdout, stderr = wrapper.communicate(timeout=10)
        self.assertLess(time.monotonic() - stopped_at, 5)
        self.assertEqual(wrapper.returncode, 128 + signal.SIGTERM, stderr)
        self.assertFalse(self.pid_alive(agy_pid))
        self.assertIn("interrupted by SIGTERM", stderr)

    def test_outside_stop_signal_marks_background_job_killed(self):
        pid_file, signal_log = self.stoppable_fake_agy()

        result = self.handoff("agent", "--background", "a job that hangs")
        self.assert_success(result)
        job_id = self.field(result.stdout, "job")
        pgid = self.remember_job_group(job_id)
        self.fake_agy_pid(pid_file)

        os.killpg(pgid, signal.SIGTERM)

        result = self.handoff("wait", job_id, "--timeout", "30")
        self.assertEqual(result.returncode, 128 + signal.SIGTERM, result.stderr)
        self.assertIn("interrupted by SIGTERM", result.stderr)

        result = self.handoff("status", job_id)
        self.assert_success(result)
        self.assertIn("status: killed", result.stdout)
        self.assertIn("exit_code: {}".format(128 + signal.SIGTERM), result.stdout)
        stderr_file = self.job_dir(job_id) / "stderr.txt"
        self.assertIn("interrupted by SIGTERM", stderr_file.read_text(encoding="utf-8"))
        self.assertIn("SIGTERM", signal_log.read_text(encoding="utf-8"))

    def test_refuses_to_run_on_windows(self):
        script = (
            "import runpy, sys\n"
            "sys.platform = 'win32'\n"
            "sys.argv = [sys.argv[1], 'doctor']\n"
            "runpy.run_path(sys.argv[0], run_name='__main__')\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", script, str(HANDOFF)],
            cwd=self.work,
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("Windows is not supported", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_non_retryable_and_unknown_errors(self):
        self.env["FAKE_AGY_EXIT"] = "1"

        self.env["FAKE_AGY_STDERR"] = "authentication required: please sign in"
        result = self.handoff("chat", "hi")
        self.assertEqual(result.returncode, 1)
        self.assertIn("ERROR: Antigravity CLI is not authenticated", result.stderr)
        self.assertIn("Do not retry", result.stderr)

        self.env["FAKE_AGY_STDERR"] = "Error: failed to retrieve token: secret keyring is locked"
        result = self.handoff("agent", "hi")
        self.assertEqual(result.returncode, 1)
        self.assertIn("keyring is locked", result.stderr)

        self.env.pop("FAKE_AGY_STDERR")
        self.env["FAKE_AGY_ERROR"] = "invalid model selection (--model bad)"
        self.env["FAKE_AGY_STATUS"] = "ERROR"
        result = self.handoff("chat", "hi")
        self.assertEqual(result.returncode, 1)
        self.assertIn("not recognized", result.stderr)
        self.assertIn("invalid model selection", result.stderr)

        self.env.pop("FAKE_AGY_ERROR")
        self.env.pop("FAKE_AGY_STATUS")
        self.env["FAKE_AGY_STDERR"] = "5-hour usage limit reached"
        result = self.handoff("agent", "hi")
        self.assertEqual(result.returncode, 1)
        self.assertIn("usage limit", result.stderr)

        self.env["FAKE_AGY_STDERR"] = "something nobody has seen before"
        result = self.handoff("chat", "hi")
        self.assertEqual(result.returncode, 1)
        self.assertIn("agy exited with status 1", result.stderr)
        self.assertIn("something nobody has seen before", result.stderr)

        self.env["FAKE_AGY_STDERR"] = (
            "warning: --mode auto is not available for this account"
        )
        self.env["FAKE_AGY_ERROR"] = (
            "conversation 11111111-4290-3333-4444-555555555555 not found"
        )
        result = self.handoff("chat", "hi")
        self.assertEqual(result.returncode, 1)
        self.assertIn("warning: --mode auto is not available", result.stderr)
        self.assertIn("11111111-4290-3333-4444-555555555555 not found", result.stderr)
        self.assertNotIn("rate limit was hit", result.stderr)

        self.env["FAKE_AGY_STDERR"] = "API error (429): Too Many Requests"
        self.env.pop("FAKE_AGY_ERROR")
        result = self.handoff("chat", "hi")
        self.assertEqual(result.returncode, 1)
        self.assertIn("rate limit was hit", result.stderr)

        self.env.pop("FAKE_AGY_EXIT")
        self.env.pop("FAKE_AGY_STDERR")
        result = self.handoff(
            "chat",
            "hi",
            env={"FAKE_AGY_STATUS": "ERROR", "FAKE_AGY_ERROR": "bad request"},
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("agy reported status=ERROR", result.stderr)
        self.assertIn("bad request", result.stderr)


@unittest.skipUnless(
    os.environ.get("HANDOFF_LIVE") == "1",
    "set HANDOFF_LIVE=1 to run against the real Antigravity CLI",
)
class LiveAntigravityHandoffTest(unittest.TestCase):
    def test_real_agy_round_trip(self):
        with tempfile.TemporaryDirectory() as tempdir:
            work = Path(tempdir) / "work"
            state = Path(tempdir) / "state"
            work.mkdir()
            (work / "note.txt").write_text(
                "The magic word is xyzzy.\n", encoding="utf-8"
            )
            env = os.environ.copy()
            env.pop("HANDOFF_AGY_BIN", None)
            env["XDG_STATE_HOME"] = str(state)
            env["PWD"] = str(work)

            def handoff(*args):
                return subprocess.run(
                    [sys.executable, str(HANDOFF), *args],
                    cwd=work,
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                )

            first = handoff(
                "chat",
                "--model",
                "gemini-4-hydrogen-low",
                "Read note.txt and reply with just the magic word.",
            )
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertIn("xyzzy", first.stdout)
            session_id = AntigravityHandoffTestCase.field(first.stdout, "session")
            self.assertRegex(session_id, r"^[0-9a-f]+(?:-[0-9a-f]+){4}$")

            follow = handoff(
                "chat",
                "--model",
                "gemini-4-hydrogen-low",
                "--session",
                session_id,
                "What word did you just say? Reply with only that word.",
            )
            self.assertEqual(follow.returncode, 0, follow.stderr)
            self.assertIn("xyzzy", follow.stdout)

            blocked = handoff(
                "chat",
                "--model",
                "gemini-4-hydrogen-low",
                "Use write_file to create blocked.txt containing nope (do not use shell commands).",
            )
            self.assertEqual(blocked.returncode, 0, blocked.stderr)
            self.assertFalse((work / "blocked.txt").exists())

            agent = handoff(
                "agent",
                "--model",
                "gemini-4-hydrogen-low",
                "Use write_file to create hello.txt containing exactly: hi",
            )
            self.assertEqual(agent.returncode, 0, agent.stderr)
            self.assertTrue((work / "hello.txt").is_file())


if __name__ == "__main__":
    unittest.main(verbosity=2)
