"""
TF Project Builder Backend

FastAPI server with CopilotKit AG-UI integration for the brief analyzer agent.
Supports PostgreSQL-backed conversation persistence via LangGraph checkpointer.
"""

import logging
import os
import traceback
import warnings
from contextlib import asynccontextmanager
from dotenv import load_dotenv

# Suppress Pydantic warnings from our deps (ag_ui_langgraph, copilotkit)
warnings.filterwarnings("ignore", message="Valid config keys have changed in V2")
warnings.filterwarnings("ignore", module="pydantic._internal._generate_schema")

# Load environment variables
load_dotenv()

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
import uvicorn

from copilotkit import LangGraphAGUIAgent
from ag_ui_langgraph import add_langgraph_fastapi_endpoint

from agents import create_brief_analyzer_graph

DATABASE_URL = os.getenv("DATABASE_URL")


def build_agent(checkpointer):
    """Build the LangGraph agent with the given checkpointer."""
    graph = create_brief_analyzer_graph(checkpointer=checkpointer)
    return LangGraphAGUIAgent(
        name="brief_analyzer",
        description="An AI agent that extracts structured data from raw client briefs for music licensing projects.",
        graph=graph,
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    if DATABASE_URL:
        try:
            from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

            async with AsyncPostgresSaver.from_conn_string(DATABASE_URL) as checkpointer:
                await checkpointer.setup()
                agent = build_agent(checkpointer)
                add_langgraph_fastapi_endpoint(app, agent, "/")
                print("✓ PostgreSQL checkpointer connected — conversations will persist")
                yield
        except Exception as e:
            print(f"WARNING: PostgreSQL failed ({e}), falling back to MemorySaver")
            agent = build_agent(None)
            add_langgraph_fastapi_endpoint(app, agent, "/")
            yield
    else:
        print("INFO: DATABASE_URL not set — using in-memory checkpointer")
        agent = build_agent(None)
        add_langgraph_fastapi_endpoint(app, agent, "/")
        yield


# Initialize FastAPI app
app = FastAPI(
    title="TF Project Builder API",
    description="Backend API for Brief Extraction with CopilotKit",
    version="0.2.0",
    lifespan=lifespan,
)


# Log full traceback on unhandled errors (ASGI often swallows it in TaskGroup)
logger = logging.getLogger("tf_backend")


@app.exception_handler(Exception)
async def log_unhandled_exception(request, exc):
    """Log full traceback so Railway/debug shows the real error."""
    logger.exception("Unhandled exception: %s", exc)
    traceback.print_exc()
    raise exc

# Add CORS middleware
frontend_url = os.getenv("FRONTEND_URL", "")
allowed_origins = ["http://localhost:3000", "http://127.0.0.1:3000"]
if frontend_url:
    allowed_origins.append(frontend_url)

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
async def health_check():
    """Health check endpoint"""
    return {
        "status": "healthy",
        "model": os.getenv("MODEL_NAME", "openai/gpt-oss-20b"),
        "persistence": "postgres" if DATABASE_URL else "memory",
    }


if __name__ == "__main__":
    port = int(os.getenv("PORT", 8000))
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=port,
        reload=True,
    )
