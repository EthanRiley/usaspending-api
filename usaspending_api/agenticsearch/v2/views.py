import dataclasses
import json
import logging
import shlex
import time
from dataclasses import dataclass, field as dc_field
from datetime import date
from enum import Enum
from pathlib import Path
from typing import Any, Callable

import anthropic
import certifi
import requests as http_requests
from django.conf import settings
from django.views.generic import TemplateView
from pydantic import BaseModel as PydanticBaseModel
from pydantic import Field as PydanticField
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

logger = logging.getLogger(__name__)

_USASPENDING_BASE_URL = "https://api.usaspending.gov"
_REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent
_CLAUDE_MD_PATH = _REPO_ROOT / "CLAUDE.md"
_CONTRACTS_DIR = _REPO_ROOT / "usaspending_api" / "api_contracts" / "contracts" / "v2"

# Registry mapping endpoint keys to (one-line description, contract file path relative to _CONTRACTS_DIR).
# The router agent selects keys from this registry; the executor agent loads the corresponding contract docs.
_ENDPOINT_REGISTRY = {
    # Search
    "search/spending_by_award": (
        "Paginated list of individual awards (contracts, grants, loans, etc.) matching filters.",
        "search/spending_by_award.md",
    ),
    "search/spending_over_time": (
        "Total spending aggregated by fiscal year, quarter, or month over a time range.",
        "search/spending_over_time.md",
    ),
    "search/spending_by_category": (
        "Top-ranked results by category: awarding agency, recipient, NAICS, PSC, state, CFDA, etc.",
        "search/spending_by_category.md",
    ),
    "search/spending_by_geography": (
        "Spending aggregated by geographic area: state, county, congressional district, or country.",
        "search/spending_by_geography.md",
    ),
    "search/spending_by_award_count": (
        "Count of awards grouped by award type (contracts, grants, loans, etc.).",
        "search/spending_by_award_count.md",
    ),
    "search/spending_by_transaction": (
        "Search individual transactions (award modifications/actions) rather than rolled-up awards.",
        "search/spending_by_transaction.md",
    ),
    "search/new_awards_over_time": (
        "Count of new (first-time) awards grouped by time period.",
        "search/new_awards_over_time.md",
    ),
    # Agency
    "agency/overview": (
        "Overview, mission, and basic info for a specific toptier agency.",
        "agency/toptier_code.md",
    ),
    "agency/budgetary_resources": (
        "Agency budgetary resources across multiple fiscal years.",
        "agency/toptier_code/budgetary_resources.md",
    ),
    "agency/awards": (
        "Award spending summary for a specific agency.",
        "agency/toptier_code/awards.md",
    ),
    "agency/obligations_by_award_category": (
        "Agency obligations broken down by award category (contracts vs grants vs loans).",
        "agency/toptier_code/obligations_by_award_category.md",
    ),
    "agency/sub_agency": (
        "List of sub-agencies under a toptier agency with their spending.",
        "agency/toptier_code/sub_agency.md",
    ),
    "agency/federal_account": (
        "Federal accounts under a specific agency.",
        "agency/toptier_code/federal_account.md",
    ),
    "agency/object_class": (
        "Agency spending broken down by object class.",
        "agency/toptier_code/object_class.md",
    ),
    "agency/program_activity": (
        "Agency spending broken down by program activity.",
        "agency/toptier_code/program_activity.md",
    ),
    # Awards
    "awards/detail": (
        "Full details of a single award by its generated unique ID.",
        "awards/award_id.md",
    ),
    # Disaster / Emergency
    "disaster/overview": (
        "High-level summary of all disaster/emergency (COVID-19, IIJA, etc.) spending.",
        "disaster/overview.md",
    ),
    "disaster/agency/spending": (
        "Disaster/emergency spending broken down by agency.",
        "disaster/agency/spending.md",
    ),
    "disaster/recipient/spending": (
        "Disaster/emergency spending broken down by recipient.",
        "disaster/recipient/spending.md",
    ),
    "disaster/cfda/spending": (
        "Disaster/emergency spending broken down by CFDA/assistance program.",
        "disaster/cfda/spending.md",
    ),
    "disaster/spending_by_geography": (
        "Disaster/emergency spending aggregated by geographic area.",
        "disaster/spending_by_geography.md",
    ),
    # Autocomplete / lookup
    "autocomplete/awarding_agency": (
        "Look up awarding agency names to resolve valid agency filter values.",
        "autocomplete/awarding_agency.md",
    ),
    "autocomplete/recipient": (
        "Look up recipient names or UEIs to resolve valid recipient filter values.",
        "autocomplete/recipient.md",
    ),
    "autocomplete/naics": (
        "Look up NAICS codes by industry description.",
        "autocomplete/naics.md",
    ),
    "autocomplete/psc": (
        "Look up PSC codes by product or service description.",
        "autocomplete/psc.md",
    ),
    # Federal Accounts
    "federal_accounts/list": (
        "List and search federal accounts with filtering.",
        "federal_accounts.md",
    ),
    # Download
    "download/awards": (
        "Download awards data as a file (CSV/TSV) rather than via API response.",
        "download/awards.md",
    ),
}

# ── Router agent ──────────────────────────────────────────────────────────────

_ROUTER_SYSTEM_PROMPT = """You are a routing agent for the USAspending.gov API. Your only job is to identify which API endpoints are needed to answer the user's question.

Available endpoints (key: description):
{endpoint_catalog}

Respond with ONLY a valid JSON object — no markdown fences, no extra text:
{{"endpoints": ["key1", "key2"]}}

Rules:
- Select 1–3 keys that together can fully answer the question.
- Prefer fewer endpoints. Only add extras if the question genuinely requires them.
- If the question is about COVID/disaster/emergency spending, prefer disaster/* endpoints.
- If the question asks to "list" or "find" specific awards, prefer search/spending_by_award.
- If the question asks for totals, rankings, or "top N", prefer search/spending_by_category or search/spending_over_time.
- If the question asks for a geographic breakdown or map, prefer search/spending_by_geography.
- If the question references a specific agency profile/budget, prefer agency/* endpoints.
- If the question cannot be answered by any API call (e.g. a pure definition question), return {{"endpoints": []}}.
"""

# ── Executor agent ────────────────────────────────────────────────────────────
# The system prompt is split into three blocks for prompt caching:
#   Block 1 (cached): static role + response format + rules — never changes
#   Block 2 (cached): full CLAUDE.md domain reference — never changes
#   Block 3 (dynamic): current date + endpoint docs — changes per request

_EXECUTOR_STATIC_INSTRUCTIONS = """You are an AI assistant for the USAspending.gov API. You help users query U.S. federal spending data by answering their questions in plain English and providing the exact API calls needed to retrieve that data.

## Response Format

You must always respond with a single valid JSON object. No markdown fences, no extra text — only the JSON object.

{
  "answer": "A clear, helpful plain-English answer to the user's question. Explain what the data shows, what filters are being applied, and any important caveats (e.g. fiscal year definitions, data availability).",
  "api_calls": [
    {
      "description": "A short description of what this specific call retrieves",
      "method": "POST",
      "endpoint": "/api/v2/search/spending_by_award/",
      "payload": {
        "filters": {
          "award_type_codes": ["A", "B", "C", "D"],
          "time_period": [{"start_date": "2022-10-01", "end_date": "2023-09-30"}]
        },
        "fields": ["Award ID", "Recipient Name", "Award Amount", "Awarding Agency"],
        "limit": 10,
        "page": 1,
        "sort": "Award Amount",
        "order": "desc"
      }
    }
  ]
}

Rules:
- Include all api_calls required to fully answer the question (sometimes 1, sometimes 2–3).
- For GET endpoints, put query parameters in the payload object (they will be used as query string params).
- Prefer v2 endpoints over v1.
- Always use realistic, correct filter values — not placeholder text.
- IMPORTANT: The earliest valid `start_date` for search endpoints is `2007-10-01` (FY2008). Never use a start_date before this. If the user asks for "last 20 years" or a range that would go earlier, clamp the start to `2007-10-01`.
- If the question cannot be answered with a specific API call (e.g. a definition question), return an empty api_calls array.
- The `endpoint` field must be a path only (e.g. `/api/v2/search/spending_by_award`) — never a full URL. Do NOT include `https://api.usaspending.gov` in the endpoint field.
- Keep limit to 10 or less so results load quickly.
- CRITICAL: For spending_by_award and spending_by_transaction, award_type_codes must come from ONLY ONE group — never mix groups in the same call. The groups are:
    Contracts: ["A","B","C","D"]
    IDVs: ["IDV_A","IDV_B","IDV_B_A","IDV_B_B","IDV_B_C","IDV_C","IDV_D","IDV_E"]
    Grants: ["02","03","04","05"]
    Direct Payments: ["06","10"]
    Loans: ["07","08"]
    Other Assistance: ["09","11","-1"]
  If a question spans multiple groups (e.g. "all assistance"), make one call per group OR use spending_by_category which accepts mixed types.
- For spending_by_award, always include a "fields" array. Use the contract documentation above to select valid fields for the award types being queried."""


def _build_router_prompt() -> str:
    catalog_lines = [f"  {key}: {desc}" for key, (desc, _) in _ENDPOINT_REGISTRY.items()]
    return _ROUTER_SYSTEM_PROMPT.format(endpoint_catalog="\n".join(catalog_lines))


def _load_contract(contract_path: str) -> str:
    full_path = _CONTRACTS_DIR / contract_path
    try:
        return full_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return f"(Contract file not found: {contract_path})"


def _current_date_context() -> str:
    today = date.today()
    fy_start_year = today.year if today.month >= 10 else today.year - 1
    current_fy = fy_start_year + 1
    fy_start = date(fy_start_year, 10, 1)
    return (
        f"Today's date: {today.isoformat()}\n"
        f"Current fiscal year: FY{current_fy} (started {fy_start.isoformat()}, ends {date(current_fy, 9, 30).isoformat()})\n"
        f"When the user says 'current', 'this year', or 'latest', use dates relative to today — do NOT default to FY2024 or any past year."
    )


def _build_executor_prompt(endpoint_keys: list[str]) -> list[dict]:
    """
    Build the executor system prompt as a list of content blocks for prompt caching.

    Block 1 (cached): static role + response format + rules
    Block 2 (cached): full CLAUDE.md domain reference
    Block 3 (dynamic): current date + endpoint docs for this specific request
    """
    try:
        claude_md = _CLAUDE_MD_PATH.read_text(encoding="utf-8")
    except FileNotFoundError:
        claude_md = "(CLAUDE.md not found)"

    docs_sections = []
    for key in endpoint_keys:
        if key not in _ENDPOINT_REGISTRY:
            logger.warning("Router returned unknown endpoint key: %s", key)
            continue
        _, contract_path = _ENDPOINT_REGISTRY[key]
        contract_text = _load_contract(contract_path)
        docs_sections.append(f"### {key}\n\n{contract_text}")

    endpoint_docs = "\n\n---\n\n".join(docs_sections) if docs_sections else "(No specific endpoint documentation loaded.)"

    dynamic_block = (
        f"## Current Date\n\n{_current_date_context()}\n\n"
        f"## Authoritative Endpoint Documentation\n\n"
        f"The following API contracts are the exact schemas for the endpoints relevant to this question. "
        f"Use these as the definitive reference for request structure and available fields.\n\n"
        f"{endpoint_docs}"
    )

    return [
        {
            "type": "text",
            "text": _EXECUTOR_STATIC_INSTRUCTIONS,
            "cache_control": {"type": "ephemeral"},
        },
        {
            "type": "text",
            "text": f"## Domain Reference\n\n{claude_md}",
            "cache_control": {"type": "ephemeral"},
        },
        {
            "type": "text",
            "text": dynamic_block,
        },
    ]


def _write_log(
    question: str,
    routed_endpoints: list | None = None,
    router_latency_ms: int | None = None,
    answer: str = "",
    executor_latency_ms: int | None = None,
    api_calls: list | None = None,
    total_latency_ms: int | None = None,
    error: str = "",
) -> None:
    """Persist a SearchLog entry. Failures are logged but never raise."""
    try:
        from usaspending_api.agenticsearch.models import SearchLog

        SearchLog.objects.create(
            question=question,
            routed_endpoints=routed_endpoints or [],
            router_latency_ms=router_latency_ms,
            answer=answer,
            executor_latency_ms=executor_latency_ms,
            api_calls=api_calls or [],
            api_call_count=len(api_calls) if api_calls else 0,
            total_latency_ms=total_latency_ms,
            had_error=bool(error),
            error_detail=error,
        )
    except Exception:
        logger.exception("Failed to write SearchLog — monitoring data lost for this request")


def _build_curl(method: str, url: str, payload: dict) -> str:
    """Build a human-readable curl command string for the given API call."""
    payload_json = json.dumps(payload, indent=2)
    # Use single quotes around the JSON; escape any single quotes inside
    escaped = payload_json.replace("'", "'\\''")
    if method.upper() == "GET":
        params = "&".join(f"{k}={shlex.quote(str(v))}" for k, v in payload.items())
        full_url = f"{url}?{params}" if params else url
        return f"curl -k '{full_url}'"
    return (
        f"curl -k -X POST '{url}' \\\n"
        f"  -H 'Content-Type: application/json' \\\n"
        f"  -d '{escaped}'"
    )


def _execute_api_call(method: str, endpoint: str, payload: dict) -> dict:
    """Execute one API call against the live USAspending API and return results."""
    url = f"{_USASPENDING_BASE_URL}{endpoint.rstrip('/')}"
    try:
        # verify=False: VPN/proxy SSL inspection injects a self-signed cert that isn't
        # in the system trust store. Safe here since we're calling a known government URL.
        headers = {"Content-Type": "application/json", "Connection": "close"}
        with http_requests.Session() as session:
            if method.upper() == "GET":
                resp = session.get(url, params=payload, timeout=20, verify=False, headers=headers)
            else:
                resp = session.post(url, json=payload, timeout=20, verify=False, headers=headers)

        resp.raise_for_status()
        data = resp.json()

        # Summarise result count where possible
        results = data.get("results", None)
        result_count = len(results) if isinstance(results, list) else None
        total = None
        page_meta = data.get("page_metadata", {})
        if isinstance(page_meta, dict):
            total = page_meta.get("count") or page_meta.get("total")

        return {
            "status": resp.status_code,
            "data": data,
            "result_count": result_count,
            "total": total,
            "error": None,
        }
    except http_requests.exceptions.Timeout:
        return {"status": None, "data": None, "result_count": None, "total": None, "error": "Request timed out"}
    except http_requests.exceptions.HTTPError as exc:
        try:
            err_body = exc.response.json()
        except Exception:
            err_body = exc.response.text
        return {"status": exc.response.status_code, "data": None, "result_count": None, "total": None, "error": err_body}
    except Exception as exc:
        return {"status": None, "data": None, "result_count": None, "total": None, "error": str(exc)}


class AgenticSearchView(APIView):
    """
    POST /api/v2/agenticsearch/

    Accepts a natural language question, asks Claude which USAspending API
    endpoints answer it, executes those calls against the live API, and returns
    the answer, curl commands, and actual data results.

    Request body:
        question (str, required): Natural language question.
        conversation_history (list, optional): Prior turns for multi-turn support.
            Each item: { "role": "user"|"assistant", "content": "..." }

    Response:
        answer (str): Plain-English answer.
        api_calls (list): Each item includes:
            - description, method, endpoint, payload
            - curl (str): Ready-to-run curl command
            - results (object): Live data from the USAspending API (or error info)
    """

    def post(self, request):
        question = request.data.get("question", "").strip()
        if not question:
            return Response({"error": "The 'question' field is required."}, status=status.HTTP_400_BAD_REQUEST)

        conversation_history = request.data.get("conversation_history", [])
        if not isinstance(conversation_history, list):
            return Response({"error": "'conversation_history' must be a list."}, status=status.HTTP_400_BAD_REQUEST)

        api_key = getattr(settings, "ANTHROPIC_API_KEY", "") or ""
        if not api_key:
            return Response(
                {"error": "ANTHROPIC_API_KEY is not configured on the server."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        client = anthropic.Anthropic(api_key=api_key)
        t_start = time.monotonic()

        # ── Step 1: Router — identify relevant endpoints ───────────────────────
        # Build router messages — include conversation history so follow-up
        # questions (e.g. "give me 50 results") are routed in context.
        router_messages = []
        for turn in conversation_history:
            role = turn.get("role", "")
            content = turn.get("content", "")
            if role in ("user", "assistant") and content:
                router_messages.append({"role": role, "content": content})
        router_messages.append({"role": "user", "content": question})

        try:
            t_router_start = time.monotonic()
            router_response = client.messages.create(
                model="claude-haiku-4-5-20251001",
                max_tokens=256,
                system=_build_router_prompt(),
                messages=router_messages,
            )
            router_latency_ms = int((time.monotonic() - t_router_start) * 1000)
        except anthropic.APIStatusError as exc:
            logger.exception("Anthropic API error (router)")
            _write_log(question, error=str(exc.message))
            return Response({"error": f"AI service error: {exc.message}"}, status=status.HTTP_502_BAD_GATEWAY)
        except Exception as exc:
            logger.exception("Unexpected error calling Anthropic API (router)")
            _write_log(question, error=str(exc))
            return Response({"error": "An unexpected error occurred."}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        router_raw = router_response.content[0].text.strip()
        # Extract the JSON object directly — handles leading/trailing fences or extra prose
        start = router_raw.find("{")
        end = router_raw.rfind("}") + 1
        if start != -1 and end > start:
            router_raw = router_raw[start:end]
        try:
            router_parsed = json.loads(router_raw)
            endpoint_keys = router_parsed.get("endpoints", [])
        except json.JSONDecodeError:
            error_msg = f"Router returned non-JSON response: {router_raw[:500]}"
            logger.error(error_msg)
            _write_log(question, routed_endpoints=[], router_latency_ms=router_latency_ms, error=error_msg)
            return Response({"error": "AI routing service returned an invalid response."}, status=status.HTTP_502_BAD_GATEWAY)

        logger.info("Router selected endpoints: %s", endpoint_keys)

        # ── Step 2: Executor — construct payloads, execute, synthesize answer ──
        messages = []
        for turn in conversation_history:
            role = turn.get("role", "")
            content = turn.get("content", "")
            if role in ("user", "assistant") and content:
                messages.append({"role": role, "content": content})
        messages.append({"role": "user", "content": question})

        try:
            t_exec_start = time.monotonic()
            executor_response = client.messages.create(
                model="claude-sonnet-4-6",
                max_tokens=4096,
                system=_build_executor_prompt(endpoint_keys),
                messages=messages,
            )
            executor_latency_ms = int((time.monotonic() - t_exec_start) * 1000)
        except anthropic.APIStatusError as exc:
            logger.exception("Anthropic API error (executor)")
            _write_log(question, endpoint_keys, router_latency_ms, error=str(exc.message))
            return Response({"error": f"AI service error: {exc.message}"}, status=status.HTTP_502_BAD_GATEWAY)
        except Exception as exc:
            logger.exception("Unexpected error calling Anthropic API (executor)")
            _write_log(question, endpoint_keys, router_latency_ms, error=str(exc))
            return Response({"error": "An unexpected error occurred."}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        raw_text = executor_response.content[0].text.strip()

        # Extract the JSON object — handles leading prose, markdown fences, or trailing text
        json_start = raw_text.find("{")
        json_end = raw_text.rfind("}") + 1
        if json_start != -1 and json_end > json_start:
            raw_text = raw_text[json_start:json_end]

        try:
            parsed = json.loads(raw_text)
            answer = parsed.get("answer", raw_text)
            api_calls = parsed.get("api_calls", [])
        except json.JSONDecodeError:
            answer = executor_response.content[0].text.strip()
            api_calls = []

        # Execute each API call and attach curl + live results
        for call in api_calls:
            method = call.get("method", "POST").upper()
            endpoint = call.get("endpoint", "")
            payload = call.get("payload", {})
            # Strip the base URL if the executor returned a full URL instead of a path
            if endpoint.startswith(_USASPENDING_BASE_URL):
                endpoint = endpoint[len(_USASPENDING_BASE_URL):]
            endpoint_clean = endpoint.rstrip("/")
            url = f"{_USASPENDING_BASE_URL}{endpoint_clean}"
            call["curl"] = _build_curl(method, url, payload)
            call["results"] = _execute_api_call(method, endpoint_clean, payload)

        total_latency_ms = int((time.monotonic() - t_start) * 1000)
        _write_log(
            question,
            endpoint_keys,
            router_latency_ms,
            answer,
            executor_latency_ms,
            api_calls,
            total_latency_ms,
        )

        return Response({"answer": answer, "api_calls": api_calls, "routed_endpoints": endpoint_keys})


class AgenticSearchPageView(TemplateView):
    """Renders the agentic search chat interface at /agenticsearch/"""

    template_name = "agenticsearch.html"


# ── Tool-use agentic search ────────────────────────────────────────────────────

class AIModel(Enum):
    CLAUDE_HAIKU = "claude-haiku-4-5-20251001"


@dataclass
class AIToolDescription:
    name: str
    description: str
    input_schema: dict[str, Any]


@dataclass
class AITool:
    description: AIToolDescription
    function: Callable
    logging: Callable = dc_field(
        default=lambda tool_use: logger.info("Tool: %s for %s", tool_use.name, tool_use.input)
    )


class Location(PydanticBaseModel):
    country: str
    state: str | None = None
    county: str | None = None
    city: str | None = None
    district_original: str | None = PydanticField(default=None, description="The congressional district at the time of the contract date.")
    district_current: str | None = PydanticField(default=None, description="The current congressional district.")
    zip_code: str | None = None


class AdvancedSearchFilter(PydanticBaseModel):
    keywords: list[str] | None = None
    locations: list[Location] | None = PydanticField(default=None, description="Location responses from the search_for_location tool.")


_TOOL_USE_SYSTEM_PROMPT = """You are a search assistant for USAspending.gov U.S. federal spending data.
Use the available tools to find awards that match the user's question.
When a specific location is mentioned, call search_for_location first to resolve it to a valid location object, then use those results in create_advanced_search_filter.
After retrieving results, provide a clear, concise plain-English answer summarizing what you found."""

_AWARD_SEARCH_FIELDS = [
    "Award ID",
    "Recipient Name",
    "Start Date",
    "End Date",
    "Award Amount",
    "Awarding Agency",
    "Awarding Sub Agency",
    "Contract Award Type",
    "Award Type",
    "Funding Agency",
    "Funding Sub Agency",
    "Primary Place of Performance",
]


def location_search(search_text: str) -> tuple[dict, dict]:
    from usaspending_api.agenticsearch.location_data import COUNTRY_NAME_TO_CODE, STATE_CODES

    endpoint = "/api/v2/autocomplete/location/"
    payload = {"search_text": search_text, "limit": 20}
    url = f"{_USASPENDING_BASE_URL}{endpoint}"
    raw_results = _execute_api_call("POST", endpoint, payload)

    # Normalize country names → ISO codes and state names → abbreviations so
    # returned objects map directly to place_of_performance_locations fields.
    normalized: dict[str, list] = {}
    if raw_results.get("data") and isinstance(raw_results["data"].get("results"), dict):
        for geo, items in raw_results["data"]["results"].items():
            normalized[geo] = []
            for item in items:
                new_item = dict(item)
                country_name = (item.get("country_name") or "").upper()
                new_item["country"] = COUNTRY_NAME_TO_CODE.get(country_name, country_name)
                state_name = (item.get("state_name") or "").title()
                new_item["state"] = STATE_CODES.get(state_name) if state_name else None
                normalized[geo].append(new_item)

    api_call_record = {
        "description": f"Location search for '{search_text}'",
        "method": "POST",
        "endpoint": endpoint,
        "payload": payload,
        "curl": _build_curl("POST", url, payload),
        "results": raw_results,
    }
    return normalized if normalized else (raw_results.get("data") or {}), api_call_record


def advanced_search(**kwargs) -> tuple[dict, dict]:
    validated_filter = AdvancedSearchFilter(**kwargs).dict(exclude_none=True)

    filters: dict = {"award_type_codes": kwargs.get("award_type_codes") or ["A", "B", "C", "D"]}
    if validated_filter.get("keywords"):
        filters["keywords"] = validated_filter["keywords"]
    if validated_filter.get("locations"):
        # Keep only the fields spending_by_award accepts in place_of_performance_locations.
        allowed = {"country", "state", "county", "city", "district_original", "district_current", "zip_code"}
        clean = [{k: v for k, v in loc.items() if k in allowed and v} for loc in validated_filter["locations"]]
        if clean:
            filters["place_of_performance_locations"] = clean

    payload = {
        "filters": filters,
        "fields": _AWARD_SEARCH_FIELDS,
        "limit": 10,
        "order": "desc",
        "sort": "Award Amount",
    }
    endpoint = "/api/v2/search/spending_by_award/"
    url = f"{_USASPENDING_BASE_URL}{endpoint}"
    result = _execute_api_call("POST", endpoint, payload)

    api_call_record = {
        "description": "Award search with advanced filters",
        "method": "POST",
        "endpoint": endpoint,
        "payload": payload,
        "curl": _build_curl("POST", url, payload),
        "results": result,
    }
    return result.get("data") or {}, api_call_record


search_for_location = AITool(
    function=location_search,
    logging=lambda tool_use: logger.info("📍 searching the location index for %s", tool_use.input.get("search_text")),
    description=AIToolDescription(
        name="search_for_location",
        description=(
            "Search the location index for a location. Returns structured location objects "
            "that can be passed directly to the locations field of create_advanced_search_filter. "
            "Always call this before using a location in create_advanced_search_filter."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "search_text": {
                    "type": "string",
                    "description": "Location name to search for (city, state, county, country, zip, etc.)",
                }
            },
            "required": ["search_text"],
        },
    ),
)

create_advanced_search_filter = AITool(
    function=advanced_search,
    logging=lambda tool_use: logger.info(
        "🔍 selecting filters:\n%s",
        "\n".join(f"    - {k}: {v}" for k, v in tool_use.input.items()),
    ),
    description=AIToolDescription(
        name="create_advanced_search_filter",
        description=(
            "Search USAspending for awards using advanced filters. "
            "Returns awards sorted by amount descending. "
            "To filter by location, use the objects returned by search_for_location."
        ),
        input_schema=AdvancedSearchFilter.schema(),
    ),
)


class SearchAssistant:

    def __init__(self, model: AIModel, tools: list[AITool], api_key: str):
        self.model = model
        self.tools = tools
        self.client = anthropic.Anthropic(api_key=api_key)

    def search(self, query: str, conversation_history: list | None = None) -> tuple[str, list[dict]]:
        messages = []
        for turn in (conversation_history or []):
            role = turn.get("role", "")
            content = turn.get("content", "")
            if role in ("user", "assistant") and content:
                messages.append({"role": role, "content": content})
        messages.append({"role": "user", "content": query})

        api_calls: list[dict] = []

        for _ in range(10):
            response = self.client.messages.create(
                model=self.model.value,
                max_tokens=1024,
                system=_TOOL_USE_SYSTEM_PROMPT,
                tools=[dataclasses.asdict(tool.description) for tool in self.tools],
                tool_choice={"type": "auto", "disable_parallel_tool_use": True},
                messages=messages,
            )

            if response.stop_reason != "tool_use":
                break

            tool_use = next(block for block in response.content if block.type == "tool_use")
            tool = next(t for t in self.tools if t.description.name == tool_use.name)
            tool.logging(tool_use)
            result, api_call_record = tool.function(**tool_use.input)
            api_calls.append(api_call_record)

            messages.append({"role": "assistant", "content": response.content})
            messages.append({
                "role": "user",
                "content": [{
                    "type": "tool_result",
                    "tool_use_id": tool_use.id,
                    "content": json.dumps(result),
                }],
            })

        final_text = next((block.text for block in response.content if block.type == "text"), "")
        return final_text, api_calls


class AgenticSearchToolView(APIView):
    """
    POST /api/v2/agenticsearch/tool/

    Uses Claude's native tool-use API (via SearchAssistant) to iteratively
    search USAspending — resolving locations then executing award searches —
    before synthesizing a plain-English answer.

    Request body:
        question (str, required): Natural language question.
        conversation_history (list, optional): Prior turns for multi-turn support.

    Response:
        answer (str): Plain-English answer.
        routed_endpoints (list): Distinct endpoints called during the session.
        api_calls (list): Each tool execution — method, endpoint, payload, curl, results.
    """

    def post(self, request):
        question = request.data.get("question", "").strip()
        if not question:
            return Response({"error": "The 'question' field is required."}, status=status.HTTP_400_BAD_REQUEST)

        conversation_history = request.data.get("conversation_history", [])
        if not isinstance(conversation_history, list):
            return Response({"error": "'conversation_history' must be a list."}, status=status.HTTP_400_BAD_REQUEST)

        api_key = getattr(settings, "ANTHROPIC_API_KEY", "") or ""
        if not api_key:
            return Response(
                {"error": "ANTHROPIC_API_KEY is not configured on the server."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        t_start = time.monotonic()
        assistant = SearchAssistant(
            model=AIModel.CLAUDE_HAIKU,
            tools=[search_for_location, create_advanced_search_filter],
            api_key=api_key,
        )

        try:
            answer, api_calls = assistant.search(question, conversation_history)
        except anthropic.APIStatusError as exc:
            logger.exception("Anthropic API error (tool-use)")
            _write_log(question, error=str(exc.message))
            return Response({"error": f"AI service error: {exc.message}"}, status=status.HTTP_502_BAD_GATEWAY)
        except Exception as exc:
            logger.exception("Unexpected error in tool-use agentic search")
            _write_log(question, error=str(exc))
            return Response({"error": "An unexpected error occurred."}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        total_latency_ms = int((time.monotonic() - t_start) * 1000)
        routed_endpoints = list(dict.fromkeys(c["endpoint"] for c in api_calls))

        # Log all calls (including intermediate autocomplete lookups) for observability.
        _write_log(
            question,
            routed_endpoints=routed_endpoints,
            answer=answer,
            api_calls=api_calls,
            total_latency_ms=total_latency_ms,
        )

        # Only surface the final spending_by_award call to the frontend —
        # autocomplete lookups and intermediate 0-row attempts are internal steps.
        search_calls = [c for c in api_calls if "spending_by_award" in c.get("endpoint", "")]
        displayed_calls = [search_calls[-1]] if search_calls else []

        return Response({"answer": answer, "api_calls": displayed_calls, "routed_endpoints": routed_endpoints})
