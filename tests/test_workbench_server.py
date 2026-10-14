"""The workbench bridge: an allow-list, not a shell.

The browser must never be able to put an arbitrary token on a command line, and
a reviewer must never be able to hand-write a value the pipeline itself would
reject. Both are checked before anything is executed.
"""

from __future__ import annotations

import json
import sys
from subprocess import CompletedProcess

import pytest

import model_schema as ms
import workbench_server as server


def _completed(command, *, report=None, returncode=0, stdout=""):
    if report is not None:
        stdout = stdout + "\n" + json.dumps(report)
    return CompletedProcess(command, returncode, stdout=stdout, stderr="")


# ---------------------------------------------------------------------------
# The allow-list.
# ---------------------------------------------------------------------------

def test_an_unknown_action_is_refused():
    with pytest.raises(ValueError, match="Action is not allowed"):
        server.build_command("rm -rf /", query="x")


def test_an_action_needing_a_model_refuses_an_empty_one():
    for action in ("approve", "research", "refine", "flag-gap", "clear-gap",
                   "set-field"):
        with pytest.raises(ValueError, match="model is required"):
            server.build_command(action, approver="R", field="inputs")


def test_validate_is_graph_wide_and_needs_no_model():
    assert server.build_command("validate") == [
        sys.executable, "model_graph.py", "validate"
    ]


def test_a_field_outside_the_schema_never_reaches_a_command_line():
    """Including a field the OLD schema had - a stale UI must fail loudly
    rather than pass a token nothing validates."""
    for bad in ("model_family", "supports_early_exercise", "; rm -rf /"):
        with pytest.raises(ValueError, match="Field is not allowed"):
            server.build_command("refine", query="Heston model", field=bad)


@pytest.mark.parametrize("field", ms.CORE_FIELDS)
def test_every_schema_field_is_accepted(field):
    command = server.build_command("refine", query="Heston model", field=field)
    assert field in command


def test_approval_requires_a_named_approver():
    with pytest.raises(ValueError, match="approver must be named"):
        server.build_command("approve", query="Heston model")


def test_the_research_action_asks_for_machine_readable_progress():
    """The UI renders the fan-out from these, rather than scraping stdout."""
    assert "--progress-json" in server.build_command("research", query="Heston model")


# ---------------------------------------------------------------------------
# Reviewer edits go through the same gate the pipeline does.
# ---------------------------------------------------------------------------

def test_a_hand_written_value_that_fails_its_shape_is_refused():
    with pytest.raises(ValueError, match="does not fit"):
        server.build_command("set-field", query="Heston model", field="inputs",
                             approver="A Reviewer",
                             value=json.dumps("a sentence, not a list"))


def test_a_well_formed_hand_written_value_is_accepted_and_attributed():
    command = server.build_command(
        "set-field", query="Heston model", field="inputs", approver="A Reviewer",
        value=json.dumps([{"local_name": "SpotPrice", "label": "spot price"}]))
    assert "--entered-by" in command and "A Reviewer" in command


def test_a_hand_written_edit_requires_a_named_reviewer():
    with pytest.raises(ValueError, match="reviewer must be named"):
        server.build_command("set-field", query="Heston model", field="inputs",
                             value=json.dumps([{"local_name": "A", "label": "a"}]))


def test_a_source_without_a_url_cannot_be_hand_entered():
    """The same rule the pipeline enforces: a citation nobody can open is
    indistinguishable from one that does not exist."""
    with pytest.raises(ValueError, match="does not fit"):
        server.build_command("set-field", query="Heston model", field="sources",
                             approver="A Reviewer",
                             value=json.dumps([{"title": "A Paper"}]))


# ---------------------------------------------------------------------------
# Execution.
# ---------------------------------------------------------------------------

def test_a_mutating_action_refreshes_what_the_browser_renders(monkeypatch):
    """Otherwise the reviewer is looking at the state before their own edit."""
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return _completed(command, report={"ok": True})

    monkeypatch.setattr(server.subprocess, "run", run)
    status, payload = server.run_action("approve", query="Heston model",
                                        approver="A Reviewer")
    assert status == 200 and payload["exported"]
    assert calls[-1][1:] == ["model_graph.py", "export"]


def test_a_read_only_action_does_not_rewrite_the_view(monkeypatch):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return _completed(command, stdout="ok")

    monkeypatch.setattr(server.subprocess, "run", run)
    status, payload = server.run_action("validate")
    assert status == 200 and not payload["exported"]
    assert len(calls) == 1


def test_a_failing_action_is_reported_as_failed_not_swallowed(monkeypatch):
    monkeypatch.setattr(server.subprocess, "run",
                        lambda command, **kwargs: _completed(command, returncode=1,
                                                             stdout="nope"))
    status, payload = server.run_action("validate")
    assert status == 422 and not payload["ok"]


def test_the_subprocess_environment_forces_utf8_and_caps_concurrency(monkeypatch):
    seen = {}

    def run(command, **kwargs):
        seen.update(kwargs.get("env") or {})
        return _completed(command, report={"ok": True})

    monkeypatch.setattr(server.subprocess, "run", run)
    server.run_action("export")
    assert seen["PYTHONUTF8"] == "1"
    # A browser-triggered run must not saturate the machine.
    assert int(seen["QM_FIELD_CONCURRENCY"]) <= 2


# ---------------------------------------------------------------------------
# Concurrency and progress.
# ---------------------------------------------------------------------------

def test_the_server_refuses_to_share_a_port():
    """On Windows SO_REUSEADDR lets a second process bind a port the first is
    listening on; both accept, and a browser silently reaches older code."""
    assert server.WorkbenchServer.allow_reuse_address is False


def test_only_one_action_runs_at_a_time():
    assert server._ACTION_LOCK.acquire(blocking=False)
    try:
        assert not server._ACTION_LOCK.acquire(blocking=False)
    finally:
        server._ACTION_LOCK.release()


def test_progress_lines_are_parsed_into_events_not_scraped_from_prose():
    event = {"field": "inputs", "kind": "field", "status": "complete"}
    line = server.PROGRESS_MARKER + json.dumps(event)
    assert line.startswith(server.PROGRESS_MARKER)
    assert json.loads(line[len(server.PROGRESS_MARKER):]) == event


def test_long_actions_are_backgrounded_and_short_ones_are_not():
    """A request that blocks for minutes is a workbench that freezes."""
    assert "research" in server.LONG_ACTIONS and "refine" in server.LONG_ACTIONS
    assert "approve" not in server.LONG_ACTIONS
    assert "export" not in server.LONG_ACTIONS


def test_the_two_gap_kinds_are_distinguishable_from_the_browser():
    """not_determined is a task; not_applicable is a finding. A UI that cannot
    say which it means can only ever record the wrong one."""
    task = server.build_command("flag-gap", query="Heston model", field="limitations")
    finding = server.build_command("flag-gap", query="Heston model",
                                   field="limitations", applicable=True)
    assert "--applicable" not in task
    assert "--applicable" in finding


# ---------------------------------------------------------------------------
# The commands the workbench builds must actually parse.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("action,kwargs", [
    ("export",    {}),
    ("validate",  {"query": "Heston model"}),
    ("approve",   {"query": "Heston model", "approver": "A Reviewer"}),
    ("flag-gap",  {"query": "Heston model", "field": "limitations"}),
    ("flag-gap",  {"query": "Heston model", "field": "limitations", "applicable": True}),
    ("clear-gap", {"query": "Heston model", "field": "limitations"}),
    ("set-field", {"query": "Heston model", "field": "inputs", "approver": "A Reviewer",
                   "value": json.dumps([{"local_name": "SpotPrice", "label": "spot price"}])}),
    ("research",  {"query": "Heston model"}),
    ("research",  {"query": "Heston model", "field": "limitations"}),
    ("refine",    {"query": "Heston model"}),
    ("refine",    {"query": "Heston model", "field": "limitations"}),
])
def test_every_built_command_is_accepted_by_the_cli_it_targets(action, kwargs):
    """Building a command and running it are two different things, and only the
    first was ever tested.

    `--progress-json` was declared on the TOP-LEVEL parser while the workbench
    passes it after the subcommand, so argparse rejected it: every research and
    refine started from the browser exited immediately with "unrecognized
    arguments", and the run reported failed with zero events.

    Note this parses with the real parser rather than shelling out with --help
    appended. --help fires mid-parse and exits 0 even when an argument is
    unrecognized, so a --help-based check passes on exactly the bug it is
    supposed to catch.
    """
    import model_graph
    import model_research

    command = server.build_command(action, **kwargs)
    parser = {"model_graph.py": model_graph,
              "model_research.py": model_research}[command[1]].build_parser()
    try:
        parser.parse_args(command[2:])
    except SystemExit as exit_code:
        raise AssertionError(
            f"{action}: the CLI rejected its own workbench command: "
            f"{' '.join(command[1:])}") from exit_code


# ---------------------------------------------------------------------------
# Deletion.
# ---------------------------------------------------------------------------

def test_deletion_needs_a_model_and_is_always_attributed(monkeypatch):
    """One click from the browser sends no name; the account running this
    local-only server is who clicked, and the deletion is recorded as theirs."""
    with pytest.raises(ValueError, match="model is required"):
        server.build_command("delete", approver="A Reviewer")
    monkeypatch.setattr(server.getpass, "getuser", lambda: "tafara")
    command = server.build_command("delete", query="Heston model")
    assert command[command.index("--deleted-by") + 1] == "tafara"
    command = server.build_command("delete", query="Heston model", approver="A Reviewer")
    assert command[command.index("--deleted-by") + 1] == "A Reviewer"


def test_a_server_older_than_its_code_says_so(monkeypatch):
    """The page is read from disk on every load; the server keeps the code it
    started with. A button the old allow-list refuses has to say why."""
    server.stale_modules()
    assert server.stale_modules() == []
    path = str(server.ROOT / "workbench_server.py")
    monkeypatch.setitem(server._LOADED_CODE, path, server._LOADED_CODE[path] - 60)
    assert server.stale_modules() == ["workbench_server.py"]


def test_a_newly_approved_recipe_makes_the_server_stale(monkeypatch):
    """The registry reads the recipes directory once, at start. A recipe
    approved since then is code the server does not have, and the next POST
    must say so exactly as it does for an edited module."""
    import pricing_recipes as pr
    monkeypatch.setattr(server, "_LOADED_RECIPES", None)
    assert server.stale_modules() == []
    pr.RECIPES_DIR.mkdir(parents=True, exist_ok=True)
    (pr.RECIPES_DIR / "digital_option.json").write_text("{}", encoding="utf-8")
    assert server.stale_modules() == ["pricing_recipes/digital_option.json"]
    (pr.RECIPES_DIR / "digital_option.json").unlink()
    assert server.stale_modules() == []


def test_automatic_lesson_drafting_can_be_turned_off(monkeypatch):
    monkeypatch.setenv("QM_LESSONS_AUTO", "0")
    assert server.start_auto_drafting() is None


def test_a_failing_drafting_tick_never_stops_the_timer(monkeypatch):
    import workflow_api

    class Locked:
        def auto_draft_lessons(self):
            raise RuntimeError("database is locked")
    monkeypatch.setattr(workflow_api, "service", lambda: Locked())
    assert server.auto_drafting_tick() == {}


def test_the_drafting_timer_waits_then_checks_on_its_interval(monkeypatch):
    import threading
    monkeypatch.delenv("QM_LESSONS_AUTO_INTERVAL_MINUTES", raising=False)
    slept, ticks, third = [], [], threading.Event()

    def sleep(seconds):
        slept.append(seconds)
        if len(slept) == 3:
            third.set()
            threading.Event().wait()  # park the daemon thread for good
    monkeypatch.setattr(server, "auto_drafting_tick", lambda: ticks.append(1) or {})
    assert server.start_auto_drafting(sleep=sleep) is not None
    assert third.wait(5)
    assert slept == [server.AUTO_FIRST_CHECK_SECONDS, 900, 900] and len(ticks) == 2


def test_deletion_maps_onto_the_archived_cli_delete():
    command = server.build_command("delete", query="Heston model",
                                   approver="A Reviewer", value="duplicate")
    assert command == [sys.executable, "model_graph.py", "delete", "Heston model",
                       "--deleted-by", "A Reviewer", "--reason", "duplicate"]


def test_a_deletion_reason_is_one_bounded_line():
    for bad in ("two\nlines", "x" * 501):
        with pytest.raises(ValueError, match="one line"):
            server.build_command("delete", query="Heston model",
                                 approver="A Reviewer", value=bad)


def test_a_deletion_refreshes_what_the_browser_renders(monkeypatch):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return _completed(command, report={"ok": True})

    monkeypatch.setattr(server.subprocess, "run", run)
    status, payload = server.run_action("delete", query="Heston model",
                                        approver="A Reviewer", value="")
    assert status == 200 and payload["exported"]
    assert calls[-1][-1] == "export"


def test_the_view_is_re_exported_when_the_graph_is_newer_than_it(monkeypatch, tmp_path):
    """A workbook upload writes a provisional card straight into the graph and
    the research CLI writes it from outside the server; neither goes through
    an action, so the export they should have triggered never ran and the
    cards tabs showed a five-card graph that held thirteen."""
    import os
    view = tmp_path / "quant_model_view.json"
    draft = tmp_path / "models_draft.ttl"
    approved = tmp_path / "models_approved.ttl"
    log = tmp_path / "research_log.jsonl"
    monkeypatch.setattr(server.mg, "VIEW_JSON_PATH", view)
    monkeypatch.setattr(server, "_EXPORT_SOURCES", (draft, approved, log))
    calls = []
    monkeypatch.setattr(server.subprocess, "run",
                        lambda command, **kwargs: (calls.append(command), _completed(command, stdout="ok"))[1])
    # No export yet: it runs.
    draft.write_text("graph", encoding="utf-8")
    assert server.ensure_view_export() and calls[-1][1:] == ["model_graph.py", "export"]
    # Now the export is newer than every source: nothing runs.
    view.write_text("{}", encoding="utf-8")
    os.utime(draft, (1, 1))
    assert not server.ensure_view_export() and len(calls) == 1
    # The graph changes by any route: the next request re-exports.
    draft.write_text("graph again", encoding="utf-8")
    os.utime(draft, None)
    os.utime(view, (1, 1))
    assert server.ensure_view_export() and len(calls) == 2


def test_a_stale_server_says_so_instead_of_serving_an_old_rendering(monkeypatch):
    """The POST guard refused every action once code changed, but previews and
    PDFs were still drawn by the old rendering code - equations printed as
    pseudo-code a day after the fix - with nothing on the page to say why."""
    import io
    from email.message import Message

    class Probe(server.WorkbenchHandler):
        def __init__(self, path):
            self.path, self.wfile, self.status, self.sent = path, io.BytesIO(), None, Message()
        def send_response(self, code, message=None): self.status = code
        def send_header(self, key, value): self.sent[key] = value
        def end_headers(self): pass

    monkeypatch.setattr(server, "stale_modules", lambda: ["analysis_report.py"])
    for path in ("/api/workflow/report/abc123/preview", "/api/workflow/report/abc123/pdf"):
        probe = Probe(path)
        probe.do_GET()
        assert probe.status == 409 and probe.sent["Content-Type"].startswith("text/html")
        body = probe.wfile.getvalue().decode()
        assert "Restart the workbench" in body and "analysis_report.py" in body


def test_a_stale_server_reads_an_upload_before_refusing_it(monkeypatch):
    """Refusing before the upload was read closed the socket under the
    browser: a 3 MB workbook came back as a bare 'Failed to fetch' (connection
    reset), never as the message saying to restart."""
    import io
    from email.message import Message

    class Probe(server.WorkbenchHandler):
        def __init__(self, body):
            self.path, self.rfile, self.wfile = "/api/workflow/submission", io.BytesIO(body), io.BytesIO()
            self.headers = {"Content-Length": str(len(body))}
            self.status, self.sent, self.close_connection = None, Message(), False
        def send_response(self, code, message=None): self.status = code
        def send_header(self, key, value): self.sent[key] = value
        def end_headers(self): pass

    monkeypatch.setattr(server, "stale_modules", lambda: ["workflow_service.py"])
    body = b'{"name": "big.xlsx", "content": "' + b"A" * 3_500_000 + b'"}'
    probe = Probe(body)
    probe.do_POST()
    assert probe.status == 409 and "Restart it" in probe.wfile.getvalue().decode()
    assert probe.rfile.tell() == len(body), "the whole body is read before the answer"
    # A body too large to be worth reading is not read; the connection closes after the answer.
    probe = Probe(b"x" * 10)
    probe.headers = {"Content-Length": str(200 * 1024 * 1024)}
    probe.do_POST()
    assert probe.status == 409 and probe.close_connection and probe.rfile.tell() == 0
