from __future__ import annotations

import gc
import hashlib
import json
import logging
import re
import time
from pathlib import Path
from typing import Callable, Sequence, TypeVar

import pandas as pd

from .config import FetchConfig

logger = logging.getLogger(__name__)

SUPPORTED_MARKET_DATA_SCHEMAS = {"mbp-1", "tbbo", "ohlcv-1m", "ohlcv-1d"}
RetryResult = TypeVar("RetryResult")


def _chunked(values: Sequence[str], size: int) -> list[list[str]]:
    return [list(values[i : i + size]) for i in range(0, len(values), size)]


def _normalize_symbol_list(symbols: str | Sequence[str | int]) -> list[str]:
    if isinstance(symbols, str):
        return [symbols]
    return [str(v) for v in symbols]


def _normalize_query_timestamp(value: object) -> pd.Timestamp | None:
    if value is None:
        return None
    try:
        if isinstance(value, (int, float)):
            return pd.Timestamp(int(value), unit="ns")
        text = str(value).strip()
        if text.isdigit():
            return pd.Timestamp(int(text), unit="ns")
        return pd.Timestamp(text)
    except Exception:
        return None


def _extract_http_status(exc: Exception) -> int | None:
    http_status = getattr(exc, "http_status", None)
    if isinstance(http_status, int):
        return http_status
    match = re.search(r"\b([45][0-9]{2})\b", str(exc))
    if match:
        try:
            return int(match.group(1))
        except Exception:
            return None
    return None


def _extract_retry_after_seconds(exc: Exception, default_seconds: float) -> float:
    headers = getattr(exc, "headers", None) or {}
    retry_after = headers.get("Retry-After") or headers.get("retry-after")
    if retry_after is not None:
        try:
            return max(float(retry_after), 0.0)
        except Exception:
            pass
    message = str(exc)
    match = re.search(r"Retry in\s+([0-9]+(?:\.[0-9]+)?)s", message, flags=re.IGNORECASE)
    if match:
        try:
            return max(float(match.group(1)), 0.0)
        except Exception:
            pass
    return default_seconds


def _is_rate_limit_error(exc: Exception) -> bool:
    return _extract_http_status(exc) == 429 or "429 Too Many Requests" in str(exc)


def _is_retryable_server_error(exc: Exception) -> bool:
    http_status = _extract_http_status(exc)
    if http_status in {500, 502, 503, 504}:
        return True
    message = str(exc)
    return any(code in message for code in ["500 ", "502 ", "503 ", "504 "])


def _is_no_data_error(exc: Exception) -> bool:
    if _extract_http_status(exc) != 422:
        return False
    message = str(exc)
    return (
        "data_no_data_found_for_request" in message
        or "No data was found for the request you submitted." in message
    )


def _call_with_retry(
    func: Callable[[], RetryResult],
    *,
    action_name: str,
    schema: str | None = None,
    max_retries: int = 8,
    base_retry_seconds: float = 2.0,
) -> RetryResult:
    for attempt in range(max_retries + 1):
        try:
            return func()
        except Exception as exc:
            can_retry_rate = _is_rate_limit_error(exc)
            can_retry_server = _is_retryable_server_error(exc)
            if (not can_retry_rate and not can_retry_server) or attempt >= max_retries:
                raise
            default_wait = base_retry_seconds * (2**attempt)
            wait = _extract_retry_after_seconds(exc, default_wait) if can_retry_rate else default_wait
            label = action_name if schema is None else f"{action_name} for schema={schema}"
            logger.warning(
                "%s failed: %s. attempt %d/%d, waiting %.1fs",
                label, exc, attempt + 1, max_retries + 1, wait,
            )
            time.sleep(wait)
    raise RuntimeError(f"{action_name} reached an unexpected retry state")


def _build_checkpoint_path(
    output_dir: Path,
    dataset: str,
    schema: str,
    start: str,
    end: str,
    stype_in: str,
    symbols: Sequence[str],
) -> Path:
    payload = {
        "dataset": dataset,
        "schema": schema,
        "start": start,
        "end": end,
        "stype_in": stype_in,
        "symbols": list(symbols),
    }
    digest = hashlib.sha1(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()[:16]
    checkpoint_dir = output_dir / "_checkpoints"
    checkpoint_dir.mkdir(parents=True, exist_ok=True)
    return checkpoint_dir / f"{schema}_{digest}.done.json"


def _load_existing_completed_chunk(
    output_dir: Path,
    dataset: str,
    schema: str,
    start: str,
    end: str,
    stype_in: str,
    symbols: Sequence[str],
) -> dict | None:
    expected_symbols = sorted(symbols)
    expected_start = pd.Timestamp(start)
    expected_end = pd.Timestamp(end)

    for child in sorted(output_dir.iterdir()) if output_dir.exists() else []:
        if not child.is_dir() or child.name == "_checkpoints":
            continue
        metadata_path = child / "metadata.json"
        if not metadata_path.exists():
            continue
        try:
            metadata = json.loads(metadata_path.read_text())
        except Exception:
            continue
        query = metadata.get("query", {}) if isinstance(metadata, dict) else {}
        query_symbols = _normalize_symbol_list(query.get("symbols", []))
        query_start = _normalize_query_timestamp(query.get("start"))
        query_end = _normalize_query_timestamp(query.get("end"))
        files = sorted(child.glob("*.dbn.zst"))
        if not files:
            continue
        if str(query.get("dataset")) != str(dataset):
            continue
        if str(query.get("schema")) != str(schema):
            continue
        if query_start != expected_start:
            continue
        if query_end != expected_end:
            continue
        if str(query.get("stype_in")) != str(stype_in):
            continue
        if sorted(query_symbols) != expected_symbols:
            continue
        return {
            "job": {
                "id": child.name,
                "dataset": dataset,
                "schema": schema,
                "state": "done",
            },
            "files": [str(p) for p in files],
            "saved_at": pd.Timestamp.utcnow().isoformat(),
            "recovered_from_existing_dir": str(child),
        }
    return None


class DatabentoBatchDownloader:
    """Stage 1 batch downloader — production implementation.

    Extracts core logic from datafetch_longterm_tbbo.ipynb.
    Supports incremental downloads via checkpoint files.
    """

    DATASET = "GLBX.MDP3"
    PRODUCT = "GC"
    DEFAULT_SCHEMAS = ("definition", "ohlcv-1m", "tbbo")
    FUTURES_LEAF = "gc_futures"
    OPTIONS_LEAF = "gc_options"
    BATCH_CHUNK_SIZE = 2000
    MAX_PENDING_JOBS = 4

    def __init__(self, config: FetchConfig):
        self.config = config
        if not self.config.api_key:
            raise ValueError(
                "DATABENTO_API_KEY not set. Export it or pass --api-key."
            )
        self._init_client()

    def _init_client(self) -> None:
        import databento as db

        self.client = db.Historical(self.config.api_key)
        self.dataset_dir = self.DATASET.lower().replace(".", "_")

    def _output_dir(self, schema: str, leaf_name: str) -> Path:
        return self.config.output_root / schema / self.dataset_dir / leaf_name

    def run(self) -> dict:
        """Execute full download pipeline: futures + options for all schemas."""
        logger.info(
            "Stage 1: downloading %s -> %s, schemas=%s",
            self.config.start, self.config.end, self.DEFAULT_SCHEMAS,
        )
        results: dict[str, object] = {"futures": {}, "options": {}}

        futures_symbols = self._get_futures_symbols()
        logger.info("Futures symbols: %d", len(futures_symbols))

        for schema in self.DEFAULT_SCHEMAS:
            output_dir = self._output_dir(schema, self.FUTURES_LEAF)
            output_dir.mkdir(parents=True, exist_ok=True)
            job, files = self._submit_and_download(
                symbols=futures_symbols,
                schema=schema,
                output_dir=output_dir,
                stype_in="parent",
            )
            results["futures"][schema] = {"job_id": job.get("id"), "files": len(files)}

        option_ids = self._get_option_universe()
        logger.info("Option instruments: %d", len(option_ids))

        for schema in self.DEFAULT_SCHEMAS:
            jobs, skipped = self._submit_option_chain_batches(
                option_ids=option_ids,
                schema=schema,
            )
            results["options"][schema] = {"jobs": len(jobs), "skipped_chunks": len(skipped)}

        logger.info("Stage 1 download complete: %s", results)
        return results

    def _get_futures_symbols(self) -> list[str]:
        """Get futures parent symbol for the product.

        Databento batch API does not support raw_symbol wildcards; use
        stype_in='parent' with the product root symbol instead.
        """
        return [f"{self.PRODUCT}.FUT"]

    def _get_option_universe(self) -> list[str]:
        """Scan definitions to build option instrument_id universe."""
        start_ts = pd.Timestamp(self.config.start).normalize()
        end_ts = pd.Timestamp(self.config.end).normalize()

        scan_dates = [start_ts]
        scan_dates.extend(pd.date_range(start_ts, end_ts, freq="MS").tolist())
        scan_dates.append(end_ts)
        as_of_dates = sorted(set(scan_dates))

        all_ids: set[str] = set()
        logger.info("Scanning definitions at %d time points for option universe", len(as_of_dates))

        for as_of_ts in as_of_dates:
            as_of_date = as_of_ts.strftime("%Y-%m-%d")
            try:
                def_df = self._load_definitions(as_of_date)
            except Exception as exc:
                logger.warning("Failed to load definitions for %s: %s", as_of_date, exc)
                continue
            options = self._filter_gold_options(def_df)
            if not options.empty and "instrument_id" in options.columns:
                all_ids.update(options["instrument_id"].astype(str).tolist())

        return sorted(all_ids)

    def _load_definitions(self, as_of_date: str) -> pd.DataFrame:
        request_start = pd.Timestamp(as_of_date, tz="UTC")
        request_end = request_start + pd.Timedelta(days=1)

        def _fetch():
            return self.client.timeseries.get_range(
                dataset=self.DATASET,
                schema="definition",
                symbols="ALL_SYMBOLS",
                start=request_start.isoformat(),
                end=request_end.isoformat(),
            )

        store = _call_with_retry(_fetch, action_name="load_definitions", schema="definition")
        return store.to_df()

    def _filter_gold_options(self, def_df: pd.DataFrame) -> pd.DataFrame:
        if def_df.empty:
            return def_df

        def _norm(col: str) -> pd.Series:
            if col not in def_df.columns:
                return pd.Series("", index=def_df.index)
            return def_df[col].fillna("").astype(str).str.upper()

        instrument_class = _norm("instrument_class")
        asset = _norm("asset")
        futures = def_df[instrument_class.eq("F") & asset.eq(self.PRODUCT.upper())]
        future_symbols = futures["raw_symbol"].fillna("").astype(str).str.upper().drop_duplicates().tolist()

        underlying = _norm("underlying")
        exchange = _norm("exchange")
        security_type = _norm("security_type")

        options = def_df[
            instrument_class.isin(["C", "P"])
            & underlying.isin(future_symbols)
            & exchange.eq("XCEC")
            & security_type.eq("OOF")
        ].copy()
        return options

    def _submit_and_download(
        self,
        symbols: list[str],
        schema: str,
        output_dir: Path,
        stype_in: str = "raw_symbol",
    ) -> tuple[dict, list[Path]]:
        normalized = _normalize_symbol_list(symbols)
        checkpoint_path = _build_checkpoint_path(
            output_dir, self.DATASET, schema,
            self.config.start, self.config.end, stype_in, normalized,
        )

        if checkpoint_path.exists():
            checkpoint = json.loads(checkpoint_path.read_text())
            logger.info("Skip completed chunk: schema=%s checkpoint=%s", schema, checkpoint_path.name)
            return checkpoint["job"], [Path(p) for p in checkpoint.get("files", [])]

        recovered = _load_existing_completed_chunk(
            output_dir, self.DATASET, schema,
            self.config.start, self.config.end, stype_in, normalized,
        )
        if recovered is not None:
            checkpoint_path.write_text(json.dumps(recovered, ensure_ascii=False, indent=2))
            logger.info("Recovered completed chunk from existing dir: schema=%s", schema)
            return recovered["job"], [Path(p) for p in recovered.get("files", [])]

        job = self._submit_job(normalized, schema, stype_in)
        return self._download_job(job, output_dir, checkpoint_path)

    def _submit_job(
        self, symbols: list[str], schema: str, stype_in: str = "raw_symbol"
    ) -> dict:
        def _submit():
            return self.client.batch.submit_job(
                dataset=self.DATASET,
                symbols=symbols,
                schema=schema,
                start=self.config.start,
                end=self.config.end,
                encoding="dbn",
                compression="zstd",
                split_duration="day",
                split_symbols=False,
                stype_in=stype_in,
            )

        job = _call_with_retry(_submit, action_name="submit_job", schema=schema)
        logger.info("Submitted job %s for schema=%s", job["id"], schema)
        return job

    def _wait_for_job(self, job_id: str, poll_seconds: float = 3.0) -> dict:
        while True:
            jobs = _call_with_retry(
                lambda: self.client.batch.list_jobs(states=["queued", "processing", "done"]),
                action_name=f"list_jobs for job={job_id}",
            )
            matches = [j for j in jobs if j["id"] == job_id]
            if matches and matches[0]["state"] == "done":
                return matches[0]
            time.sleep(poll_seconds)

    def _download_job(
        self, job: dict, output_dir: Path, checkpoint_path: Path
    ) -> tuple[dict, list[Path]]:
        done_job = self._wait_for_job(job["id"])
        files = _call_with_retry(
            lambda: self.client.batch.download(job_id=job["id"], output_dir=output_dir),
            action_name=f"download job={job['id']}",
        )
        logger.info("Downloaded %d files for job %s", len(files), job["id"])

        checkpoint_payload = {
            "job": done_job,
            "files": [str(p) for p in files],
            "saved_at": pd.Timestamp.utcnow().isoformat(),
        }
        checkpoint_path.write_text(json.dumps(checkpoint_payload, ensure_ascii=False, indent=2))
        gc.collect()
        return done_job, files

    def _submit_option_chain_batches(
        self, option_ids: list[str], schema: str
    ) -> tuple[list[dict], list[dict]]:
        output_dir = self._output_dir(schema, self.OPTIONS_LEAF)
        output_dir.mkdir(parents=True, exist_ok=True)

        jobs: list[dict] = []
        skipped: list[dict] = []
        pending: list[tuple[dict, Path]] = []
        chunks = _chunked(option_ids, self.BATCH_CHUNK_SIZE)

        logger.info(
            "Submitting %d batch jobs for %d option IDs, schema=%s",
            len(chunks), len(option_ids), schema,
        )

        def _drain():
            nonlocal pending
            for job, cp in pending:
                done_job, _ = self._download_job(job, output_dir, cp)
                jobs.append(done_job)
            pending = []

        for idx, chunk in enumerate(chunks, 1):
            checkpoint_path = _build_checkpoint_path(
                output_dir, self.DATASET, schema,
                self.config.start, self.config.end, "instrument_id", chunk,
            )
            if checkpoint_path.exists():
                cp = json.loads(checkpoint_path.read_text())
                jobs.append(cp["job"])
                logger.debug("Skip completed chunk %d/%d for schema=%s", idx, len(chunks), schema)
                continue

            recovered = _load_existing_completed_chunk(
                output_dir, self.DATASET, schema,
                self.config.start, self.config.end, "instrument_id", chunk,
            )
            if recovered is not None:
                checkpoint_path.write_text(json.dumps(recovered, ensure_ascii=False, indent=2))
                jobs.append(recovered["job"])
                continue

            if len(pending) >= self.MAX_PENDING_JOBS:
                _drain()

            try:
                job = self._submit_job(chunk, schema, stype_in="instrument_id")
            except Exception as exc:
                if not _is_no_data_error(exc):
                    raise
                skipped.append({"chunk": idx, "reason": "no_data", "schema": schema})
                logger.info("No data for chunk %d/%d schema=%s", idx, len(chunks), schema)
                continue

            pending.append((job, checkpoint_path))

        _drain()
        return jobs, skipped
