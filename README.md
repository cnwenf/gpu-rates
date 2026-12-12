# GPU Rates

[Open the GPU rental dashboard](https://cnwenf.github.io/gpu-rates/)

Compare public cloud GPU rental prices per GPU-hour. Filter current offers by GPU, provider, region, and billing market. Select a GPU in the global benchmark to track daily listed rates, or compare individual providers in the history view.

## Reading the prices

- Rates are displayed in USD per GPU-hour. A multi-GPU instance may have a minimum quantity and include CPU, memory, or networking in the listed price.
- On-demand prices, spot or preemptible prices, marketplace capacity, and other billing markets are identified separately.
- Each daily GPU benchmark uses one source and a fixed sample of providers. The initial sample comes from providers present in every qualifying snapshot day for that source during a 14-day archive window. It requires at least two providers and three qualifying days, and favors the source that covers more dates. Each point is the median of those same providers’ lowest verified on-demand quotes on one UTC date.
- A missing provider leaves a gap. The chart lists the sample, the source, and the lowest quote link. Earlier weekly points come from [GPU Economy’s weekly per-model file](https://gpueconomy.com/data#history-json). The separate [H100 SXM Price Index](https://gpueconomy.com/price-index) uses its own panel rules.
- Provider curves use the lowest observed offer for the selected period and billing market. Check the source link for current rental terms and capacity.

## Data sources

- [GPU Economy public data](https://gpueconomy.com/data), [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). GPU Economy supplies normalized current quotes and weekly per-GPU history, based on directly collected provider quotes.
- [GPU Rental Prices](https://gpurentalprices.com/data), [CC BY 4.0 daily archive](https://github.com/adriannutiu/gpu-rental-prices/tree/main/data/snapshots). The archive supplies additional provider observations and supplemental quotes.

The dashboard links to each data publication and to original provider pricing when the source includes it. The frontend uses the graphite design tokens from [Unslop by Damir Sokolovsky](https://github.com/heydamir/unslop).

## Updates and local setup

[GitHub Actions](https://github.com/cnwenf/gpu-rates/actions/workflows/prices.yml) collects data every day at **20:43 UTC**, commits the observations and dashboard snapshot to Git, publishes to GitHub Pages, and verifies the hosted file. The workflow can also run on demand.

Each collection saves a compressed JSON file under [archive/](archive/) using its UTC date and time. Files include source timestamps, normalized quotes before dashboard filtering or deduplication, and observed histories returned by the feeds. When the previous UTC day is missing from GPU Rental Prices history, the updater checks its dated archive. Merging each refresh keeps previously observed chart points when an upstream feed omits them. Archive files stay in the repository and can be downloaded with `git pull`.

```sh
python3 scripts/update.py
python3 -m unittest discover -s tests
node --test tests/*.test.mjs
python3 -m http.server 8382 --directory public
```

Open [localhost:8382](http://localhost:8382). The site and the data refresh use public sources and require no API keys.
