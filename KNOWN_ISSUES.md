# Known Issues - TF Project Builder

## CopilotKit State Management Issues (To Fix Later)

### 1. Chat History Not Persisting on Reload
**Problem:** When the page is reloaded, the chat conversation disappears.
**Root Cause:** Chat messages are only stored in CopilotKit's in-memory state, not persisted to the database.
**Solution (Deferred):** Add `chat_history` column to `tf_briefs` table and implement load/save logic.

### 2. Stale Header Data Across Projects
**Problem:** The header shows "BMW iX Electric Future Global Campaign" even when viewing other projects.
**Root Cause:** `useCoAgent` state persists at the CopilotKit provider level. When navigating between projects, the `initialState` doesn't re-apply, and some state (particularly data used for headers) remains stale.
**Partial Fix Applied:** Added useEffect to reset state on project ID change, but it doesn't fully solve the issue on page reload where old cached state may be restored.
**Full Solution (Deferred):** 
- Investigate CopilotKit's thread management for per-project conversations
- Consider using `key` prop pattern with proper state initialization
- May need to store/restore full agent state per project

### 3. Agent Context on Existing Projects
**Problem:** When loading an existing project and asking questions, the agent sometimes doesn't have context.
**Root Cause:** The `useCopilotReadable` context and `extracted_brief` state need to be properly synced with fetched data before the agent can answer questions.
**Workaround:** Agent has a `get_project_data` tool that can fetch from the API, but it's not always triggered correctly.

---

## Backend / Infrastructure Issues

### 4. PostgreSQL Connection Dying on Railway (FIXED)
**Problem:** Chat completely broken — `psycopg.OperationalError: the connection is closed` on every message after idle time.
**Root Cause:** `AsyncPostgresSaver.from_conn_string()` created a single `AsyncConnection` at startup. Supabase closes idle connections after ~60s-5min, and there was no reconnection logic.
**Fix Applied:** Replaced with `AsyncConnectionPool` from `psycopg_pool` with health checks (`check_connection`), `max_idle=300s`, and `max_lifetime=3600s`. Pool automatically detects and replaces dead connections.

### 5. Agent Reverted to Non-Conversational State
**Problem:** Conversational improvements (conversation history, temperature 0.3, message format handling) were reverted in commit `1a67859` because they caused 500 errors due to AG-UI/CopilotKit message format incompatibility.
**Current State:** Agent works but processes each message independently (no conversation history), temperature 0.1.
**Solution (Deferred):** Carefully re-add conversation history without ToolNode routing. Keep tool handling inline in `extract_node`.

---

## Notes
- These issues are related to how CopilotKit manages state in a SPA with dynamic routes
- New project creation → analysis → save flow works correctly
- Issues primarily affect navigation between existing projects and page reloads
