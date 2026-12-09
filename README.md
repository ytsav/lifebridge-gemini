# LifeBridge — From Chaos to Verified Action

> **Live Deployment:** https://lifebridge-gemini.onrender.com *(Docker container, Cloud Run-ready `Dockerfile`)*
> **Automated Test Suite:** `31/31 passing` (`9/9` clinical, FDA & crisis verifier tests + `18/18` adversarial security tests + `4/4` efficiency & caching tests)

**LifeBridge** is a Gemini-powered universal bridge that turns messy, unstructured real-world inputs (**handwritten photos, native PDFs, voice recordings, pasted notes/WhatsApp forwards, and live weather/location data**) into **externally verified, plain-language, life-saving actions** — and explicitly refuses to guess when a dose, reading, or fact is illegible or unverified.

Built for **PromptWars x In AI Era — From Chaos to Action: The Gemini Life Bridge**.

---

## Architecture & 4-Mode Verification Pipeline

```mermaid
flowchart LR
    A["Messy Inputs\n(Photos, PDFs, Voice, Text, Live Weather)"] --> B["Gemini Multimodal Engine\n(google-genai · 4-mode case_mode\n+ Image Bounding Boxes + Auto-Script)"]
    B --> C{"Parallel Live Verifiers\n(Mode-Gated Async)"}
    C --> D["NIH RxNorm & Global PubChem\n(Zero-Hardcoded Combo-Salt Lookup)"]
    C --> E["OpenFDA Drug Labels\n(Official DailyMed Warnings)"]
    C --> F["Deterministic Clinical & Crisis Rules\n(Labs, Duplicates, Allergies, DDI, SOS Dedup)"]
    C --> G["Open-Meteo · OSM · USGS · 48h News\n(Live Telemetry, Bounded ER Map, Quakes)"]
    D & E & F & G --> H{"Human Verification Gate\n(Pauses Illegible/Missing Items)"}
    H --> I["Verified Outputs\n(Verdict, Checklist, Alerts, Handoff Form,\nMap, .ics, WhatsApp, FHIR/JSON, Audio)"]
```

---

## Why LifeBridge vs. Generic LLM Wrappers

| Problem with Generic AI Demos | How LifeBridge Solves It in Code |
| :--- | :--- |
| **LLM "self-checking" its own hallucinations** | Runs **independent external APIs** (NIH RxNorm, Global PubChem, OpenFDA DailyMed, Open-Meteo, OpenStreetMap, USGS, 48h News) + **deterministic Python math/rules** (`verifiers.py`) *before* showing actions. |
| **Guesses smudged handwriting or missing SOS info** | Pauses illegible doses (`Lasix ?? mg`) or missing callback/location fields in an interactive **Human Verification Gate** (`Ask the doctor` / `I know the dose`) — refuses to guess. |
| **Fails on Indian / global combination brands** | **Zero hardcoded brand dictionaries** — splits combo salts dynamically (`_build_salt_candidates`) and verifies global salts via **NIH PubChem** alongside US RxNorm/OpenFDA. |
| **Fires irrelevant widgets, faraway clinics, or stale news** | Enforces a **4-mode `case_mode` contract** (no random hospital/weather spam on OPD slips), strict **`≤ 48h` `<pubDate>` news filter**, **`~18 km` bounded OSM search**, and **emergency-hospital filtering**. |
| **No visual proof of where advice came from** | **Click-to-Highlight Visual Provenance:** Clicking any checklist step, lab value, medicine, or evidence chip draws a **bounding-box rectangle directly over the exact handwritten line on the uploaded photo** (or highlights the exact verbatim phrase in text sources) via Gemini `0..1000` normalized `bbox` coordinates (`SourceRail.tsx`). |
| **Bookish translations, jargon, & unguarded endpoints** | Auto-matches **native scripts in polite everyday spoken tone** (Hindi, Tamil, Punjabi, etc.) and passes **18/18 adversarial security tests** (HMAC-signed ledgers, magic-byte checks, XXE/prompt-injection/XFF defenses). |

---

## Challenge Rubric → Exact Code Evidence Map

Every requirement is implemented directly in code — no mocks, no hardcoded brand lookup tables, and no unverified advice:

| Requirement | What LifeBridge Does | Exact Code Location |
| :--- | :--- | :--- |
| **1. Messy Real-World Inputs** | Drag-and-drop / upload **photos** (PNG/JPEG/WebP/GIF), **native PDFs** (`application/pdf`), **live browser microphone voice notes**, **pasted text / Hinglish / native-script messages**, and **live city weather/AQI telemetry**. Includes **4 built-in test cases**, including a real privacy-blurred handwritten hospital OPD slip. | [IntakeView.tsx](frontend/src/components/IntakeView.tsx), [SourceRail.tsx](frontend/src/components/SourceRail.tsx), `extract_structured_claims` in [gemini_service.py](backend/app/gemini_service.py), [samples.py](backend/app/samples.py) |
| **2. Gemini Multimodal Understanding & Mode Routing** | Uses `google-genai` (`gemini-3.5-flash-lite` primary with automatic `gemini-3.5-flash` failover on `503/504/429/timeout`, resilient JSON repair). Classifies every case into one of 4 deterministic modes (`document_review`, `active_emergency`, `environmental_check`, `general_safety`) so hospitals, weather, news, and seismic tools only fire when relevant. Extracts verbatim `source_quote` and normalized `0..1000` image `bbox` coordinates. | `_generate_with_fallback`, `_parse_json_response`, `EXTRACTION_SYSTEM_PROMPT` in [gemini_service.py](backend/app/gemini_service.py) |
| **3. Verify *Before* Suggesting Any Action** | Streams real-time SSE verification steps before producing the final plan: <br>• **Global Medicines (Zero Hardcoding):** Splits combo salts (`_build_salt_candidates`) and queries **NIH RxNorm** → **Global NIH PubChem** (handles Indian/international salts like Aceclofenac, Teneligliptin, Telmisartan) + **OpenFDA Drug Labels** (DailyMed links).<br>• **Deterministic Safety Engine:** Exact numeric lab thresholds (`eGFR`, `Creatinine`, `Potassium`, `Hemoglobin`, `Platelets`, `HbA1c`, `SpO2`, `INR`), duplicate active ingredients, allergy-class conflicts, `Warfarin + Aspirin/NSAID` bleeding risk, `Metformin + eGFR <30 / 30–45`, and crisis SOS phone deduplication.<br>• **Live World Grounding:** **Open-Meteo** live weather/AQI, **Google News RSS** strictly filtered to `≤ 48 hours`, **USGS** seismic sensors (`350 km`), and **OpenStreetMap Nominatim** with strict `~18 km` bounded `viewbox` (`25 km` max guard) + emergency-capable hospital filter.<br>• **Human Verification Gate:** Illegible doses (`Lasix ?? mg`) or missing SOS details pause in an amber confirmation card (`Ask the doctor` / `I know the dose`) instead of guessing. | [verifiers.py](backend/app/verifiers.py) (`verify_drug_rxnorm`, `verify_drug_openfda`, `evaluate_lab_claims`, `run_medical_conflict_engine`, `fetch_live_environment`, `fetch_live_news_headlines`, `check_live_earthquakes`, `run_crisis_verification_engine`), `/api/analyze/stream` & `/api/confirm-claim` in [main.py](backend/app/main.py) |
| **4. All 4 Structured Outputs + Actionable Bridges** | 1. **Verdict & Grounded Summary** with interactive proof popovers that highlight exact text/image bounding boxes in the sticky `Source` rail.<br>2. **Unified Action Checklist** (`Immediate`, `Do not do`, `Next`) with inline external `Proof` links and RFC-5545 **`.ics` calendar reminder export** (`/api/export/ics`).<br>3. **Verified Alerts** with official NIH/FDA/sensor citations.<br>4. **Editable Hospital Intake / Incident Report Form** + Print PDF, **FHIR / Incident JSON export**, **embedded interactive OpenStreetMap** with clickable facility pins & Google Maps routes, **1-tap country-aware emergency helplines** (`108`, `1906`, `112`, `911`), **Copy for ER**, **WhatsApp Share**, and **Grounded Q&A** (`/api/qa`). | [WorkspaceView.tsx](frontend/src/components/WorkspaceView.tsx), `_build_structured_export` & `export_ics` in [main.py](backend/app/main.py) |
| **5. Accessibility & Natural Script-Aware Multilingual UX** | Calm, warm editorial design ([DESIGN.md](DESIGN.md)), mobile-responsive layout, **Larger Text** mode, **PII Redaction** toggle, **Web Speech Read-Aloud** (using detected BCP-47 `speech_locale`), and **script-aware natural language auto-matching**: English/Hinglish → plain English; native scripts (Hindi Devanagari, Tamil, Punjabi, Bengali, Marathi, etc.) → warm, everyday spoken phrasing (including localized Python guardrails & lab notes via `localize_deterministic_items`), plus 1-click Hindi toggle. | [DESIGN.md](DESIGN.md), [App.tsx](frontend/src/App.tsx), `localize_deterministic_items` & `translate_outputs` in [gemini_service.py](backend/app/gemini_service.py) |
| **6. Production Security Fortification** | **Zero-retention** stateless architecture (no database, `Cache-Control: no-store` on `/api/*`). Hardened against 18 adversarial attack vectors — see full breakdown below. | [main.py](backend/app/main.py), [models.py](backend/app/models.py), [gemini_service.py](backend/app/gemini_service.py), [verifiers.py](backend/app/verifiers.py), [test_security_fortification.py](backend/tests/test_security_fortification.py) |
| **7. Cloud Run Deployment** | Multi-stage Docker build (Node 22 + Python 3.12), non-root `appuser`, `--no-server-header`, `/api/health` `HEALTHCHECK`, serves FastAPI + built React SPA from a single container on `PORT=8080`. | [Dockerfile](Dockerfile), [.dockerignore](.dockerignore) |

---

## Security & Fortification Summary (18/18 Adversarial Tests Passing)

Every defense is verified by automated tests in [test_security_fortification.py](backend/tests/test_security_fortification.py):

- **Tamper-Proof HMAC-SHA256 Ledger Integrity:** `/api/analyze/stream` and `/api/confirm-claim` sign every `AnalysisResult` (`_sign_analysis`). `/api/qa` and `/api/confirm-claim` verify `integrity_token` with constant-time `hmac.compare_digest` — blocking DevTools payload tampering or forged free-LLM-proxy abuse with `403 Forbidden`.
- **Same-Origin Enforcement & Cloud Run-Safe Rate Limiting:** Cross-origin browser `POST /api/*` requests are blocked with `403`. Rate limiting (`15 req/min` burst + `80 req/hr` per IP on AI routes, `30 req/min` on `/api/live-context`) reads only the **rightmost** proxy-appended `X-Forwarded-For` IP on Cloud Run (`K_SERVICE`), preventing leftmost header spoofing. An `asyncio.Semaphore(6)` concurrency guard prevents parallel flood OOMs.
- **Upload Magic-Byte Verification & Memory-Bomb Guard:** Strict binary MIME whitelist (blocks `image/svg+xml`), pre-decode base64 size cap (`MAX_B64_CHARS`), binary magic-byte header validation (`_verify_magic_bytes`) blocking HTML/JS polyglots disguised as PNG/JPEG/PDF, and 15 MB body-size guard covering both `Content-Length` and chunked transfers.
- **Prompt Injection, XXE, Protocol XSS, & Secret Scrubbing:** Strict regex validation on `target_language`, `<untrusted_user_source>` / `<user_question>` prompt delimiters, XML `<!DOCTYPE`/`<!ENTITY` rejection before RSS parsing, `http(s)://` URL validation in Pydantic + React `safeHttpUrl()`, `.ics` CRLF injection sanitization (`_ics_safe`), `_sanitize_error()` scrubbing `AIza...` keys/paths from errors, production `/docs` disabled by default, `sourcemap: false`, and strict `CSP` + `HSTS` + `X-Frame-Options: DENY`.

---

## Repository Structure

```text
├── backend/
│   ├── app/
│   │   ├── main.py             # FastAPI app, lifespan pooled AsyncClient, SSE orchestrator, .ics/FHIR exports
│   │   ├── security.py         # HMAC-SHA256 signing, BoundedTTLCache (O(1) LRU), deque rate limiter, error scrubbing, CSP
│   │   ├── gemini_service.py   # Cached google-genai singleton, multimodal extraction, 503/JSON failover, magic-byte validation
│   │   ├── drug_verifier.py    # TTL-cached NIH RxNorm, Global PubChem, and OpenFDA Drug Label verifiers
│   │   ├── clinical_rules.py   # Pre-compiled 9-lab thresholds, universal lab fallback, dynamic OpenFDA class-level DDI & allergy rules
│   │   ├── crisis_verifier.py  # TTL-cached OSM bounded search, Open-Meteo telemetry, 48h local News RSS, USGS seismic, SOS dedup
│   │   ├── verifiers.py        # Public verification facade re-exporting drug, clinical, and crisis modules
│   │   ├── models.py           # Strict Pydantic v2 schemas, URL protocol validators, field & list bounds
│   │   └── samples.py          # 4 built-in evaluation cases (incl. real blurred handwritten hospital OPD slip)
│   ├── samples/                # Privacy-blurred real handwritten OPD slip image
│   └── tests/
│       ├── test_verifiers.py               # 9 clinical, dynamic OpenFDA & crisis verification tests
│       └── test_security_fortification.py  # 18 adversarial security tests (HMAC, XFF, XXE, MIME polyglot, prompt injection, CORS)
├── frontend/
│   └── src/
│       ├── App.tsx             # App shell, SSE state, 8-language selector, Web Speech read-aloud, PII redaction, large text
│       ├── components/
│       │   ├── IntakeView.tsx      # Multimodal composer (text, photo/PDF drag-drop, mic voice recording, live weather)
│       │   ├── WorkspaceView.tsx   # Memoized verdict hero, proof popovers, Human Gate, checklist, interactive OSM map, Q&A
│       │   ├── ReferenceDrawer.tsx # React.memo deep-dive drawer (medicines, labs, alerts, editable handoff form)
│       │   └── SourceRail.tsx      # Sticky source viewer with inline quote highlights & padded image bounding boxes
│       ├── utils/safety.ts     # Shared PII redaction, strict http(s) URL sanitizer, and human source labels
│       └── api.ts / types.ts   # Typed SSE client & schemas
├── DESIGN.md                   # Editorial design system & accessibility specification
├── Dockerfile                  # Multi-stage non-root Cloud Run container
└── .env.example                # Environment variable reference
```

---

## Automated Verification & Security Test Commands

```bash
# 1. Clinical, dynamic OpenFDA & crisis verification tests (9/9)
python3 backend/tests/test_verifiers.py

# 2. Adversarial security fortification tests (18/18)
python3 backend/tests/test_security_fortification.py

# 3. Efficiency, LRU TTL cache, deque limiter & GZip tests (4/4)
python3 backend/tests/test_efficiency.py
```

---

## Local Run

```bash
cp .env.example .env
# Add GEMINI_API_KEY in .env (or paste in the top-right "Add API key" modal)

cd frontend && npm ci && npm run build && cd ..
cd backend && python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8080 --no-server-header
```

## Deploy to Google Cloud Run

```bash
gcloud run deploy lifebridge \
  --source . \
  --region asia-south1 \
  --allow-unauthenticated \
  --max-instances 3 \
  --memory 1Gi \
  --set-env-vars "GEMINI_API_KEY=YOUR_KEY,GEMINI_MODEL=gemini-3.5-flash-lite"
```
*(Or deploy directly from GitHub in Google Cloud Console → Cloud Run → Continuously deploy from a repository → Dockerfile.)*
