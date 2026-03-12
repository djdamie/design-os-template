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

from psycopg_pool import AsyncConnectionPool
from psycopg.rows import dict_row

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

            # Use a connection pool instead of a single connection.
            # from_conn_string() creates one connection that dies when idle;
            # a pool detects dead connections and replaces them automatically.
            pool = AsyncConnectionPool(
                conninfo=DATABASE_URL,
                min_size=1,
                max_size=5,
                max_idle=300.0,       # Close idle connections after 5 min
                max_lifetime=3600.0,  # Recycle connections after 1 hour
                check=AsyncConnectionPool.check_connection,
                open=False,
                kwargs={
                    "autocommit": True,
                    "prepare_threshold": 0,  # Required for Supabase pooler
                    "row_factory": dict_row,
                },
            )
            await pool.open()

            checkpointer = AsyncPostgresSaver(conn=pool)
            await checkpointer.setup()

            agent = build_agent(checkpointer)
            add_langgraph_fastapi_endpoint(app, agent, "/")
            app.state.pg_pool = pool

            print("✓ PostgreSQL checkpointer connected (pooled) — conversations will persist")
            try:
                yield
            finally:
                await pool.close()

        except Exception as e:
            print(f"WARNING: PostgreSQL failed ({e}), falling back to MemorySaver")
            agent = build_agent(None)
            add_langgraph_fastapi_endpoint(app, agent, "/")
            app.state.pg_pool = None
            yield
    else:
        print("INFO: DATABASE_URL not set — using in-memory checkpointer")
        agent = build_agent(None)
        add_langgraph_fastapi_endpoint(app, agent, "/")
        app.state.pg_pool = None
        yield


# Initialize FastAPI app
app = FastAPI(
    title="TF Project Builder API",
    description="Backend API for Brief Extraction with CopilotKit",
    version="0.2.0",
    lifespan=lifespan,
)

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
    """Health check endpoint with pool status"""
    pool = getattr(app.state, "pg_pool", None)
    persistence = "memory"
    pool_info = None

    if pool is not None:
        persistence = "postgres"
        stats = pool.get_stats()
        pool_info = {
            "pool_size": stats.get("pool_size", 0),
            "pool_available": stats.get("pool_available", 0),
            "requests_num": stats.get("requests_num", 0),
        }

    result = {
        "status": "healthy",
        "model": os.getenv("MODEL_NAME", "openai/gpt-oss-20b"),
        "persistence": persistence,
    }
    if pool_info is not None:
        result["pool"] = pool_info

    return result


if __name__ == "__main__":
    port = int(os.getenv("PORT", 8000))
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=port,
        reload=True,
    )
