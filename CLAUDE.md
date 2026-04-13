# CLAUDE.md — USAspending API

## Claude Behaviour Rules

- **Never** include `Co-Authored-By: Claude` or any Anthropic attribution in git commit messages.

## Project Overview

This is the **USAspending API**, the backend powering [usaspending.gov](https://www.usaspending.gov). It is a Django REST Framework application that provides public access to all U.S. federal spending data as required by the DATA Act. The data includes contracts, grants, loans, direct payments, and other financial assistance awards made by the federal government.

**Primary goal for this codebase:** Build a **natural language search function** that accepts a plain-English question from a user and returns:
1. A direct answer (or best-effort answer based on the data)
2. The specific API endpoint(s) and example request payload(s) needed to retrieve that data

The live API is hosted at `https://api.usaspending.gov`. All endpoint paths below are relative to that base URL.

---

## Tech Stack

- **Framework:** Django 4.2 + Django REST Framework 3.15
- **Language:** Python 3.10+
- **Primary DB:** PostgreSQL 13
- **Search:** Elasticsearch 7.x
- **Analytics:** DuckDB, PySpark / Delta Lake
- **Cloud:** AWS (boto3), MinIO for local S3
- **Testing:** pytest + pytest-django + pytest-xdist
- **Linting:** ruff
- **Package management:** uv

---

## Running Locally

```bash
cp .env.template .env        # configure DB, ES, etc.
make local-dev-setup         # install dependencies

# With Docker (recommended):
docker compose --profile usaspending build
docker compose --profile usaspending up -d usaspending-db usaspending-es
docker compose run --rm usaspending-manage python3 manage.py migrate
docker compose run --rm usaspending-manage python3 manage.py load_reference_data
docker compose --profile usaspending up usaspending-api
# API available at http://localhost:8000
```

## Running Tests

```bash
docker compose run --rm -e BROKER_DB='' usaspending-test
# or locally:
uv run pytest
```

---

## API Structure

All current (v2) endpoints are under `/api/v2/`. Legacy v1 endpoints exist under `/api/v1/` but are being phased out.

**Fiscal year note:** The US federal fiscal year runs October 1 – September 30. FY2024 = Oct 1 2023 – Sep 30 2024. Time period filters use calendar dates, not fiscal year numbers.

---

## Core Concepts & Domain Vocabulary

| Term | Meaning |
|------|---------|
| **Award** | A contract, grant, loan, IDV, or direct payment issued by a federal agency to a recipient |
| **Transaction** | An individual financial action on an award (modifications, amendments) |
| **Subaward** | A secondary award issued by a prime award recipient to a sub-recipient |
| **Obligation** | Amount the government is legally committed to pay |
| **Outlay** | Amount actually disbursed/paid |
| **CFDA / Assistance Listing** | Catalog of Federal Domestic Assistance program number (e.g., 10.331) |
| **NAICS** | North American Industry Classification System code for contracts |
| **PSC** | Product and Service Code classifying what was purchased |
| **DEFC** | Disaster Emergency Fund Code (e.g., COVID-19 = codes L, M, N, O, P, U; IIJA = code Z) |
| **TAS** | Treasury Account Symbol — identifies a specific federal account |
| **IDV** | Indefinite Delivery Vehicle (umbrella contract) |
| **Toptier agency** | Cabinet-level agency (e.g., Department of Defense, code "097") |
| **Subtier agency** | Sub-component of a toptier agency (e.g., Army, Navy) |
| **UEI** | Unique Entity Identifier — the standard ID for recipients (replaced DUNS) |
| **PIID** | Procurement Instrument Identifier — award ID for contracts |
| **FAIN** | Federal Award Identification Number — award ID for assistance awards |

---

## Award Type Codes

### Contracts
| Code | Type |
|------|------|
| `A` | BPA Call |
| `B` | Purchase Order |
| `C` | Delivery Order |
| `D` | Definitive Contract |

### IDVs (Indefinite Delivery Vehicles)
| Code | Type |
|------|------|
| `IDV_A` | GWAC |
| `IDV_B` | IDC |
| `IDV_B_A` | IDIQ |
| `IDV_B_B` | Requirements |
| `IDV_B_C` | Indefinite Delivery / Indefinite Quantity |
| `IDV_C` | FSS |
| `IDV_D` | BOA |
| `IDV_E` | BPA |

### Grants & Assistance
| Code | Type |
|------|------|
| `02` | Block Grant |
| `03` | Formula Grant |
| `04` | Project Grant |
| `05` | Cooperative Agreement |
| `06` | Direct Payment (formula) |
| `07` | Direct Loan |
| `08` | Guaranteed/Insured Loan |
| `09` | Insurance |
| `10` | Direct Payment (unrestricted) |
| `11` | Other Financial Assistance |

---

## Common Filter Object (`AdvancedFilterObject`)

Most `/api/v2/search/` endpoints accept this filter object. All fields are optional unless noted.

```json
{
  "keywords": ["transportation", "infrastructure"],
  "description": "keyword searched against award description text",
  "time_period": [
    { "start_date": "2023-10-01", "end_date": "2024-09-30" }
  ],
  "award_type_codes": ["A", "B", "C", "D"],
  "agencies": [
    {
      "type": "awarding",
      "tier": "toptier",
      "name": "Department of Defense"
    }
  ],
  "recipient_search_text": ["Lockheed Martin"],
  "recipient_type_names": ["category_business", "sole_proprietorship"],
  "recipient_scope": "domestic",
  "recipient_locations": [
    { "country": "USA", "state": "CA" }
  ],
  "place_of_performance_scope": "domestic",
  "place_of_performance_locations": [
    { "country": "USA", "state": "TX", "county": "Harris" }
  ],
  "award_amounts": [
    { "lower_bound": 1000000, "upper_bound": 10000000 }
  ],
  "award_ids": ["SPE30018FLGFZ"],
  "program_numbers": ["10.331"],
  "naics_codes": { "require": ["3364"], "exclude": [] },
  "psc_codes": { "require": [["Aircraft", "15", "1510"]], "exclude": [] },
  "tas_codes": { "require": [["097"]], "exclude": [] },
  "def_codes": ["L", "M", "N"],
  "program_activity": [1234],
  "program_activities": [{ "name": "Operations and Maintenance", "code": "0001" }],
  "contract_pricing_type_codes": ["J"],
  "set_aside_type_codes": ["NONE"],
  "extent_competed_type_codes": ["A"]
}
```

**Location object fields:** `country` (ISO 3166-1 alpha-3, e.g. "USA"), `state` (2-letter abbreviation), `county`, `city`, `zip`, `congressional_district`, `district_id`

---

## API Endpoint Catalog

### Search Endpoints (`/api/v2/search/`)

All search endpoints accept `POST` with `Content-Type: application/json`.

---

#### `POST /api/v2/search/spending_by_award/`
**Purpose:** Retrieve a paginated list of individual awards matching filters. The core "find awards" endpoint.

**Use when user asks:**
- "Show me contracts awarded to [company]"
- "What grants did the Department of Energy give in FY2023?"
- "Find awards related to cybersecurity"
- "List all contracts over $1M in Texas"

**Request:**
```json
{
  "filters": { "<AdvancedFilterObject>" },
  "fields": ["Award ID", "Recipient Name", "Award Amount", "Awarding Agency", "Start Date", "End Date", "Award Type"],
  "limit": 10,
  "page": 1,
  "sort": "Award Amount",
  "order": "desc",
  "subawards": false
}
```

**Key fields available:** `Award ID`, `Recipient Name`, `Recipient UEI`, `Award Amount`, `Total Outlays`, `Awarding Agency`, `Awarding Sub Agency`, `Funding Agency`, `Start Date`, `End Date`, `Description`, `NAICS`, `PSC`, `CFDA Number`, `Award Type`, `Contract Award Type`, `Place of Performance City Code`, `Place of Performance State Code`

**Response:** `{ results: [...], page_metadata: { page, hasNext }, limit }`

---

#### `POST /api/v2/search/spending_over_time/`
**Purpose:** Return total spending aggregated by time period (fiscal year, calendar year, quarter, or month).

**Use when user asks:**
- "How has spending on defense changed over time?"
- "Show federal grant spending by fiscal year"
- "What was the spending trend for COVID relief?"
- "Break down contract spending by quarter for FY2023"

**Request:**
```json
{
  "group": "fiscal_year",
  "filters": { "<AdvancedFilterObject>" },
  "spending_level": "transactions"
}
```

`group` options: `fiscal_year`, `calendar_year`, `quarter`, `month`
`spending_level` options: `transactions`, `awards`, `subawards`

**Response:** `{ results: [{ time_period: { fiscal_year: "2023" }, aggregated_amount: 1234567, Contract_Obligations: ..., Grant_Obligations: ... }] }`

---

#### `POST /api/v2/search/spending_by_category/`
**Purpose:** Return top spenders/recipients ranked by total obligations for a given category.

**Use when user asks:**
- "Which agencies spent the most on IT contracts?"
- "Who are the top 10 recipients of federal grants?"
- "What NAICS codes received the most contract spending?"
- "Which states received the most disaster relief funding?"
- "What are the top programs by spending?"

**Request:**
```json
{
  "category": "awarding_agency",
  "filters": { "<AdvancedFilterObject>" },
  "limit": 10,
  "page": 1,
  "spending_level": "transactions"
}
```

`category` options:
- `awarding_agency` — top agencies awarding money
- `awarding_subagency` — top sub-agencies
- `funding_agency` — top agencies providing funds
- `funding_subagency`
- `recipient_duns` — top recipient organizations
- `recipient_parent_duns` — top parent organizations
- `cfda` — top assistance listing / CFDA programs
- `naics` — top NAICS industry codes
- `psc` — top product/service codes
- `object_class` — top object classes (budget category)
- `program_activity` — top program activities
- `federal_account` — top federal accounts
- `state_territory` — top states by spending
- `county` — top counties
- `district` — top congressional districts
- `country` — top countries
- `tas` — top treasury account symbols
- `defc` — disaster emergency fund codes

**Response:** `{ results: [{ id, name, code, amount, total_outlays }], page_metadata }`

---

#### `POST /api/v2/search/spending_by_geography/`
**Purpose:** Return spending aggregated by geographic area (state, county, district, or country).

**Use when user asks:**
- "Which states receive the most federal spending?"
- "Show a map of COVID relief spending by state"
- "Which congressional districts have the most defense contracts?"
- "Where is infrastructure funding going?"

**Request:**
```json
{
  "filters": { "<AdvancedFilterObject>" },
  "scope": "place_of_performance",
  "geo_layer": "state",
  "spending_level": "transactions"
}
```

`scope` options: `place_of_performance`, `recipient_location`
`geo_layer` options: `state`, `county`, `district`, `country`
`geo_layer_filters`: optional list of state codes, county codes, district codes, or ISO 3-letter country codes

**Response:** `{ results: [{ shape_code: "CA", display_name: "California", aggregated_amount: 123456789, population: 39538223, per_capita: 3.12 }] }`

---

#### `POST /api/v2/search/spending_by_award_count/`
**Purpose:** Return count of awards grouped by award type matching filters.

**Use when user asks:**
- "How many contracts were awarded to small businesses?"
- "How many grants did the NIH make in FY2022?"
- "What is the number of awards by type?"

**Request:**
```json
{
  "filters": { "<AdvancedFilterObject>" },
  "subawards": false
}
```

**Response:** `{ results: { contracts: 1234, idvs: 56, grants: 789, direct_payments: 12, loans: 3, other: 10 } }`

---

#### `POST /api/v2/search/spending_by_transaction/`
**Purpose:** Search individual transactions (award modifications/actions) rather than rolled-up awards.

**Use when user asks:**
- "Show me individual contract actions for Boeing"
- "List transactions related to 'software development'"
- "Find recent grant modifications for universities"

**Request:**
```json
{
  "filters": { "<AdvancedFilterObject>" },
  "fields": ["Award ID", "Modification Number", "Transaction Amount", "Action Date", "Recipient Name"],
  "limit": 10,
  "page": 1,
  "sort": "Action Date",
  "order": "desc"
}
```

---

#### `POST /api/v2/search/spending_by_transaction_count/`
**Purpose:** Return count of transactions matching filters.

---

#### `POST /api/v2/search/new_awards_over_time/`
**Purpose:** Return count of new (first-time) awards grouped by time period.

**Use when user asks:**
- "How many new contracts were started each year?"
- "Show new grant awards per fiscal year for the Department of Education"

**Request:**
```json
{
  "group": "fiscal_year",
  "filters": { "<AdvancedFilterObject>" }
}
```

---

### Agency Endpoints (`/api/v2/agency/`)

#### `GET /api/v2/agency/{toptier_code}/`
**Purpose:** Basic overview of a toptier agency for a given fiscal year.

**Use when:** "Tell me about the Department of Defense" / "What is the mission of agency 097?"

**Parameters:** `toptier_code` (3-4 digit string, e.g., `097` for DoD, `020` for Treasury), `?fiscal_year=2023`

**Response:** agency name, abbreviation, mission, website, subtier count, DEF codes

---

#### `GET /api/v2/agency/{toptier_code}/budgetary_resources/`
**Purpose:** Agency budgetary resources over multiple fiscal years.

**Use when:** "What is DoD's budget?" / "How much funding does HHS have?"

---

#### `GET /api/v2/agency/{toptier_code}/awards/`
**Purpose:** Award spending summary for an agency.

#### `GET /api/v2/agency/{toptier_code}/awards/new/count/`
**Purpose:** Count of new awards issued by the agency.

#### `GET /api/v2/agency/{toptier_code}/sub_agency/`
**Purpose:** List of sub-agencies with their spending.

#### `GET /api/v2/agency/{toptier_code}/federal_account/`
**Purpose:** Federal accounts under an agency.

#### `GET /api/v2/agency/{toptier_code}/object_class/`
**Purpose:** Spending by object class for the agency.

#### `GET /api/v2/agency/{toptier_code}/program_activity/`
**Purpose:** Spending by program activity for the agency.

#### `GET /api/v2/agency/{toptier_code}/obligations_by_award_category/`
**Purpose:** Obligations broken down by award category (contracts, grants, loans, etc.).

**Use when:** "How does the Department of Labor divide its spending between grants and contracts?"

---

### Awards Endpoints (`/api/v2/awards/`)

#### `GET /api/v2/awards/{award_id}/`
**Purpose:** Full details of a single award by its generated unique ID.

**Use when:** "Give me details on award CONT_AWD_12345" / "Look up this specific contract"

#### `GET /api/v2/awards/funding/`
**Purpose:** Funding agencies and amounts for an award.

#### `GET /api/v2/awards/count/transaction/{award_id}/`
**Purpose:** Count of transactions for a specific award.

#### `GET /api/v2/awards/count/subaward/{award_id}/`
**Purpose:** Count of subawards for an award.

---

### Disaster / COVID / Emergency Spending (`/api/v2/disaster/`)

#### `GET /api/v2/disaster/overview/`
**Purpose:** High-level summary of all disaster/emergency spending.

**Use when:** "How much was spent on COVID relief?" / "What is the total disaster spending?"

#### `POST /api/v2/disaster/agency/spending/`
#### `POST /api/v2/disaster/cfda/spending/`
#### `POST /api/v2/disaster/federal_account/spending/`
#### `POST /api/v2/disaster/object_class/spending/`
#### `POST /api/v2/disaster/recipient/spending/`
**Purpose:** Disaster spending broken down by agency / CFDA program / federal account / object class / recipient.

**Request pattern:**
```json
{
  "filter": { "def_codes": ["L", "M", "N", "O", "P"] },
  "pagination": { "limit": 10, "page": 1, "sort": "obligated_amount", "order": "desc" }
}
```

#### `POST /api/v2/disaster/spending_by_geography/`
**Purpose:** Disaster spending by geographic area.

---

### Recipient Endpoints (`/api/v2/recipient/`)

#### `GET /api/v2/recipient/{recipient_id}/`
**Purpose:** Profile of a specific recipient.

#### `POST /api/v2/recipient/duns/`
**Purpose:** Search recipients by name/UEI/DUNS.

**Use when:** "Find information about Lockheed Martin as a federal contractor"

---

### Federal Accounts (`/api/v2/federal_accounts/`)

#### `POST /api/v2/federal_accounts/`
**Purpose:** List federal accounts with filtering and sorting.

#### `GET /api/v2/federal_accounts/{federal_account_code}/`
**Purpose:** Details of a specific federal account.

#### `GET /api/v2/federal_accounts/{federal_account_id}/fiscal_year_snapshot/`
**Purpose:** Budget snapshot for an account in a given fiscal year.

---

### Autocomplete / Reference (`/api/v2/autocomplete/`, `/api/v2/references/`)

These are used to look up valid filter values before constructing search queries.

| Endpoint | Purpose |
|----------|---------|
| `POST /api/v2/autocomplete/awarding_agency/` | Find agency names matching text |
| `POST /api/v2/autocomplete/funding_agency/` | Find funding agency names |
| `POST /api/v2/autocomplete/recipient/` | Find recipient names |
| `POST /api/v2/autocomplete/naics/` | Find NAICS codes by description |
| `POST /api/v2/autocomplete/psc/` | Find PSC codes by description |
| `POST /api/v2/autocomplete/cfda/` | Find CFDA program numbers |
| `POST /api/v2/autocomplete/glossary/` | Find term definitions |
| `GET /api/v2/references/toptier_agencies/` | List all toptier agencies with codes |
| `GET /api/v2/references/agency/{toptier_code}/` | Agency details by code |

**Autocomplete request pattern:**
```json
{ "search_text": "defense", "limit": 10 }
```

---

### Download Endpoints (`/api/v2/download/`, `/api/v2/bulk_download/`)

Use these when a user wants to download data as a file rather than via API response.

#### `POST /api/v2/download/awards/`
#### `POST /api/v2/download/transactions/`
#### `POST /api/v2/bulk_download/awards/`

---

### Other Useful Endpoints

| Endpoint | Purpose |
|----------|---------|
| `GET /api/v2/budget_functions/list_budget_functions/` | List OMB budget functions |
| `POST /api/v2/spending/` | Spending explorer — nested breakdown |
| `GET /api/v2/reporting/` | Agency data quality / reporting coverage |
| `GET /status/` | API health check |

---

## Natural Language Search — Implementation Guide

The goal is a function that:
1. Takes a natural language question
2. Identifies which endpoint(s) answer the question
3. Constructs the correct request payload
4. Calls the API and returns a formatted answer

### Question → Endpoint Mapping Strategy

**Step 1: Identify intent**
- "List / find / show me awards/contracts/grants" → `spending_by_award`
- "How much total / aggregate spending" → `spending_over_time` or `spending_by_category`
- "Which states / map / geographic breakdown" → `spending_by_geography`
- "Top 10 / ranking / who got the most" → `spending_by_category`
- "Over time / trends / by year / by quarter" → `spending_over_time`
- "How many awards / count" → `spending_by_award_count`
- "Specific award / award ID" → `GET /api/v2/awards/{award_id}/`
- "Agency budget / agency profile" → `GET /api/v2/agency/{toptier_code}/`
- "COVID / disaster / CARES Act" → `POST /api/v2/disaster/...` + `def_codes` filter
- "Download / export" → `/api/v2/download/` or `/api/v2/bulk_download/`

**Step 2: Extract filter parameters from the question**
- Agency names → use `/api/v2/autocomplete/awarding_agency/` to resolve to agency object
- Recipient names → `recipient_search_text` in filters
- Geographic mentions (state, county, city) → `place_of_performance_locations` or `recipient_locations`
- Time mentions ("in FY2023", "last year", "since 2020") → `time_period`
- Award types ("contracts", "grants", "loans") → `award_type_codes`
- Industry/product ("IT services", "aircraft") → `naics_codes` or `psc_codes` (may need autocomplete first)
- Dollar amounts ("over $1M") → `award_amounts`
- Keywords → `keywords` array

**Step 3: Construct and execute the request**

### Example Mappings

| User Question | Endpoint | Key Filter Parameters |
|--------------|----------|-----------------------|
| "How much did the DoD spend on contracts in FY2023?" | `spending_by_category` with `category: awarding_agency` OR `spending_over_time` | `agencies: [{type: awarding, tier: toptier, name: Department of Defense}]`, `award_type_codes: [A,B,C,D]`, `time_period: [{start: 2022-10-01, end: 2023-09-30}]` |
| "Who are the top 10 contractors?" | `spending_by_category` | `category: recipient_duns`, `award_type_codes: [A,B,C,D,IDV_A,...]` |
| "Show grants to universities in California" | `spending_by_award` | `award_type_codes: [02,03,04,05]`, `recipient_search_text: university`, `place_of_performance_locations: [{country: USA, state: CA}]` |
| "How has federal spending changed since 2018?" | `spending_over_time` | `group: fiscal_year`, `time_period: [{start: 2018-10-01, end: present}]` |
| "Which states got the most COVID relief money?" | `spending_by_geography` | `def_codes: [L,M,N,O,P,U]`, `geo_layer: state`, `scope: place_of_performance` |
| "Tell me about agency 097" | `GET /api/v2/agency/097/` | URL parameter only |
| "Find contracts for software development" | `spending_by_award` | `award_type_codes: [A,B,C,D]`, `keywords: [software development]` |

### Common Fiscal Year Date Ranges
- FY2024: `2023-10-01` to `2024-09-30`
- FY2023: `2022-10-01` to `2023-09-30`
- FY2022: `2021-10-01` to `2022-09-30`
- FY2021: `2020-10-01` to `2021-09-30`
- FY2020: `2019-10-01` to `2020-09-30`

### Common Agency Toptier Codes
| Agency | Code |
|--------|------|
| Department of Defense | 097 |
| Department of Health and Human Services | 075 |
| Department of Energy | 089 |
| Department of Education | 091 |
| Department of Transportation | 069 |
| Department of the Treasury | 020 |
| Department of Homeland Security | 070 |
| Department of Veterans Affairs | 036 |
| Department of Agriculture | 012 |
| Department of Commerce | 013 |
| Department of Justice | 015 |
| Department of Labor | 016 |
| Department of State | 019 |
| NASA | 080 |
| EPA | 068 |
| Small Business Administration | 073 |

### DEFC for Disaster/Emergency Spending
| Codes | Disaster |
|-------|---------|
| L, M, N, O, P, U | COVID-19 (CARES Act, Consolidated Appropriations, American Rescue Plan) |
| Z | Infrastructure Investment and Jobs Act (IIJA/Bipartisan Infrastructure Law) |

---

## API Contract Documentation

All endpoint schemas are documented in API Blueprint format at:
`usaspending_api/api_contracts/contracts/v2/`

These markdown files contain the full request/response schemas for every endpoint and are the authoritative source of truth for endpoint behavior.

---

## Code Organization

```
usaspending_api/
├── search/v2/          # Search endpoints (spending_by_award, spending_over_time, etc.)
├── agency/v2/          # Agency endpoints
├── awards/v2/          # Individual award endpoints
├── disaster/v2/        # Disaster/emergency spending
├── recipient/v2/       # Recipient profiles
├── references/v2/      # Reference data & autocomplete
├── accounts/           # Federal accounts & TAS
├── download/v2/        # Download endpoints
├── bulk_download/v2/   # Bulk download endpoints
├── api_contracts/      # API Blueprint documentation
└── agenticsearch/      # Natural language search (agentic chain + logging)
    ├── models.py       # SearchLog model
    ├── admin.py        # Django admin dashboard for SearchLog
    ├── migrations/     # DB migrations
    └── v2/
        ├── urls.py     # Routes POST /api/v2/agenticsearch/
        └── views.py    # AgenticSearchView (two-agent chain) + AgenticSearchPageView
```

---

## Agentic Search — Implementation Details

The agentic search feature lives in `usaspending_api/agenticsearch/` and is accessible at:

- **Chat UI:** `GET /agenticsearch/` — serves `templates/agenticsearch.html`
- **Standard API:** `POST /api/v2/agenticsearch/` — two-agent chain (router + executor)
- **Tool Use API:** `POST /api/v2/agenticsearch/tool/` — `SearchAssistant` tool-use loop

The chat UI has a **Standard / Tool Use** toggle that switches which endpoint is called.

### Request Format (both endpoints)

```json
{
  "question": "Which states received the most COVID relief money?",
  "conversation_history": [
    { "role": "user", "content": "..." },
    { "role": "assistant", "content": "..." }
  ]
}
```

`conversation_history` is optional; include prior turns for multi-turn follow-ups.

### Response Format (both endpoints)

```json
{
  "answer": "Plain-English explanation...",
  "routed_endpoints": ["search/spending_by_geography"],
  "api_calls": [
    {
      "description": "...",
      "method": "POST",
      "endpoint": "https://api.usaspending.gov/api/v2/search/spending_by_geography/",
      "payload": { ... },
      "curl": "curl -X POST ...",
      "results": { "status": 200, "data": { ... }, "result_count": 50 }
    }
  ]
}
```

---

## Standard Endpoint — Two-Agent Chain

**Step 1 — Router (Claude Haiku `claude-haiku-4-5-20251001`):**
- Input: user question **+ full conversation history** + endpoint registry (28 keys with descriptions)
- Output: `{"endpoints": ["key1", "key2"]}` (1–3 keys)
- Fast and cheap; selects which endpoints are relevant
- Conversation history is included so follow-up questions route correctly without needing to repeat context
- Response parsing extracts the JSON object by finding `{...}` boundaries — handles markdown fences, trailing prose, and other formatting

**Step 2 — Executor (Claude Sonnet `claude-sonnet-4-6`):**
- Input: question + conversation history + cached system prompt (static instructions + full CLAUDE.md) + dynamic block (current date + endpoint contract docs)
- Output: `{"answer": "...", "api_calls": [...]}`
- Constructs accurate payloads using contract docs as source of truth
- System prompt uses **Anthropic prompt caching** (two cached blocks) to reduce input token cost ~10x on cache hits

**Prompt Caching Structure:**
- Block 1 (cached): static role + response format + rules
- Block 2 (cached): full CLAUDE.md domain reference
- Block 3 (dynamic, not cached): current date + endpoint contract docs for this request

**Step 3 — API Execution:**
- Each api_call from the executor is executed live against `https://api.usaspending.gov`
- `curl` command (with `-k` flag for VPN/proxy SSL environments) and live `results` (status, data, result_count, total) are attached

**Step 4 — Logging:**
- Every request is persisted to the `SearchLog` DB table
- Router JSON parse failures are logged as errors (`had_error=True`) with the raw response in `error_detail` — they are **not** silently swallowed

---

## Tool Use Endpoint — SearchAssistant Loop

A hybrid agent pattern: Claude handles intent and filter reasoning; traditional software handles reliable data lookup and schema validation.

**Models + Classes (mirror the coworker's notebook conventions):**
- `AIModel` enum — model IDs
- `AIToolDescription` dataclass — tool name, description, input_schema
- `AITool` dataclass — description, function, logging
- `Location` Pydantic model — location filter fields
- `AdvancedSearchFilter` Pydantic model — keywords + locations
- `SearchAssistant` class — runs the tool-use loop
- `search_for_location` / `create_advanced_search_filter` — `AITool` instances

**Loop (Claude Haiku `claude-haiku-4-5-20251001`):**
1. Model receives question + conversation history + two tools
2. If a location is mentioned → calls `search_for_location` → hits `/api/v2/autocomplete/location/` → normalizes country names to ISO codes and state names to abbreviations via `location_data.py`
3. Calls `create_advanced_search_filter` with resolved locations + keywords → hits `/api/v2/search/spending_by_award/`
4. Model writes plain-English answer → `stop_reason == "end_turn"`
5. Max 10 iterations as a safety cap

**Key difference from Standard:** Location codes come from real API data (not model memory), making filters more reliable. However it only has access to `spending_by_award` — no aggregates, trends, or geography breakdowns.

**Frontend filtering:** All intermediate calls (autocomplete lookups, 0-row attempts) are logged to the DB but only the final `spending_by_award` result is returned to the frontend.

---

### Endpoint Registry

28 endpoints are registered in `_ENDPOINT_REGISTRY` in `views.py`. Keys map to `(description, contract_path)` tuples covering all major search, agency, disaster, autocomplete, federal account, and download endpoints.

### SearchLog Model

Every search (both endpoints) is logged to the `agenticsearch_searchlog` table with:

| Field | Description |
|-------|-------------|
| `question` | User's natural language question |
| `created_at` | Timestamp (indexed) |
| `routed_endpoints` | JSON list of endpoint keys selected by router |
| `router_latency_ms` | Router agent wall-clock time |
| `answer` | Synthesized plain-English answer |
| `executor_latency_ms` | Executor agent wall-clock time |
| `api_calls` | Full JSON of all calls (method, endpoint, payload, curl, results) |
| `api_call_count` | Number of live API calls made |
| `total_latency_ms` | End-to-end latency |
| `had_error` | Boolean error flag (indexed) |
| `error_detail` | Error message if applicable |

### Admin Dashboard

The `SearchLogAdmin` at `/admin/agenticsearch/searchlog/` provides:
- List view with colored endpoint badges, latency color-coding (green <5s, orange <15s, red ≥15s), and error status badges
- Summary stats injected into changelist: total searches, error rate, avg latency, top routed endpoints
- Read-only detail view with formatted JSON for all fields
- Filter by `had_error`, `created_at`; search across `question`, `answer`, `error_detail`

### Configuration

| Setting | Location |
|---------|----------|
| `ANTHROPIC_API_KEY` | `settings.py` → `os.environ.get("ANTHROPIC_API_KEY", "")` |
| `.env.template` | `ANTHROPIC_API_KEY=` placeholder |
| `INSTALLED_APPS` | `"usaspending_api.agenticsearch"` |
| `pyproject.toml` | `"anthropic>=0.40,<1.0"` |

### Chat UI (`agenticsearch.html`)

- **Mode toggle:** Standard / Tool Use segmented control above the input — switches which API endpoint is called
- **Tab order:** Results → Payload → curl (results shown first by default)
- **Plotly time-series charts:** When the results array contains `time_period` objects (e.g. `spending_over_time`, `new_awards_over_time`), a Plotly line chart is rendered above the data table
  - Primary series line is **green** (`#2e8540`); additional series use the site's blue/gold palette
  - Y-axis uses abbreviated labels: `$1.2B`, `$450M`, `12K`, etc. — computed via `makeYAxisTicks()` in the template
  - Chart is rendered via a `data-chart-rows` placeholder on a `.chart-wrap` div; Plotly is called after the node is in the DOM (avoids sizing issues)
  - Background and grid match the site theme (`#f8fafc` plot area, `#112e51` hover labels)
- **curl commands** include `-k` to skip SSL verification (matches `verify=False` on server-side requests)

### Key Design Decisions

- **Router uses Haiku** for speed/cost; **executor uses Sonnet** for reasoning quality
- **Prompt caching** on executor: two static blocks (instructions + CLAUDE.md) are cached server-side, reducing Sonnet input cost ~10x on cache hits. Cache TTL is 5 minutes per API key.
- **Contract-driven prompts:** API Blueprint docs injected at runtime to prevent hallucinations about endpoint schemas
- **Live API execution:** Calls real `api.usaspending.gov` — not mocked
- **`verify=False`** on outbound requests to allow VPN/proxy SSL inspection in dev environments; `-k` added to generated curl commands for the same reason
- **CSRF protection** in the chat UI via cookie-based `X-CSRFToken` header
- **Multi-turn conversation** history is maintained client-side and passed to **both** agents each turn
- **Current date injected at request time** — prevents model from defaulting to stale fiscal years
- **Tool Use is a hybrid agent:** location resolution uses real API data (deterministic), Claude only handles intent + filter reasoning

Each module follows the pattern: `urls.py` → view class (inherits `APIView`) → filter/serializer logic.
