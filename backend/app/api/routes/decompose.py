"""Hierarchical decomposition endpoints (process tree → subprocess views)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import APIRouter, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field

from app.decomposition.hierarchy import DEFAULT_LEVEL, LEVELS
from app.decomposition.naming import BlockToName, llm_status, name_blocks
from app.decomposition.service import (
    decompose_model,
    decompose_traces,
    discovered_model,
    hierarchy_payload,
    read_log,
)
from app.experiments import ExperimentConfig
from app.history import service as hist
from app.llm.tracing import LlmTrace, get_traces, reset_trace_context, start_trace_context
from app.model.formats.pydantic_ir import PydanticConverter
from app.model.schema import BpmnDiagram

router = APIRouter(prefix="/decompose", tags=["decompose"])

LOG_SUFFIXES = (".xes", ".xes.gz", ".csv")
MAX_LOG_BYTES = 200 * 1024 * 1024


class DecomposeRequest(BaseModel):
    diagram: BpmnDiagram
    level: int = Field(default=DEFAULT_LEVEL, ge=min(LEVELS), le=max(LEVELS))
    # block_id → title, from an earlier /decompose/name call
    names: dict[str, str] = Field(default_factory=dict)


class NameRequest(BaseModel):
    blocks: list[BlockToName]
    process_context: str = ""
    config: ExperimentConfig = Field(default_factory=ExperimentConfig)


class NameResponse(BaseModel):
    names: dict[str, dict]
    naming: dict
    llm_traces: list[LlmTrace] = Field(default_factory=list)


class StatusRequest(BaseModel):
    config: ExperimentConfig = Field(default_factory=ExperimentConfig)


@router.post("")
async def decompose(req: DecomposeRequest) -> dict:
    try:
        decomposition = await asyncio.to_thread(decompose_model, req.diagram)
        return await asyncio.to_thread(hierarchy_payload, decomposition, req.level, req.names)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/name", response_model=NameResponse)
async def name(req: NameRequest) -> NameResponse:
    token = start_trace_context()
    try:
        result = await name_blocks(req.blocks, req.process_context, req.config)
        traces = get_traces()
    finally:
        reset_trace_context(token)
    return NameResponse(**result, llm_traces=traces)


@router.post("/llm-status")
async def status(req: StatusRequest) -> dict:
    return llm_status(req.config)


@router.post("/log")
async def decompose_log(
    file: UploadFile,
    noise_threshold: float = Form(0.0, ge=0.0, le=1.0),
    with_metrics: bool = Form(True),
) -> dict:
    """event log → IMd/IMfD → full BPMN model for the editor (+ discovery report)"""
    filename = file.filename or ""
    if not filename.lower().endswith(LOG_SUFFIXES):
        raise HTTPException(status_code=400, detail="Upload an event log: .xes, .xes.gz or .csv")
    content = await file.read()
    if len(content) > MAX_LOG_BYTES:
        raise HTTPException(status_code=413, detail="Event log is larger than 200 MB")

    def run() -> dict:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / Path(filename).name
            path.write_bytes(content)
            traces, df = read_log(path)
        if not traces:
            raise ValueError("the log contains no cases")
        decomposition = decompose_traces(traces, noise_threshold)
        stem = filename.split(".")[0] or "log"
        diagram = discovered_model(decomposition, stem)
        report = {
            "cases": len(traces),
            "events": sum(len(t) for t in traces),
            "activities": len(decomposition.dfg.activities),
            "dfg_edges": len(decomposition.dfg.edges),
            "noise_threshold": noise_threshold,
            "tree": decomposition.tree.to_string(),
            "discovery_ms": round(decomposition.seconds * 1000, 1),
        }
        if with_metrics:
            try:
                from app.decomposition.pm4py_bridge import log_metrics

                report["metrics"] = log_metrics(df, decomposition.tree)
            except Exception as exc:  # metrics are a bonus, never block the import
                report["metrics_error"] = str(exc)
        return {"diagram": diagram, "report": report}

    try:
        result = await asyncio.to_thread(run)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    diagram: BpmnDiagram = result["diagram"]
    session_id = hist.create_session()
    hist.snapshot(
        session_id=session_id,
        diagram=diagram,
        message=f"discovered from {filename} (IMd, noise {noise_threshold})",
        author="user",
    )
    return {
        "diagram": diagram.model_dump(mode="json"),
        "xml": PydanticConverter().serialize(diagram).decode("utf-8"),
        "session_id": session_id,
        "filename": filename,
        "report": result["report"],
    }
