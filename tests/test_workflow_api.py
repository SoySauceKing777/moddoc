"""HTTP status truthfulness. 404 means the record is missing, 422 means the
caller can fix the request, 500 means the server broke - and no branch is
allowed to lie: a missing payload field is not a 404, an unbound submission is
not a server fault, and an error body is never empty.
"""

from __future__ import annotations

import base64
import io
import json

import pytest
from openpyxl import Workbook

import workflow_api
from conftest import offline_inference
from workflow_service import Workflow


class FakeHandler:
    def __init__(self, path, payload=None):
        self.path = path
        body = json.dumps(payload).encode() if payload is not None else b""
        self.rfile = io.BytesIO(body)
        self.headers = {"Content-Length": str(len(body))}
        self.response = None

    def _json(self, status, body):
        self.response = (status, body)


@pytest.fixture
def api(tmp_path, monkeypatch):
    service = Workflow(tmp_path / "w.sqlite", tmp_path / "a", inference=offline_inference)
    monkeypatch.setattr(workflow_api, "_service", service)
    return service


def call(path, payload=None):
    handler = FakeHandler(path, payload)
    assert workflow_api.handle(handler, "POST" if payload is not None else "GET")
    return handler.response


def upload_content(tmp_path):
    book = Workbook()
    sheet = book.active
    sheet["A1"] = "notional"
    sheet["B1"] = 1_000_000
    sheet["D1"] = "=B1*2"
    path = tmp_path / "u.xlsx"
    book.save(path)
    return base64.b64encode(path.read_bytes()).decode()


def test_a_genuinely_missing_record_is_404(api):
    status, body = call("/api/workflow/submission/does-not-exist")
    assert status == 404
    assert "Unknown submission" in body["error"]


def test_an_unknown_resource_is_404(api):
    status, body = call("/api/workflow/telemetry")
    assert status == 404
    assert body["error"]


def test_a_missing_payload_field_is_the_callers_422_not_a_404(api):
    status, body = call("/api/workflow/submission", {})
    assert status == 422
    assert body["error"] == "Missing field: name"


def test_an_unbound_submission_is_a_422_with_the_missing_step_named(api, tmp_path):
    submission = api.upload("u.xlsx", upload_content(tmp_path))
    status, body = call("/api/workflow/job", {"submission_id": submission["id"], "benchmark_id": "b-1"})
    assert status == 422
    assert "not bound" in body["error"]


def test_an_api_upload_defers_inference_off_the_http_thread(api, tmp_path):
    status, body = call("/api/workflow/submission", {"name": "u.xlsx", "content": upload_content(tmp_path)})
    assert status == 200
    assert body["result"]["state"] == "inferring"
    settled = api.wait_for_inference(body["result"]["id"], timeout=30)
    assert settled["state"] != "inferring"


def test_a_code_fault_is_an_honest_500_with_a_nonempty_message(api, monkeypatch):
    def broken(kind):
        raise KeyError("wrong key in a dict, not a missing record")
    monkeypatch.setattr(api.store, "list", broken)
    status, body = call("/api/workflow/submission")
    assert status == 500
    assert "KeyError" in body["error"]

    def silent(kind):
        raise TimeoutError()
    monkeypatch.setattr(api.store, "list", silent)
    status, body = call("/api/workflow/submission")
    assert status == 500
    assert body["error"] == "TimeoutError"
