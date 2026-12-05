"""infra/prod/cd_agent.py (F1-20e1, ADR-048 §4, §5, §7, §11): every reason not to declare a release deployable.

No network: a fake GitHub opener serves canned API answers; real throwaway git repositories (fetched from a
local path); fake cd-preflight.sh and verify_attestations.py. The token canary must never leave its header.
F1-20e2 (§8, §9, §10): one fake program stands in for systemd-run, systemctl, curl and cd-preflight.sh
--observe, logs every call and plays a script (exit codes, restarts, the stop mark); a fake clock.
"""

import contextlib
import datetime as dt
import importlib.util
import io
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import zipfile
from unittest import mock

import release_record as rr
from test_release_record import Repo, approval, env_lines, run_json

PATH = pathlib.Path(__file__).resolve().parents[2] / "infra/prod/cd_agent.py"
spec = importlib.util.spec_from_file_location("cd_agent", PATH)
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)

REPO = agent.REPO
NOW = dt.datetime(2026, 11, 27, 15, 0, 0, tzinfo=dt.timezone.utc)
TOKEN = "canaryTOKEN_" + "q" * 30
DEPLOYMENTS = "deployments?task=crm-release&environment=production&per_page=100&page=1"
REAL_RUN = subprocess.run
NOTIFY = "https://push.example.invalid/hook/canaryURL"
FAKE = """#!{python}
import json, pathlib, sys
D = pathlib.Path({root!r})
name, args = pathlib.Path(sys.argv[0]).name, sys.argv[1:]
stdin = sys.stdin.read() if name == "curl" else ""
with open(D / "calls", "a") as f:
    f.write(json.dumps([name, args, stdin]) + "\\n")
def pop(file, default):
    p = D / file
    lines = p.read_text().splitlines() if p.exists() else []
    p.write_text("\\n".join(lines[1:]))
    return lines[0] if lines else default
if name == "curl":  # what a failing curl may print: the URL (never to be logged)
    sys.exit(sys.stderr.write("curl: (6) Could not resolve " + stdin) and int(pop("curl-rc", "0")))
if name == "observe":  # HALT: the watcher sets the mark; TAMPER: someone deploys in between
    rc, _, text = pop("observe", "0 reinicios 0").partition(" ")
    if text in ("HALT", "TAMPER"):
        (D / ("deploy/cd-halted" if text == "HALT" else "etc/release.env.previous")).write_text("REVISION=" + "f" * 40)
    sys.exit(print("reinicios 0" if text == "HALT" else text) or int(rc))
if name == "systemctl" and args[0] == "is-active":  # exit 0 only active or reloading; a collected unit is "inactive"
    state = pop("is-active", "inactive")
    sys.exit(print(state) or (0 if state in ("active", "reloading") else 3))
if name == "systemd-run":
    unit = [a for a in args if a.startswith("--unit=")][0][7:]
    rc, _, how = pop(unit, "0").partition(" ")  # "0 silent": exit 0 without deploying; "0 hang": systemd-run hangs
    if how == "hang":
        __import__("time").sleep(5)
    rc, cur, prev = int(rc), D / "etc/release.env", D / "etc/release.env.previous"
    if rc == 0 and unit == "crm-cd-deploy" and not how:
        prev.write_text(cur.read_text())
        cur.write_text(pathlib.Path(args[-1]).read_text())
    if unit == "crm-cd-rollback" and (how == "swapped" or rc == 0 and not how):  # "143 swapped": back, but failed
        old = cur.read_text()
        cur.write_text(prev.read_text())
        prev.write_text(old)
    sys.exit(rc)
"""
# literal: a signal is a failure (#1175), bounded, then TERM and KILL 90 s later (review of #1254)
ONESHOT = ["--property=Type=oneshot", "--property=TimeoutStartSec=2700", "--property=TimeoutStopSec=90", "--wait"]
REMOTE_RE = agent.REMOTE_RE  # the real one; setUp swaps it for local paths


def t(hours_ago):
    return (NOW - dt.timedelta(hours=hours_ago)).strftime(rr.TIME)


def job(name, run_id=7, attempt=1, started=1):
    return {"name": name, "run_id": run_id, "run_attempt": attempt, "conclusion": "success", "started_at": t(started)}


def zipped(text, name="release.env"):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr(name, text)
    return out.getvalue()


class Opener:
    """GitHub API double: routes by path; an int is an HTTP error; `not_modified` answers 304 to the ETag."""

    def __init__(self, routes):
        self.routes, self.requests, self.not_modified = routes, [], False

    def open(self, req, timeout):
        self.requests.append(req)
        value = self.routes.get(req.full_url.removeprefix(f"{agent.API}/repos/{REPO}/"), 404)
        if self.not_modified and req.get_header("If-none-match") == '"v1"':
            value = 304
        if isinstance(value, int):
            raise urllib.error.HTTPError(req.full_url, value, "fake", {}, None)
        if isinstance(value, Exception):
            raise value
        resp = io.BytesIO(value if isinstance(value, bytes) else json.dumps(value).encode())
        resp.headers = {"ETag": '"v1"', "Link": '<https://evil.example.invalid/repos/x/deployments?page=2>; rel="next"'}
        return resp


class AgentTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = pathlib.Path(tmp.name)
        (d / "git").mkdir()
        self.repo = Repo(str(d / "git"))
        self.sha, self.base = self.repo.a1, self.repo.base
        (d / "state").mkdir()
        (d / "etc").mkdir()
        self.state, self.conf = d / "state", d / "etc/cd.conf"
        (d / "etc/release.env").write_text(f"REVISION={self.base}\n")
        self.d = d
        (d / "deploy").mkdir()
        (d / "fake").mkdir()
        for name in ("systemd-run", "systemctl", "curl", "observe"):
            (d / "fake" / name).write_text(FAKE.format(python=sys.executable, root=str(d)))
            (d / "fake" / name).chmod(0o755)
        self.notify = d / "etc/cd-notify"
        self.notify.write_text(f"# owner and deputy\n{NOTIFY}\n{NOTIFY}2\n")
        self.notify.chmod(0o600)
        self.token = d / "etc/cd.env"
        self.token.write_text(f"CD_GITHUB_TOKEN={TOKEN}\n")
        self.token.chmod(0o600)
        self.settings = {"MODE": "approve", "CD_APPROVERS": "owner, deputy", "TOKEN_FILE": str(self.token),
                         "ENV_DIR": str(d / "etc"), "GIT_DIR": self.repo.root,
                         "GIT_REMOTE": self.repo.root, "NOTIFY_FILE": str(self.notify)}
        payload = {"schema": 1, "sha": self.sha, "fingerprint": rr.fingerprint(env_lines(self.sha)),
                   "base": self.base, "class": "A1", "repository": REPO, "run_id": "7", "run_attempt": "1",
                   "images_run_id": "42", "approved_by": ["owner"], "approved_at": t(1), "expires_at": t(-23)}
        self.record = {"id": 900, "sha": self.sha, "ref": self.sha, "task": "crm-release",
                       "environment": "production", "created_at": t(1), "payload": payload,
                       "creator": {"login": "github-actions[bot]", "type": "Bot", "id": 41898282}}
        self.run = {"id": 7, "path": ".github/workflows/release.yml", "event": "workflow_dispatch",
                    "head_branch": "main", "head_sha": self.repo.docs, "status": "completed", "conclusion": "success",
                    "run_attempt": 1, "display_title": f"release {self.sha} base {self.base}",
                    "repository": {"full_name": REPO}, "head_repository": {"full_name": REPO},
                    "actor": {"login": "agent-bot"}, "triggering_actor": {"login": "agent-bot"}}
        self.jobs = {"total_count": 2, "jobs": [job("release prepare", started=2), job("release approve")]}
        self.images_jobs = {"total_count": 2, "jobs": [job(n, 42) for n in rr.IMAGES_JOBS]}
        self.approvals = [approval("owner")]
        self.images_runs = run_json(self.sha, run_attempt=1, run_started_at=t(4))
        self.artifact = {"id": 5, "name": "release-env", "expired": False, "created_at": t(3),
                         "workflow_run": {"id": 42, "head_sha": self.sha}}  # before prepare (2 h ago)
        self.routes = {
            DEPLOYMENTS: [self.record], "actions/runs/7": self.run,
            "actions/runs/7/attempts/1/jobs?per_page=100": self.jobs, "actions/runs/7/approvals?per_page=100": self.approvals,
            f"actions/workflows/images.yml/runs?head_sha={self.sha}&per_page=100": self.images_runs,
            "actions/runs/42/jobs?filter=latest&per_page=100": self.images_jobs,
            "actions/runs/42/artifacts?name=release-env": {"artifacts": [self.artifact]},
            "actions/artifacts/5/zip": zipped("\n".join(env_lines(self.sha)) + "\n"),
            f"actions/runs?head_sha={self.sha}&event=push&per_page=100": self.ci(self.sha),
        }
        self.opener = Opener(self.routes)
        self.argv, self.timeouts = [], []
        self.t = 1000.0
        fake = [str(d / "fake" / n) for n in ("systemd-run", "systemctl", "curl", "observe")]
        for name, value in (("DEPLOY_DIR", str(d / "deploy")), ("UNIT", [fake[0], "--quiet", "--collect"]),
                            ("SYSTEMCTL", [fake[1]]), ("CURL", [fake[2]]), ("OBSERVE", [fake[3]]), ("WINDOW", 120),
                            ("clock", self.tick), ("pause", self.sleep),
                            ("REMOTE_RE", re.compile(".+")), ("STATE_DIR", str(self.state)),  # a local path stands in for the https remote
                            ("PREFLIGHT", [sys.executable, "-c", "print('PREFLIGHT OK')"]),
                            ("ATTEST", [sys.executable, "-c", "import sys; sys.exit(sys.argv[1:3] != ['--sha', "
                                        f"'{self.sha}'])"])):
            patcher = mock.patch.object(agent, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        spy = mock.patch.object(subprocess, "run", side_effect=self.spy)
        spy.start()
        self.addCleanup(spy.stop)

    def tick(self):
        self.t += 1  # every look at the clock takes a second
        return self.t

    def sleep(self, seconds):
        self.t += seconds

    def ci(self, sha, conclusion="success", **run):
        runs = [{"id": 50 + i, "workflow_id": i, "name": n, "head_sha": sha, "event": "push", "status": "completed",
                 "conclusion": conclusion if i == 1 else "success", **run} for i, n in ((1, "backend"), (2, "images"))]
        return {"total_count": len(runs), "workflow_runs": runs}

    def calls(self, name=None):
        path = self.d / "calls"
        rows = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        return [r for r in rows if name in (None, r[0])]

    def units(self):
        return [next(a[7:] for a in r[1] if a.startswith("--unit=")) for r in self.calls("systemd-run")]

    def notices(self):
        return [json.loads(r[1][r[1].index("--data-binary") + 1]) for r in self.calls("curl")][::2]

    def mark(self):
        path = self.d / "deploy/cd-halted"
        return path.read_text() if path.exists() else None

    def fresh(self):
        """The server before a deploy: base in production, nothing executed, no mark; main checked out."""
        for name in ("consumed", "notified", "preflight-red", "executing"):
            (self.state / name).unlink(missing_ok=True)
        if (self.d / "etc/release.env.previous").exists():  # a fake deploy ran
            (self.d / "etc/release.env").write_text(f"REVISION={self.base}\n")
        for path in (self.d / "deploy/cd-halted", self.d / "etc/release.env.previous", self.d / "calls"):
            path.unlink(missing_ok=True)
        self.repo.git("checkout", "-q", "main")
        self.argv.clear()
        self.timeouts.clear()

    def script(self, name, *lines):
        (self.d / name).write_text("".join(f"{line}\n" for line in lines))

    def spy(self, argv, **kwargs):
        self.argv.append((list(argv), dict(kwargs.get("env") or {})))
        self.timeouts.append((argv[0].rsplit("/", 1)[-1], kwargs.get("timeout")))
        return REAL_RUN(argv, **kwargs)

    def tearDown(self):
        # The token only ever travels in an unredirected header to api.github.com; never in argv or env.
        for req in self.opener.requests:
            self.assertTrue(req.full_url.startswith("https://api.github.com/repos/"))
            self.assertNotIn(TOKEN, req.full_url)
            self.assertNotIn("Authorization", req.headers)
            self.assertEqual(req.unredirected_hdrs["Authorization"], f"Bearer {TOKEN}")
        self.assertNotIn(TOKEN, repr(self.argv))

    def cycle(self, now=NOW, mode=0o644, fresh=True, **settings):
        if fresh:
            self.fresh()
        if mode:
            self.conf.write_text("".join(f"{k}={v}\n" for k, v in {**self.settings, **settings}.items()))
            self.conf.chmod(mode)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = agent.once(str(self.conf), self.opener, now)
        self.assertNotIn(TOKEN, out.getvalue())
        self.assertNotIn(NOTIFY, out.getvalue())
        return code, out.getvalue()

    def refused(self, reason, code=0, **settings):
        got, text = self.cycle(**settings)
        self.assertIn(reason, text)
        self.assertNotIn("DEPLOYABLE", text)
        self.assertEqual(got, code, text)
        self.assertFalse((self.state / "deployable.json").exists())
        return text

    def set_sha(self, sha):
        for obj in (self.record, self.record["payload"]):
            obj.update({"sha": sha, "ref": sha} if obj is self.record else {"sha": sha})
        self.run["display_title"] = f"release {sha} base {self.base}"

    def test_deployable_only_with_every_check_green(self):
        (self.state / "deployable.json.tmp").write_text("stale")
        (self.state / "deployable.json.tmp").chmod(0o666)  # a stale .tmp never lends its mode
        code, text = self.cycle(STATE_DIR=str(self.state.with_name("ignored")))  # not a configurable key
        self.assertEqual(code, 0, text)
        self.assertIn(f"DEPLOYABLE record 900: {self.sha} class A1", text)
        result = json.loads((self.state / "deployable.json").read_text())
        self.assertEqual((result["approved_at"], result["approved_by"], result["base"]), (t(1), ["owner"], self.base))
        self.assertEqual(os.stat(self.state / "deployable.json").st_mode & 0o777, 0o600)
        self.assertTrue(any(a[:2] == agent.PREFLIGHT[:2] for a, _ in self.argv))

    def test_any_mode_but_approve_is_off_without_network(self):
        for mode in ("off", "auto", "AUTO", "", "deploy", "approve,auto"):
            with self.subTest(mode=mode):
                (self.state / "deployable.json").write_text("{}")
                self.refused("mode off", MODE=mode, STATE_DIR="/elsewhere")  # STATE_DIR is not configurable
        self.assertEqual((self.opener.requests, self.argv), ([], []))

    def test_forged_records_from_anywhere_but_release_yml_on_main(self):
        cases = [(self.record["creator"], {"login": "owner", "type": "User", "id": 1}, "github-actions[bot]"),
                 (self.record, {"task": "deploy"}, "not a crm-release record"),
                 (self.record, {"ref": self.repo.docs}, "record sha/ref differ"),
                 (self.record["creator"], {"id": 1}, "github-actions[bot]"),  # a user can take the login
                 (self.run, {"path": ".github/workflows/ci.yml"}, "release run: path"),
                 (self.run, {"event": "push"}, "release run: event"),
                 (self.run, {"head_branch": "feature"}, "release run: head_branch"),
                 (self.run, {"display_title": "release x"}, "release run: display_title"),
                 (self.run, {"conclusion": "failure"}, "release run: conclusion"),
                 (self.run, {"head_repository": {"full_name": "fork/crm"}}, "not from this repository"),
                 (self.record["payload"], {"repository": "fork/crm"}, "another repository")]
        for obj, change, reason in cases:
            with self.subTest(reason=reason), mock.patch.dict(obj, change):
                self.refused(reason)

    def test_head_branch_main_from_a_tag_is_not_main(self):
        self.run["head_sha"] = self.repo.side  # a tag named main gives head_branch == main
        self.refused("head_sha not in main")

    def test_sha_not_an_ancestor_of_main(self):
        self.set_sha(self.repo.side)
        self.refused("the SHA is not an ancestor of main")

    def test_unauthorized_approver_self_approval_and_rejection(self):
        for approvals, run, reason in (([approval("mallory")], {}, "not in CD_APPROVERS"),
                                       ([approval("owner")], {"actor": {"login": "Owner"}}, "self-approval"),
                                       ([approval("owner")], {"triggering_actor": {"login": "owner"}}, "self-approval"),
                                       ([approval("owner"), approval("deputy", "rejected")], {}, "approval state"),
                                       ([], {}, "no approval")):
            with self.subTest(reason=reason), mock.patch.dict(self.run, run):
                self.approvals[:] = approvals
                self.refused(reason)

    def test_tuple_is_recomputed(self):
        other = zipped("\n".join(env_lines(self.sha, BACKEND_IMAGE=f"{rr.REGISTRY}/backend@sha256:{'b' * 64}")))
        cases = [("actions/artifacts/5/zip", other, "fingerprint differs"),
                 ("actions/artifacts/5/zip", zipped("x", "other.txt"), "not exactly one small release.env"),
                 ("actions/runs/42/artifacts?name=release-env", {"artifacts": []}, "release-env artifact"),
                 (f"actions/workflows/images.yml/runs?head_sha={self.sha}&per_page=100",
                  run_json(self.sha, id=43), "not THE images run")]
        for path, value, reason in cases:
            with self.subTest(reason=reason), mock.patch.dict(self.routes, {path: value}):
                self.refused(reason)
        with mock.patch.dict(self.record["payload"], {"class": "A2"}):
            self.refused("class recomputed as A1")
        pathlib.Path(self.settings["ENV_DIR"], "release.env").write_text(f"REVISION={self.repo.docs}\n")
        self.refused("base is not the REVISION in production")

    def test_approval_time_is_the_approve_job_start_not_the_payload(self):
        self.jobs["jobs"][1]["started_at"] = t(25)  # the forged payload still says approved 1 h ago
        self.refused("approval expired")
        self.jobs["jobs"][1]["started_at"] = t(-1)
        self.refused("approval expired")

    def test_exactly_one_job_per_name(self):
        self.jobs["jobs"].insert(0, job("release approve", started=30))
        self.jobs["total_count"] = 3
        self.refused("two jobs named 'release approve'")
        self.jobs["jobs"].pop(0)
        self.jobs["total_count"] = 2
        self.images_jobs["jobs"].append(job("images publish", 42))
        self.images_jobs["total_count"] = 3
        self.refused("two jobs named 'images publish'")

    def test_rerun_with_another_run_attempt(self):
        self.run["run_attempt"] = 2
        self.refused("run_attempt is '2'")
        self.run["run_attempt"] = 1
        self.jobs["jobs"][1]["run_attempt"] = 2
        self.refused("another run or attempt")

    def test_preflight_or_provenance_red(self):
        with mock.patch.object(agent, "ATTEST", [sys.executable, "-c", "exit(1)"]):
            self.refused("verify_attestations.py failed")
        with mock.patch.object(agent, "PREFLIGHT", [sys.executable, "-c", "print('BLOQUEA lock: x'); exit(1)"]):
            self.assertIn("preflight: BLOQUEA lock", self.refused("cd-preflight.sh is not green"))

    def test_every_field_is_validated(self):
        p = self.record["payload"]
        for key, bad in (("sha", self.sha.upper()), ("base", self.base[:39]), ("fingerprint", "sha256:abc"),
                         ("run_id", "7; id"), ("run_attempt", True), ("images_run_id", "0"), ("class", "C"),
                         ("run_id", None)):
            with self.subTest(key=key, bad=bad), mock.patch.dict(p, {key: bad}):
                self.refused("not deployable")
        self.assertFalse([r for r in self.opener.requests if r.full_url.endswith("/actions/runs/7")])  # before any use

    def test_304_reverifies_the_cached_body_and_the_window_moves(self):
        self.assertEqual(self.cycle()[0], 0)
        self.opener.not_modified, first = True, len(self.opener.requests)
        self.assertIn("DEPLOYABLE", self.cycle()[1])
        self.assertEqual(self.opener.requests[first].get_header("If-none-match"), '"v1"')
        self.refused("nothing deployable", now=NOW + dt.timedelta(hours=24))

    def test_fail_closed_on_api_network_git_and_config_errors(self):
        for value, reason in ((403, "answered 403"), (429, "answered 429"), (500, "answered 500"),
                              (b"{not json", "invalid JSON"), ({"a": 1}, "not a list"),
                              (urllib.error.URLError("down"), "unreachable")):
            with self.subTest(reason=reason), mock.patch.dict(self.routes, {DEPLOYMENTS: value}):
                self.refused(reason, code=1)
        self.refused("cannot fetch main", code=1, GIT_REMOTE=self.repo.root + "/missing")
        self.refused("nobody can approve", CD_APPROVERS="")  # no list: nobody can approve

    def test_token_file_must_be_private_and_remote_without_credentials(self):
        self.token.chmod(0o640)
        self.refused("must be a regular file of root, mode 0600", code=1)
        self.token.chmod(0o600)
        self.token.write_text(f"GITHUB_TOKEN={TOKEN}\n")
        self.refused("no valid CD_GITHUB_TOKEN", code=1)
        for bad in ("short", f"{TOKEN} x", f"{TOKEN}:x"):
            self.token.write_text(f"CD_GITHUB_TOKEN={bad}\n")
            self.refused("no valid CD_GITHUB_TOKEN", code=1)
        self.token.write_text(f"CD_GITHUB_TOKEN={TOKEN}\n")
        self.refused("must be a regular file of root, mode go-w", code=1, mode=0o664)  # group-writable cd.conf
        link = self.token.with_name("link")
        link.symlink_to(self.token)
        self.refused("not deployable: OSError", code=1, TOKEN_FILE=str(link))  # O_NOFOLLOW
        self.assertEqual(self.opener.requests, [])
        with mock.patch.object(agent, "REMOTE_RE", REMOTE_RE):
            self.refused("GIT_REMOTE must be", code=1, GIT_REMOTE=f"https://x:{TOKEN}@github.com/a/b")
        for url in ("http://github.com/a/b", "ssh://github.com/a/b", "file:///srv/repo", "https://u@github.com/a/b"):
            self.assertIsNone(REMOTE_RE.fullmatch(url))
        self.assertTrue(REMOTE_RE.fullmatch(agent.REMOTE))
        with self.assertRaises(agent.Refused):
            agent.HttpsOnly().redirect_request(None, None, 302, "", {}, "http://blob.example/x")

    def test_images_rerun_after_the_preparation_is_refused(self):
        # A re-run of the same images run (same id, still green) with a new artifact and a forged record that
        # carries the new fingerprint: the digests are not the approved ones (ADR-048 §5).
        lines = env_lines(self.sha, BACKEND_IMAGE=f"{rr.REGISTRY}/backend@sha256:{'b' * 64}")
        self.routes["actions/artifacts/5/zip"] = zipped("\n".join(lines))
        self.record["payload"]["fingerprint"] = rr.fingerprint(lines)
        self.artifact["created_at"] = t(1.5)
        self.refused("created after prepare")
        for change, reason in (({"workflow_run": {"id": 43, "head_sha": self.sha}}, "not of the latest attempt of that run"),
                               ({"workflow_run": {"id": 42, "head_sha": self.repo.docs}}, "not of the latest attempt of that run"),
                               ({"created_at": None}, "artifact created_at is not")):
            with self.subTest(change=change), mock.patch.dict(self.artifact, {"created_at": t(3), **change}):
                self.refused(reason)
        # Re-run before prepare: the artifact of attempt 1 (before the latest attempt started) is not the prepared one.
        self.images_runs["workflow_runs"][0].update(run_attempt=2, run_started_at=t(4))
        self.artifact["created_at"] = t(5)
        self.refused("not of the latest attempt")
        self.artifact["created_at"] = t(3)
        self.assertIn("DEPLOYABLE", self.cycle()[1])
        self.images_runs["workflow_runs"][0].update(run_attempt=2, run_started_at=t(1.5))
        self.refused("images run re-run after the preparation")
        self.images_runs["workflow_runs"][0].update(run_attempt=1, run_started_at=t(4))
        self.artifact["expired"] = True
        self.refused("not exactly one live release-env artifact")

    def test_incomplete_job_list(self):
        self.jobs["total_count"] = 3  # another page exists: a duplicate could hide there
        self.refused("incomplete list")

    def test_no_old_verdict_survives_an_unreadable_or_missing_config(self):
        for breaks in (lambda: self.conf.chmod(0o666), self.conf.unlink):
            self.assertIn("DEPLOYABLE", self.cycle()[1])
            breaks()
            self.refused("not deployable", code=1, mode=None)

    # --- F1-20e2: execution, stop mark, observation, rollback, notices (ADR-048 §8, §9, §10) ---

    def executed(self, **settings):
        code, text = self.cycle(**settings)
        self.assertIn("DEPLOYABLE", text)
        return code, text

    def test_executes_once_watcher_first_then_deploy_and_observation(self):
        code, text = self.executed()
        self.assertEqual(code, 0, text)
        self.assertEqual(self.units(), ["crm-cd-watch", "crm-cd-deploy"])
        watch, deploy = (r[1] for r in self.calls("systemd-run"))
        self.assertIn(f"--property=RuntimeMaxSec={agent.WATCH_MAX}", watch)  # bounded even if the agent dies
        self.assertEqual(watch[-1], agent.WATCH)
        release = self.state / f"release-{self.sha}.env"
        # oneshot: a signal is a failure, not a clean exit (#1175); bounded; nothing else reaches deploy.sh
        self.assertEqual(deploy[-6:], [*ONESHOT, agent.DEPLOY, str(release)])
        self.assertIn("--property=TimeoutStopSec=30", watch)  # systemctl stop of the watcher ends inside its 60 s
        self.assertNotIn("--property=Type=oneshot", watch)  # it would block systemd-run until the watcher ends
        self.assertEqual(sorted(release.read_text().splitlines()), sorted(env_lines(self.sha)))
        self.assertEqual((os.stat(release).st_mode & 0o777, self.repo.git("rev-parse", "HEAD")), (0o600, self.sha))
        self.assertEqual(len(self.calls("observe")), 4)  # WINDOW 120 s, a probe every 30 s
        self.assertEqual(self.calls("systemctl")[-1][1], ["stop", "crm-cd-watch.service"])
        self.assertEqual([n["event"] for n in self.notices()], ["inicio", "despliegue-ok"])
        self.assertEqual((self.mark(), (self.state / "consumed").read_text(), (self.state / "executing").exists()),
                         (None, "7", False))
        for never in ("--allow-revision-mismatch", "--resume", "cd-halted"):
            self.assertNotIn(never, json.dumps(self.calls()))
        source = PATH.read_text()  # deploy.sh only ever gets the verified release or --rollback; the mark is never removed
        self.assertEqual(set(re.findall(r'wait_unit\("crm-cd-\w+", \w+_MAX, DEPLOY, (str\(release\)|[^)]+)\)', source)),
                         {"str(release)", '"--rollback"'})
        self.assertNotIn("allow-revision-mismatch", source)
        self.assertEqual(re.findall(r".*cd-halted.*(?:unlink|remove|rename|replace).*", source), [])
        # One approval, one deploy: the same run again (back on base, mark removed by the owner) is refused.
        self.fresh()
        (self.state / "consumed").write_text("7")
        self.assertIn("release run 7 was already executed", self.refused("nothing deployable", fresh=False))
        self.assertEqual(self.calls("systemd-run"), [])

    def test_the_most_recent_approval_wins(self):
        later = {**self.record, "id": 901, "payload": {**self.record["payload"], "run_id": "8"}}
        jobs8 = {"total_count": 2, "jobs": [job("release prepare", 8, started=2), job("release approve", 8, started=0.5)]}
        self.routes.update({"actions/runs/8": {**self.run, "id": 8}, "actions/runs/8/attempts/1/jobs?per_page=100": jobs8,
                            "actions/runs/8/approvals?per_page=100": self.approvals})
        for order in ([self.record, later], [later, self.record]):
            with self.subTest(order=[r["id"] for r in order]):
                self.routes[DEPLOYMENTS] = order
                self.assertIn("DEPLOYABLE record 901", self.executed()[1])
        self.approvals[:] = [approval("owner")] * 100
        self.refused("may continue on another page")

    def test_notices_carry_only_fixed_fields_and_the_url_only_on_stdin(self):
        self.script("curl-rc", 6, 6)  # the fake curl writes the URL to stderr: it must not reach the log
        self.executed()
        curls = self.calls("curl")
        self.assertEqual([r[2] for r in curls[:2]], [f'url = "{NOTIFY}"\n', f'url = "{NOTIFY}2"\n'])
        for _, argv, _ in curls:
            self.assertNotIn(NOTIFY, " ".join(argv))
            self.assertIn("--max-time", argv)
            self.assertFalse({"-v", "--verbose", "-L", "--trace"} & set(argv))
        for notice in self.notices():
            self.assertEqual(set(notice), {"event", "sha", "class", "step", "duration_s", "priority", "run"})
            self.assertEqual((notice["sha"], notice["class"], notice["run"]),
                             (self.sha[:12], "A1", f"https://github.com/{REPO}/actions/runs/7"))
        self.assertNotIn(TOKEN, json.dumps(self.calls()))
        for bad in (f"http://push.example.invalid/x\n", f'{NOTIFY}"\n', "", "\n".join([NOTIFY] * 5)):
            with self.subTest(bad=bad):
                self.notify.write_text(bad)
                self.assertEqual(self.cycle()[0], 1)
                self.assertEqual((self.units(), self.mark(), (self.state / "consumed").exists()), ([], None, False))
        self.notify.write_text(NOTIFY)
        self.notify.chmod(0o644)
        self.assertIn("no push channel", self.cycle()[1])
        self.assertIn("mode 0600", self.cycle()[1])

    def test_rechecked_right_before_executing(self):
        ci = f"actions/runs?head_sha={self.sha}&event=push&per_page=100"
        hooks = pathlib.Path(self.repo.root, ".git/hooks")
        cases = [("halt", "cd-halted exists"), ("ci", "CI not green in the range (§7): backend"),
                 ("expiry", "approval expired or production"), ("hooks", "without group/other write"),
                 ("revert", "reverts one of the range"), ("base", "production no longer at the base")]  # both stay: last
        moved = lambda base, sha: (self.d / "etc/release.env").write_text(f"REVISION={self.repo.docs}\n")
        for case, reason in cases:
            with self.subTest(case=case):
                self.fresh()
                if case == "halt":
                    (self.d / "deploy/cd-halted").write_text("motivo del propietario")
                self.routes[ci] = self.ci(self.sha, "failure" if case == "ci" else "success")
                self.jobs["jobs"][1]["started_at"] = t(24 - 1 / 3600) if case == "expiry" else t(1)  # valid 1 s more
                hooks.chmod(0o777 if case == "hooks" else 0o755)
                if case == "revert":
                    self.repo.git("commit", "-q", "--allow-empty", "-m", f"Revert\n\nThis reverts commit {self.sha[:10]}.")
                with mock.patch.object(agent.Agent, "range_checks", side_effect=moved) if case == "base" else \
                        contextlib.nullcontext():  # someone deploys while the range is checked
                    text = self.cycle(fresh=False)[1]
                self.assertIn(reason, text)
                self.assertEqual(self.units(), [])
                self.assertFalse((self.state / "consumed").exists())
                if case == "halt":
                    self.assertEqual(self.mark(), "motivo del propietario")  # never touched

    def test_ci_of_the_range_latest_run_per_workflow_decides(self):
        self.executed()
        rel_agent = agent.Agent({**self.settings}, agent.GitHub(TOKEN, self.opener), NOW)
        commits = self.repo.git("rev-list", f"{self.base}..{self.repo.docs}").split()  # newest first
        def route(c, conclusion="success", **run):
            self.routes[f"actions/runs?head_sha={c}&event=push&per_page=100"] = self.ci(c, conclusion, **run)
        for c in commits:
            route(c, "failure" if c == commits[-1] else "success")  # an older red run, green again later: passes
        rel_agent.range_checks(self.base, self.repo.docs)
        for conclusion, change, reason in (("failure", {}, "backend"), ("success", {"status": "in_progress"}, "images"),
                                           ("success", {"event": "pull_request"}, "another commit or event")):
            with self.subTest(reason=reason):
                route(commits[0], conclusion, **change)
                with self.assertRaisesRegex(agent.Refused, reason):
                    rel_agent.range_checks(self.base, self.repo.docs)
        route(commits[0])
        self.routes[f"actions/runs?head_sha={commits[0]}&event=push&per_page=100"]["total_count"] = 3
        with self.assertRaisesRegex(agent.Refused, "incomplete list"):
            rel_agent.range_checks(self.base, self.repo.docs)
        for c in commits:
            self.routes[f"actions/runs?head_sha={c}&event=push&per_page=100"] = {"total_count": 0, "workflow_runs": []}
        with self.assertRaisesRegex(agent.Refused, "no runs"):
            rel_agent.range_checks(self.base, self.repo.docs)
        with self.assertRaisesRegex(agent.Refused, "unreadable or longer"):
            rel_agent.range_checks(self.base, self.base)

    def test_deploy_or_watcher_failure_stops_the_line_without_observing(self):
        for unit, value, units in (("crm-cd-deploy", 1, ["crm-cd-watch", "crm-cd-deploy"]),
                                   ("crm-cd-deploy", "0 silent", ["crm-cd-watch", "crm-cd-deploy"]),
                                   ("crm-cd-watch", 1, ["crm-cd-watch"])):
            with self.subTest(unit=unit, value=value):
                self.fresh()
                self.script(unit, value)
                self.cycle(fresh=False)
                self.assertEqual(self.units(), units)  # never a rollback after a failed deploy.sh: it did its own
                self.assertEqual(self.calls("observe"), [])
                self.assertIn("cd_agent: ", self.mark())
                self.assertEqual(self.notices()[-1]["event"], "fallo")
                self.assertEqual(self.notices()[-1]["priority"], "high")
                self.assertEqual((self.state / "consumed").read_text(), "7")

    def observed(self, *probes, rollback_rc=0):
        self.fresh()
        self.script("observe", *probes)
        self.script("crm-cd-rollback", rollback_rc)
        self.out = self.cycle(fresh=False)[1]
        return self.units()

    def test_observation_breach_rolls_back_once_only_when_safe(self):
        for probes, reason in ((("0 reinicios 0", "0 reinicios 1"), "a CRM container restarted"),
                               (("0 reinicios x",), "count is unreadable"),
                               (("1 reinicios 0",) * 3, "not healthy in 3 probes"),
                               (("0 HALT",), "the stop mark appeared")):
            with self.subTest(reason=reason):
                self.assertEqual(self.observed(*probes), ["crm-cd-watch", "crm-cd-deploy", "crm-cd-rollback"])
                self.assertIn(reason, self.out)
                self.assertEqual(self.calls("systemd-run")[-1][1][-6:], [*ONESHOT, agent.DEPLOY, "--rollback"])
                self.assertEqual(self.repo.git("rev-parse", "HEAD"), self.base)  # the procedure of the README
                self.assertEqual((self.d / "etc/release.env").read_text(), f"REVISION={self.base}\n")
                self.assertIsNotNone(self.mark())
                self.assertEqual(self.notices()[-1], {**self.notices()[-1], "event": "vuelta-atras", "priority": "high"})
        self.observed("1 reinicios 0", "1 reinicios 0", "0 reinicios 0", "1 reinicios 0")  # never 3 in a row
        self.assertEqual((self.units(), self.mark()), (["crm-cd-watch", "crm-cd-deploy"], None))
        self.observed("0 reinicios 0", "0 reinicios 1", rollback_rc=2)
        self.assertEqual((self.notices()[-1]["event"], self.units()[-1]), ("fallo", "crm-cd-rollback"))
        self.assertIn("observation: a CRM container restarted", self.mark())  # written before the rollback
        # Exit 0 with production not back on the base (e.g. a signal the unit counted as clean): a failure.
        self.observed("0 reinicios 0", "0 reinicios 1", rollback_rc="0 silent")
        self.assertEqual((self.notices()[-1]["event"], self.units()[-1]), ("fallo", "crm-cd-rollback"))
        self.assertIn("rollback FAILED", self.out)
        self.assertIn("observation: a CRM container restarted", self.mark())
        # Production back on the base but deploy.sh --rollback failed (e.g. TERM in its gate): not "rollback OK".
        self.observed("0 reinicios 0", "0 reinicios 1", rollback_rc="143 swapped")
        self.assertEqual((self.d / "etc/release.env").read_text(), f"REVISION={self.base}\n")
        self.assertEqual((self.notices()[-1]["event"], self.units()[-1]), ("fallo", "crm-cd-rollback"))
        self.assertIn("rollback FAILED", self.out)
        self.assertIn("observation: a CRM container restarted", self.mark())
        # Someone deployed in between (release.env.previous is not the base): mark and notice, no rollback.
        self.assertEqual(self.observed("0 TAMPER", "0 reinicios 1"), ["crm-cd-watch", "crm-cd-deploy"])
        self.assertIn("no automatic rollback: release.env.previous is not the base", self.mark())
        self.assertEqual(self.notices()[-1]["event"], "parada")
        rel = {"class": "C", "sha": self.sha, "base": self.base}
        a = agent.Agent(self.settings, None, NOW)
        self.assertEqual(a.unsafe(rel, self.tick()), "class C")
        self.assertEqual(a.unsafe({**rel, "class": "B"}, self.tick() - agent.WINDOW - 5), "outside the observation window")

    def test_a_run_cut_or_failing_midway_stops_the_line_and_never_redeploys(self):
        for error in (RuntimeError, KeyboardInterrupt):  # SIGINT is not an Exception
            with self.subTest(error=error), mock.patch.object(agent.Agent, "deploy", side_effect=error("boom")):
                if error is KeyboardInterrupt:
                    self.assertRaises(KeyboardInterrupt, self.cycle)
                else:
                    self.assertEqual(self.executed()[0], 1)
                self.assertIn(f"error of the agent in the middle of the run ({error.__name__})", self.mark())
                self.assertEqual(((self.state / "consumed").read_text(), (self.state / "executing").exists()), ("7", False))
        self.fresh()
        (self.state / "executing").write_text("7")  # a power cut: the unit's ExecStopPost did not run
        before = len(self.opener.requests)
        self.refused("the previous run was cut in the middle", code=1, fresh=False)
        self.assertIn("cut in the middle", self.mark())
        self.assertFalse((self.state / "executing").exists())
        self.assertEqual(len(self.opener.requests), before)
        # The unit's ExecStopPost (TERM, OOM, timeout): marks only a run cut while executing; never overwrites.
        unit = (PATH.parent / "crm-cd-agent.service").read_text()
        line = next(x for x in unit.splitlines() if x.startswith("ExecStopPost=/bin/sh -c '"))
        command = line.split("-c '", 1)[1][:-1].replace("$$", "$").replace("%%", "%")
        command = command.replace("/var/lib/crm-cd", str(self.state)).replace("/var/lib/crm-deploy", str(self.d / "deploy"))
        for result, executing, marked in (("signal", True, True), ("timeout", True, True), ("success", True, False),
                                          ("exit-code", False, False)):
            with self.subTest(result=result, executing=executing):
                self.fresh()
                if executing:
                    (self.state / "executing").write_text("7")
                REAL_RUN(["sh", "-c", command], env={"SERVICE_RESULT": result, "PATH": os.environ["PATH"]}, check=True)
                self.assertEqual(self.mark() is not None, marked)
                if marked:
                    self.assertRegex(self.mark(), rf"^\d{{4}}-\d\d-\d\dT\d\d:\d\d:\d\dZ crm-cd-agent: cortado a mitad \({result}\)\n$")
        (self.d / "deploy/cd-halted").write_text("motivo del propietario")
        REAL_RUN(["sh", "-c", command], env={"SERVICE_RESULT": "signal", "PATH": os.environ["PATH"]}, check=True)
        self.assertEqual(self.mark(), "motivo del propietario")
        self.assertIn("TimeoutStartSec=3h", unit)
        self.assertIn("Type=oneshot", unit)
        self.assertIn("ExecStart=/usr/bin/python3 -I -u ", unit)  # unbuffered: the journal sees each line live
        self.assertIn("OnUnitInactiveSec=2min", (PATH.parent / "crm-cd-agent.timer").read_text())

    def test_a_second_run_while_one_is_in_progress_does_nothing(self):
        (self.state / "deployable.json").write_text("{}")
        fd = os.open(self.state / "agent.lock", os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        agent.fcntl.flock(fd, agent.fcntl.LOCK_EX)
        code, text = self.cycle(fresh=False)
        self.assertEqual((code, (self.state / "deployable.json").read_text()), (0, "{}"))
        self.assertIn("another run of the agent is in progress", text)
        self.assertEqual((self.opener.requests, self.argv), ([], []))
        agent.fcntl.flock(fd, agent.fcntl.LOCK_UN)
        self.state.chmod(0o777)  # it holds the ledger and the attested cache
        self.refused("must be root's, not a link, without group/other write", code=1)

    def test_red_preflight_notifies_once_per_condition_and_waits_10_min(self):
        red = [sys.executable, "-c", "print('BLOQUEA ventana: fuera de la ventana'); exit(1)"]
        with mock.patch.object(agent, "PREFLIGHT", red):
            self.refused("cd-preflight.sh is not green")
            self.assertEqual([(n["event"], n["step"]) for n in self.notices()], [("bloqueado", "ventana")])
            self.refused("red less than 10 min ago", fresh=False, now=NOW + dt.timedelta(minutes=9))
            self.refused("cd-preflight.sh is not green", fresh=False, now=NOW + dt.timedelta(minutes=11))
        self.assertEqual(len(self.notices()), 1)  # the same release and condition: one notice
        self.assertEqual(self.units(), [])

    # --- F1-20e3 (#1241): time budget, units confirmed gone, paging of the records ---

    def test_the_worst_run_fits_in_the_agent_unit_with_its_margin(self):
        unit = (PATH.parent / "crm-cd-agent.service").read_text()
        self.assertEqual(re.findall(r"^TimeoutStartSec=(.*)$", unit, re.M), ["3h"])
        self.assertEqual(agent.AGENT_MAX, 3 * 3600)
        # checkouts, systemctl, notices, deploy + rollback caps, 3 x (stop + slack), observation + last probe + pause
        self.assertEqual(agent.EXECUTION_MAX, 600 + 240 + 480 + 2700 + 2700 + 3 * 150 + 1800 + 120 + 30)
        self.assertEqual((agent.EXECUTION_MAX, agent.MARGIN), (9120, 600))
        self.assertGreaterEqual(agent.AGENT_MAX - agent.EXECUTION_MAX - agent.MARGIN, 15 * 60)  # for the checks
        self.assertIn("2 h 32 min", PATH.read_text())  # the comment says the real figure
        code, text = self.executed()
        self.assertEqual(code, 0, text)
        self.assertIn(("systemd-run", 2700 + 90 + 60), self.timeouts)  # systemd-run --wait itself is bounded
        first = next(i for i, (name, _) in enumerate(self.timeouts) if name == "systemd-run")
        self.assertNotIn(None, [t for _, t in self.timeouts[first - 3:]])  # from the checkout on, all bounded
        for slow, ran in ((agent.AGENT_MAX - agent.EXECUTION_MAX - agent.MARGIN + 1, False), (900, True)):
            with self.subTest(slow=slow), mock.patch.object(agent.Agent, "range_checks", lambda *_: self.sleep(slow)):
                self.fresh()
                code, text = self.cycle(fresh=False)
                self.assertEqual(("min left in this run" in text, self.units() != []), (not ran, ran), text)
                self.assertEqual((self.state / "consumed").exists(), ran)  # refused before anything is consumed

    def test_a_failed_wait_stops_the_unit_and_confirms_it_gone_before_marking(self):
        for state, gone in (("inactive", True), ("active", False), ("deactivating", False)):
            with self.subTest(state=state):
                self.fresh()
                self.script("crm-cd-deploy", 255)  # systemd-run --wait cut by its timeout
                self.script("is-active", state)
                self.cycle(fresh=False)
                rows = [r[1][:2] if r[0] == "systemctl" else r[0] for r in self.calls()]
                after = rows[rows.index("systemd-run") + 2:]  # the watcher, then deploy.sh
                self.assertEqual(after[:2], [["stop", "crm-cd-deploy.service"], ["is-active", "crm-cd-deploy.service"]])
                self.assertEqual(["stop", "crm-cd-watch.service"] in after, gone)  # still running: keeps its watcher
                self.assertEqual(after[-2:], ["curl", "curl"])  # the notice only after the unit is stopped
                self.assertEqual(("still running" in self.mark(), self.notices()[-1]["event"]), (not gone, "fallo"))
                self.assertEqual(self.units(), ["crm-cd-watch", "crm-cd-deploy"])
        with mock.patch.multiple(agent, STOP_MAX=0, WAIT_SLACK=1):  # a real timeout of systemd-run --wait
            self.fresh()
            self.script("crm-cd-deploy", "0 hang")
            a = agent.Agent(self.settings, None, NOW)
            self.assertEqual(a.wait_unit("crm-cd-deploy", 0, "x"), (255, True))
            self.assertEqual([r[1] for r in self.calls("systemctl")],
                             [["stop", "crm-cd-deploy.service"], ["is-active", "crm-cd-deploy.service"]])

    def test_no_rollback_while_the_deploy_unit_runs_and_a_stuck_rollback_is_a_failure(self):
        self.script("is-active", "active")
        self.assertEqual(self.observed("0 reinicios 0", "0 reinicios 1"), ["crm-cd-watch", "crm-cd-deploy"])
        self.assertIn("no automatic rollback: crm-cd-deploy still running", self.mark())
        self.assertEqual(self.notices()[-1]["event"], "parada")
        self.fresh()
        self.script("is-active", "inactive", "active")  # the deploy unit gone; the rollback unit not
        self.script("crm-cd-rollback", 255)
        self.script("observe", "0 reinicios 0", "0 reinicios 1")
        text = self.cycle(fresh=False)[1]
        self.assertEqual([r[1] for r in self.calls("systemctl")][-2:],
                         [["stop", "crm-cd-rollback.service"], ["is-active", "crm-cd-rollback.service"]])
        self.assertIn("rollback FAILED; crm-cd-rollback still running", text)
        self.assertEqual(self.notices()[-1]["event"], "fallo")

    def forged(self, n, hours_ago=1):
        return [{**self.record, "id": 1000 + i, "created_at": t(hours_ago),
                 "payload": {**self.record["payload"], "run_id": "99"}} for i in range(n)]

    def pages(self):
        return [r.full_url.rsplit("&page=", 1)[1] for r in self.opener.requests if "/deployments?" in r.full_url]

    def test_records_are_paged_to_24_h_and_a_flood_fails_closed(self):
        page2 = DEPLOYMENTS[:-1] + "2"
        self.routes.update({DEPLOYMENTS: self.forged(100), page2: [self.record]})
        self.assertIn("DEPLOYABLE record 900", self.cycle()[1])  # 100 newer forged records no longer hide it
        self.assertEqual(self.pages(), ["1", "2"])
        self.assertFalse([r for r in self.opener.requests if "evil" in r.full_url])  # the Link header is never followed
        self.opener.not_modified, self.opener.requests[:] = True, []  # 304 on page 1: the cached full list
        self.assertIn("DEPLOYABLE record 900", self.cycle()[1])
        self.assertEqual(self.pages(), ["1"])
        self.opener.not_modified, self.opener.requests[:] = False, []
        self.routes[DEPLOYMENTS] = self.forged(99) + self.forged(1, hours_ago=25)  # past the horizon: no page 2
        self.refused("nothing deployable")
        self.assertEqual(self.pages(), ["1"])
        self.opener.requests[:] = []
        for n in range(1, 6):
            self.routes[DEPLOYMENTS[:-1] + str(n)] = self.forged(100)
        self.routes[DEPLOYMENTS[:-1] + "6"] = [self.record]
        self.refused("more than 500 records in 24 h", code=1)
        self.assertEqual(self.pages(), ["1", "2", "3", "4", "5"])
        self.routes[page2] = {"message": "x"}
        self.refused("deployments: not a list", code=1)

    def test_a_deep_or_large_payload_is_refused_without_breaking_the_pass(self):
        for value in (b"[" * 100000 + b"]" * 100000, b'[{"payload": ' + b"[" * 5000 + b"]" * 5000 + b"}]"):
            with self.subTest(size=len(value)), mock.patch.dict(self.routes, {DEPLOYMENTS: value}):
                code, text = self.cycle()  # by Python version: refused whole (RecursionError) or record by record
                self.assertIn((code, text.splitlines()[-1]), {(1, "not deployable: GitHub answered invalid JSON for "
                                                                f"/repos/{REPO}/deployments"),
                                                              (1, "not deployable: deployments: nested too deep"),
                                                              (0, "nothing deployable")})
        good, deep = self.record["payload"], {}
        for _ in range(50):
            deep = {"a": deep}
        for bad in ({**good, "approved_by": [["owner"]]}, {**good, "extra": deep}, {**good, "pad": "x" * 4096}):
            with self.subTest(keys=sorted(bad)):
                self.routes[DEPLOYMENTS] = [{**self.record, "id": 901, "payload": bad}, self.record]
                text = self.cycle()[1]
                self.assertIn("record 901: not deployable: payload: not a flat object of at most 4096 bytes", text)
                self.assertIn("DEPLOYABLE record 900", text)

if __name__ == "__main__":
    unittest.main()
