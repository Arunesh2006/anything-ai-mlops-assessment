# Production-Grade Batch Signal Pipeline

This project implements a production-oriented Python batch job for computing a deterministic rolling-mean signal metric from market close prices.

The script is executed using the required interface:

```bash
python run.py --input data.csv --config config.yaml --output metrics.json --log-file run.log
```

---

## Architecture and Design Choices

### Why OOP (`SignalPipeline`)

The solution uses an object-oriented design centered around a `SignalPipeline` class. This structure improves scalability and maintainability by separating concerns into clear methods:

- `load_config()` for validated config ingestion
- `load_input_data()` for resilient CSV loading and schema checks
- `compute_metrics()` for deterministic signal logic
- `write_output()` for strict JSON output behavior

This design makes each component independently testable and easy to swap/extend in future iterations (e.g., adding more metrics, alternate signal logic, or new data sources).

### Why Pydantic for Configuration

`pydantic` is used to parse and validate `config.yaml` into a strict `AppConfig` model with required fields:

- `seed: int`
- `window: int`
- `version: str`

This prevents runtime surprises by failing fast on missing or invalid config values, which is a key production requirement.

### Logging Strategy

Standard Python `logging` is configured to write to both:

- Console (`stdout`)
- A file path supplied via `--log-file`

This supports both local debugging and operational traceability in containerized or scheduled batch environments.

---

## Project Files

```text
.
├── run.py
├── config.yaml
├── requirements.txt
├── Dockerfile
├── README.md
├── data.csv
├── metrics.json
└── run.log
```

---

## Configuration

`config.yaml`:

```yaml
seed: 42
window: 5
version: "v1"
```

---

## Local Run Instructions

1. (Optional) Create and activate a virtual environment.
2. Install dependencies:

   ```bash
   pip install -r requirements.txt
   ```

3. Ensure `data.csv` exists in the project root and contains a `close` column.
4. Run:

   ```bash
   python run.py --input data.csv --config config.yaml --output metrics.json --log-file run.log
   ```

---

## Docker Instructions

Build image:

```bash
docker build -t mlops-task .
```

Run container:

```bash
docker run --rm mlops-task
```

The Docker image uses:

- `python:3.9-slim`
- non-root runtime user (`appuser`)
- dependency-first copy/install layering for efficient rebuilds

---

## Processing Logic Summary

1. Parse CLI arguments dynamically (no hardcoded paths).
2. Validate YAML config using Pydantic.
3. Set deterministic seed via `np.random.seed(seed)`.
4. Validate CSV input (missing file, empty file, invalid CSV, missing `close`, non-numeric `close`).
5. Compute rolling mean on `close` with configured `window`.
6. Drop warm-up rows (`window - 1`) where rolling mean is `NaN`.
7. Compute signal: `1` if `close > rolling_mean`, else `0`.
8. Emit metrics with runtime latency in milliseconds.
9. Always write `metrics.json` and print JSON to `stdout` (including error cases).

---

## Output Format (Strict)

### Success JSON

```json
{
  "version": "v1",
  "rows_processed": 123,
  "metric": "signal_rate",
  "value": 0.5123,
  "latency_ms": 18,
  "seed": 42,
  "status": "success"
}
```

### Error JSON

```json
{
  "version": "v1",
  "status": "error",
  "error_message": "Input CSV must contain a 'close' column"
}
```
