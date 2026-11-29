# Agents

Each agent has one role, typed Pydantic input/output, and depends only on ports
and domain. The orchestrator (`orchestrator/pipeline.py`) wires them in order.

## Person A — acquisition

| Agent | Input | Output | LLM | Why it exists |
|---|---|---|---|---|
| CleaningAgent (`agents/cleaning.py`) | `list[ModelRecord]` | `CleaningOutput` (models, rejected rows + reason, warnings) | no | Deterministic normalization: stable ids, power in W, dates, family key, acceptance-date window, dedup. |
| SearchAgent (`agents/search.py`) | `CleanedModel` | `SearchOutput` (ranked `DatasheetCandidate`s, query, `ranked_by`, tokens, latency) | optional | Finds candidate URLs via `SearchProvider` (cached) and ranks them: LLM if injected, else heuristic. |
| DownloadAgent (`agents/download.py`) | `CleanedModel`, candidates | `DownloadOutput` (`DownloadResult`, duplicate_of, reused_existing, errors, latency) | no | Tries candidates in rank order, names `Manufacturer_Model.pdf`, skips existing files, dedups by sha256. |

### Search ranking
Heuristic score (0..1): model name in URL/title +0.4, manufacturer in domain +0.25,
`.pdf` link +0.15, datasheet keyword (EN/DE/FR/ES) +0.15, manual/certificate/brochure
-0.3. The LLM prompt asks for the same criteria plus latest revision and language,
returns JSON validated by Pydantic; invalid answers are retried with the error fed
back, then the heuristic takes over.

### Politeness (HttpDownloader adapter)
Per-domain delay (`REQUEST_DELAY_SECONDS`), identifying User-Agent, robots.txt
checked and cached per host, retries with exponential backoff only for 429/5xx and
network errors, magic-byte PDF check (HTML/captcha/login pages rejected), 50 MB cap.

## Job flow

`PENDING --search--> SEARCHED --download--> DOWNLOADED` (Phase 1 stops here).
No candidate -> `NOT_FOUND`. Exception or all downloads failed -> `FAILED`; the
next run retries from `last_good_status` (search is not redone) up to
`--max-attempts`.

## Person B — understanding

| Agent | Input | Output | LLM | Why it exists |
|---|---|---|---|---|
| ExtractionAgent (`agents/extraction.py`) | `CleanedModel`, `pdf_path` | `ExtractionResult` (values keyed by schema field, tokens, latency) | yes | Reads pages via `PDFReader`, clarifies multi-model/merged tables, fills the YAML `ExtractionSchema` for one target model, and verifies quotes in code. |

### Extraction verification & known limitation
`ExtractionAgent` checks every non-`NA` value in code before returning it:
1. The cited 1-based `page` exists and the `snippet` appears verbatim (whitespace-normalized) on that page's text or table cells.
2. The `snippet` actually supports the returned `value` (handling formatted numbers like `"5,000"` = `5000`, compact codes like `"IP 66"` = `IP66`, range bounds like `"65 - 600"` for max `600`, and phase notation like `"1~"` = `1`). Any unsupported or unquoted value is downgraded to `NA`.

**Important limitation:** These checks only prove that the value and quote appear on that page and agree with each other — **they cannot prove that the value came from the correct model column** in a multi-column family datasheet (for instance, picking a sibling model's column on the same page still produces a real quote that supports that sibling's value). Detecting wrong-column picks belongs to downstream cross-checks (e.g. `ValidationAgent` checking CSV rated power and variant column alignment).

### Product profiles & unit conversions
- Product-specific schemas and validation rules live under `config/profiles/<name>/` (`schema.yaml` + `rules.yaml`), selected via `--profile` (default: `pv_inverter`; example: `microcontroller`).
- `ExtractionAgent` and `ValidationAgent` contain no hardcoded field names; CSV cross-checks, slash-pair warnings (`flag_slash_values`), and tilde tokens (`allow_tilde_token`) are driven by `rules.yaml`.
- Memory unit conversions follow the binary IEC/JEDEC convention: **1 MB = 1024 KB** (and **1 GB = 1024 MB**).

ValidationAgent: documented by Person B (`agents/validation.py`).

## Limites connues

- **Testé sur STM32F407VG, 20 premières pages, avec gemini-3.5-flash-lite :**
  - `gpio_count` et `flash_kb` sont retournés comme `NA`. La cause n'est pas encore confirmée (suspicion : colonnes non détectées comme en-têtes de modèle ou ambiguïté de sous-colonnes — plusieurs valeurs présentes dans la colonne `STM32F407Vx` pour Flash).
  - Un essai précédent sur 5 pages a retourné `gpio_count = 140` (maximum famille), marqué `OK` par l'extraction — illustrant le risque de valeur famille non détectée sans avertissement explicite.
- **Faux avertissement « different columns »** : persiste sur certaines phrases en prose comportant deux nombres séparés par « to » avec des unités (ex. « up to 192+4 Kbytes »). La correction du `_RANGE_RE` réduit les cas mais ne les élimine pas tous.
- **Datasheets longs** : la sélection de pages (scoring local + découpage en chunks) n'est pas encore implémentée. Les datasheets de plus de ~15 pages sont envoyés intégralement au LLM, ce qui peut dépasser les limites pratiques de contexte et augmenter le coût.
