"""Publish a sourced GPU rental snapshot and observed history using public feeds."""

import gzip
import json
import math
import os
import re
import sys
import tempfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from http.client import HTTPException
from io import BytesIO
from pathlib import Path
from statistics import median
from time import monotonic
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from zipfile import BadZipFile, ZipFile

OUTPUT = Path(__file__).resolve().parents[1] / "public" / "data.json"
ARCHIVE = OUTPUT.parents[1] / "archive"
LICENSE = "https://creativecommons.org/licenses/by/4.0/"
ECONOMY = "https://gpueconomy.com"
RENTAL = "https://gpurentalprices.com"
RENTAL_REPO = "https://github.com/adriannutiu/gpu-rental-prices"
PANEL_SEED_DAYS = 14
BENCHMARK_SOURCES = {
    "gpu-economy": "gpu-economy",
    "rental-prices": "rental-prices",
    "rental-prices-backfill": "rental-prices",
}
SOURCES = {
    "gpu-economy": ("GPU Economy", ECONOMY + "/data", "Current quotes and daily observations collected by GPU Rates"),
    "gpu-economy-history": ("GPU Economy · observed", ECONOMY + "/history.json", "Weekly GPU medians and measured H100 index"),
    "rental-prices": ("GPU Rental Prices", RENTAL + "/data", "Supplemental current quotes and daily observations collected by GPU Rates"),
    "rental-archive": ("GPU Rental Prices · archive", RENTAL_REPO + "/tree/main/data/snapshots", "Weekly sample of corrected, dated provider snapshots"),
}
PROVIDER_ALIASES = {
    "oci": "oracle", "verda": "datacrunch", "ovh": "ovhcloud", "massedcompute": "massed",
    "gmicloud": "gmi-cloud", "voltagepark": "voltage-park", "thundercompute": "thunder",
}
PROVIDER_NAMES = {
    "aws": "Amazon Web Services", "azure": "Microsoft Azure", "gcp": "Google Cloud",
    "cudo": "Cudo Compute", "oracle": "Oracle Cloud (OCI)", "datacrunch": "Verda",
    "runpod": "RunPod", "coreweave": "CoreWeave", "cloudrift": "CloudRift", "fluidstack": "FluidStack",
    "novita": "Novita AI", "spheron": "Spheron", "primeintellect": "Prime Intellect",
    "impossiblecloud": "Impossible Cloud", "synteq": "Synteq", "hyperai": "HyperAI",
    "digitalocean": "DigitalOcean",
}
RENTAL_MARKETS = {
    "on-demand": "on_demand", "secure": "on_demand", "spot": "spot",
    "community": "community", "marketplace": "marketplace", "serverless": "serverless",
    "reserved": "reserved", "shared": "shared",
}
GPU_ALIASES = {
    "a100-40gb": "a100-40", "a100-80gb": "a100-80", "v100-32gb": "v100-32",
    "rtx6000ada": "rtx-6000-ada", "rtxpro6000": "rtx-pro-6000", "a6000": "rtx-a6000",
    "rtx-pro-6000-maxq": "rtx-pro-6000-max-q", "rtx-4060-ti-16gb": "rtx-4060-ti-16",
    "rtx-5060-ti-16gb": "rtx-5060-ti-16",
}


def slug(value):
    return re.sub(r"[^a-z0-9]+", "-", str(value or "").lower()).strip("-")


def provider_id(value):
    value = slug(value)
    return PROVIDER_ALIASES.get(value, value)


def gpu_id(value):
    value = slug(value)
    return GPU_ALIASES.get(value, value)


def https_url(value):
    if isinstance(value, str):
        parsed = urlsplit(value)
        if parsed.scheme == "https" and parsed.hostname and not parsed.username:
            return value
    return None


def timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        normalized = re.sub(r"\.(\d+)", lambda match: "." + match[1][:6].ljust(6, "0"), value)
        result = datetime.fromisoformat(normalized.replace("Z", "+00:00"))
        if result.tzinfo is None:
            return result.replace(tzinfo=timezone.utc)
        return result.astimezone(timezone.utc)
    except ValueError:
        return None


def day_string(value):
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        return None


def positive_number(value):
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if result > 0 and math.isfinite(result) else None


def positive_count(value):
    result = positive_number(value)
    return int(result) if result and result.is_integer() else None


def iso_utc(value):
    return value.isoformat(timespec="seconds").replace("+00:00", "Z")


def quote_status(status, checked, now):
    if status in {"stopped", "thin_market"}:
        return status
    age = now - checked
    if age > timedelta(days=7):
        return "stopped"
    if status == "unconfirmed" or age > timedelta(hours=48):
        return "unconfirmed"
    return "live"


def prepare_quote(gpu, provider, market, price, source, checked, status, dataset, now, **details):
    checked = timestamp(checked)
    price = positive_number(price)
    source = https_url(source)
    if not all((gpu, provider, market, price, source, checked)) or checked > now:
        return None
    quote = {
        "gpu": gpu, "provider": provider, "market": market, "price": price, "source": source,
        "checked": iso_utc(checked), "status": quote_status(status, checked, now), "dataset": dataset,
    }
    quote.update({key: value for key, value in details.items() if value not in (None, "")})
    return quote


def economy_quotes(snapshot, now):
    quotes = []
    for row in snapshot["prices"]:
        quote = prepare_quote(
            gpu_id(row.get("gpu_id")), provider_id(row.get("provider_id")),
            slug(row.get("market") or row.get("price_type")).replace("-", "_"),
            row.get("usd_per_gpu_hour"), row.get("source_url"),
            row.get("last_confirmed_at") or row.get("scraped_at"), row.get("status"),
            "gpu-economy", now, region=row.get("region"), scope=row.get("price_scope"),
            configuration=row.get("instance"), gpuCount=positive_count(row.get("gpu_count")),
            listedPrice=positive_number(row.get("listed_price_hour")) or positive_number(row.get("listed_price_usd_hour")),
            listedCurrency=row.get("listed_currency"), listedUnit=row.get("listed_unit"),
            minCommitment=row.get("min_commitment"), statusReason=row.get("withheld_reason"),
        )
        if quote:
            quotes.append(quote)
    if not quotes:
        raise ValueError("the feed has no valid quotes")
    return quotes


def corrected_rental_kind(row, snapshot, errata):
    kind = row.get("kind")
    for rule in errata:
        if rule.get("provider") != row.get("provider") or not rule["from"] <= snapshot["date"] <= rule["to"]:
            continue
        if rule.get("gpus") != "*" and row.get("gpu") not in rule["gpus"]:
            continue
        if "kinds" in rule and row.get("kind") not in rule["kinds"]:
            continue
        if "usd_hr" in rule and positive_number(row.get("usd_hr")) != positive_number(rule["usd_hr"]):
            continue
        if rule.get("snapshot_generated_at", snapshot.get("generated_at")) != snapshot.get("generated_at"):
            continue
        action = rule["action"]
        if action == "exclude":
            return None
        if action.startswith("reclassify-"):
            kind = action.removeprefix("reclassify-")
    return kind


def rental_quote(row, snapshot, errata, now, dataset):
    kind = corrected_rental_kind(row, snapshot, errata)
    checked = timestamp(row.get("fetched_at"))
    status = "live" if checked and checked.date().isoformat() == snapshot["date"] else "unconfirmed"
    if row.get("provider") in snapshot.get("meta", {}).get("stale_providers", []):
        status = "unconfirmed"
    commitment = row.get("commitment")
    min_commitment = commitment
    if isinstance(commitment, dict):
        months = positive_count(commitment.get("months"))
        min_commitment = commitment.get("payment") or (f"{months} months" if months else None)
    return prepare_quote(
        gpu_id(row.get("gpu")), provider_id(row.get("provider")), RENTAL_MARKETS.get(kind),
        row.get("usd_hr"), row.get("source_url"), row.get("fetched_at"), status, dataset, now,
        region=row.get("region"), scope=row.get("rate_basis"), originalMarket=kind,
        configuration=row.get("instance"), minCommitment=min_commitment,
        minimumMonths=positive_count(commitment.get("months")) if isinstance(commitment, dict) else None,
        gpuCount=positive_count(row.get("min_gpus")), availability=row.get("availability"),
        vramGB=positive_count(row.get("vram_gb")), vcpus=positive_count(row.get("vcpus")),
        ramGB=positive_number(row.get("ram_gib")), disk=row.get("disk_label"),
    )


def rental_quotes(snapshot, errata, now, dataset="rental-prices"):
    quotes = [rental_quote(row, snapshot, errata, now, dataset) for row in snapshot["offers"]]
    return [quote for quote in quotes if quote]


def series_key(item):
    return (item["gpu"], item.get("provider", ""), item["market"])


def make_point(day, value, sample, dataset, cadence, **details):
    result = {"date": day, "value": round(value, 6), "source": dataset, "cadence": cadence}
    if sample:
        result["sample"] = sample
    result.update(details)
    return result


def group_series(groups):
    result = []
    for (gpu, provider, market), points in sorted(groups.items()):
        item = {"gpu": gpu, "market": market, "points": sorted(points, key=lambda point: point["date"])}
        if provider:
            item["provider"] = provider
        result.append(item)
    return result


def verified_quotes(quotes, day):
    for quote in quotes:
        if quote["status"] == "live" and quote["checked"][:10] == day and quote.get("availability") != "out-of-stock":
            yield quote


def observe_quotes(quotes, day, cadence="daily"):
    groups = defaultdict(list)
    for quote in verified_quotes(quotes, day):
        groups[series_key(quote)].append(quote)
    points = defaultdict(list)
    for key, rows in groups.items():
        picked = min(rows, key=lambda quote: quote["price"])
        points[key].append(make_point(day, picked["price"], len(rows), picked["dataset"], cadence))
    # GPU-level medians are over each provider's lowest quote for the same market.
    by_gpu = defaultdict(list)
    for (gpu, _, market), values in points.items():
        by_gpu[gpu, "", market].append(values[0])
    for key, values in by_gpu.items():
        points[key] = [make_point(day, median(row["value"] for row in values), len(values), values[0]["source"], cadence)]
    return group_series(points)


def economy_history(snapshot):
    result = defaultdict(list)
    for model in snapshot["models"]:
        gpu = gpu_id(model.get("gpu_id"))
        for item in model["series"]:
            if item["source"] != "gpueconomy":
                continue
            for row in item["weeks"]:
                day = day_string(row.get("week_start"))
                value = positive_number(row.get("median_usd_per_gpu_hour"))
                if not (gpu and day and value):
                    continue
                point = make_point(day, value, positive_count(row.get("providers")),
                                   "gpu-economy-history", "weekly", segment="observed")
                low = positive_number(row.get("min_usd_per_gpu_hour"))
                link = https_url(row.get("min_source_url"))
                if low and link:
                    point["lowestQuote"] = {
                        "value": round(low, 6), "provider": provider_id(row.get("min_provider")), "url": link,
                    }
                result[gpu, "", "on_demand"].append(point)
    if not result:
        raise ValueError("the history feed has no valid observations")
    return group_series(result)


def build_index(snapshot):
    points = []
    for row in snapshot["series"]:
        day = day_string(row.get("week_start"))
        price = positive_number(row.get("usd_per_gpu_hour"))
        if day and price:
            details = {"segment": "observed"}
            if row.get("vintage") == "provisional":
                details["provisional"] = True
            points.append(make_point(day, price, positive_count(row.get("providers")),
                                     "gpu-economy-history", "weekly", **details))
    if not points:
        raise ValueError("the index feed has no valid observations")
    return {
        "label": "Global H100 SXM rental benchmark", "unit": "USD / GPU-hour",
        "source": ECONOMY + "/price-index",
        "points": sorted(points, key=lambda point: point["date"]),
        "method": index_method(),
    }


def index_method():
    return (
        "GPU Economy’s weekly USD benchmark for one NVIDIA H100 SXM GPU-hour. "
        "The median uses eligible publicly listed provider-region rates. "
        "It excludes spot, reserved and marketplace floors and can include fixed-rate community cloud and serverless."
    )


def measured_points(points):
    return [point for point in points
            if point.get("source") in SOURCES and point.get("segment") != "reconstructed"]


def merge_series(*collections):
    accumulated = defaultdict(dict)
    for collection in collections:
        for series in collection:
            for point in series["points"]:
                accumulated[series_key(series)][point["date"]] = point
    return group_series({key: list(points.values()) for key, points in accumulated.items()})


def download(urls, limit=5_000_000, timeout=60):
    errors = []
    for url in urls:
        try:
            deadline = monotonic() + timeout
            request = Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; GPU Rates public data refresh)"})
            with urlopen(request, timeout=18) as response:
                body = bytearray()
                while len(body) <= limit and monotonic() < deadline:
                    chunk = response.read1(65_536)
                    if not chunk:
                        return bytes(body)
                    body.extend(chunk)
            raise ValueError("download exceeded its size or time limit")
        except (OSError, ValueError, HTTPException) as error:
            errors.append(f"{url}: {error}")
    raise ValueError(" | ".join(errors))


def json_feed(urls):
    return json.loads(download(urls))


def economy_feed(name, key):
    urls = [
        f"https://www.gpueconomy.com/{name}.json",
        f"{ECONOMY}/{name}.json?format=json",
    ]
    snapshot = json_feed(urls)
    if snapshot.get("license") != "CC BY 4.0" or not snapshot.get(key):
        raise ValueError(f"invalid or empty GPU Economy {name} feed")
    return snapshot


def economy_data(name, key, transform):
    snapshot = economy_feed(name, key)
    checked = snapshot.get("data_updated_at")
    if not timestamp(checked):
        raise ValueError(f"missing observation time for GPU Economy {name}")
    return transform(snapshot), checked


def rental_errata():
    return json_feed([RENTAL + "/api/errata.json"])["entries"]


def rental_feed(now):
    snapshot = json_feed([
        RENTAL + "/api/latest.json",
        "https://raw.githubusercontent.com/adriannutiu/gpu-rental-prices/main/data/latest.json",
    ])
    quotes = rental_quotes(snapshot, rental_errata(), now)
    if not quotes:
        raise ValueError("the feed has no valid quotes")
    return quotes, snapshot["generated_at"]


def rental_archive_day(day, now):
    url = f"https://raw.githubusercontent.com/adriannutiu/gpu-rental-prices/main/data/snapshots/{day}.json"
    snapshot = json_feed([url])
    observed = timestamp(snapshot["generated_at"])
    if snapshot["date"] != day or not observed or observed > now or observed.date().isoformat() != day:
        raise ValueError(f"GPU Rental Prices archive did not return {day}")
    return rental_quotes(snapshot, rental_errata(), observed), snapshot["generated_at"]


def historical_rental():
    archive_url = "https://codeload.github.com/adriannutiu/gpu-rental-prices/zip/refs/heads/main"
    payload = download([archive_url], limit=12_000_000)
    errata = rental_errata()
    with ZipFile(BytesIO(payload)) as archive:
        weekly_files = {}
        pattern = re.compile(r"[^/]+/data/snapshots/(\d{4}-\d{2}-\d{2})\.json")
        for info in sorted(archive.infolist(), key=lambda item: item.filename):
            match = pattern.fullmatch(info.filename)
            if match and info.file_size < 3_000_000:
                snapshot_day = date.fromisoformat(match[1])
                weekly_files[snapshot_day.isocalendar()[:2]] = info
        series = []
        last = None
        for info in weekly_files.values():
            snapshot = json.loads(archive.read(info))
            observed = timestamp(snapshot.get("generated_at"))
            if observed:
                quotes = rental_quotes(snapshot, errata, observed, dataset="rental-archive")
                series.append(observe_quotes(quotes, snapshot["date"], "weekly"))
                last = observed
    if not series:
        raise ValueError("the snapshot archive has no valid observations")
    return merge_series(*series), iso_utc(last)


def normalize_metadata(snapshot, kind):
    result = {}
    for row in snapshot.get(kind, []):
        identifier = provider_id(row.get("id")) if kind == "providers" else gpu_id(row.get("id"))
        if not identifier or not row.get("name"):
            continue
        item = {"id": identifier, "name": row["name"]}
        if kind == "providers":
            if url := https_url(row.get("website")):
                item["url"] = url
            if row.get("type"):
                item["type"] = row["type"]
        else:
            if memory := positive_count(row.get("vram_gb")):
                item["vramGB"] = memory
            if row.get("vendor"):
                item["vendor"] = row["vendor"]
        result[identifier] = item
    return result


def gpu_name(gpu):
    if gpu.startswith("a100-") and gpu.rsplit("-", 1)[-1] in {"40", "80"}:
        form = gpu.split("-")[1].replace("pcie", "PCIe")
        return f"NVIDIA A100 {gpu[-2:]}GB {form.upper() if form != 'PCIe' else form}"
    return gpu.upper().replace("PCIE", "PCIe").replace("-", " ")


def metadata_for(previous, catalog, references, kind, quote_metadata):
    metadata = {item["id"]: item for item in previous.get(kind, [])}
    metadata.update(catalog)
    for identifier in references:
        if identifier not in metadata:
            if kind == "providers":
                name = PROVIDER_NAMES.get(identifier, identifier.replace("-", " ").title())
            else:
                name = gpu_name(identifier)
            metadata[identifier] = {"id": identifier, "name": name, **quote_metadata.get(identifier, {})}
    return sorted((metadata[identifier] for identifier in references), key=lambda item: item["name"].casefold())


def source_record(identifier, checked, state="ok"):
    name, url, about = SOURCES[identifier]
    if identifier.startswith("rental"):
        credit = "GPU Rental Prices"
    else:
        credit = "GPU Economy"
    result = {
        "id": identifier, "name": name, "credit": credit, "url": url,
        "license": "CC BY 4.0", "licenseUrl": LICENSE, "state": state, "description": about,
    }
    if checked:
        result["checked"] = checked
    return result


def freshness(checked, now):
    checked = timestamp(checked)
    if checked and now - checked <= timedelta(hours=48):
        return "ok"
    return "stale"


def benchmark_samples(directory, today):
    samples = defaultdict(lambda: defaultdict(dict))
    # 在合并报价前读原始来源，避免同一家平台被另一个来源替换。
    for offset in range(PANEL_SEED_DAYS - 1, -1, -1):
        folder = directory / (today - timedelta(days=offset)).isoformat()
        for path in sorted(folder.glob("*.json.gz")):
            with gzip.open(path, "rt", encoding="utf-8") as handle:
                archive = json.load(handle)
            for dataset, feed in archive["sources"].items():
                source = BENCHMARK_SOURCES.get(dataset)
                checked = timestamp(feed.get("checked"))
                if not source or not checked or checked.date() > today:
                    continue
                day = checked.date().isoformat()
                lows = defaultdict(dict)
                for quote in verified_quotes(feed["quotes"], day):
                    if quote["market"] != "on_demand":
                        continue
                    providers = lows[quote["gpu"]]
                    current = providers.get(quote["provider"])
                    if current is None or quote["price"] < current["price"]:
                        providers[quote["provider"]] = quote
                for gpu, providers in lows.items():
                    samples[gpu][source].setdefault(day, []).append((checked, providers))
    return samples


def select_benchmark_panel(sources):
    candidates = []
    for source, days in sources.items():
        # 用至少三个有报价的日期选样本，优先选择实测日期覆盖更广的来源。
        eligible = [set(max(snapshots, key=lambda item: item[0])[1]) for snapshots in days.values()]
        eligible = [providers for providers in eligible if len(providers) >= 2]
        if len(eligible) >= 3:
            providers = sorted(set.intersection(*eligible))
            if len(providers) >= 2:
                candidates.append((len(eligible), len(providers), source, providers))
    if candidates:
        _, _, source, providers = max(candidates)
        return {"source": source, "providers": providers, "points": []}
    return None


def update_benchmarks(previous, directory, now):
    benchmarks = dict(previous)
    for gpu, sources in sorted(benchmark_samples(directory, now.date()).items()):
        panel = benchmarks.get(gpu) or select_benchmark_panel(sources)
        if not panel:
            continue
        source = panel["source"]
        providers = panel["providers"]
        points = {point["date"]: point for point in panel["points"]}
        for day, snapshots in sources.get(source, {}).items():
            # 样本一旦确定就持久化，只接受同一来源、该日全员齐全的快照。
            complete = [(checked, lows) for checked, lows in snapshots if all(provider in lows for provider in providers)]
            if not complete:
                continue
            _, lows = sorted(complete, key=lambda item: item[0])[-1]
            quotes = [lows[provider] for provider in providers]
            cheapest = min(quotes, key=lambda quote: quote["price"])
            points[day] = make_point(
                day, median(quote["price"] for quote in quotes), len(providers), source, "daily",
                segment="observed", lowestQuote={
                    "provider": cheapest["provider"], "value": cheapest["price"], "url": cheapest["source"],
                },
            )
        benchmarks[gpu] = dict(panel, points=[points[day] for day in sorted(points)])
    return benchmarks


def refresh(previous, now, *, archive_dir=None):
    previous_sources = {item["id"]: item for item in previous.get("sources", [])}
    tasks = {
        "prices": lambda: economy_data("prices", "prices", lambda snapshot: economy_quotes(snapshot, now)),
        "providers": lambda: economy_feed("providers", "providers"),
        "gpus": lambda: economy_feed("gpus", "gpus"),
        "history": lambda: economy_data("history", "models", economy_history),
        "index": lambda: economy_data("price-index", "series", build_index),
        "rental": lambda: rental_feed(now),
    }
    if previous_sources.get("rental-archive", {}).get("state") != "ok":
        tasks["rental-archive"] = historical_rental
    # 上游 latest 可能跳过某天，按原始日期补采前一个 UTC 日，避免用今天的价格填昨天。
    yesterday = (now.astimezone(timezone.utc).date() - timedelta(days=1)).isoformat()
    if previous and not any(
        point["date"] == yesterday and point.get("cadence") == "daily" and point["source"] == "rental-prices"
        for line in previous.get("series", []) if line.get("provider") for point in line["points"]
    ):
        tasks["rental-gap"] = lambda: rental_archive_day(yesterday, now)
    results = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        jobs = {pool.submit(task): name for name, task in tasks.items()}
        for job in as_completed(jobs):
            name = jobs[job]
            try:
                results[name] = job.result()
            except (KeyError, TypeError, ValueError, OSError, BadZipFile) as error:
                print(f"{name}: {error}", file=sys.stderr)

    if archive_dir is not None:
        archive_observations(archive_dir, now, results)

    quote_feeds = {
        "gpu-economy": results.get("prices", (None, None)),
        "rental-prices": results.get("rental", (None, None)),
    }
    old_index = previous.get("index") or {}
    index, index_checked = results.get("index", (old_index, None))
    if index:
        index_points = {point["date"]: point for point in measured_points(old_index.get("points", []))}
        index_points.update((point["date"], point) for point in measured_points(index["points"]))
        index = dict(index, method=index_method(), points=[index_points[day] for day in sorted(index_points)])
    history, history_checked = results.get("history", ([], None))
    source_rows = {}
    selected = {}
    captured_history = {}
    quote_times = []
    for source, (new, checked) in quote_feeds.items():
        old = previous_sources.get(source, {})
        if new is None:
            checked = old.get("checked")
            new = []
            for row in previous.get("quotes", []):
                if row.get("dataset") == source:
                    status = row["status"] if row["status"] != "live" else "unconfirmed"
                    new.append(dict(row, status=quote_status(status, timestamp(row["checked"]), now)))
            state = "stale"
        else:
            state = freshness(checked, now)
            if state == "ok":
                day = timestamp(checked).date().isoformat()
                captured_history[source] = observe_quotes(new, day)
        if checked:
            quote_times.append(timestamp(checked))
        source_rows[source] = source_record(source, checked, state)
        selected[source] = new

    economy = selected["gpu-economy"]
    rental = selected["rental-prices"]
    matched = {series_key(quote) for quote in economy if quote["status"] == "live"}
    quotes = economy + [quote for quote in rental if series_key(quote) not in matched]
    repeated = {}
    for quote in quotes:
        key = (*series_key(quote), quote.get("region"), quote.get("configuration"), quote.get("gpuCount"),
               quote.get("minCommitment"), quote["price"], quote["source"])
        if key not in repeated or quote["checked"] > repeated[key]["checked"]:
            repeated[key] = quote
    quotes = list(repeated.values())

    source = "gpu-economy-history"
    checked = history_checked or index_checked or previous_sources.get(source, {}).get("checked")
    state = freshness(checked, now) if "history" in results else "stale"
    source_rows[source] = source_record(source, checked, state)
    backfill, archive_checked = results.get("rental-archive", ([], None))
    if archive_checked:
        source_rows["rental-archive"] = source_record("rental-archive", archive_checked)
    else:
        source_rows["rental-archive"] = previous_sources.get("rental-archive") or source_record("rental-archive", None, "stale")

    if not quotes or not index or not any(results.get(key) for key in ("prices", "rental", "history", "index")):
        raise ValueError("no complete pricing snapshot is available; the existing output was kept")
    existing = [dict(item, points=measured_points(item["points"])) for item in previous.get("series", [])]
    previous_weekly = [
        dict(item, points=[point for point in item["points"] if point["source"] == "gpu-economy-history"])
        for item in existing if not item.get("provider") and item["market"] == "on_demand"
    ]
    missed_quotes, _ = results.get("rental-gap", ([], None))
    merged = merge_series(
        backfill, observe_quotes(missed_quotes, yesterday), existing, captured_history.get("rental-prices", []),
        captured_history.get("gpu-economy", []), previous_weekly, history,
    )
    series = []
    for item in merged:
        official = [point for point in item["points"] if point["source"] == "gpu-economy-history"]
        if official and not item.get("provider") and item["market"] == "on_demand":
            item["points"] = official
        if item["points"]:
            series.append(item)
    all_gpus = {item["gpu"] for item in quotes}.union(item["gpu"] for item in series)
    all_providers = {item["provider"] for item in quotes}.union(item["provider"] for item in series if "provider" in item)
    mem = {quote["gpu"]: {"vramGB": quote["vramGB"]} for quote in quotes if "vramGB" in quote}
    quote_times = [checked for checked in quote_times if checked]
    if previous_updated := timestamp(previous.get("updated")):
        quote_times.append(previous_updated)
    benchmarks = previous.get("dailyBenchmarks", {})
    if archive_dir is not None:
        benchmarks = update_benchmarks(benchmarks, archive_dir, now)
    all_gpus.update(benchmarks)
    all_providers.update(provider for panel in benchmarks.values() for provider in panel["providers"])
    return {
        "updated": iso_utc(max(quote_times)),
        "providers": metadata_for(previous, normalize_metadata(results.get("providers", {}), "providers"),
                                  all_providers, "providers", {}),
        "gpus": metadata_for(previous, normalize_metadata(results.get("gpus", {}), "gpus"), all_gpus, "gpus", mem),
        "quotes": sorted(quotes, key=lambda quote: (*series_key(quote), quote["price"], quote.get("region", ""))),
        "series": series, "dailyBenchmarks": benchmarks, "index": index, "sources": list(source_rows.values()),
        "notes": [
            "Prices are USD per GPU-hour. Node rates are divided by the required GPU count. Billing scope, minimum commitment and availability can vary.",
            "Per-provider history shows the lowest publicly quoted rate in each market among the configurations observed.",
            "The daily on-demand benchmark uses the median of a fixed provider sample from one source per GPU. Earlier weekly medians come from GPU Economy.",
            "Coverage varies by date, provider, model and market. Gaps reflect missing observations.",
            "Older or unconfirmed quotes preserve the upstream verification date. Listed prices can change and may omit CPU, network, storage or taxes.",
        ],
    }


def archive_observations(directory, now, results):
    sources = {}
    feeds = (
        ("prices", "gpu-economy", "quotes"),
        ("rental", "rental-prices", "quotes"),
        ("rental-gap", "rental-prices-backfill", "quotes"),
        ("history", "gpu-economy-history", "series"),
        ("index", "gpu-economy-index", "index"),
        ("rental-archive", "rental-archive", "series"),
    )
    for key, source, field in feeds:
        if key in results:
            observations, checked = results[key]
            sources[source] = {"checked": checked, field: observations}
    if not sources:
        return
    captured = now.astimezone(timezone.utc)
    payload = {"capturedAt": captured.isoformat().replace("+00:00", "Z"), "sources": sources}
    data = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    digest = sha256(data).hexdigest()
    target = directory / captured.date().isoformat() / f"{captured:%H%M%S%fZ}-{digest}.json.gz"
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent) as temporary:
        temporary.write(gzip.compress(data, mtime=0))
        temporary.flush()
        os.chmod(temporary.name, 0o644)
        try:
            os.link(temporary.name, target)
        except FileExistsError:
            pass
    print(f"Archived observations in {target.relative_to(directory.parent)}")


def write_snapshot(path, payload):
    data = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n"
    if path.is_file() and path.read_text(encoding="utf-8") == data:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as temporary:
        temporary_path = Path(temporary.name)
        try:
            temporary.write(data)
            temporary.close()
            os.chmod(temporary_path, 0o644)
            temporary_path.replace(path)
        finally:
            temporary_path.unlink(missing_ok=True)
    return True


def main():
    try:
        previous = json.loads(OUTPUT.read_text("utf-8")) if OUTPUT.is_file() else {}
        snapshot = refresh(previous, datetime.now(timezone.utc), archive_dir=ARCHIVE)
        changed = write_snapshot(OUTPUT, snapshot)
    except (KeyError, OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    print(f"{'Wrote' if changed else 'Kept'} {OUTPUT.name}: {len(snapshot['quotes'])} quotes, "
          f"{len(snapshot['providers'])} providers, {len(snapshot['gpus'])} GPUs, "
          f"{len(snapshot['series'])} series and {len(snapshot['index']['points'])} benchmark observations")
    return 0


if __name__ == "__main__":
    sys.exit(main())
