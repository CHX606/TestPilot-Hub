"""Local API for the public generation and review workflow."""
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from back.infrastructure.persistence.hub_store import OptimisticLockError, TestPilotStore
from back.knowledge.retrieval.rd_retriever import TestKnowledgeService
from back.workflows.generation_graph import TestGenerationWorkflow


class GenerationRequest(BaseModel):
    title: str = Field(min_length=1)
    requirement_input: str = Field(min_length=1)
    tenant_id: str = "default"
    creator_id: str = "local-reviewer"


class ReviewRequest(BaseModel):
    reviewer_id: str = Field(min_length=1)
    expected_version: int = Field(ge=1)


def create_app() -> FastAPI:
    app = FastAPI(title="TestPilot Hub", version="0.1.0")
    store = TestPilotStore()
    knowledge = TestKnowledgeService()
    workflow = TestGenerationWorkflow(knowledge, store)

    @app.get("/api/health")
    def health():
        return {"service": "testpilot-hub", "status": "ok"}

    @app.post("/api/knowledge/ingest")
    def ingest():
        return knowledge.ingest_default_bundle()

    @app.post("/api/suites/generate")
    async def generate(req: GenerationRequest):
        return await workflow.generate(**req.model_dump())

    @app.get("/api/suites/{suite_id}")
    def get_suite(suite_id: str):
        suite = store.get_suite(suite_id)
        if suite is None:
            raise HTTPException(404, "Suite not found")
        return suite

    @app.post("/api/suites/{suite_id}/approve")
    def approve(suite_id: str, req: ReviewRequest):
        if store.get_suite(suite_id) is None:
            raise HTTPException(404, "Suite not found")
        try:
            return store.review_suite(suite_id, action="approve", **req.model_dump())
        except OptimisticLockError as err:
            raise HTTPException(409, str(err)) from err

    return app
