"""
TF Project Builder Backend

FastAPI server with CopilotKit AG-UI integration for the brief analyzer agent.
Supports PostgreSQL-backed conversation persistence via LangGraph checkpointer.
"""

import os
import warnings
from contextlib import asynccontextmanager
from dotenv import load_dotenv

# Suppress Pydantic warnings
warnings.filterwarnings("ignore", message="Valid config keys have changed in V2")

# Load environment variables
load_dotenv()

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
import uvicorn

from copilotkit import LangGraphAGUIAgent
from ag_ui_langgraph import add_langgraph_fastapi_endpoint

from agents import create_brief_analyzer_graph


# ---------------------------------------------------------------------------
# Checkpointer setup: AsyncPostgresSaver for persistence, MemorySaver fallback
# ---------------------------------------------------------------------------
DATABASE_URL = os.getenv("DATABASE_URL")
checkpointer = None
_async_pool = None

if DATABASE_URL:
    try:
        import psycopg
        from psycopg_pool import AsyncConnectionPool
        from langgraph.checkpoint.postgres import PostgresSaver
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

        # Sync setup for table creation (autocommit for CREATE INDEX CONCURRENTLY)
        with psycopg.connect(DATABASE_URL, autocommit=True) as setup_conn:
            PostgresSaver(setup_conn).setup()

        # Create async pool (opened in lifespan, closed on shutdown)
        _async_pool = AsyncConnectionPool(
            conninfo=DATABASE_URL, min_size=2, max_size=10, open=False
        )
        checkpointer = AsyncPostgresSaver(_async_pool)
        print("✓ PostgreSQL checkpointer configured (pool opens on startup)")
    except ImportError:
        print("WARNING: langgraph-checkpoint-postgres or psycopg not installed.")
        print("         Install with: pip install langgraph-checkpoint-postgres psycopg[binary] psycopg-pool")
        print("         Falling back to in-memory checkpointer.")
    except Exception as e:
        print(f"WARNING: Failed to configure PostgreSQL checkpointer: {e}")
        print("         Falling back to in-memory checkpointer.")
else:
    print("INFO: DATABASE_URL not set. Using in-memory checkpointer (conversations won't persist).")


# ---------------------------------------------------------------------------
# Lifespan: open/close the async connection pool
# ---------------------------------------------------------------------------
@asynccontextmanager
async def lifespan(app: FastAPI):
    if _async_pool:
        await _async_pool.open()
        print("✓ PostgreSQL connection pool opened — conversations will persist")
    yield
    if _async_pool:
        await _async_pool.close()
        print("PostgreSQL connection pool closed")


# Initialize FastAPI app
app = FastAPI(
    title="TF Project Builder API",
    description="Backend API for Brief Extraction with CopilotKit",
    version="0.2.0",
    lifespan=lifespan,
)

# Add CORS middleware
# FRONTEND_URL env var should be set to your Vercel URL in production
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


# ---------------------------------------------------------------------------
# Build the LangGraph agent with the checkpointer
# ---------------------------------------------------------------------------
brief_analyzer_graph = create_brief_analyzer_graph(checkpointer=checkpointer)

# Create the agent using LangGraphAGUIAgent
agent = LangGraphAGUIAgent(
    name="brief_analyzer",
    description="An AI agent that extracts structured data from raw client briefs for music licensing projects.",
    graph=brief_analyzer_graph,
)

# Add the LangGraph endpoint at root path (AG-UI protocol)
# Note: This handles GET / for agent discovery and POST / for agent execution
add_langgraph_fastapi_endpoint(app, agent, "/")


@app.get("/health")
async def health_check():
    """Health check endpoint"""
    return {
        "status": "healthy",
        "model": os.getenv("MODEL_NAME", "openai/gpt-oss-20b"),
        "persistence": "postgres" if DATABASE_URL and checkpointer else "memory",
    }


if __name__ == "__main__":
    port = int(os.getenv("PORT", 8000))
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=port,
        reload=True,
    )
