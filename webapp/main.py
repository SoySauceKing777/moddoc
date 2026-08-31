# webapp/main.py

import json
import sys

import truststore

from ssl_bootstrap import ensure_ca_bundle_for_curl_cffi

truststore.inject_into_ssl()
ensure_ca_bundle_for_curl_cffi()

# See app.py for why: Windows' default console codepage can't encode every
# character in retrieved academic abstracts/titles, so a print() of
# retrieved context could otherwise crash the run over a console-display
# concern, not a data problem.
if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from excel_export import PricingNotAvailableError, workbook_to_bytes
from webapp.run_manager import run_manager
from webapp.schemas import StartRunRequest, SubmitInputsRequest

load_dotenv()

app = FastAPI(title="ModDoc")


@app.post("/api/runs")
def start_run(body: StartRunRequest):
    run_id = run_manager.start_run(body.query)
    return {"run_id": run_id}


@app.get("/api/runs/{run_id}/stream")
def stream(run_id: str):
    def event_source():
        for item in run_manager.events(run_id):
            yield f"event: {item['event']}\ndata: {json.dumps(item['data'])}\n\n"

    return StreamingResponse(
        event_source(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/runs/{run_id}/inputs", status_code=202)
def submit_inputs(run_id: str, body: SubmitInputsRequest):
    context = run_manager.context_dict(run_id)

    if context is None:
        raise HTTPException(status_code=404, detail=f"Unknown run_id {run_id}")

    run_manager.submit_inputs(run_id, body.input_values)

    return {"status": "accepted"}


@app.get("/api/runs/{run_id}")
def get_run(run_id: str):
    context = run_manager.context_dict(run_id)

    if context is None:
        raise HTTPException(status_code=404, detail=f"Unknown run_id {run_id}")

    return context


@app.get("/api/runs/{run_id}/export.xlsx")
def export_workbook(run_id: str):
    context = run_manager.context_dict(run_id)

    if context is None:
        raise HTTPException(status_code=404, detail=f"Unknown run_id {run_id}")

    if context.get("status") != "completed":
        raise HTTPException(status_code=409, detail="Run is not yet complete.")

    try:
        xlsx_bytes = workbook_to_bytes(context)
    except PricingNotAvailableError as error:
        raise HTTPException(status_code=422, detail=str(error))

    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="moddoc_{run_id}.xlsx"'},
    )


@app.get("/api/health")
def health():
    return {"status": "ok"}


app.mount("/", StaticFiles(directory="webapp/static", html=True), name="static")
