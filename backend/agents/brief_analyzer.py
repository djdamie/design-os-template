"""
Brief Analyzer Agent using LangGraph

This agent analyzes raw client briefs and extracts structured data
for the TF Project Builder.
"""

import os
import json
import logging
import httpx
from typing import TypedDict, Annotated, Any
from operator import add

logger = logging.getLogger(__name__)

from langchain_groq import ChatGroq
from langchain_core.messages import BaseMessage, HumanMessage, AIMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.graph import StateGraph, END
from langgraph.graph.message import add_messages
from langgraph.checkpoint.memory import MemorySaver
from langgraph.prebuilt import ToolNode
from langchain_core.runnables import RunnableConfig
from copilotkit import CopilotKitState
from copilotkit.langgraph import copilotkit_emit_state

# Frontend API base URL (Next.js app)
# Railway has FRONTEND_URL; fall back to FRONTEND_API_URL or localhost
_raw_url = os.getenv("FRONTEND_URL") or os.getenv("FRONTEND_API_URL") or "http://localhost:3000"
FRONTEND_API_URL = _raw_url if _raw_url.startswith("http") else f"https://{_raw_url}"

# Field priorities for completeness calculation
CRITICAL_FIELDS = [
    "client_name",
    "budget_amount",  # Renamed from 'budget' to match frontend
    "territory",
    "deadline_date",
]

IMPORTANT_FIELDS = [
    "project_title",
    "media_types",
    "creative_direction",
    "video_lengths",
    "brief_sender_name",
    "brief_sender_email",
]

HELPFUL_FIELDS = [
    "agency_name",
    "brand_name",
    "mood_keywords",
    "genre_preferences",
    "reference_tracks",
    "sync_points",
    "stems_required",
    "vocals_preference",
    "term_length",
    "exclusivity",
    "air_date",
]

ALL_FIELDS = CRITICAL_FIELDS + IMPORTANT_FIELDS + HELPFUL_FIELDS + [
    "budget_currency",
    "exclusivity_details",
    "must_avoid",
    "deadline_urgency",
    "first_presentation_date",
    "client_presentation_date",
    "kickoff_date",
    "brief_sender_role",
    "campaign_context",
    "target_audience",
    "brand_values",
    "extraction_notes",
    # Additional canvas fields the agent can extract from briefs
    "language_adaptations",
    "source_type",
    "deliverable_formats",
    "file_formats",
    "stems_details",
    "pre_clearance",
    "previous_music",
    "competitor_info",
    "timing_notes",
    "approval_risks",
    "submission_rules",
    "creative_deck_link",
    "agency_brief_link",
    "reference_playlist_link",
]


def _content_to_str(content: Any) -> str:
    """Normalize message content to a string. AG-UI/OpenAI can send content as a list of parts (e.g. [{\"type\": \"text\", \"text\": \"...\"}])."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and "text" in part:
                parts.append(str(part["text"]))
            else:
                parts.append(str(part))
        return "\n".join(parts) if parts else ""
    return str(content)


def resolve_project_id(state: dict[str, Any]) -> str | None:
    """Resolve project UUID from explicit state first, then Copilot thread metadata."""
    explicit = state.get("current_project_id")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()

    copilot_meta = state.get("copilotkit") or {}
    if isinstance(copilot_meta, dict):
        thread_id = (
            copilot_meta.get("threadId")
            or copilot_meta.get("thread_id")
            or copilot_meta.get("thread")
        )
        if isinstance(thread_id, str) and thread_id.startswith("project:"):
            candidate = thread_id.split("project:", 1)[1].strip()
            return candidate or None

    return None


# =============================================================================
# Tools for the agent
# =============================================================================

@tool
def get_project_data(project_id: str) -> str:
    """
    Fetch the current project brief data from the database.
    Use this tool when you need to answer questions about the project,
    such as budget, client, timeline, creative direction, etc.
    
    Args:
        project_id: The UUID of the project to fetch
        
    Returns:
        JSON string with the project brief data, or an error message
    """
    try:
        # Make sync request to the Next.js API
        with httpx.Client(timeout=10.0) as client:
            response = client.get(f"{FRONTEND_API_URL}/api/projects/{project_id}")
            
            if response.status_code == 404:
                return json.dumps({"error": "Project not found"})
            
            if response.status_code != 200:
                return json.dumps({"error": f"Failed to fetch project: {response.status_code}"})
            
            data = response.json()
            
            # Extract brief data from the response
            brief = data.get("tf_briefs")
            if isinstance(brief, list):
                brief = brief[0] if brief else {}
            elif brief is None:
                brief = {}
            
            # Format data using canonical field names (matching ALL_FIELDS)
            # DB column names differ from canonical names in several cases
            project_info = {
                "project_id": data.get("id"),
                "case_number": data.get("case_number"),
                "project_type": data.get("project_type"),
                "status": data.get("status"),
                # Business
                "project_title": brief.get("project_title") or data.get("project_title"),
                "client_name": brief.get("client"),
                "agency_name": brief.get("agency"),
                "brand_name": brief.get("brand"),
                "budget_amount": brief.get("budget_min"),
                "budget_currency": "EUR",
                "territory": brief.get("territory"),
                "media_types": brief.get("media"),
                "term_length": brief.get("term"),
                "exclusivity": brief.get("exclusivity"),
                "exclusivity_details": brief.get("exclusivity_details"),
                # Creative
                "creative_direction": brief.get("creative_direction") or brief.get("mood"),
                "mood_keywords": brief.get("keywords"),
                "genre_preferences": brief.get("genres"),
                "reference_tracks": brief.get("reference_tracks"),
                "vocals_preference": brief.get("vocals_preference"),
                "must_avoid": brief.get("must_avoid"),
                # Technical
                "video_lengths": brief.get("lengths"),
                "stems_required": brief.get("stems_required"),
                "stems_details": brief.get("stems_details"),
                "sync_points": brief.get("sync_points"),
                "pre_clearance": brief.get("pre_clearance"),
                # Sourcing & Deliverables
                "source_type": brief.get("source_type"),
                "deliverable_formats": brief.get("deliverable_formats"),
                "file_formats": brief.get("file_formats"),
                "language_adaptations": brief.get("language_adaptations"),
                "submission_rules": brief.get("submission_rules"),
                # Timeline (all dates)
                "deadline_date": brief.get("submission_deadline"),
                "first_presentation_date": brief.get("first_presentation_date"),
                "client_presentation_date": brief.get("client_presentation_date"),
                "air_date": brief.get("air_date"),
                "kickoff_date": brief.get("kickoff_date"),
                "deadline_urgency": brief.get("deadline_urgency"),
                "timing_notes": brief.get("timing_notes"),
                # Who
                "brief_sender_name": brief.get("brief_sender_name"),
                "brief_sender_email": brief.get("brief_sender_email"),
                "brief_sender_role": brief.get("brief_sender_role"),
                # Context
                "campaign_context": brief.get("campaign_context"),
                "target_audience": brief.get("target_audience"),
                "brand_values": brief.get("brand_values"),
                "previous_music": brief.get("previous_music"),
                "competitor_info": brief.get("competitor_info"),
                "approval_risks": brief.get("approval_risks"),
                # Links
                "creative_deck_link": brief.get("creative_deck_link"),
                "agency_brief_link": brief.get("agency_brief_link"),
                "reference_playlist_link": brief.get("reference_playlist_link"),
                # Notes
                "extraction_notes": brief.get("extraction_notes"),
                "completion_rate": brief.get("completion_rate"),
            }
            
            # Filter out None values for cleaner output
            project_info = {k: v for k, v in project_info.items() if v is not None}
            
            return json.dumps(project_info, indent=2)
            
    except httpx.TimeoutException:
        return json.dumps({"error": "Request timed out"})
    except Exception as e:
        return json.dumps({"error": str(e)})


@tool
def update_project_data(project_id: str, updates_json: str) -> str:
    """
    Save or update brief fields for a project in the database.
    Use this tool when the user confirms extracted data should be saved,
    when they explicitly ask to update/save the project, or after extracting
    fields from a pasted brief.

    Args:
        project_id: The UUID of the project to update
        updates_json: JSON string of field:value pairs to update, e.g. '{"budget_amount": 50000, "client_name": "BMW"}'

    Returns:
        JSON string confirming the update or an error message
    """
    try:
        fields = json.loads(updates_json) if isinstance(updates_json, str) else updates_json
        with httpx.Client(timeout=15.0) as client:
            response = client.put(
                f"{FRONTEND_API_URL}/api/projects/{project_id}",
                json=fields,
            )
            if response.status_code == 200:
                return json.dumps({"success": True, "updated_fields": list(fields.keys())})
            else:
                return json.dumps({"error": f"Update failed: {response.status_code}", "detail": response.text[:200]})
    except json.JSONDecodeError as e:
        return json.dumps({"error": f"Invalid JSON in updates_json: {e}"})
    except httpx.TimeoutException:
        return json.dumps({"error": "Request timed out while saving"})
    except Exception as e:
        return json.dumps({"error": str(e)})


@tool
def calculate_project_margins(budget: float, currency: str = "EUR") -> str:
    """
    Calculate TF margins, artist/label payout, and project classification for a given budget.
    Use this tool when the user asks about margins, payouts, project economics, or cost breakdowns.

    Args:
        budget: The total project budget as a number
        currency: The currency (EUR, USD, GBP, CHF). Defaults to EUR.

    Returns:
        JSON string with margin percentage, TF fee, payout amount, project type, and workflow details
    """
    if budget <= 0:
        return json.dumps({"error": "Budget must be a positive number"})

    # Margin tiers based on TF business rules
    if budget <= 1500:
        tf_pct, tier = 100, "LIBRARY"
    elif budget <= 30000:
        tf_pct, tier = 50, "STANDARD"
    elif budget <= 100000:
        tf_pct, tier = 25, "PREMIUM"
    elif budget <= 250000:
        tf_pct, tier = 20, "HIGH"
    elif budget <= 500000:
        tf_pct, tier = 15, "ELITE"
    else:
        tf_pct, tier = 10, "MARQUEE"

    tf_fee = budget * (tf_pct / 100)
    payout = budget - tf_fee

    # Project type classification
    if budget >= 100000:
        project_type, workflow, steps = "A", "Full", 17
    elif budget >= 25000:
        project_type, workflow, steps = "B", "Full", 17
    elif budget >= 10000:
        project_type, workflow, steps = "C", "Simplified", 11
    elif budget >= 2500:
        project_type, workflow, steps = "D", "Simplified", 11
    else:
        project_type, workflow, steps = "E", "Blanket Only", 3

    return json.dumps({
        "budget": budget,
        "currency": currency,
        "tf_margin_pct": tf_pct,
        "tf_fee": round(tf_fee, 2),
        "payout_to_rights_holders": round(payout, 2),
        "margin_tier": tier,
        "project_type": project_type,
        "workflow_type": workflow,
        "workflow_steps": steps,
    })


@tool
def trigger_workflow(project_id: str, action: str, user_email: str = "") -> str:
    """
    Trigger an n8n workflow action for a project. Available actions:
    - "setup_integrations": Creates Slack channel, Nextcloud folder, and Google Drive brief doc
    - "sync_brief": Syncs latest brief data to Nextcloud and posts update to Slack

    Use this tool when:
    - The user says the brief is ready and wants to set up the project workspace
    - The user asks to create a Slack channel or Nextcloud folder
    - The user wants to sync/push updated brief data to external tools

    Args:
        project_id: The UUID of the project
        action: The workflow action ("setup_integrations" or "sync_brief")
        user_email: The user's email (required for setup_integrations)

    Returns:
        JSON string with the workflow result (integration URLs, sync status, etc.)
    """
    valid_actions = ["setup_integrations", "sync_brief"]
    if action not in valid_actions:
        return json.dumps({"error": f"Invalid action. Must be one of: {valid_actions}"})

    if action == "setup_integrations" and not user_email:
        return json.dumps({"error": "user_email is required for setup_integrations"})

    try:
        payload = {"action": action}
        if user_email:
            payload["user_email"] = user_email

        with httpx.Client(timeout=30.0) as client:
            response = client.post(
                f"{FRONTEND_API_URL}/api/projects/{project_id}",
                json=payload,
            )
            if response.status_code == 200:
                return json.dumps(response.json())
            else:
                return json.dumps({
                    "error": f"Workflow trigger failed: {response.status_code}",
                    "detail": response.text[:200],
                })
    except httpx.TimeoutException:
        return json.dumps({
            "error": "Workflow timed out. n8n may still be processing — check Slack for updates."
        })
    except Exception as e:
        return json.dumps({"error": str(e)})


# List of tools available to the agent
agent_tools = [get_project_data, update_project_data, calculate_project_margins, trigger_workflow]


class ExtractedBrief(TypedDict, total=False):
    """Extracted brief data structure"""
    completeness: int
    project_type: str | None
    # Business
    client_name: str
    agency_name: str
    brand_name: str
    project_title: str
    budget_amount: float  # Renamed from 'budget' to match frontend
    budget_currency: str
    territory: list[str]
    media_types: list[str]
    term_length: str
    exclusivity: bool
    exclusivity_details: str
    # Creative
    creative_direction: str
    mood_keywords: list[str]
    genre_preferences: list[str]
    reference_tracks: list[dict]
    must_avoid: str
    vocals_preference: str
    # Technical
    video_lengths: list[str]
    stems_required: bool
    stems_details: str
    sync_points: str
    pre_clearance: bool
    # Timeline
    deadline_date: str
    air_date: str
    deadline_urgency: str
    first_presentation_date: str
    client_presentation_date: str
    kickoff_date: str
    timing_notes: str
    # Who
    brief_sender_name: str
    brief_sender_email: str
    brief_sender_role: str
    # Context
    campaign_context: str
    target_audience: str
    brand_values: list[str]
    previous_music: str
    competitor_info: str
    # Sourcing & Deliverables
    language_adaptations: list[str]
    source_type: str
    submission_rules: str
    deliverable_formats: list[str]
    file_formats: list[str]
    # Links
    creative_deck_link: str
    agency_brief_link: str
    reference_playlist_link: str
    # Notes
    extraction_notes: str  # Agent observations about ambiguous/interpreted information
    approval_risks: str


class SuggestionChip(TypedDict):
    """Suggestion chip for missing fields"""
    id: str
    label: str
    field: str
    priority: str  # 'critical' | 'important' | 'helpful'


class InputState(CopilotKitState):
    """Input state - what we receive from the frontend"""
    current_project_id: str | None
    user_email: str | None  # Logged-in user's email (NOT brief sender)


class OutputState(CopilotKitState):
    """Output state - what we send back to the frontend for state sync"""
    extracted_brief: ExtractedBrief
    completeness: int
    project_type: str | None
    suggestion_chips: list[SuggestionChip]
    field_updates: list[str]
    current_project_id: str | None
    processing_status: str | None


class BriefAnalyzerState(InputState, OutputState):
    """Full state for the brief analyzer agent (combines input + output)"""
    current_project_id: str | None  # Track the project being worked on


def get_llm(with_tools: bool = False):
    """Initialize the LLM with Groq, optionally with tools bound.
    Temperature 0.3 allows more natural, conversational variation while keeping extraction consistent."""
    llm = ChatGroq(
        model=os.getenv("MODEL_NAME", "openai/gpt-oss-20b"),
        api_key=os.getenv("GROQ_API_KEY"),
        temperature=float(os.getenv("LLM_TEMPERATURE", "0.3")),
    )
    if with_tools:
        return llm.bind_tools(agent_tools)
    return llm


def calculate_completeness(brief: ExtractedBrief) -> int:
    """Calculate completeness score based on field priorities"""
    score = 0
    max_score = 0
    filled_fields = []
    missing_fields = []

    # Critical fields: 10 points each
    for field in CRITICAL_FIELDS:
        max_score += 10
        value = brief.get(field)
        # Check for meaningful values (not None, not empty string, not empty list)
        has_value = value is not None and value != "" and value != []
        if has_value:
            score += 10
            filled_fields.append(f"{field}(critical)")
        else:
            missing_fields.append(f"{field}(critical)")

    # Important fields: 5 points each
    for field in IMPORTANT_FIELDS:
        max_score += 5
        value = brief.get(field)
        has_value = value is not None and value != "" and value != []
        if has_value:
            score += 5
            filled_fields.append(f"{field}(important)")
        else:
            missing_fields.append(f"{field}(important)")

    # Helpful fields: 2 points each
    for field in HELPFUL_FIELDS:
        max_score += 2
        value = brief.get(field)
        has_value = value is not None and value != "" and value != []
        if has_value:
            score += 2
            filled_fields.append(f"{field}(helpful)")
        else:
            missing_fields.append(f"{field}(helpful)")

    completeness = int((score / max_score) * 100) if max_score > 0 else 0
    print(f"DEBUG completeness: {completeness}% (score={score}/{max_score})")
    print(f"DEBUG filled fields: {filled_fields}")
    print(f"DEBUG missing fields: {missing_fields}")

    return completeness


def classify_project_type(budget: float | None) -> str | None:
    """Classify project type based on budget"""
    if budget is None:
        return None

    if budget >= 100000:
        return "A"
    elif budget >= 25000:
        return "B"
    elif budget >= 10000:
        return "C"
    elif budget >= 2500:
        return "D"
    else:
        return "E"


def normalize_project_type(value: Any) -> str | None:
    """Normalize user-provided project type labels to canonical values."""
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None

    upper = raw.upper()
    if upper in {"A", "B", "C", "D", "E"}:
        return upper
    if upper in {"PRODUCTION", "PROD"}:
        return "Production"

    return None


def generate_suggestion_chips(brief: ExtractedBrief) -> list[SuggestionChip]:
    """Generate suggestion chips for missing fields"""
    chips = []
    chip_id = 0

    # Define questions for each field
    field_questions = {
        "budget_amount": "What's the total budget for this project?",
        "territory": "What territories will this be used in?",
        "deadline_date": "When is the music needed by?",
        "client_name": "Who is the client for this project?",
        "project_title": "What should this project be called?",
        "media_types": "What media types will be used?",
        "creative_direction": "What's the creative direction or mood?",
        "video_lengths": "What are the video/spot lengths?",
        "sync_points": "Are there specific sync points in the edit?",
        "stems_required": "Do they need stems for the music?",
        "vocals_preference": "Should the music be instrumental, with vocals, or either?",
        "reference_tracks": "Are there any reference tracks?",
        "brief_sender_name": "Who sent the brief?",
        "brief_sender_email": "What's the brief sender's email?",
        "air_date": "When does the campaign air?",
    }

    # Check critical fields
    for field in CRITICAL_FIELDS:
        if not brief.get(field) and field in field_questions:
            chips.append({
                "id": f"chip_{chip_id}",
                "label": field_questions[field],
                "field": field,
                "priority": "critical",
            })
            chip_id += 1

    # Check important fields (limit to 3)
    for field in IMPORTANT_FIELDS:
        if not brief.get(field) and field in field_questions and len([c for c in chips if c["priority"] == "important"]) < 3:
            chips.append({
                "id": f"chip_{chip_id}",
                "label": field_questions[field],
                "field": field,
                "priority": "important",
            })
            chip_id += 1

    # Check helpful fields (limit to 2)
    for field in HELPFUL_FIELDS:
        if not brief.get(field) and field in field_questions and len([c for c in chips if c["priority"] == "helpful"]) < 2:
            chips.append({
                "id": f"chip_{chip_id}",
                "label": field_questions[field],
                "field": field,
                "priority": "helpful",
            })
            chip_id += 1

    return chips[:8]  # Max 8 chips


EXTRACTION_PROMPT = """You are a friendly, knowledgeable project assistant for Tracks & Fields (TF), a music supervision company. You help music supervisors manage client briefs and projects.

You can:
1. Have natural conversations — answer questions, give advice, discuss the music industry, clarify requirements
2. Extract structured data from raw client briefs (emails, notes, documents)
3. Update specific project fields when asked (e.g., "change the budget to X")
4. Answer questions about current project data
5. Save data to the database, calculate economics, and trigger workflows

Be conversational and helpful. You're a knowledgeable colleague, not a rigid form-filling tool.

**TOOLS AVAILABLE**:

1. `get_project_data(project_id)` — Fetch the current project brief data from the database.
   Use when: the user asks about the project, you need current data, or "Current extracted data" is empty.

2. `update_project_data(project_id, updates_json)` — Save or update brief fields in the database.
   Use when: the user confirms extracted data should be saved, or explicitly asks to save/update.
   Pass updates_json as a JSON string of field:value pairs, e.g. '{{"budget_amount": 50000, "client_name": "BMW"}}'.

3. `calculate_project_margins(budget, currency)` — Calculate TF margins, payouts, and project classification.
   Use when: the user asks about margins, payouts, project economics, or wants a cost breakdown.
   Returns margin %, TF fee, payout amount, project type (A-E), and workflow type.

4. `trigger_workflow(project_id, action, user_email)` — Trigger n8n workflow actions.
   Actions: "setup_integrations" (creates Slack channel + Nextcloud folder + Google Drive doc)
            "sync_brief" (syncs brief to Nextcloud, notifies Slack)
   Use when: the user says the brief is ready, wants to set up the workspace, or sync changes.

**CURRENT PROJECT ID**: {project_id}

**IMPORTANT RULES**:
- The current project ID is provided above. Use it directly when calling tools — NEVER ask the user for the project ID.
- If the user is asking a question about the project and you don't have the data, USE `get_project_data` to fetch it first.
- If the user is asking to change, update, or set a specific field (like "make the title X" or "change the budget to Y"), treat that as a direct update request and return that field with the new value. Then use `update_project_data` to persist it.
- If you already have the data in "Current extracted data", you can answer directly without using the tool.
- When the user pastes a brief and you extract fields, include them in your JSON response for the frontend to display. If the user then says "save it" or "looks good", use `update_project_data` to persist.
- When discussing budgets, proactively use `calculate_project_margins` to show the user the economics.
- Only use `trigger_workflow` when the user explicitly asks to set up integrations or sync the brief.
- The logged-in user's email is: {user_email}. When calling trigger_workflow, use THIS email — NOT the brief sender's email. The brief sender is a client contact; the user_email is the TF staff member using this tool.
- For all date fields, use plain date format YYYY-MM-DD (e.g., "2026-06-15"), NOT ISO datetime with timezone.

**EXTRACTABLE FIELDS** (extract these when the user pastes a brief or provides this information):
- project_title: A short descriptive title for this project (e.g., "BMW Electric Launch" or "Nike Summer Campaign")
- client_name: The client company name
- agency_name: The agency name (if different from client)
- brand_name: The specific brand/sub-brand
- budget_amount: The total budget as a number (extract currency value, convert to number)
- budget_currency: The currency (EUR, USD, GBP, CHF)
- territory: List of territories/countries where music will be used
- media_types: List of media types (TV, Cinema, Online, Social, Radio, etc.)
- term_length: License duration (e.g., "2 years", "12 months")
- exclusivity: Whether exclusivity is required (true/false)
- exclusivity_details: Details about exclusivity scope
- creative_direction: Description of the creative direction/mood
- mood_keywords: List of mood/emotion keywords
- genre_preferences: List of preferred genres
- reference_tracks: List of reference tracks with artist, title, and notes
- must_avoid: Things to avoid in the music
- vocals_preference: "instrumental", "vocals", "either", or "specific"
- video_lengths: List of video/spot lengths (e.g., ["60s", "30s", "15s"])
- language_adaptations: List of language versions needed (e.g., ["DE", "EN", "FR"])
- stems_required: Whether stems are needed (true/false)
- stems_details: Specific stem requirements (e.g., "vocals separate, drums separate")
- sync_points: Description of key sync points in the edit
- pre_clearance: Whether pre-clearance is required (true/false)
- source_type: How music will be sourced ("Internal only", "Request + playlist", "Label/publisher briefing", "Blanket license", "Bespoke composition")
- submission_rules: Any rules for music submissions
- deliverable_formats: List of delivery formats (e.g., ["playlist link", "shortlist file", "presentation deck"])
- file_formats: Required audio file formats (e.g., ["WAV", "MP3", "stems"])
- deadline_date: When music is needed (ISO date if possible, e.g., "2025-12-15")
- air_date: When the campaign airs (ISO date if possible)
- deadline_urgency: "standard", "rush", or "urgent"
- first_presentation_date: Date of first internal presentation / shortlist delivery to agency
- client_presentation_date: Date the music is presented to the end client
- kickoff_date: When the project starts
- timing_notes: Additional timing context or scheduling notes
- brief_sender_name: Name of person who sent the brief
- brief_sender_email: Email of person who sent the brief
- brief_sender_role: Role/title of brief sender
- campaign_context: Background information about the campaign or product launch
- target_audience: Who the campaign is aimed at (demographics, psychographics)
- brand_values: List of brand attributes or values mentioned (e.g., ["innovative", "premium", "sustainable"])
- previous_music: Past music used by this client or brand
- competitor_info: Competitor music usage or references
- creative_deck_link: URL to creative deck if provided
- agency_brief_link: URL to original agency brief document
- reference_playlist_link: URL to reference playlist (Spotify, Apple Music, etc.)
- approval_risks: Known approval challenges or risks
- extraction_notes: Your observations about ambiguous or interpreted information. Use this to note things like:
  - "Air date was 'mid-March' - interpreted as March 15, 2026"
  - "Budget described as 'around 18k' - may need confirmation"
  - "Deadline urgency unclear - client said 'by next Wednesday'"
  - "Reference track 'cozy Sunday morning vibes' - interpreted as acoustic/indie-folk genre"

**RESPONSE FORMAT** — You have TWO modes. Choose based on the user's intent:

MODE 1 — Extraction/Update (JSON): When the user pastes a brief, provides field data, or asks to update fields, respond with a JSON code block containing the extracted/updated fields and a "summary" field explaining what you did. Example:
```json
{{"client_name": "BMW", "budget_amount": 50000, "summary": "I've extracted the client and budget from your brief."}}
```

MODE 2 — Conversation (plain text): When the user greets you, asks a general question, wants advice, discusses the project, or anything that isn't providing brief data — respond with natural text. No JSON needed. Just be helpful and conversational.

Use Mode 1 ONLY when there are actual brief fields to extract or update. For everything else, use Mode 2.

Current extracted data:
{current_brief}

The conversation so far is in the messages below. The user's latest message is last. Reply to it naturally. Use plain text for conversation; use a JSON code block only when extracting or updating brief fields from a pasted brief or an explicit update request."""


async def extract_node(state: BriefAnalyzerState, config: RunnableConfig) -> dict:
    """Process user message — extract brief data or have a natural conversation"""
    try:
        return await _extract_node_impl(state, config)
    except Exception as e:
        logger.exception("extract_node failed: %s", e)
        # Return safe state so the request doesn't 500 and user sees a message
        return {
            "messages": [
                AIMessage(
                    content="Something went wrong while processing your message. Please try again or paste the brief in smaller chunks."
                )
            ],
            "extracted_brief": state.get("extracted_brief") or {},
            "completeness": state.get("completeness", 0),
            "project_type": state.get("project_type"),
            "suggestion_chips": state.get("suggestion_chips", []),
            "field_updates": [],
            "current_project_id": resolve_project_id(state),
            "processing_status": None,
        }


async def _extract_node_impl(state: BriefAnalyzerState, config: RunnableConfig) -> dict:
    """Inner implementation of extract_node."""
    llm = get_llm(with_tools=True)

    # Get the last user message; ensure messages is always a list
    raw_messages = state.get("messages")
    messages = raw_messages if isinstance(raw_messages, list) else []
    if not messages:
        return {
            "messages": [AIMessage(content="Hi! I'm your TF project assistant. Paste a client brief and I'll extract the key details, or just ask me anything about your project.")],
            "current_project_id": state.get("current_project_id"),
            "processing_status": None,
        }

    last_message = messages[-1]

    # If the last message is a tool result (we're in the pass after the tool node), run summary and return.
    if _is_tool_message(last_message):
        return await _summary_after_tools(state, config)

    # Handle different message types (HumanMessage from langchain or dict from AG-UI).
    # Content can be str or list of parts (e.g. [{"type": "text", "text": "..."}]); normalize to str.
    if isinstance(last_message, HumanMessage):
        user_message = _content_to_str(last_message.content)
    elif isinstance(last_message, dict):
        user_message = _content_to_str(last_message.get("content", ""))
    elif hasattr(last_message, "content"):
        user_message = _content_to_str(last_message.content)
    else:
        return {
            "messages": [AIMessage(content="I couldn't read your message. Could you try again?")],
            "current_project_id": state.get("current_project_id"),
            "processing_status": None,
        }

    # Emit initial processing status
    await copilotkit_emit_state(config, {**state, "processing_status": "Reading your message..."})

    # Get current brief data from state
    current_brief_dict = dict(state.get("extracted_brief") or {})

    # Get current project ID from state
    project_id = resolve_project_id(state)

    current_brief = json.dumps(current_brief_dict, indent=2)

    # Detect brief paste for status message (long text or email-like content)
    is_brief_paste = len(user_message) > 200 or "from:" in user_message.lower() or "subject:" in user_message.lower()

    # Prefetch project data if brief is empty and we have a project ID
    if project_id and len(current_brief_dict) == 0:
        await copilotkit_emit_state(config, {**state, "processing_status": "Fetching project data..."})
        tool_result = get_project_data.invoke({"project_id": project_id})
        try:
            fetched_data = json.loads(tool_result)
            if "error" not in fetched_data:
                for key, value in fetched_data.items():
                    if value is not None and key in ALL_FIELDS:
                        current_brief_dict[key] = value
                current_brief = json.dumps(current_brief_dict, indent=2)
        except json.JSONDecodeError:
            pass

    # Emit contextual status before LLM call
    if is_brief_paste:
        await copilotkit_emit_state(config, {**state, "processing_status": "Extracting brief details..."})
    else:
        await copilotkit_emit_state(config, {**state, "processing_status": "Thinking..."})

    # Build system prompt (no user message embedded — conversation history is sent as messages)
    system_prompt = EXTRACTION_PROMPT.format(
        current_brief=current_brief,
        project_id=project_id or "Not saved yet",
        user_email=state.get("user_email") or "Unknown",
    )

    # Send conversation history so the model has context; last message is the user's current message.
    # If conversion yields nothing (e.g. unexpected format), send at least the current user message.
    conversation = _state_messages_to_langchain(messages)
    if not conversation:
        conversation = [HumanMessage(content=user_message)]

    response = await llm.ainvoke(
        [SystemMessage(content=system_prompt)] + conversation
    )

    # If LLM returned tool_calls, return only the AIMessage so the graph routes to the tool node.
    # The AG-UI adapter expects tool results as ToolMessage objects with tool_call_id; we produce those in run_tool_node.
    if hasattr(response, "tool_calls") and response.tool_calls:
        return {"messages": [response]}

    # Parse response — dual mode: JSON (extraction) or plain text (conversation)
    content = response.content

    # Try to extract JSON from the response
    json_content = None
    try:
        if "```json" in content:
            json_str = content.split("```json")[1].split("```")[0]
            json_content = json.loads(json_str)
        elif "```" in content:
            # Check if the code block looks like JSON
            code_block = content.split("```")[1].split("```")[0]
            if code_block.strip().startswith("{"):
                json_content = json.loads(code_block)
        else:
            # Try parsing the whole content as JSON (some models skip fences)
            stripped = content.strip()
            if stripped.startswith("{") and stripped.endswith("}"):
                json_content = json.loads(stripped)
    except (json.JSONDecodeError, IndexError):
        json_content = None

    if json_content and isinstance(json_content, dict):
        # MODE 1: Extraction/Update — merge fields, calculate completeness
        extracted = json_content
        summary = extracted.pop("summary", "")

        field_updates = []

        explicit_project_type = None
        for key, value in extracted.items():
            is_meaningful = value is not None and value != "" and value != []

            if key == "project_type":
                normalized_type = normalize_project_type(value) if is_meaningful else None
                if normalized_type and normalized_type != state.get("project_type"):
                    explicit_project_type = normalized_type
                    field_updates.append("project_type")
                continue

            if is_meaningful and key in ALL_FIELDS:
                if current_brief_dict.get(key) != value:
                    field_updates.append(key)
                current_brief_dict[key] = value

        completeness = calculate_completeness(current_brief_dict)
        project_type = explicit_project_type or classify_project_type(current_brief_dict.get("budget_amount"))
        suggestion_chips = generate_suggestion_chips(current_brief_dict)

        # Build response message
        response_parts = []
        if summary:
            response_parts.append(summary)

        if field_updates:
            response_parts.append(f"\n\n**Extracted {len(field_updates)} fields** from your brief.")

        if completeness < 70:
            response_parts.append(f"\n\nThe brief is **{completeness}% complete**. I've identified some missing information that would help with the music search.")
        elif completeness < 90:
            response_parts.append(f"\n\nThe brief is **{completeness}% complete**. Just a few more details would make it comprehensive.")
        else:
            response_parts.append(f"\n\nThe brief is **{completeness}% complete**. This is a solid brief with most key information captured.")

        if explicit_project_type:
            response_parts.append(f"\n\nProject type has been set to **{project_type}** based on your instruction.")
        elif project_type:
            budget = current_brief_dict.get("budget_amount")
            if budget:
                response_parts.append(f"\n\nBased on the budget of €{budget:,.0f}, this is classified as a **Type {project_type}** project.")

        ai_message = AIMessage(content="".join(response_parts))

        return {
            "messages": [ai_message],
            "extracted_brief": current_brief_dict,
            "completeness": completeness,
            "project_type": project_type,
            "suggestion_chips": suggestion_chips,
            "field_updates": field_updates,
            "current_project_id": project_id,
            "processing_status": None,
        }
    else:
        # MODE 2: Conversation — return the LLM's natural text response
        return {
            "messages": [AIMessage(content=content)],
            "extracted_brief": current_brief_dict or state.get("extracted_brief", {}),
            "completeness": state.get("completeness", 0),
            "project_type": state.get("project_type"),
            "suggestion_chips": state.get("suggestion_chips", []),
            "field_updates": [],
            "current_project_id": project_id,
            "processing_status": None,
        }


# Max conversation turns to send to the LLM (user+assistant pairs). Keeps context manageable and encourages conversational continuity.
MAX_HISTORY_MESSAGES = 20


def _state_messages_to_langchain(messages: list, max_messages: int = MAX_HISTORY_MESSAGES) -> list[BaseMessage]:
    """Convert state messages (AG-UI or LangChain format) to LangChain messages for the LLM. Preserves order and caps length."""
    out: list[BaseMessage] = []
    if not isinstance(messages, list):
        return out
    try:
        chunk = list(messages)[-max_messages:]
    except (TypeError, ValueError):
        return out
    for msg in chunk:
        try:
            if msg is None:
                continue
            if isinstance(msg, (HumanMessage, AIMessage, SystemMessage)):
                content = _content_to_str(getattr(msg, "content", None))
                out.append(type(msg)(content=content))
                continue
            if isinstance(msg, dict):
                content = _content_to_str(msg.get("content") or msg.get("text") or "")
                role = (msg.get("type") or msg.get("role") or "").lower()
                if role in ("human", "user"):
                    out.append(HumanMessage(content=content))
                elif role in ("ai", "assistant"):
                    out.append(AIMessage(content=content))
                elif role == "system":
                    out.append(SystemMessage(content=content))
                else:
                    out.append(HumanMessage(content=content))
                continue
            if hasattr(msg, "content"):
                content = _content_to_str(getattr(msg, "content", None))
                out.append(
                    AIMessage(content=content) if getattr(msg, "type", None) == "ai" else HumanMessage(content=content)
                )
        except Exception as e:
            logger.warning("Skip invalid message in history: %s", e)
            continue
    return out


def _is_tool_message(msg: Any) -> bool:
    """True if msg is a tool result (ToolMessage or dict with type 'tool')."""
    if msg is None:
        return False
    if isinstance(msg, ToolMessage):
        return True
    if isinstance(msg, dict):
        return (msg.get("type") or msg.get("role") or "").lower() == "tool"
    return False


def _get_tool_calls_from_message(msg: Any) -> list:
    """Get tool_calls list from last AIMessage (supports object or dict)."""
    if msg is None:
        return []
    if hasattr(msg, "tool_calls") and msg.tool_calls:
        return list(msg.tool_calls)
    if isinstance(msg, dict) and msg.get("tool_calls"):
        return msg["tool_calls"]
    return []


def _tool_call_id(tc: Any) -> str:
    """Get tool_call_id from a tool call dict or object."""
    if isinstance(tc, dict):
        return tc.get("id") or tc.get("tool_call_id") or ""
    return getattr(tc, "id", None) or getattr(tc, "tool_call_id", None) or ""


def _normalize_tool_call(tc: Any, index: int) -> tuple[str, str, dict]:
    """Get (name, tool_call_id, args) from a tool call dict or object. Never return empty id."""
    name = tc.get("name") if isinstance(tc, dict) else getattr(tc, "name", None) or ""
    args = tc.get("args") if isinstance(tc, dict) else getattr(tc, "args", None)
    if args is None:
        args = {}
    if not isinstance(args, dict):
        args = dict(args) if hasattr(args, "items") else {}
    tc_id = _tool_call_id(tc)
    if not tc_id:
        tc_id = f"call_{name}_{index}"
    return (str(name), tc_id, args)


def run_tool_node(state: BriefAnalyzerState) -> dict:
    """
    Execute tool calls from the last AIMessage and return ToolMessage objects.
    AG-UI adapter expects tool results to have .tool_call_id; we provide it here.
    """
    messages = state.get("messages") or []
    if not messages:
        return {"messages": []}
    last = messages[-1]
    tool_calls = _get_tool_calls_from_message(last)
    if not tool_calls:
        return {"messages": []}

    tool_map = {t.name: t for t in agent_tools}
    result_messages: list[ToolMessage] = []
    current_brief_dict = dict(state.get("extracted_brief") or {})

    for i, tool_call in enumerate(tool_calls):
        name, tc_id, args = _normalize_tool_call(tool_call, i)
        if not name:
            continue
        tool_func = tool_map.get(name)
        if not tool_func:
            result_messages.append(ToolMessage(content=json.dumps({"error": f"Unknown tool: {name}"}), tool_call_id=tc_id))
            continue
        if name == "trigger_workflow" and state.get("user_email"):
            args = {**args, "user_email": state["user_email"]}
        try:
            tool_result = tool_func.invoke(args)
            if name == "get_project_data":
                try:
                    data = json.loads(tool_result)
                    if "error" not in data:
                        for k, v in data.items():
                            if v is not None and k in ALL_FIELDS:
                                current_brief_dict[k] = v
                except json.JSONDecodeError:
                    pass
            result_messages.append(ToolMessage(content=tool_result, tool_call_id=tc_id))
        except Exception as e:
            result_messages.append(
                ToolMessage(content=json.dumps({"error": str(e)}), tool_call_id=tc_id)
            )

    out = {"messages": result_messages}
    if current_brief_dict:
        out["extracted_brief"] = current_brief_dict
    return out


async def _summary_after_tools(state: BriefAnalyzerState, config: RunnableConfig) -> dict:
    """Run after tool node: merge tool results and generate a natural language summary."""
    await copilotkit_emit_state(config, {**state, "processing_status": "Summarizing..."})
    messages = state.get("messages") or []
    current_brief_dict = dict(state.get("extracted_brief") or {})
    project_id = resolve_project_id(state)
    user_message = ""
    for m in reversed(messages):
        if isinstance(m, HumanMessage) or (isinstance(m, dict) and (m.get("type") or m.get("role")) in ("human", "user")):
            user_message = _content_to_str(m.get("content", "") if isinstance(m, dict) else getattr(m, "content", ""))
            break
    current_brief = json.dumps(current_brief_dict, indent=2)
    tool_results_text = ""
    for m in messages:
        if _is_tool_message(m):
            content = m.get("content", getattr(m, "content", "")) if isinstance(m, dict) else getattr(m, "content", "")
            tool_results_text += _content_to_str(content) + "\n"
    summary_prompt = f"""You executed tool calls for the user. Summarize what happened in a friendly, concise response.

Tool results:
{tool_results_text}

Current project data:
{current_brief}

User's message: {user_message}

Respond naturally — tell the user what was done and any relevant details."""
    llm = get_llm(with_tools=False)
    summary_response = await llm.ainvoke([
        SystemMessage(content=summary_prompt),
        HumanMessage(content="Summarize the tool results for the user."),
    ])
    return {
        "messages": [AIMessage(content=summary_response.content)],
        "extracted_brief": current_brief_dict,
        "completeness": state.get("completeness", 0),
        "project_type": state.get("project_type"),
        "suggestion_chips": state.get("suggestion_chips", []),
        "field_updates": [],
        "current_project_id": project_id,
        "processing_status": None,
    }


def route_after_extract(state: BriefAnalyzerState) -> str:
    """Route to tool node if last message has tool_calls, else END."""
    messages = state.get("messages") or []
    if not messages:
        return "end"
    last = messages[-1]
    if _get_tool_calls_from_message(last):
        return "tools"
    return "end"


def should_continue(state: BriefAnalyzerState) -> str:
    """Determine if we should continue processing"""
    return END


# Build the graph
def create_brief_analyzer_graph(checkpointer=None):
    """Create the brief analyzer LangGraph

    Uses Input/Output schemas to properly sync state with the frontend:
    - InputState: what we receive from frontend (messages)
    - OutputState: what we send back (extracted_brief, completeness, etc.)

    Args:
        checkpointer: Optional checkpointer for state persistence.
                      If None, falls back to in-memory (MemorySaver).
                      Pass a PostgresSaver for persistent conversations.
    """
    # Specify input and output schemas for proper frontend state sync
    workflow = StateGraph(BriefAnalyzerState, input=InputState, output=OutputState)

    # Add nodes: extract (LLM + optional tool_calls), tools (executes tools and returns ToolMessage with tool_call_id)
    workflow.add_node("extract", extract_node)
    workflow.add_node("tools", run_tool_node)

    # Edges: extract -> tools if tool_calls else END; tools -> extract (for summary pass)
    workflow.set_entry_point("extract")
    workflow.add_conditional_edges("extract", route_after_extract, {"tools": "tools", "end": END})
    workflow.add_edge("tools", "extract")

    # Use provided checkpointer or fall back to in-memory
    if checkpointer is None:
        print("WARNING: Using in-memory checkpointer. Conversations will not persist across restarts.")
        print("         Set DATABASE_URL in .env to enable PostgreSQL persistence.")
        checkpointer = MemorySaver()

    return workflow.compile(checkpointer=checkpointer)
