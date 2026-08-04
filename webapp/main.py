# webapp/main.py

import json

from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles

from webapp.run_manager import run_manager
from webapp.schemas import StartRunRequest, SubmitInputsRequest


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


@app.get("/api/health")
def health():
    return {"status": "ok"}


app.mount("/", StaticFiles(directory="webapp/static", html=True), name="static")
