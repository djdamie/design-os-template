# CLAUDE.md - TF Project Builder

## Project Context

This is the TF Project Builder — a conversational AI tool for music supervisors that transforms unstructured client briefs into actionable project data. Built with Next.js, CopilotKit, and Supabase.

**Who uses it:** Music supervisors at Tracks & Fields (TF) who receive messy client briefs via email and need to extract structured project data.

**What it does:** User pastes a raw brief → LangGraph agent extracts 30+ fields → Canvas displays structured data → User refines → Brief is saved and synced to Slack/Nextcloud/Drive via n8n.

---

## Architecture

```
┌─────────────────────┐     AG-UI Protocol     ┌──────────────────────┐
│  Next.js 14 App     │ ◄──────────────────────►│  FastAPI Backend     │
│  (app/)             │                         │  (backend/)          │
│                     │                         │                      │
│  CopilotKit Chat    │     useCoAgent          │  LangGraph Agent     │
│  Brief Canvas       │ ◄── state sync ────────►│  (brief_analyzer)    │
│  Project Dashboard  │                         │                      │
│  shadcn/ui          │                         │  Groq LLM            │
│                     │                         │  (gpt-oss-20b)       │
└────────┬────────────┘                         └──────────┬───────────┘
         │                                                  │
         │  Supabase REST API                               │ httpx → frontend API
         ▼                                                  ▼
┌─────────────────────┐                         ┌──────────────────────┐
│  Supabase PostgreSQL│                         │  n8n Webhooks        │
│                     │                         │                      │
│  tf_cases           │                         │  /tf-project-setup   │
│  tf_briefs          │                         │  /tf-brief-sync      │
│  tf_case_activity   │                         │  /sync-brief-to-nc   │
│  tf_users           │                         │                      │
│  tf_workflow_steps  │                         │  → Slack channel     │
│                     │                         │  → Nextcloud folder  │
│  + checkpoint tables│                         │  → Google Drive doc  │
└─────────────────────┘                         └──────────────────────┘
```

**Frontend:** Next.js 14 App Router + CopilotKit + shadcn/ui → `app/`
**Backend:** FastAPI + LangGraph agent + Groq LLM → `backend/`
**Database:** Supabase PostgreSQL (data + conversation checkpoints)
**Integrations:** n8n webhooks → Slack, Nextcloud, Google Drive

---

## Quick Start

```bash
# Terminal 1: Frontend
cd app && npm install && npm run dev
# → http://localhost:3000

# Terminal 2: Backend
cd backend && pip install -r requirements.txt && uvicorn main:app --reload
# → http://localhost:8000

# Health check
curl http://localhost:8000/health
# → {"status":"healthy","model":"openai/gpt-oss-20b","persistence":"postgres"}
```

**Required env vars** (see `backend/.env.example`):
- `GROQ_API_KEY` — from https://console.groq.com/keys
- `DATABASE_URL` — Supabase direct Postgres connection (for conversation persistence)
- `NEXT_PUBLIC_SUPABASE_URL` + `SUPABASE_SERVICE_ROLE_KEY` — Supabase project
- `NEXT_PUBLIC_N8N_BASE_URL` + `n8n_api_key` — n8n instance

---

## Key Design Documents

Read these before making changes:

| Document | Location | Purpose |
|----------|----------|---------|
| Build Instructions | `BUILD_INSTRUCTIONS.md` | Step-by-step build guide |
| Product Overview | `product/product-overview.md` | Vision, problems, features |
| Data Model | `product/data-model/data-model.md` | Entity definitions & table schemas |
| Shell Spec | `product/shell/spec.md` | Layout structure |
| Section Specs | `product/sections/*/spec.md` | UI section requirements |
| Brief Template | `reference/brief-template.md` | All brief fields |
| Business Rules | `reference/business-rules.md` | Classification, margins, workflows |
| Workflow Details | `reference/09-workflow-tracker-section.md` | Workflow steps, n8n integration |
| n8n Lean Specs | `reference/n8n-workflows/lean-workflow-specs.md` | New n8n workflow designs |
| Design OS Agents | `agents.md` | Design OS agent directives |

---

## LangGraph Agent (`backend/agents/brief_analyzer.py`)

### Overview

Single-node LangGraph state machine. Processes user messages, extracts brief data, and manages project state.

**LLM:** Groq `openai/gpt-oss-20b` (MoE, 20B params, ~1000 tps, 131K context)
**Temperature:** 0.1 (low for consistent extractions)
**Checkpointer:** PostgreSQL (persistent) or MemorySaver (fallback)

### Agent Tools (4 total)

| Tool | Purpose | Calls |
|------|---------|-------|
| `get_project_data(project_id)` | Fetch current brief from DB | GET `/api/projects/{id}` |
| `update_project_data(project_id, updates_json)` | Save/update brief fields | PUT `/api/projects/{id}` |
| `calculate_project_margins(budget, currency)` | Compute margins, payouts, project type | Pure computation |
| `trigger_workflow(project_id, action, user_email)` | Trigger n8n actions | POST `/api/projects/{id}` |

### State Schema

```python
# What the frontend sends
InputState(CopilotKitState):
    messages  # Chat history

# What the agent sends back
OutputState(CopilotKitState):
    extracted_brief: ExtractedBrief   # 30+ fields
    completeness: int                  # 0-100%
    project_type: str | None           # A, B, C, D, E
    suggestion_chips: list             # Missing field prompts
    field_updates: list[str]           # Which fields changed
    current_project_id: str | None
```

### Graph Structure

```
[START] → [extract_node] → [END]
             │
             ├─ Detects message type (question vs brief paste)
             ├─ Calls tools if needed (get_project_data, etc.)
             ├─ Invokes LLM with extraction prompt
             ├─ Parses JSON response
             ├─ Merges fields into state
             ├─ Calculates completeness score
             └─ Generates suggestion chips
```

### Adding a New Tool

1. Define the tool with `@tool` decorator in `brief_analyzer.py`
2. Add it to `agent_tools` list
3. Document it in `EXTRACTION_PROMPT` under **TOOLS AVAILABLE**
4. If it calls the frontend API, use `httpx.Client` with `FRONTEND_API_URL`

```python
@tool
def my_new_tool(param: str) -> str:
    """Clear docstring — the LLM reads this to decide when to use the tool."""
    # Implementation
    return json.dumps({"result": "..."})

agent_tools = [..., my_new_tool]
```

### Completeness Scoring

Weighted by field priority:
- **Critical** (4 fields × 10pts): client_name, budget_amount, territory, deadline_date
- **Important** (6 fields × 5pts): project_title, media_types, creative_direction, video_lengths, brief_sender_name, brief_sender_email
- **Helpful** (11 fields × 2pts): agency, brand, mood, genres, references, etc.
- **Score:** earned / 92 × 100

### Margin Calculation (Business Rules)

| Budget Range | TF Margin | Tier |
|-------------|-----------|------|
| ≤€1,500 | 100% | LIBRARY |
| €1,500–€30K | 50% | STANDARD |
| €30K–€100K | 25% | PREMIUM |
| €100K–€250K | 20% | HIGH |
| €250K–€500K | 15% | ELITE |
| >€500K | 10% | MARQUEE |

### Project Types

| Type | Budget | Workflow | Steps |
|------|--------|----------|-------|
| A | ≥€100K | Full | 17 |
| B | €25K–€100K | Full | 17 |
| C | €10K–€25K | Simplified | 11 |
| D | €2.5K–€10K | Simplified | 11 |
| E | <€2.5K | Blanket Only | 3 |

---

## CopilotKit Integration

The app uses CopilotKit's `useCoAgent` for bidirectional state sync between the chat and canvas:

```typescript
const { state, setState } = useCoAgent<BriefAnalyzerState>({
  name: "brief_analyzer",
  initialState: {
    ...EMPTY_AGENT_STATE,
    current_project_id: id,
  },
});
```

Canvas edits → `setState()` → syncs to agent state.
Agent extractions → state updates → canvas fields refresh.

**Frontend route:** `/api/copilotkit` proxies to `LANGGRAPH_URL` (FastAPI backend).

---

## Database Tables

### tf_cases (projects)
Core project record. Key fields: `id`, `case_number`, `case_title`, `project_type` (A-E), `status` (draft/active/in_progress/completed/cancelled), `slack_channel`, `slack_channel_id`, `nextcloud_folder`, `google_drive_url`, `brief_completeness_score`.

### tf_briefs (brief data)
All extracted brief fields. Linked to `tf_cases` via `case_id`. Versioned with `version` field. Contains business, creative, technical, timeline, and context sections.

### tf_case_activity (audit log)
Every change logged with `activity_type`, `changes` (JSON old/new), `source` (ui/chat/n8n/api), `user_id`.

### tf_workflow_steps
Per-project workflow steps with `status`, `assigned_role`, `sequence_number`.

---

## n8n Webhook Integration

Two lean workflows (app-first model — app owns DB, n8n handles external integrations):

### POST `/webhook/tf-project-setup`
**Payload:** `{ case_id, user_email }`
**Creates:** Slack channel, Nextcloud folder, Google Drive brief doc (parallel)
**Returns:** `{ slack_channel_id, slack_channel_name, nextcloud_folder_url, google_drive_brief_url }`

### POST `/webhook/tf-brief-sync`
**Payload:** `{ case_id, change_summary, changed_by }`
**Does:** Syncs brief to Nextcloud (versioned), posts Slack notification
**Returns:** `{ version, nextcloud_current_url, nextcloud_versioned_url }`

The frontend API at `POST /api/projects/[id]` wraps these — the agent's `trigger_workflow` tool calls through the frontend.

---

## Frontend API Routes

| Method | Route | Purpose |
|--------|-------|---------|
| GET | `/api/projects` | List all projects (with optional status filter) |
| POST | `/api/projects` | Create new project + empty brief |
| GET | `/api/projects/[id]` | Fetch project with full brief |
| PUT | `/api/projects/[id]` | Update brief fields (with date parsing) |
| POST | `/api/projects/[id]` | Trigger actions (setup_integrations, sync_brief) |
| POST | `/api/copilotkit` | CopilotKit runtime → LangGraph backend |
| GET | `/api/integrations` | Integration status dashboard |

---

## File Naming Conventions

- Components: PascalCase (`BriefCanvas.tsx`)
- Hooks: camelCase with `use-` prefix (`use-brief.ts`)
- Utils: camelCase (`calculateMargin.ts`)
- Types: PascalCase (`Brief.ts`)

---

## Common Tasks

### Modify brief extraction fields
1. Add field to `ExtractedBrief` TypedDict
2. Add to appropriate priority list (`CRITICAL_FIELDS`, `IMPORTANT_FIELDS`, `HELPFUL_FIELDS`)
3. Add extraction instruction in `EXTRACTION_PROMPT`
4. Add suggestion chip in `generate_suggestion_chips()` if applicable
5. Update frontend canvas to display the new field

### Change the LLM model
1. Update `MODEL_NAME` in `backend/.env`
2. Default fallback is in `get_llm()` in `brief_analyzer.py`
3. Ensure the model supports tool/function calling via Groq

### Debug the agent
```bash
# Watch agent logs (lots of DEBUG prints)
cd backend && uvicorn main:app --reload --log-level debug

# Test health + persistence status
curl http://localhost:8000/health

# Key debug output in agent:
# - "DEBUG: State keys:" — what's coming in
# - "DEBUG: is_question=..., is_brief_paste=..." — message classification
# - "DEBUG: Updated field '...'" — which fields changed
# - "DEBUG completeness: X%" — score calculation
```

### Add a new n8n workflow trigger
1. Create the webhook in n8n
2. Add the endpoint to `app/src/lib/n8n/client.ts` → `N8N_ENDPOINTS`
3. Add the action handler in `app/src/app/api/projects/[id]/route.ts` (POST handler)
4. Add a new `@tool` in `brief_analyzer.py` or extend `trigger_workflow`

---

## Important Notes

1. **Always read the spec** before building a section — they're in `product/sections/*/spec.md`
2. **Brief fields** are documented in `reference/brief-template.md` and `reference/03-data-model-input.md`
3. **Workflow steps** vary by project type — see `reference/09-workflow-tracker-section.md`
4. **n8n automation** handles Slack/Nextcloud/Drive — the UI just triggers webhooks and displays status
5. **Design tokens** (colors, spacing) are in the shadcn config — use TF brand fuchsia as accent
6. **Agent tools** call through the frontend API (not directly to Supabase) to maintain the app-first data model
7. **Conversation persistence** requires `DATABASE_URL` env var pointing to Supabase direct Postgres connection

---

## Build Sequence

Follow `BUILD_INSTRUCTIONS.md` for the full sequence. Summary:

1. **Sprint 1:** Project scaffolding, Supabase, shell layout
2. **Sprint 2:** Brief Extraction (MVP priority — Canvas + Chat)
3. **Sprint 3:** Project Dashboard + Canvas page
4. **Sprint 4:** Workflow Tracker
