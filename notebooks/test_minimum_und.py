import argparse
import csv
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta
import gzip

import pandas as pd
from massive import RESTClient
from tqdm import tqdm

# ====== 默认配置 ======
DEFAULT_START_DATE = "2026-04-12"
DEFAULT_END_DATE = "2026-05-12"
DEFAULT_FEED = "trades"
DEFAULT_OPTION_FEED = "trades"
DEFAULT_LIMIT = 50000
DEFAULT_MAX_TICKERS = 0
DEFAULT_DOWNLOAD_WORKERS = 4
DEFAULT_WRITE_CHUNK_SIZE = 10_000

API_KEY = os.getenv("MASSIVE_API_KEY", "BPphzdkspRYm5m7up7DqqG5WR6udvpgQ")
UNDERLYING_DIR = "/srv/quant/research/options/data/tmp/massive/option_underlyings"
OUT_DIR = "/srv/quant/research/options/data/tmp/massive/raw_massive_data_und"
# =====================


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Read option underlyings and download underlying stock trades/quotes via Massive REST API over a date range.")
    parser.add_argument("--start-date", default=DEFAULT_START_DATE, help="Inclusive start date in ISO format, for example 2026-04-12.")
    parser.add_argument("--end-date", default=DEFAULT_END_DATE, help="Inclusive end date in ISO format, for example 2026-05-12.")
    parser.add_argument(
        "--feed",
        default=DEFAULT_FEED,
        choices=["trades", "quotes"],
        help="Underlying stock feed to download from REST API.",
    )
    parser.add_argument(
        "--option-feed",
        default=DEFAULT_OPTION_FEED,
        choices=["trades", "quotes"],
        help="Which option-underlyings file to read as the source ticker list.",
    )
    parser.add_argument("--underlyings-csv", default=None, help="Optional explicit path to a CSV containing an underlying_ticker column.")
    parser.add_argument("--api-key", default=API_KEY, help="Massive API key. Default reads MASSIVE_API_KEY env.")
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help="Per-request page size passed to Massive REST API.")
    parser.add_argument("--max-tickers", type=int, default=DEFAULT_MAX_TICKERS, help="Optional cap on number of underlyings to download. 0 means all.")
    parser.add_argument("--download-workers", type=int, default=DEFAULT_DOWNLOAD_WORKERS, help="Maximum concurrent ticker-day download workers.")
    parser.add_argument("--write-chunk-size", type=int, default=DEFAULT_WRITE_CHUNK_SIZE, help="Rows buffered before flushing streamed REST records to CSV.GZ.")
    parser.add_argument("--out-dir", default=OUT_DIR, help="Local output directory.")
    return parser


def resolve_date_range(args: argparse.Namespace) -> list[date]:
    if not args.start_date or not args.end_date:
        raise ValueError("--start-date and --end-date must be provided together.")
    start_date = date.fromisoformat(args.start_date)
    end_date = date.fromisoformat(args.end_date)

    if start_date > end_date:
        raise ValueError("start date must be earlier than or equal to end date.")

    total_days = (end_date - start_date).days + 1
    return [start_date + timedelta(days=offset) for offset in range(total_days)]


def build_underlyings_csv_path(option_feed: str, start_date: str, end_date: str) -> str:
    return os.path.join(
        UNDERLYING_DIR,
        option_feed,
        f"{start_date}_{end_date}_underlyings.csv",
    )


def read_underlyings(csv_path: str) -> list[str]:
    df = pd.read_csv(csv_path)
    if "underlying_ticker" not in df.columns:
        raise RuntimeError(f"CSV missing underlying_ticker column: {csv_path}")
    values = df["underlying_ticker"].dropna().astype(str).str.strip()
    return sorted(v for v in values.unique().tolist() if v)


def normalize_record(record) -> dict:
    if hasattr(record, "model_dump"):
        return record.model_dump()
    if hasattr(record, "__dict__"):
        return dict(vars(record))
    return dict(record)


def iter_records(client: RESTClient, feed: str, ticker: str, start_ts: str, end_ts: str, limit: int):
    params = {
        "ticker": ticker,
        "timestamp_gte": start_ts,
        "timestamp_lt": end_ts,
        "limit": limit,
        "sort": "timestamp",
        "order": "asc",
    }
    if feed == "trades":
        iterator = client.list_trades(**params)
    else:
        iterator = client.list_quotes(**params)
    for record in iterator:
        yield normalize_record(record)


def write_records(records_iter, out_path: str, chunk_size: int = DEFAULT_WRITE_CHUNK_SIZE) -> int:
    os.makedirs(os.path.dirname(out_path), exist_ok=True)

    rows_written = 0
    fieldnames: list[str] | None = None
    chunk: list[dict] = []

    def flush(writer):
        nonlocal chunk, rows_written, fieldnames
        if not chunk:
            return
        df = pd.DataFrame.from_records(chunk)
        if fieldnames is None:
            fieldnames = list(df.columns)
            writer.writerow(fieldnames)
        else:
            for column in fieldnames:
                if column not in df.columns:
                    df[column] = None
            extra_columns = [column for column in df.columns if column not in fieldnames]
            if extra_columns:
                df = df.drop(columns=extra_columns)
            df = df.reindex(columns=fieldnames)

        df.to_csv(writer, index=False, header=False)
        rows_written += len(df)
        chunk = []

    with gzip.open(out_path, "wt", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        for record in records_iter:
            chunk.append(record)
            if len(chunk) >= max(1, chunk_size):
                flush(writer)

        if chunk:
            flush(writer)

        if fieldnames is None:
            writer.writerow(["ticker"])

    return rows_written


def build_time_window(year: str, month: str, day: str) -> tuple[str, str, str]:
    start_date = date(int(year), int(month), int(day))
    end_date = start_date + timedelta(days=1)
    label = start_date.isoformat()
    return label, start_date.isoformat(), end_date.isoformat()


def download_underlyings_for_date_range(
    *,
    api_key: str,
    feed: str,
    underlyings: list[str],
    dates: list[date],
    out_dir: str,
    limit: int,
    max_workers: int,
    write_chunk_size: int,
) -> list[dict]:
    results: list[dict] = []

    def download_one(ticker: str, current_date: date) -> dict:
        client = RESTClient(api_key)
        year = f"{current_date.year:04d}"
        month = f"{current_date.month:02d}"
        day = f"{current_date.day:02d}"
        day_label, start_ts, end_ts = build_time_window(year, month, day)
        out_path = os.path.join(out_dir, feed, year, month, f"{ticker}_{day_label}.csv.gz")
        rows = write_records(
            iter_records(client, feed, ticker, start_ts, end_ts, limit),
            out_path,
            chunk_size=write_chunk_size,
        )
        return {
            "ticker": ticker,
            "date": day_label,
            "rows": rows,
            "out_path": out_path,
        }

    jobs = [(ticker, current_date) for current_date in dates for ticker in underlyings]
    with ThreadPoolExecutor(max_workers=max(1, max_workers)) as executor:
        futures = {
            executor.submit(download_one, ticker, current_date): (ticker, current_date)
            for ticker, current_date in jobs
        }
        with tqdm(total=len(futures), desc="Downloading underlyings", unit="ticker-day") as progress:
            for future in as_completed(futures):
                ticker, current_date = futures[future]
                try:
                    result = future.result()
                    results.append(result)
                    print(
                        f"[{result['date']}] {ticker} {feed}: wrote {result['rows']} rows -> {result['out_path']}"
                    )
                except Exception as exc:
                    raise RuntimeError(
                        f"failed to fetch {feed} for {ticker} on {current_date.isoformat()}: {exc}"
                    ) from exc
                finally:
                    progress.update(1)

    return results


def main():
    args = build_parser().parse_args()
    if not args.api_key:
        raise RuntimeError("Missing API key. Set MASSIVE_API_KEY or pass --api-key.")

    client = RESTClient(args.api_key)
    dates = resolve_date_range(args)
    underlyings_csv = args.underlyings_csv or build_underlyings_csv_path(args.option_feed, args.start_date, args.end_date)
    print("reading underlyings:", underlyings_csv)
    underlyings = read_underlyings(underlyings_csv)
    if args.max_tickers:
        underlyings = underlyings[: args.max_tickers]
    print(f"loaded {len(underlyings)} underlyings for {args.start_date} to {args.end_date}")

    download_underlyings_for_date_range(
        api_key=args.api_key,
        feed=args.feed,
        underlyings=underlyings,
        dates=dates,
        out_dir=args.out_dir,
        limit=args.limit,
        max_workers=max(1, args.download_workers),
        write_chunk_size=max(1, args.write_chunk_size),
    )


if __name__ == "__main__":
    main()