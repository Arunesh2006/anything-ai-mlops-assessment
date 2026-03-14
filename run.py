"""Batch signal processing pipeline for technical assessment.

This module implements a production-style, class-based batch job that:
- Validates YAML configuration with Pydantic.
- Reads and validates CSV input data.
- Computes rolling-mean trading signals.
- Produces strict JSON output for success and error cases.
"""

from __future__ import annotations

import argparse
import io
import json
import logging
import sys
import time
from pathlib import Path
from typing import Any, Dict

import numpy as np
import pandas as pd
import yaml
from pydantic import BaseModel, ValidationError

try:
    from pydantic import field_validator
except ImportError:  # pragma: no cover - compatibility for pydantic v1
    from pydantic import validator as field_validator


class AppConfig(BaseModel):
    """Validated application configuration loaded from YAML."""

    seed: int
    window: int
    version: str

    @field_validator("window")
    @classmethod
    def validate_window(cls, value: int) -> int:
        """Ensure rolling window size is a positive integer.

        Args:
            value: Rolling window value from configuration.

        Returns:
            The validated positive window value.

        Raises:
            ValueError: If window is not greater than zero.
        """
        if value <= 0:
            raise ValueError("'window' must be greater than 0")
        return value


class SignalPipeline:
    """Encapsulates batch signal generation and metric computation."""

    def __init__(self, input_path: Path, config_path: Path, output_path: Path) -> None:
        """Initialize the pipeline.

        Args:
            input_path: Path to input CSV file.
            config_path: Path to YAML configuration file.
            output_path: Path where metrics JSON will be written.
        """
        self.input_path = input_path
        self.config_path = config_path
        self.output_path = output_path
        self.config: AppConfig | None = None

    def load_config(self) -> AppConfig:
        """Load and validate YAML configuration.

        Returns:
            Parsed and validated AppConfig object.

        Raises:
            FileNotFoundError: If config file does not exist.
            ValueError: If config file is empty or malformed.
            ValidationError: If required config fields are invalid/missing.
        """
        if not self.config_path.exists():
            raise FileNotFoundError(f"Configuration file not found: {self.config_path}")

        with self.config_path.open("r", encoding="utf-8") as file_obj:
            raw_config: Dict[str, Any] | None = yaml.safe_load(file_obj)

        if raw_config is None:
            raise ValueError("Configuration file is empty")
        if not isinstance(raw_config, dict):
            raise ValueError("Configuration YAML must define a mapping/object")

        if hasattr(AppConfig, "model_validate"):
            config = AppConfig.model_validate(raw_config)
        else:
            config = AppConfig.parse_obj(raw_config)
        self.config = config
        return config

    def _read_csv_with_fallback(self) -> pd.DataFrame:
        """Read CSV with fallback support for fully-quoted row format.

        Returns:
            Parsed pandas dataframe.

        Raises:
            ValueError: If CSV cannot be parsed by supported strategies.
        """
        try:
            dataframe = pd.read_csv(self.input_path)
            if len(dataframe.columns) > 1:
                return dataframe
        except Exception:
            dataframe = None

        try:
            raw_text = self.input_path.read_text(encoding="utf-8")
        except Exception as exc:
            raise ValueError(f"Failed to read CSV: {exc}") from exc

        normalized_lines = [line.strip().strip('"') for line in raw_text.splitlines() if line.strip()]
        normalized_text = "\n".join(normalized_lines)

        try:
            return pd.read_csv(io.StringIO(normalized_text))
        except pd.errors.EmptyDataError as exc:
            raise ValueError("Input CSV file is empty") from exc
        except pd.errors.ParserError as exc:
            raise ValueError("Input CSV is invalid or malformed") from exc
        except Exception as exc:
            raise ValueError(f"Failed to read CSV: {exc}") from exc

    def load_input_data(self) -> pd.DataFrame:
        """Load and validate input CSV.

        Returns:
            Input dataframe with a validated numeric 'close' column.

        Raises:
            FileNotFoundError: If input file does not exist.
            ValueError: If file is empty, invalid CSV, missing 'close', or bad data.
        """
        if not self.input_path.exists():
            raise FileNotFoundError(f"Input file not found: {self.input_path}")

        if self.input_path.stat().st_size == 0:
            raise ValueError("Input CSV file is empty")

        try:
            dataframe = self._read_csv_with_fallback()
        except pd.errors.EmptyDataError as exc:
            raise ValueError("Input CSV file is empty") from exc
        except pd.errors.ParserError as exc:
            raise ValueError("Input CSV is invalid or malformed") from exc
        except Exception as exc:
            raise ValueError(f"Failed to read CSV: {exc}") from exc

        if dataframe.empty:
            raise ValueError("Input CSV has no rows")

        if "close" not in dataframe.columns:
            raise ValueError("Input CSV must contain a 'close' column")

        try:
            dataframe["close"] = pd.to_numeric(dataframe["close"], errors="raise")
        except Exception as exc:
            raise ValueError("'close' column must contain numeric values") from exc

        return dataframe

    def compute_metrics(self, dataframe: pd.DataFrame, latency_ms: int) -> Dict[str, Any]:
        """Compute rolling signal and metrics payload.

        Args:
            dataframe: Validated dataframe containing 'close'.
            latency_ms: Total script runtime in milliseconds.

        Returns:
            Success metrics payload with strict keys and formatting.

        Raises:
            RuntimeError: If configuration is not loaded prior to computation.
        """
        if self.config is None:
            raise RuntimeError("Configuration not loaded")

        working_df = dataframe.copy()
        working_df["rolling_mean"] = working_df["close"].rolling(window=self.config.window).mean()

        # Drop NaN rows from rolling warm-up period before signal calculation.
        working_df = working_df.dropna(subset=["rolling_mean"]).copy()

        if working_df.empty:
            rows_processed = 0
            signal_rate = 0.0
        else:
            working_df["signal"] = (working_df["close"] > working_df["rolling_mean"]).astype(int)
            rows_processed = int(len(working_df))
            signal_rate = float(working_df["signal"].mean())

        return {
            "version": self.config.version,
            "rows_processed": rows_processed,
            "metric": "signal_rate",
            "value": round(signal_rate, 4),
            "latency_ms": int(latency_ms),
            "seed": self.config.seed,
            "status": "success",
        }

    def build_error_payload(self, error_message: str) -> Dict[str, Any]:
        """Build strict error payload.

        Args:
            error_message: Error details to include in output.

        Returns:
            Error payload dictionary.
        """
        version = self.config.version if self.config is not None else "v1"
        return {
            "version": version,
            "status": "error",
            "error_message": error_message,
        }

    def write_output(self, payload: Dict[str, Any]) -> None:
        """Write metrics payload to JSON file and stdout.

        Args:
            payload: Payload dictionary for output.
        """
        self.output_path.parent.mkdir(parents=True, exist_ok=True)

        with self.output_path.open("w", encoding="utf-8") as output_file:
            json.dump(payload, output_file, ensure_ascii=False)

        print(json.dumps(payload, ensure_ascii=False))


def setup_logger(log_file_path: Path) -> logging.Logger:
    """Configure logger with both console and file handlers.

    Args:
        log_file_path: Target log file path from CLI argument.

    Returns:
        Configured logger instance.
    """
    log_file_path.parent.mkdir(parents=True, exist_ok=True)

    logger = logging.getLogger("signal_pipeline")
    logger.setLevel(logging.INFO)
    logger.propagate = False

    logger.handlers.clear()

    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = logging.FileHandler(log_file_path, encoding="utf-8")
    file_handler.setFormatter(formatter)

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(formatter)

    logger.addHandler(file_handler)
    logger.addHandler(console_handler)

    return logger


def parse_args() -> argparse.Namespace:
    """Parse CLI arguments.

    Returns:
        Parsed argparse namespace.
    """
    parser = argparse.ArgumentParser(description="Run batch signal processing pipeline")
    parser.add_argument("--input", required=True, help="Path to input CSV file")
    parser.add_argument("--config", required=True, help="Path to YAML config file")
    parser.add_argument("--output", required=True, help="Path to output metrics JSON")
    parser.add_argument("--log-file", required=True, help="Path to log file")
    return parser.parse_args()


def main() -> None:
    """Entrypoint with global error handling and deterministic execution."""
    args = parse_args()
    start_time = time.perf_counter()
    logger = setup_logger(Path(args.log_file))

    pipeline = SignalPipeline(
        input_path=Path(args.input),
        config_path=Path(args.config),
        output_path=Path(args.output),
    )

    try:
        config = pipeline.load_config()
        np.random.seed(config.seed)
        logger.info("Loaded configuration successfully")

        dataframe = pipeline.load_input_data()
        logger.info("Loaded input data with %d rows", len(dataframe))

        latency_ms = int((time.perf_counter() - start_time) * 1000)
        payload = pipeline.compute_metrics(dataframe=dataframe, latency_ms=latency_ms)
        pipeline.write_output(payload)
        logger.info("Pipeline completed successfully")

    except (FileNotFoundError, ValueError, ValidationError, RuntimeError) as exc:
        logger.exception("Pipeline failed: %s", exc)
        error_payload = pipeline.build_error_payload(str(exc))
        pipeline.write_output(error_payload)
        sys.exit(1)
    except Exception as exc:
        logger.exception("Unexpected pipeline failure: %s", exc)
        error_payload = pipeline.build_error_payload(f"Unexpected error: {exc}")
        pipeline.write_output(error_payload)
        sys.exit(1)


if __name__ == "__main__":
    main()
