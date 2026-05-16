import argparse
import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta

import boto3
import pandas as pd
from botocore.config import Config
from botocore.exceptions import ClientError
from tqdm import tqdm

# ====== 默认配置 ======
DEFAULT_START_DATE = "2026-04-12"  # 默认起始日期，ISO 格式
DEFAULT_END_DATE = "2026-05-12"  # 默认结束日期，ISO 格式
DEFAULT_FEED = "trades"  # 可选: trades / quotes
DEFAULT_MODE = "both"  # 可选: download / extract-underlyings / both
DEFAULT_SP500_ONLY = False
DEFAULT_SP500_CSV_PATH = "/srv/quant/research/options/data/tmp/massive/sp500_historical_summary.csv"
DEFAULT_CHUNK_SIZE = 250_000
DEFAULT_DOWNLOAD_WORKERS = 4

ENDPOINT_URL = "https://files.massive.com"  # Massive flatfiles 的 S3-compatible endpoint
BUCKET_NAME = "flatfiles"  # Massive flatfiles bucket 名称

ACCESS_KEY = os.environ.get("MASSIVE_AWS_KEY", "f04c088e-d96f-4944-a048-8e419c0bd524")  # flatfiles access key，优先读环境变量
SECRET_KEY = os.environ.get("MASSIVE_AWS_SECRET", "0_STHVfnT0CLigISYj9Oo0SIWVVpC9vO")  # flatfiles secret key，优先读环境变量

DOWNLOAD_OUT_DIR = "/srv/quant/research/options/data/tmp/massive/raw_massive_data"  # 下载的 options 原始文件输出目录
SP500_DOWNLOAD_OUT_DIR = "/srv/quant/research/options/data/tmp/massive/raw_massive_data_sp500"  # 只保留 S&P 500 标的后的 options 输出目录
UNDERLYING_OUT_DIR = "/srv/quant/research/options/data/tmp/massive/option_underlyings"  # 提取后的标的列表输出目录
# =====================

OPTION_TICKER_RE = re.compile(r"^O:(?P<underlying>.+?)(?=\d{6}[CP]\d{8}$)")  # 从 OPRA 期权代码里提取 underlying ticker


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Download Massive options flatfiles or extract unique underlying stock tickers over a date range.")
    parser.add_argument("--start-date", default=DEFAULT_START_DATE, help="Inclusive start date in ISO format, for example 2026-04-12.")
    parser.add_argument("--end-date", default=DEFAULT_END_DATE, help="Inclusive end date in ISO format, for example 2026-05-12.")
    parser.add_argument(
        "--mode",
        default=DEFAULT_MODE,
        choices=["download", "extract-underlyings", "both"],
        help="download: fetch options flatfiles, extract-underlyings: parse local file, both: do download then extraction.",
    )
    parser.add_argument(
        "--feed",
        default=DEFAULT_FEED,
        choices=["trades", "quotes"],
        help="Options flatfiles feed to download/read.",
    )
    parser.add_argument("--download-out-dir", default=DOWNLOAD_OUT_DIR, help="Root directory for downloaded options flatfiles.")
    parser.add_argument("--sp500-download-out-dir", default=SP500_DOWNLOAD_OUT_DIR, help="Root directory for S&P 500 filtered options flatfiles.")
    parser.add_argument("--underlying-out-dir", default=UNDERLYING_OUT_DIR, help="Output directory for extracted underlying ticker lists.")
    parser.add_argument("--chunk-size", type=int, default=DEFAULT_CHUNK_SIZE, help="Rows per streamed CSV chunk when reading flatfiles.")
    parser.add_argument("--download-workers", type=int, default=DEFAULT_DOWNLOAD_WORKERS, help="Maximum concurrent day-level flatfile download workers.")
    parser.add_argument("--sp500-csv-path", default=DEFAULT_SP500_CSV_PATH, help="CSV path used to load S&P 500 symbols. The file must contain one of: symbol, ticker, underlying_ticker.")
    parser.add_argument("--sp500-only", dest="sp500_only", action="store_true", default=DEFAULT_SP500_ONLY, help="Only keep option rows whose underlying is in the S&P 500 symbol CSV.")
    parser.add_argument("--all-underlyings", dest="sp500_only", action="store_false", help="Disable S&P 500 filtering and keep the full daily flatfile.")
    return parser


def resolve_date_range(args: argparse.Namespace) -> list[date]:
    if args.start_date or args.end_date:
        if not args.start_date or not args.end_date:
            raise ValueError("--start-date and --end-date must be provided together.")
        start_date = date.fromisoformat(args.start_date)
        end_date = date.fromisoformat(args.end_date)
    else:
        start_date = date(int(args.year), int(args.month), int(args.day))
        end_date = start_date

    if start_date > end_date:
        raise ValueError("start date must be earlier than or equal to end date.")

    total_days = (end_date - start_date).days + 1
    return [start_date + timedelta(days=offset) for offset in range(total_days)]


def resolve_dataset(feed: str) -> str:
    mapping = {
        "trades": "trades_v1",
        "quotes": "quotes_v1",
    }
    return mapping[feed]


def build_prefix(year: str, month: str, day: str, dataset: str) -> str:
    return f"us_options_opra/{dataset}/{year}/{month}/{year}-{month}-{day}"


def create_s3_client():
    if not ACCESS_KEY or not SECRET_KEY:
        raise RuntimeError("Missing credentials. Set MASSIVE_AWS_KEY and MASSIVE_AWS_SECRET.")

    return boto3.client(
        "s3",
        endpoint_url=ENDPOINT_URL,
        aws_access_key_id=ACCESS_KEY,
        aws_secret_access_key=SECRET_KEY,
        config=Config(signature_version="s3v4"),
    )


def list_daily_keys(s3, bucket: str, prefix: str) -> list[str]:
    paginator = s3.get_paginator("list_objects_v2")
    keys = []
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        for obj in page.get("Contents", []):
            key = obj["Key"]
            if key.endswith(".csv") or key.endswith(".csv.gz"):
                keys.append(key)
    return sorted(keys)


def load_sp500_symbols(csv_path: str) -> set[str]:
    if not os.path.exists(csv_path):
        raise FileNotFoundError(f"S&P 500 csv not found: {csv_path}")

    sp500_df = pd.read_csv(csv_path)
    candidate_columns = ["symbol", "ticker", "underlying_ticker"]
    source_column = next((column for column in candidate_columns if column in sp500_df.columns), None)
    if source_column is None:
        raise ValueError(
            f"S&P 500 csv must contain one of {candidate_columns}, got columns={sp500_df.columns.tolist()}"
        )

    symbols = (
        sp500_df[source_column]
        .dropna()
        .astype(str)
        .str.strip()
        .str.replace(".", "-", regex=False)
    )
    symbols = symbols[symbols != ""]
    return set(symbols.tolist())


def stream_copy_flatfile_via_s3(
    s3,
    bucket: str,
    key: str,
    out_path: str,
    chunksize: int = DEFAULT_CHUNK_SIZE,
) -> int:
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    response = s3.get_object(Bucket=bucket, Key=key)
    body = response["Body"]
    compression = "gzip" if key.endswith(".gz") else None
    total_rows = 0
    wrote_header = False
    columns = None

    reader = pd.read_csv(body, compression=compression, chunksize=chunksize)
    for chunk in reader:
        columns = chunk.columns
        chunk.to_csv(
            out_path,
            index=False,
            mode="a" if wrote_header else "w",
            header=not wrote_header,
            compression="gzip" if out_path.endswith(".gz") else None,
        )
        total_rows += len(chunk)
        wrote_header = True

    if not wrote_header:
        pd.DataFrame(columns=columns if columns is not None else ["ticker"]).to_csv(
            out_path,
            index=False,
            compression="gzip" if out_path.endswith(".gz") else None,
        )

    print(f"streamed {total_rows:,} rows: s3://{bucket}/{key} -> {out_path}")
    return total_rows


def stream_filter_sp500_options_via_s3(
    s3,
    bucket: str,
    key: str,
    out_path: str,
    allowed_underlyings: set[str],
    chunksize: int = 250_000,
) -> int:
    os.makedirs(os.path.dirname(out_path), exist_ok=True)

    response = s3.get_object(Bucket=bucket, Key=key)
    body = response["Body"]
    compression = "gzip" if key.endswith(".gz") else None
    reader = pd.read_csv(body, compression=compression, chunksize=chunksize)

    total_rows = 0
    wrote_header = False
    columns = None

    for chunk in reader:
        columns = chunk.columns
        underlying = chunk["ticker"].map(extract_underlying)
        filtered_chunk = chunk.loc[underlying.isin(allowed_underlyings)].copy()
        if filtered_chunk.empty:
            continue

        filtered_chunk.to_csv(
            out_path,
            index=False,
            mode="a" if wrote_header else "w",
            header=not wrote_header,
            compression="gzip" if out_path.endswith(".gz") else None,
        )
        total_rows += len(filtered_chunk)
        wrote_header = True

    if not wrote_header:
        pd.DataFrame(columns=columns if columns is not None else ["ticker"]).to_csv(
            out_path,
            index=False,
            compression="gzip" if out_path.endswith(".gz") else None,
        )

    print(f"filtered {total_rows:,} rows: s3://{bucket}/{key} -> {out_path}")
    return total_rows


def download_options_file(
    s3,
    feed: str,
    year: str,
    month: str,
    day: str,
    out_dir: str,
    sp500_only: bool = False,
    allowed_underlyings: set[str] | None = None,
    chunksize: int = DEFAULT_CHUNK_SIZE,
) -> str | None:
    dataset = resolve_dataset(feed)
    prefix = build_prefix(year, month, day, dataset)
    print("listing prefix:", prefix)

    try:
        keys = list_daily_keys(s3, BUCKET_NAME, prefix)
    except ClientError as exc:
        raise RuntimeError(f"failed to list {prefix}: {exc}") from exc

    if not keys:
        print(f"skipping {year}-{month}-{day}: no flatfiles found under prefix {prefix}")
        return None

    if len(keys) != 1:
        print(f"found {len(keys)} file(s), downloading all")

    last_out_path = ""
    for key in keys:
        filename = os.path.basename(key)
        out_path = os.path.join(out_dir, feed, year, month, filename)
        if sp500_only:
            if not allowed_underlyings:
                raise RuntimeError("sp500_only=True requires a non-empty allowed_underlyings set.")
            stream_filter_sp500_options_via_s3(s3, BUCKET_NAME, key, out_path, allowed_underlyings, chunksize=chunksize)
        else:
            stream_copy_flatfile_via_s3(s3, BUCKET_NAME, key, out_path, chunksize=chunksize)
        last_out_path = out_path
    return last_out_path


def build_input_path(root_dir: str, feed: str, year: str, month: str, day: str) -> str:
    candidates = [
        os.path.join(root_dir, feed, year, month, f"{year}-{month}-{day}.csv.gz"),
        os.path.join(root_dir, feed, year, month, f"{year}-{month}-{day}.csv"),
        os.path.join(root_dir, feed, f"{year}-{month}-{day}.csv.gz"),
        os.path.join(root_dir, feed, f"{year}-{month}-{day}.csv"),
    ]
    for path in candidates:
        if os.path.exists(path):
            return path
    raise FileNotFoundError(f"No options file found for {feed} {year}-{month}-{day} under {root_dir}")


def extract_underlying(option_ticker: str) -> str | None:
    if not isinstance(option_ticker, str):
        return None
    match = OPTION_TICKER_RE.match(option_ticker)
    if not match:
        return None
    return match.group("underlying")


def load_unique_underlyings(input_path: str, chunksize: int = DEFAULT_CHUNK_SIZE) -> set[str]:
    unique_underlyings: set[str] = set()

    for chunk in pd.read_csv(input_path, usecols=["ticker"], chunksize=chunksize):
        underlyings = chunk["ticker"].map(extract_underlying).dropna()
        if underlyings.empty:
            continue
        unique_underlyings.update(underlyings.astype(str).tolist())

    return unique_underlyings


def write_output(underlyings: pd.Series, out_path: str):
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    out_df = pd.DataFrame({"underlying_ticker": underlyings})
    out_df.to_csv(out_path, index=False)
    print(f"wrote {len(out_df)} unique underlyings -> {out_path}")


def build_underlyings_out_path(out_dir: str, feed: str, start_label: str, end_label: str) -> str:
    return os.path.join(out_dir, feed, f"{start_label}_{end_label}_underlyings.csv")


def extract_underlyings_for_date_range(feed: str, dates: list[date], input_dir: str, out_dir: str) -> str:
    all_underlyings: set[str] = set()
    start_label = dates[0].isoformat()
    end_label = dates[-1].isoformat()

    for current_date in tqdm(dates, desc="Extracting underlyings"):
        year = f"{current_date.year:04d}"
        month = f"{current_date.month:02d}"
        day = f"{current_date.day:02d}"
        try:
            input_path = build_input_path(input_dir, feed, year, month, day)
        except FileNotFoundError:
            print(f"skipping {year}-{month}-{day}: local options file not found")
            continue
        print("reading:", input_path)
        all_underlyings.update(load_unique_underlyings(input_path))

    if not all_underlyings:
        raise RuntimeError(f"no local options files found for feed={feed} in range {start_label} to {end_label}")

    underlyings = pd.Series(sorted(all_underlyings), dtype="string")
    out_path = build_underlyings_out_path(out_dir, feed, start_label, end_label)
    write_output(underlyings, out_path)
    print(underlyings.head(20).to_string(index=False))
    return out_path


def download_options_for_date_range(
    *,
    dates: list[date],
    feed: str,
    out_dir: str,
    sp500_only: bool,
    allowed_underlyings: set[str] | None,
    chunksize: int,
    max_workers: int,
) -> list[str]:
    completed_paths: list[str] = []

    def download_one(current_date: date) -> str | None:
        s3_client = create_s3_client()
        year = f"{current_date.year:04d}"
        month = f"{current_date.month:02d}"
        day = f"{current_date.day:02d}"
        return download_options_file(
            s3=s3_client,
            feed=feed,
            year=year,
            month=month,
            day=day,
            out_dir=out_dir,
            sp500_only=sp500_only,
            allowed_underlyings=allowed_underlyings,
            chunksize=chunksize,
        )

    with ThreadPoolExecutor(max_workers=max(1, max_workers)) as executor:
        futures = {executor.submit(download_one, current_date): current_date for current_date in dates}
        with tqdm(total=len(futures), desc="Downloading option files", unit="day") as progress:
            for future in as_completed(futures):
                current_date = futures[future]
                try:
                    out_path = future.result()
                    if out_path:
                        completed_paths.append(out_path)
                except Exception as exc:
                    iso_date = current_date.isoformat()
                    raise RuntimeError(f"download failed for {iso_date}: {exc}") from exc
                finally:
                    progress.update(1)

    return completed_paths


def main():
    args = build_parser().parse_args()
    dates = resolve_date_range(args)
    allowed_underlyings = load_sp500_symbols(args.sp500_csv_path) if args.sp500_only else None
    input_dir = args.sp500_download_out_dir if args.sp500_only else args.download_out_dir

    if args.sp500_only:
        print(f"loaded {len(allowed_underlyings):,} S&P 500 symbols from {args.sp500_csv_path}")
    else:
        print("S&P 500 filtering disabled; streaming full OPRA flatfiles.")

    if args.mode in {"download", "both"}:
        download_options_for_date_range(
            dates=dates,
            feed=args.feed,
            out_dir=input_dir,
            sp500_only=args.sp500_only,
            allowed_underlyings=allowed_underlyings,
            chunksize=max(1, args.chunk_size),
            max_workers=max(1, args.download_workers),
        )

    if args.mode in {"extract-underlyings", "both"}:
        extract_underlyings_for_date_range(args.feed, dates, input_dir, args.underlying_out_dir)


if __name__ == "__main__":
    main()