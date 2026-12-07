"""Publish a sourced GPU rental snapshot and observed history using public feeds."""

import csv
import json
import math
import os
import re
import sys
import tempfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from http.client import HTTPException
from io import BytesIO, StringIO
from pathlib import Path
from statistics import median
from time import monotonic
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from zipfile import BadZipFile, ZipFile

OUTPUT = Path(__file__).resolve().parents[1] / "public" / "data.json"
LICENSE = "https://creativecommons.org/licenses/by/4.0/"
ECONOMY = "https://gpueconomy.com"
RENTAL = "https://gpurentalprices.com"
RENTAL_REPO = "https://github.com/adriannutiu/gpu-rental-prices"
MITTAL = "https://github.com/rahilmittal1/gpu-price-history"
PANEL = "https://raw.githubusercontent.com/rahilmittal1/gpu-price-history/main/data/rent/rent_panel_monthly.csv"
SOURCES = {
    "gpu-economy": ("GPU Economy", ECONOMY + "/data", "Current quotes and daily observations collected by GPU Rates"),
    "gpu-economy-history": ("GPU Economy · observed", ECONOMY + "/history.json", "Weekly GPU medians and measured H100 index"),
    "skypilot-history": ("GPU Economy · SkyPilot reconstruction", ECONOMY + "/methodology#second-hand-history", "Historical SkyPilot catalog observations compiled by GPU Economy"),
    "rental-prices": ("GPU Rental Prices", RENTAL + "/data", "Supplemental current quotes and daily observations collected by GPU Rates"),
    "rental-archive": ("GPU Rental Prices · archive", RENTAL_REPO + "/tree/main/data/snapshots", "Weekly sample of corrected, dated provider snapshots"),
    "mittal-panel": ("R. Mittal · GPU price history", MITTAL, "Monthly observations from versioned cloud catalogs, provider price lists and archived pages"),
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


def observe_quotes(quotes, day, cadence="daily"):
    groups = defaultdict(list)
    for quote in quotes:
        if quote["status"] != "live" or quote["checked"][:10] != day or quote.get("availability") == "out-of-stock":
            continue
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


def monthly_series(records, cutoff):
    monthly = defaultdict(list)
    for entry in records:
        month = entry.get("month", "")
        day = day_string(month + "-01")
        gpu, form = gpu_id(entry.get("gpu")), slug(entry.get("form_factor"))
        market = entry.get("market")
        provider = provider_id(entry.get("provider"))
        value = positive_number(entry.get("min_usd_per_gpu_hour"))
        if not day or month < cutoff or not all((gpu, provider, value)):
            continue
        if entry.get("in_index") != "True" or entry.get("observation_type") == "effective_date_backfill":
            continue
        if market not in {"on_demand", "spot", "community"}:
            continue
        if gpu == "h100" and form in {"pcie", "sxm", "nvl"}:
            gpu = gpu + "-" + form
        elif gpu == "h200" and form == "nvl":
            gpu = "h200-nvl"
        elif gpu in {"a100-40", "a100-80"} and form in {"pcie", "sxm"}:
            gpu = "a100-" + form + "-" + gpu[-2:]
        monthly[gpu, provider, market, day].append((value, positive_count(entry.get("n_quotes")) or 1))
    points = defaultdict(list)
    for (*key, day), values in monthly.items():
        points[tuple(key)].append(make_point(
            day, min(value for value, _ in values), sum(count for _, count in values),
            "mittal-panel", "monthly",
        ))
    return group_series(points)


def economy_history(snapshot):
    result = defaultdict(list)
    for model in snapshot["models"]:
        gpu = gpu_id(model.get("gpu_id"))
        datasets = {item["source"]: item["weeks"] for item in model["series"]}
        observed = datasets.get("gpueconomy", [])
        crossover = min((row["week_start"] for row in observed), default="9999")
        for rows, source, segment in (
            (datasets.get("skypilot-catalog", []), "skypilot-history", "reconstructed"),
            (observed, "gpu-economy-history", "observed"),
        ):
            for row in rows:
                day = day_string(row.get("week_start"))
                value = positive_number(row.get("median_usd_per_gpu_hour"))
                if gpu and day and value and (segment == "observed" or day < crossover):
                    point = make_point(
                        day, value, positive_count(row.get("providers")), source, "weekly", segment=segment,
                    )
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
    observed = snapshot["series"]
    crossover = min((row["week_start"] for row in observed), default="9999")
    points = []
    for rows, source, segment in (
        (snapshot["historical_series"]["points"], "skypilot-history", "reconstructed"),
        (observed, "gpu-economy-history", "observed"),
    ):
        for row in rows:
            day = day_string(row.get("week_start"))
            price = positive_number(row.get("usd_per_gpu_hour"))
            if day and price and (segment == "observed" or day < crossover):
                details = {"segment": segment}
                if row.get("vintage") == "provisional":
                    details["provisional"] = True
                points.append(make_point(day, price, positive_count(row.get("providers")), source, "weekly", **details))
    if not points:
        raise ValueError("the index feed has no valid observations")
    return {
        "label": "Global H100 SXM rental benchmark", "unit": "USD / GPU-hour",
        "source": ECONOMY + "/price-index", "points": sorted(points, key=lambda point: point["date"]),
        "method": (
            "GPU Economy’s weekly USD benchmark for one NVIDIA H100 SXM GPU-hour. "
            "The measured panel uses the median of eligible publicly listed provider-region rates. "
            "It excludes spot, reserved and marketplace floors and can include fixed-rate community cloud and serverless. "
            "Earlier weeks use the median of provider lows reconstructed from the SkyPilot catalog. "
            "Provider coverage and weighting change at the boundary."
        ),
    }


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


def historical_monthly(now):
    cutoff = (now.date() - timedelta(days=365)).replace(day=1).isoformat()[:7]
    panel = download([PANEL + "?download=1", PANEL], limit=23_000_000, timeout=110)
    series = monthly_series(csv.DictReader(StringIO(panel.decode("utf-8-sig"))), cutoff)
    if not series:
        raise ValueError("the monthly panel has no valid observations")
    return series, max(item["points"][-1]["date"] for item in series)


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
    if identifier == "mittal-panel":
        credit = "Rahil Mittal, Reconstructing Cloud GPU Price Histories"
    elif identifier.startswith("rental"):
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


def refresh(previous, now):
    previous_sources = {item["id"]: item for item in previous.get("sources", [])}
    tasks = {
        "prices": lambda: economy_data("prices", "prices", lambda snapshot: economy_quotes(snapshot, now)),
        "providers": lambda: economy_feed("providers", "providers"),
        "gpus": lambda: economy_feed("gpus", "gpus"),
        "history": lambda: economy_data("history", "models", economy_history),
        "index": lambda: economy_data("price-index", "series", build_index),
        "rental": lambda: rental_feed(now),
    }
    if previous_sources.get("mittal-panel", {}).get("state") != "ok":
        tasks["mittal-panel"] = lambda: historical_monthly(now)
    if previous_sources.get("rental-archive", {}).get("state") != "ok":
        tasks["rental-archive"] = historical_rental
    results = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        jobs = {pool.submit(task): name for name, task in tasks.items()}
        for job in as_completed(jobs):
            name = jobs[job]
            try:
                results[name] = job.result()
            except (KeyError, TypeError, ValueError, OSError, BadZipFile) as error:
                print(f"{name}: {error}", file=sys.stderr)

    quote_feeds = {
        "gpu-economy": results.get("prices", (None, None)),
        "rental-prices": results.get("rental", (None, None)),
    }
    index, index_checked = results.get("index", (previous.get("index"), None))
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

    for source in ("gpu-economy-history", "skypilot-history"):
        checked = index_checked or history_checked or previous_sources.get(source, {}).get("checked")
        state = freshness(checked, now) if "index" in results and "history" in results else "stale"
        source_rows[source] = source_record(source, checked, state)
    backfill = []
    for source in ("rental-archive", "mittal-panel"):
        if source in results:
            series, checked = results[source]
            backfill.extend(series)
            source_rows[source] = source_record(source, checked)
        elif source in previous_sources:
            source_rows[source] = previous_sources[source]
        else:
            source_rows[source] = source_record(source, None, "stale")

    if not quotes or not index or not any(results.get(key) for key in ("prices", "rental", "history", "index")):
        raise ValueError("no complete pricing snapshot is available; the existing output was kept")
    merged = merge_series(
        previous.get("series", []), backfill, captured_history.get("rental-prices", []),
        captured_history.get("gpu-economy", []), history,
    )
    series = []
    for item in merged:
        if not item.get("provider") and item["market"] == "on_demand":
            official = [point for point in item["points"] if point["source"] in {"gpu-economy-history", "skypilot-history"}]
            if official:
                item["points"] = official
        series.append(item)
    all_gpus = {item["gpu"] for item in quotes}.union(item["gpu"] for item in series)
    all_providers = {item["provider"] for item in quotes}.union(item["provider"] for item in series if "provider" in item)
    mem = {quote["gpu"]: {"vramGB": quote["vramGB"]} for quote in quotes if "vramGB" in quote}
    quote_times = [checked for checked in quote_times if checked]
    if previous_updated := timestamp(previous.get("updated")):
        quote_times.append(previous_updated)
    return {
        "updated": iso_utc(max(quote_times)),
        "providers": metadata_for(previous, normalize_metadata(results.get("providers", {}), "providers"),
                                  all_providers, "providers", {}),
        "gpus": metadata_for(previous, normalize_metadata(results.get("gpus", {}), "gpus"), all_gpus, "gpus", mem),
        "quotes": sorted(quotes, key=lambda quote: (*series_key(quote), quote["price"], quote.get("region", ""))),
        "series": series, "index": index, "sources": list(source_rows.values()),
        "notes": [
            "Prices are USD per GPU-hour. Node rates are divided by the required GPU count. Billing scope, minimum commitment and availability can vary.",
            "Per-provider history shows the lowest publicly quoted rate in each market among the configurations observed. Monthly dates mark the observation month.",
            "Global on-demand model history uses GPU Economy’s median of provider lows. Other global market series summarize the median of current provider lows.",
            "SkyPilot reconstruction and measured pricing use different source panels. Coverage varies by date, provider, model and market.",
            "Older or unconfirmed quotes preserve the upstream verification date. Listed prices can change and may omit CPU, network, storage or taxes.",
        ],
    }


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
        snapshot = refresh(previous, datetime.now(timezone.utc))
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
