# Architecture

Ports & adapters. Agents depend only on `/ports` (interfaces) and `/domain`
(Pydantic models + pure logic). Adapters implement ports and are injected by the
orchestrator, the only component that knows the pipeline order.

## Pipeline and job states

```mermaid
flowchart LR
    CSV[(input CSV)] --> O[Orchestrator]
    O --> C[CleaningAgent<br/>no LLM]
    C --> S[SearchAgent<br/>heuristic or opt-in Gemini ranking]
    S --> D[DownloadAgent<br/>no LLM]
    D --> E[ExtractionAgent<br/>LLM + YAML schema]
    E --> V[ValidationAgent<br/>code first]
    V --> R[ReportAgent<br/>no LLM]
    R --> OUT[(CSV / Excel + quality report)]
    D -. PDFs + DownloadResult .-> PDF[(data/pdfs/)]
    PDF -.-> E
    O <--> JS[(SQLite job store)]
```

```mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> SEARCHED
    SEARCHED --> DOWNLOADED
    DOWNLOADED --> EXTRACTED
    EXTRACTED --> VALIDATED
    PENDING --> NOT_FOUND
    SEARCHED --> NOT_FOUND
    PENDING --> FAILED
    SEARCHED --> FAILED
    DOWNLOADED --> FAILED
    EXTRACTED --> FAILED
    FAILED --> SEARCHED: retry() -> last_good_status
    VALIDATED --> [*]
    NOT_FOUND --> [*]
```

A FAILED job keeps `last_good_status`; `retry()` puts it back there so finished
steps are never redone. `resumable_jobs(max_attempts)` returns every job that still
needs work, so one model's failure never stops the batch.

## Ports and adapters

```mermaid
classDiagram
    direction LR
    class LLMProvider { complete(prompt, system, json_schema) LLMResponse }
    class SearchProvider { search(query, max_results) list~DatasheetCandidate~ }
    class Downloader { download(url, dest) DownloadResult }
    class PDFReader { page_count(path) ; read_pages(path) list~PageContent~ }
    class OCRProvider { ocr_page(path, page, languages) str }
    class Storage { create_job ; advance ; mark_failed ; retry ; resumable_jobs }
    class Exporter { export(rows, path) Path }
    SearchProvider <|.. MockSearchProvider
    Downloader <|.. MockDownloader
    Storage <|.. SQLiteJobStore
```

| Port | Phase 0 adapter | Later |
|---|---|---|
| LLMProvider | – | Gemini (backoff + on-disk cache), available via `acquire --llm` |
| SearchProvider | `MockSearchProvider` (tests/samples) | real search API + cache |
| Downloader | `MockDownloader` (`mock://samples/…`) | httpx, rate limit, robots.txt |
| PDFReader / OCRProvider | – | PyMuPDF + pdfplumber / Tesseract |
| Storage | `SQLiteJobStore` | – |
| Exporter | – | CSV + Excel (openpyxl) |

## Layout

```
domain/    models.py (data contract), jobs.py (states), schema.py, naming.py   [shared]
ports/     one Protocol per port                                              [shared]
adapters/  sqlite_job_store, schema_loader, csv_input, mock_search, mock_downloader
config/    settings.py (env), extraction_schema.yaml, input.yaml (CSV layout)
tests/     pytest suite; tests/samples/ = fictitious sample PDFs + CSV
data/      runtime output (gitignored): pdfs/, jobs.sqlite, cache/
```

## Traceability contract

`ExtractedValue` = value, unit, source_file, page, snippet, confidence, verified.
A non-`NA` value without source_file + page + non-blank snippet is rejected by the
model itself. `NA` carries no evidence and can never be `verified`. The
ValidationAgent sets `verified=True` only after finding the snippet in the page text.
