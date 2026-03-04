# LangGraph Agent Assessment: Brief Analyzer

Assessment of `backend/agents/brief_analyzer.py` against LangGraph best practices (Swarnendu De, [LangGraph Best Practices](https://www.swarnendu.de/blog/langgraph-best-practices/), and official/community patterns). Purpose: identify strengths and concrete improvements.

---

## Changes implemented (tracking for Claude Code)

*Use this section to see what’s already been done so you don’t redo or contradict it.*

**Conversational feel (implemented):**

- **Conversation history sent to the LLM** — `extract_node` now passes `state["messages"]` to the LLM (capped at last 20 messages). Helper `_state_messages_to_langchain()` converts AG-UI or LangChain message format to `HumanMessage`/`AIMessage`/`SystemMessage`. Invocation is `[SystemMessage(system_prompt)] + conversation` so the model sees full dialogue and the latest user message is the last message.
- **User message as last HumanMessage** — The system prompt no longer embeds "User message: {user_message}". It ends with: "The conversation so far is in the messages below. The user's latest message is last. Reply to it naturally. Use plain text for conversation; use a JSON code block only when extracting or updating brief fields…" The actual user content is in the conversation list as the final `HumanMessage`.
- **Temperature** — Default LLM temperature changed from `0.1` to `0.3` (overridable via `LLM_TEMPERATURE`). A short docstring in `get_llm()` explains the choice.

**Message content and robustness (implemented):**

- **Content normalized to string** — AG-UI can send message `content` as a list of parts. Added `_content_to_str()` and use it when reading the last user message and when building conversation for the LLM, so we never call `.lower()` or pass list content to the API. Avoids AttributeError when the user sends the second message (e.g. the brief).
- **Defensive message conversion** — `_state_messages_to_langchain()` now: ensures `messages` is a list; supports `msg.get("text")` as well as `"content"`; skips `None`; wraps each message conversion in try/except and logs a warning for invalid entries. If conversion yields no messages, we send at least the current user message as one HumanMessage so the LLM always has input.
- **Top-level error handling in extract_node** — The node body is wrapped in try/except. On any exception we call `logger.exception()` and return a safe state with an AI message so the request does not 500.

**Tool execution and AG-UI compatibility (implemented → fixed again):**

- **Previous attempt (custom `run_tool_node`)** — Added a dedicated graph node that returned `ToolMessage` objects with `.tool_call_id`. This still crashed because calling `tool_func.invoke(args)` inside a custom node causes LangGraph's streaming runtime to emit `OnToolEnd` events where `event["data"]["output"]` is the raw string result, not a ToolMessage. The AG-UI adapter then tries `.tool_call_id` on that string and crashes.
- **Current fix: prebuilt `ToolNode`** — Replaced custom `run_tool_node` with `ToolNode(agent_tools)` from `langgraph.prebuilt`. The prebuilt ToolNode handles tool execution in a way the AG-UI adapter understands (proper `OnToolEnd` event format). Removed dead helpers: `_tool_call_id`, `_normalize_tool_call`, `run_tool_node`. Moved brief merging from `get_project_data` results into `_summary_after_tools`.
- **Graph flow unchanged:** extract → (if tool_calls) → tools → extract (summary pass) → END.

**Backend main.py (implemented):**

- **Pydantic warning suppression** — `warnings.filterwarnings("ignore", module="pydantic._internal._generate_schema")` to hide UnsupportedFieldAttributeWarning from ag_ui_langgraph/copilotkit deps.
- **Exception handler** — `@app.exception_handler(Exception)` logs full traceback with `logger.exception()` and `traceback.print_exc()` before re-raising, so Railway logs show the real error when something fails.

**Still open (from Section 11 and elsewhere):**

- Shorten/restructure system prompt and lead with "conversational first" (Section 11.3).
- Use the model’s `summary` as the main reply and append structured lines after it when JSON is returned (Section 11.5).
- Validation at boundaries (schema for parsed JSON), tests, logging (Sections 1.3, 7, 8).

---

## 1. Core Architecture & State Design

### 1.1 Keep state boring—and typed

**Practice:** State minimal, explicit, typed (TypedDict/Pydantic/dataclass). Use reducers (e.g. `add_messages`) only where accumulation is needed. Don’t dump transient values into state.

**Current:**  
- State is typed via `InputState`, `OutputState`, `BriefAnalyzerState` (TypedDict).  
- You do **not** use `add_messages` in the state schema; CopilotKit/AG-UI manages `messages` and syncs it.  
- `extracted_brief`, `completeness`, `project_type`, `suggestion_chips`, `field_updates`, `processing_status` are explicit and match frontend needs.

**Gap:**  
- `processing_status` is transient (only for UX during the run). Best practice is to avoid transient values in state; passing via function scope or a dedicated channel is preferred. In your case it’s used for `copilotkit_emit_state` and cleared at the end, so impact is low but it’s worth noting.

**Recommendation:**  
- Keep current state shape. Optionally document that `processing_status` is a “streaming-only” field. If AG-UI supports a custom stream channel for progress, moving status there would align better with “no transient dump.”

---

### 1.2 Immutability mindset in node functions

**Practice:** Nodes as pure functions: return partial state updates; don’t mutate input state.

**Current:**  
- `extract_node` never mutates `state`. It builds `current_brief_dict` (a local dict), updates it, and returns a single dict of updates (e.g. `messages`, `extracted_brief`, `completeness`, …). LangGraph merges that into state.

**Verdict:** Aligned with best practice.

---

### 1.3 Validation at the boundaries

**Practice:** Validate inbound/outbound state at node boundaries (schema checks, guards) to avoid downstream “mystery errors.”

**Current:**  
- No explicit validation. You assume `state["messages"]` exists and use `.get()` for optional keys. Tool results are parsed with `json.loads` and checked for `"error"` in dict, but there’s no schema (e.g. Pydantic) for `extracted_brief` or tool outputs.

**Gap:**  
- Malformed or unexpected state could cause KeyError or type errors deep inside `extract_node`.  
- LLM JSON is parsed loosely; bad shapes could set wrong types (e.g. string where number expected) and only fail later.

**Recommendation:**  
- At the start of `extract_node`: validate that `messages` is a non-empty list and that the last element has a `content`-like field.  
- After parsing LLM JSON: validate extracted fields against a small schema (e.g. Pydantic `ExtractedBrief` or a subset) or at least type-normalize (e.g. `budget_amount` to float, list fields to list).  
- Optional: validate tool outputs (e.g. `get_project_data` response shape) with a minimal schema before merging into `current_brief_dict`.

---

## 2. Graph Flow & Edges

### 2.1 Simple vs conditional edges

**Practice:** Prefer simple edges for linear steps; add conditionals only where behavior genuinely branches.

**Current:**  
- Single node `extract` → `should_continue` → always `END`. No branching, no cycles.

**Verdict:** Appropriate for a “one-shot per turn” design. No change needed unless you add branches (e.g. “needs approval” vs “auto-proceed”).

---

### 2.2 Cycles and guardrails

**Practice:** If you have cycles (retry, tool loops), add hard stops: `max_steps`, backoff, “no progress” exit.

**Current:**  
- No cycle. One invocation = one pass through `extract_node`. Tool calls are handled inside the node (LLM returns tool_calls → you execute them and then call LLM again once for summary). So there’s no graph-level loop.

**Verdict:** N/A. If you later move to a ReAct-style loop (node → tools → node → …), then add `max_steps` and possibly “no progress” detection.

---

### 2.3 Node granularity

**Practice:** Map discrete steps to nodes; keep shared state clear.

**Current:**  
- One large node does: message parsing, project resolution, prefetch, LLM invoke, tool execution, JSON extraction, completeness/chips, response assembly.

**Gap:**  
- Harder to test individual steps and to stream progress at a finer granularity. “Thinking” vs “Extracting” vs “Saving” are only reflected via `processing_status`, not graph steps.

**Recommendation (optional):**  
- Consider splitting into smaller nodes, e.g. `classify` (question vs brief vs update) → `extract_or_tools` → `format_response`. That would allow clearer streaming and per-step tests. Not required for correctness; do it if you want better observability and testability.

---

## 3. Memory, Persistence & Threads

### 3.1 Production checkpointer (Postgres)

**Practice:** Use a Postgres-backed checkpointer for anything beyond demos.

**Current:**  
- `main.py` uses `AsyncPostgresSaver` when `DATABASE_URL` is set; otherwise falls back to `MemorySaver`. Graph is compiled with that checkpointer.

**Verdict:** Aligned.

---

### 3.2 thread_id as first-class key

**Practice:** Every invocation should carry a meaningful `thread_id` so checkpoints and HITL attach to the right conversation.

**Current:**  
- CopilotKit sends `threadId` (e.g. `project:<uuid>`). You use it in `resolve_project_id()` for project context; the AG-UI/LangGraph integration passes config (including thread) to the backend. So conversation identity is tied to the project.

**Verdict:** Good. Ensure `thread_id` is always set from the frontend (e.g. from `CopilotProvider` / `threadId`) so resumption and persistence are correct.

---

### 3.3 Namespacing

**Practice:** Use namespacing for long-term or cross-thread memory (e.g. user preferences).

**Current:**  
- No use of LangGraph stores or checkpoint namespaces.

**Recommendation:**  
- Optional. If you later add “user preferences” or cross-project defaults, use a store with a clear namespace (e.g. by user id). Not needed for current scope.

---

## 4. Streaming & Performance

### 4.1 Right stream mode for UI

**Practice:** Choose stream mode deliberately: `messages` (tokens), `updates` (state deltas), `values` (full state), or `custom`.

**Current:**  
- Streaming is effectively driven by CopilotKit/AG-UI. You emit intermediate state via `copilotkit_emit_state(config, {...})` with `processing_status` and other fields, which gives a form of “state delta” UX (e.g. “Saving to database...”).

**Verdict:** Appropriate for your stack. If you take more control of the LangGraph endpoint, consider documenting whether you use `updates` or `values` so the frontend can rely on it.

---

### 4.2 Parallelize independent work (Send API)

**Practice:** When steps are independent (e.g. multiple tool calls), use Send API to run in parallel and rejoin.

**Current:**  
- Tool calls are executed sequentially in a `for tool_call in response.tool_calls` loop.

**Gap:**  
- If the LLM ever returns multiple independent tool calls (e.g. `get_project_data` + `calculate_project_margins`), parallelizing would reduce latency.

**Recommendation:**  
- Low priority. Your main path is single-tool or sequential (e.g. get then update). If you see multiple independent tools in traces, consider a small subgraph or Send-based fan-out for those.

---

### 4.3 Context and prompt size

**Practice:** Monitor prompt and tool I/O size; compress history; use cheaper models for non-critical steps.

**Current:**  
- Full `current_brief` JSON is sent every turn. No summarization of long conversations. Second LLM call (tool summary) uses the same model without tools.

**Recommendation:**  
- Cap or summarize `current_brief` if it grows very large (e.g. many reference tracks). Consider a smaller/faster model for the “summarize tool results” step to save cost and latency.

---

## 5. Error Handling & Resilience

### 5.1 Multiple levels of handling

**Practice:** Handle errors at node level (typed error in state), graph level (conditional edge to error handler), and app level (rate limits, alerting).

**Current:**  
- **Tools:** Try/except in each tool; return `{"error": "..."}` JSON.  
- **Node:** You parse tool results and append to `tool_results_summary`; you don’t set a global `last_error` or `error_count` in state.  
- **Graph:** No dedicated `error_handler` node or conditional edge.  
- **App:** No circuit breaker or rate limit in the snippet seen.

**Gap:**  
- If the LLM returns invalid JSON or the tool loop raises, the exception can bubble and the user may get a generic failure. No structured “degraded” state (e.g. “Extraction failed; here’s what we have”).

**Recommendation:**  
- In `extract_node`, wrap the main flow in try/except. On exception: return a partial state update with a clear `processing_status` or `last_error` (e.g. “Something went wrong; you can try again or edit the canvas.”) and the last known `extracted_brief` so the UI doesn’t go blank.  
- Optionally add a simple `error_count` and a graph-level `error_handler` node that either retries or returns a safe message, as in the [best-practices post](https://www.swarnendu.de/blog/langgraph-best-practices/).

---

### 5.2 Bounded retries and graceful degradation

**Practice:** Limit retries; fall back to simpler behavior (cached response, lighter model, human escalation).

**Current:**  
- No retry logic for LLM or tool calls. One failure fails the turn.

**Recommendation:**  
- For transient tool errors (e.g. 502 from frontend API), consider 1–2 retries with backoff before returning an error message. For LLM, optional fallback: if JSON parsing fails, respond with “I couldn’t structure that; here’s what I understood: …” and keep previous state.

---

## 6. Human-in-the-Loop (HITL)

**Practice:** Use `interrupt()` where human judgment adds value (e.g. high-risk or irreversible actions); design a clear resume path.

**Current:**  
- No interrupts. `trigger_workflow` (setup_integrations, sync_brief) runs as soon as the LLM asks for it.

**Gap:**  
- Creating Slack/Nextcloud/Drive and syncing briefs are visible, impactful actions. Some teams may want approval before “Set up project workspace.”

**Recommendation:**  
- Optional: before calling `trigger_workflow`, push an `interrupt` with a summary of the action (e.g. “Create Slack channel and Nextcloud folder for this project?”). Resume with the operator’s approve/reject in state and only call the tool if approved. Document the resume contract (what state the node expects after resume).

---

## 7. Testing & Quality

**Practice:** Test the graph (invoke with minimal state, assert on final state and edges). Mock LLM and tools. Assert state invariants.

**Current:**  
- No tests in the repo for the LangGraph agent (no `test_brief_analyzer` or similar).

**Recommendation:**  
- Add at least one integration-style test: build the graph with `MemorySaver`, invoke with one message (e.g. “Hello”) and assert you get one AI message and no crash.  
- Add a test with a mock “brief paste” (e.g. a short fixture) and assert `extracted_brief` contains expected keys and `completeness` is in 0–100.  
- Mock `get_project_data` / `update_project_data` (e.g. with `httpx.MockTransport` or patch) so tests don’t hit the real API.  
- Optional: property-style checks (e.g. `completeness` in 0–100, `project_type` in A–E when budget is set).

---

## 8. Deployment, Observability & Security

### 8.1 Configuration per environment

**Practice:** Provider, model, feature flags in config; inject via `configurable` at runtime.

**Current:**  
- Model from `os.getenv("MODEL_NAME", "openai/gpt-oss-20b")`, API key from `GROQ_API_KEY`, frontend URL from env. No `configurable` in the agent for model/features.

**Verdict:** Adequate. If you add A/B tests or per-tenant model choice, pass them in `config["configurable"]` and read in the node.

---

### 8.2 Tracing and observability

**Practice:** Trace runs (e.g. LangSmith/OTEL), log edges, sanitized tool payloads, retries.

**Current:**  
- No LangSmith or tracing mentioned. Some `print` debugging in `calculate_completeness`.

**Recommendation:**  
- Enable LangSmith (or your APM) in non-local envs so you can see node duration, token usage, and tool calls.  
- Replace `print` in `calculate_completeness` with `logging.debug` (or remove) so production logs stay clean.

---

### 8.3 Security and state

**Practice:** State may contain PII and prompts; sanitize logs, encrypt at rest; validate inputs; scope by tenant/user where relevant.

**Current:**  
- State has `user_email`, brief content, and extracted fields. No explicit sanitization of logs. Frontend URL and project ID are validated by usage (you call a fixed base URL + project_id).

**Recommendation:**  
- Avoid logging full `state` or `extracted_brief` in production. Log only non-PII (e.g. project_id, completeness, field_updates list).  
- If you go multi-tenant, enforce that `project_id` (and thus `thread_id`) belongs to the current tenant before running the graph.

---

## 9. Summary Table

| Area                    | Current state        | Priority  | Action |
|-------------------------|----------------------|-----------|--------|
| State typing            | Good                 | —         | Keep; optionally document `processing_status` |
| Pure node / immutability| Good                 | —         | None   |
| Validation at boundaries| Missing              | High      | Validate messages and parsed JSON; optional Pydantic for brief |
| Graph flow              | Appropriate          | —         | None   |
| Checkpointer / thread_id| Good                 | —         | None   |
| Streaming               | Good via CopilotKit  | —         | None   |
| Error handling          | Partial              | High      | Try/except in node; return safe partial state on failure |
| Retries                 | None                 | Medium    | Optional retry for transient tool errors |
| HITL                    | None                 | Low       | Optional interrupt before `trigger_workflow` |
| Tests                   | None                 | High      | Add graph invoke + mock tool tests |
| Tracing / logs          | Debug prints         | Medium    | LangSmith + replace print with logging |
| Security / PII          | No formal rules      | Medium    | Don’t log full state; scope by tenant if needed |

---

## 10. Suggested Implementation Order

1. **Quick wins**  
   - Wrap `extract_node` in try/except; on exception return last known state + user-friendly message.  
   - Replace `print` in `calculate_completeness` with `logging.debug`.

2. **Robustness**  
   - Validate last message shape at the start of `extract_node`.  
   - After parsing LLM JSON, normalize types (e.g. `budget_amount` to float) and optionally validate with a small schema.

3. **Quality**  
   - Add one or two graph-level tests with mocked HTTP and a fixed prompt or mock LLM.

4. **Later**  
   - Optional HITL for `trigger_workflow`.  
   - Optional split of `extract_node` into smaller nodes for streaming and testing.  
   - Optional parallel tool execution if you see multiple independent tools in practice.

---

## 11. Why the chat may feel non-conversational

Several things in the current agent push it toward extraction/form-filling and away from natural dialogue:

### 11.1 No conversation history sent to the LLM — ✅ Fixed

**What used to happen:** The LLM was invoked with only two messages:
- `SystemMessage(content=prompt)` — where `prompt` includes the full extraction instructions, current brief JSON, and the **current** user message as text (e.g. "User message: {user_message}").
- `HumanMessage(content="Respond to the user naturally. Use JSON format only if...")` — a generic instruction, not the user’s actual words.

**Impact:** The model never sees prior turns. It has no context for "you mentioned X", "following up on that", or tone continuity. Each turn is stateless, so the assistant can’t behave like a continuing conversation.

**Fix (done):** `extract_node` now passes `_state_messages_to_langchain(state["messages"])` (last 20 messages) after the system message. The latest user message is the last `HumanMessage` in that list.

### 11.2 User message is buried in the system prompt — ✅ Fixed

**What used to happen:** The real user input was in the system prompt as "User message: …". The only HumanMessage was the meta-instruction about JSON vs plain text.

**Impact:** Models are trained to respond to the last human message. Here that’s the instruction, not the user. The model may "answer" the instruction or underweight the actual user message, which can feel off or formal.

**Fix (done):** System prompt no longer contains the user message. The conversation (including the user’s latest message) is sent as the message list after the system block; the system block ends with instructions to reply to the last message and use JSON only when extracting/updating.

### 11.3 Prompt is extraction-heavy

**What happens today:** The system prompt is dominated by a long list of extractable fields, tool docs, and a big "Current extracted data" JSON blob. The "be conversational" and "Mode 2" bits are a small fraction.

**Impact:** The model’s attention is skewed toward extraction. It’s more likely to try to fill fields or return JSON even when the user is just chatting.

**Fix:** Shorten or move the field list (e.g. to a separate reference the model can use, or a condensed list). Lead with identity and conversation: "You are a friendly TF project assistant. Have natural conversations; only use structured extraction when the user pastes a brief or gives field data." Repeat that "default to conversation" at the end of the system message.

### 11.4 Low temperature — ✅ Fixed

**What used to happen:** `temperature=0.1` in `get_llm()`.

**Impact:** Output was more deterministic and often more formal. **Fix (done):** Default is now `0.3` (via `LLM_TEMPERATURE` env). You can still use a lower value for extraction-only paths if you split them later.

### 11.5 Templated reply when JSON is returned

**What happens today:** When the model returns JSON (Mode 1), the code **replaces** its content with a built string: summary + "Extracted N fields" + completeness % + project type. The model’s own wording is dropped.

**Impact:** If the model sometimes returns JSON for borderline cases (e.g. a short question it misread as an update), the user gets a generic "Extracted N fields" reply instead of a direct answer. That feels robotic.

**Fix:** Prefer using the model’s `summary` (and optionally its natural lead-in) as the main reply, and only **append** the structured line ("Extracted N fields", completeness) after it. If you detect "conversation-like" JSON (e.g. only `summary` and no real field updates), treat it as Mode 2 and return the summary as the message.

### 11.6 Summary: changes that help the most

| Priority | Change | Status |
|----------|--------|--------|
| **High** | Pass conversation history + real user message as last HumanMessage | ✅ Done |
| **High** | Put user message in a HumanMessage, not inside system prompt | ✅ Done |
| **Medium** | Shorten/restructure system prompt; lead with "conversational first" | Open |
| **Medium** | Use model’s summary as main reply; append structured bits after | Open |
| **Low** | Slightly higher temperature (e.g. 0.3) | ✅ Done |

---

## 12. Accuracy, conversation, and extraction-as-a-tool

### 12.1 Can the current setup do both accurate extraction and natural conversation?

**In theory, yes.** The same agent is instructed to do two things: (1) extract brief fields when the user pastes a brief or gives field data (Mode 1 / JSON), and (2) have a natural conversation otherwise (Mode 2 / plain text). With the recent changes (history, user message as last HumanMessage, higher temperature), conversation should feel more natural. Extraction still runs in the same turn: the model decides whether to reply with JSON or plain text and the code branches on that.

**In practice, there’s tension.** One prompt is asking the model to both “be a friendly colleague” and “when you see a brief, output strict JSON with 30+ fields.” That can lead to:

- **Extraction:** Accuracy depends on the model (e.g. gpt-oss-20b), how clearly the brief is written, and how reliably the model outputs valid JSON. Mis-parsing, wrong types, or partial JSON will lower accuracy. A dedicated extraction flow with a focused prompt (and optionally a stricter schema or a second pass) can do better.
- **Conversation:** The same prompt is long and extraction-heavy, so the model may still sometimes answer in JSON when a plain reply would be better, or give short/formulaic answers when you want more personality.

So the current setup can do both, but “high accuracy extraction” and “very natural conversation” in a single prompt is a trade-off. If you need **both** to be very strong, separating extraction into a dedicated tool (or subgraph) is a good direction.

### 12.2 Does it make sense to make brief analysis a “perfect tool” the agent uses?

**Yes.** Treating brief analysis as a dedicated capability the agent **calls** when the user needs it has several benefits:

1. **Separation of concerns** — The main agent stays conversational: it interprets intent, answers questions, and decides when to “run brief analysis.” The extraction logic lives in one place (a tool or a dedicated node/subgraph) with a single job: turn raw brief text into structured data. That makes it easier to tune for accuracy (e.g. extraction-only prompt, lower temperature, structured output or validation).
2. **Better extraction** — The extraction tool can use a long, field-specific prompt, examples, or even a smaller/faster model tuned for NER-style extraction, without polluting the conversational prompt. You can add validation, retries, or a second pass inside the tool without changing how the agent chats.
3. **Clearer behavior** — The agent “calls `analyze_brief` when the user pastes a brief or asks to extract”; otherwise it just chats. That’s easier to reason about and to test (conversation tests vs extraction tests).

So yes: making brief analysis a dedicated tool (or subgraph) that the agent uses when the user needs it is a sensible and more powerful design.

### 12.3 Would that drastically change how the app works?

**No.** The change is mostly **inside** the backend agent. The app contract can stay the same:

- **Frontend** — The UI still uses `useCoAgent` with the same state shape (`extracted_brief`, `completeness`, `project_type`, `suggestion_chips`, `field_updates`, `messages`). The canvas still shows the extracted brief; the chat still shows the conversation. No need to change Next.js pages or CopilotKit wiring.
- **State** — The agent still returns the same `OutputState` (e.g. after the tool runs, the node merges the tool result into `extracted_brief`, recomputes `completeness` and `suggestion_chips`, and returns that in state). So the frontend keeps working as today.
- **What changes** — **Backend only:**  
  - Add a tool, e.g. `analyze_brief(raw_brief_text: str, current_brief_json: str | None) -> str`, that runs a dedicated extraction flow (e.g. an LLM call with an extraction-only system prompt and structured output), returns JSON, and is used by the main agent when it detects a pasted brief or an “extract this” request.  
  - In `extract_node`, when the model chooses to extract, it can call `analyze_brief` instead of (or in addition to) returning JSON in its own reply. The node then merges the tool result into state and builds the reply (“I’ve extracted the following…”) from the tool output.  
  - Optionally, the main agent’s system prompt can be shortened: fewer extraction details, more “when the user pastes a brief, use the `analyze_brief` tool.”

You can also implement extraction as a **subgraph** (e.g. a small graph that takes raw text and returns structured brief), and the main agent invokes it as a single step. Either way, the external behavior (user pastes brief → canvas updates; user chats → natural reply) stays the same. So it’s an internal, backend-focused improvement, not a drastic app-wide change.

---

*References:*
- [LangGraph Best Practices – Swarnendu De](https://www.swarnendu.de/blog/langgraph-best-practices/)
- LangGraph concepts: state, streaming, checkpoints (LangChain docs)
- CopilotKit AG-UI / LangGraph integration (thread_id, state sync)
