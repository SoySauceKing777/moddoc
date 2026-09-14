"""Regression checks for the local workbench action bridge."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from subprocess import CompletedProcess

import pytest

import workbench_server as server


def _completed(command, *, report=None, returncode=0, stdout=""):
    if report is not None:
        stdout = stdout + "\n" + json.dumps(report)
    return CompletedProcess(command, returncode, stdout=stdout, stderr="")


def test_successful_research_exports_the_updated_workbench(monkeypatch):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if command[1:] == ["quant_model_graph.py", "export"]:
            return _completed(command, stdout="Wrote quant_model_view.json")
        return _completed(command, report={
            "status": "complete",
            "resolved": [{"field": "applies_to"}],
            "unresolved": [],
        })

    monkeypatch.setattr(server.subprocess, "run", run)
    status, payload = server.execute_project_action("refine", "Fixture model")

    assert status == 200
    assert payload["ok"]
    assert payload["exported"]
    assert len(calls) == 2
    assert calls[1][1:] == ["quant_model_graph.py", "export"]


def test_research_action_supplies_full_field_and_verification_limits(monkeypatch):
    seen_env = None

    def run(command, **kwargs):
        nonlocal seen_env
        seen_env = kwargs["env"]
        return _completed(command, report={
            "status": "incomplete", "resolved": [], "unresolved": [],
        })

    monkeypatch.setattr(server.subprocess, "run", run)
    status, _payload = server.execute_project_action("refine", "Fixture model")

    assert status == 200
    assert seen_env["QM_REFINER_CONCURRENCY"] == "1"
    assert seen_env["QM_REFINER_FIELD_BUDGET_USD"] == "1.00"
    assert seen_env["QM_REFINER_VERIFY_BUDGET_USD"] == "1.00"
    assert seen_env["QM_REFINER_FIELD_MAX_TURNS"] == "10"
    assert seen_env["QM_REFINER_VERIFY_MAX_TURNS"] == "12"
    assert seen_env["QM_REFINER_TIMEOUT"] == "300"
    assert seen_env["PYTHONUTF8"] == "1"


def test_unsuccessful_research_does_not_export_or_claim_successful_update(monkeypatch):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return _completed(command, report={
            "status": "incomplete",
            "resolved": [],
            "unresolved": [{"field": "applies_to", "stage": "research",
                            "error": "refiner_specialist_timeout"}],
        })

    monkeypatch.setattr(server.subprocess, "run", run)
    status, payload = server.execute_project_action("refine", "Fixture model")

    assert status == 200
    assert payload["ok"]
    assert not payload["exported"]
    assert len(calls) == 1


def test_export_failure_is_reported_after_graph_update(monkeypatch):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if command[1:] == ["quant_model_graph.py", "export"]:
            return _completed(command, returncode=1, stdout="export failed")
        return _completed(command, report={
            "status": "complete",
            "resolved": [{"field": "applies_to"}],
        })

    monkeypatch.setattr(server.subprocess, "run", run)
    status, payload = server.execute_project_action("refine", "Fixture model")

    assert status == 500
    assert not payload["ok"]
    assert "export failed" in payload["error"].lower()


def test_action_bridge_rejects_unlisted_commands():
    try:
        server.execute_project_action("shell", "anything")
    except ValueError as exc:
        assert str(exc) == "Action is not allowed."
    else:
        raise AssertionError("unlisted command was accepted")


def test_a_legacy_console_cannot_break_a_report_that_carries_unicode(tmp_path):
    """The defect this guards was silent: research succeeded, the graph was
    written, and only the closing ``print`` of the JSON report raised
    UnicodeEncodeError on a CP-1252 console - so the bridge saw a non-zero exit,
    reported failure and skipped the export. Run the real CLI in a real process
    with stdio pinned to CP-1252 and a report carrying U+2248, which CP-1252
    cannot encode.
    """
    driver = tmp_path / "drive_cli.py"
    driver.write_text(
        "import sys\n"
        "import quant_model_refiner as refiner\n"
        "refiner.audit_graph = lambda **kwargs: {\n"
        "    'status': 'complete',\n"
        "    'findings': [{'reason': 'variance \u2248 0.04 under the fitted measure'}],\n"
        "}\n"
        "sys.argv = ['quant_model_refiner.py', 'audit']\n"
        "refiner.main()\n",
        encoding="utf-8",
    )
    environment = dict(os.environ)
    environment["PYTHONIOENCODING"] = "cp1252"
    environment.pop("PYTHONUTF8", None)
    environment["PYTHONPATH"] = str(server.ROOT)

    completed = subprocess.run(
        [sys.executable, str(driver)], cwd=server.ROOT, env=environment,
        capture_output=True, timeout=180,
    )

    assert completed.returncode == 0, completed.stderr.decode("utf-8", "replace")
    assert "≈" in completed.stdout.decode("utf-8", "replace")


def test_a_second_workbench_cannot_silently_steal_the_port():
    """Two servers were found bound to 8765 at once during this work. Windows
    honours SO_REUSEADDR as permission to bind a port another process already
    listens on, so the stdlib default silently split traffic between an old and
    a new server - a browser could reach either. The bind must be exclusive.
    """
    assert server.WorkbenchServer.allow_reuse_address is False

    first = server.WorkbenchServer((server.HOST, 0), server.WorkbenchHandler)
    try:
        port = first.server_address[1]
        with pytest.raises(OSError):
            server.WorkbenchServer((server.HOST, port), server.WorkbenchHandler)
    finally:
        first.server_close()


def test_a_stuck_field_cannot_starve_the_rest_of_its_model(monkeypatch):
    """The refiner sorts gaps deterministically and takes the first one, so
    ``--max-fields 1`` re-picks the SAME field every call. Observed live: the
    discrete hazard rate model's numerical_method was skipped on four
    consecutive runs while model_family ahead of it kept failing verification.
    The bridge must be able to name the field it wants.
    """
    seen = []

    def run(command, **kwargs):
        seen.append(command)
        return _completed(command, report={
            "status": "incomplete", "resolved": [], "unresolved": [],
        })

    monkeypatch.setattr(server.subprocess, "run", run)
    server.execute_project_action("refine", "Fixture model", field="numerical_method")

    assert seen[0][-2:] == ["--field", "numerical_method"]

    # Omitting it keeps the previous behaviour rather than passing an empty arg.
    seen.clear()
    server.execute_project_action("refine", "Fixture model")
    assert "--field" not in seen[0]


def test_the_bridge_refuses_a_field_it_does_not_recognise():
    """Every other argument crossing this boundary is allow-listed; a field
    name reaches a command line, so it is checked the same way.
    """
    with pytest.raises(ValueError):
        server.execute_project_action(
            "refine", "Fixture model", field="--output=/etc/passwd",
        )
