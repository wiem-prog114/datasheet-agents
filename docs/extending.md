# Extending datasheet-agents

The project follows ports and adapters (`AGENTS.md`). Agents depend only on
`ports/` (Protocols) and `domain/` (Pydantic models). Concrete technologies live in
`adapters/`. The pipeline order is known only to `orchestrator/pipeline.py`. Most
extensions are a new YAML file or a new adapter, with no agent change.

## 1. Add a field to an existing profile (no code change)

Profiles live in `config/profiles/<name>/`:

- `schema.yaml`: one entry per field, with `name`, `type`
  (`string | number | integer | boolean | date`), `unit`, `description`,
  `synonyms` and `required`. The extraction prompt and the result columns are built
  from this file.
- `rules.yaml`: validation rules, namely plausible `ranges` per field (with unit),
  `family_qualifier_words` (phrases such as "up to" that trigger a WARNING),
  optional `csv_crosschecks` (compare a field with a CSV column, within
  `power_tolerance`), and slash-value options.

Example: to add `adc_channels` to `microcontroller`, append a field to
`schema.yaml` and, if useful, a range in `rules.yaml`. Then:

```powershell
python -m pytest tests/test_profiles.py
```

Existing batches are not re-extracted automatically. A new batch folder, or a run
without the cached LLM answers, is needed to fill the new field.

## 2. Add a product family (new profile)

Create `config/profiles/<new_name>/schema.yaml` and `rules.yaml`, using
`config/profiles/microcontroller/` as a template, and select it with `--profile`:

```powershell
python -m orchestrator run --input my_models.csv --profile <new_name> --data-dir data/<batch>
```

For the dashboard, readable field labels are optional (`FIELD_LABELS` in
`ui/dashboard.py`). Unknown fields are shown with their raw identifier.

## 3. Add an official source or an aggregator

`config/sources.yaml` lists the official domains of each manufacturer (and their
aliases) and the known aggregators. When ranking, an official domain gets +0.5
and an aggregator -0.5. When downloading, official direct PDFs are tried first
and aggregators last. No code change is needed. Check a model with:

```powershell
python -m orchestrator search-check "<Manufacturer>" "<Model>"
```

## 4. Add an adapter (search engine, LLM, OCR, storage, export)

1. Implement the matching Protocol from `ports/` in a new `adapters/<name>.py`.
   For example, a new search engine implements `SearchProvider.search(query)`.
2. Wire it where the adapters are selected (for search: the provider selection in
   `orchestrator/cli.py`, driven by `SEARCH_PROVIDER`). Keys come from `.env`
   through `config/settings.py` and are never written in code.
3. Add an offline test with a fake transport. Agents stay unchanged: the switch
   from `mock` to `tavily` search was done this way.

Rate limits, retries and caching belong in the adapter. See
`adapters/cached_search.py` and `adapters/gemini_llm.py`, which keep an on-disk
cache keyed by a hash of the request.

## 5. Add an agent (pipeline step)

1. Write a class in `agents/` with typed Pydantic input/output, depending only on
   ports and domain.
2. Register one step in `AcquisitionPipeline` (`orchestrator/pipeline.py`):
   `self.register(<status that triggers it>, "<name>", self._<name>_step)`. The
   step records its metadata in the job store and advances the job status.
3. Add tests. Resume works automatically: a finished status is never processed
   again.

## 6. Evaluation and supplementary scores

- Reference values: `eval/mcu_truth.csv` (`;`, UTF-8, columns
  `Fabricant;Modèle;Champ;Valeur;Unité;Fichier;Page`). Rules are in
  `docs/evaluation.md`. Never edit the reference after seeing system output.
- Runner: `python -m eval.runner --ground-truth <csv> --pdf-dir <dir> --profile <p> --out-dir <dir>`.
- Hand-documented supplementary scores (shown by the dashboard, never mixed with
  runner output) are declared per evaluation folder in
  `config/eval_supplement.yaml`. The dashboard shows them only when every listed
  decision matches that folder's runner files. Justify each decision in
  `docs/results/eval_annex.md`.

## 7. Windows note

On machines where Windows Smart App Control blocks unsigned DLLs, pandas may fail
to load. The dashboard therefore renders tables as escaped HTML and charts from
Arrow data, and the OCR adapter imports `pytesseract` lazily: an unusable OCR
stack is reported as "OCR unavailable" instead of crashing. Keep new UI code free
of `st.dataframe`, `st.table` and the built-in chart helpers, which need pandas.
