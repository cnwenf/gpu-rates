# GPU Rates

[Open the GPU rental dashboard](https://cnwenf.github.io/gpu-rates/)

Compare public cloud GPU rental prices per GPU-hour. Filter current offers by GPU, provider, region, and billing market. Select a GPU in the global benchmark to track weekly listed rates, or compare individual providers in the history view.

## Reading the prices

- Rates are displayed in USD per GPU-hour. A multi-GPU instance may have a minimum quantity and include CPU, memory, or networking in the listed price.
- On-demand prices, spot or preemptible prices, marketplace capacity, and other billing markets are identified separately.
- Global benchmarks use [GPU Economy’s weekly per-model file](https://gpueconomy.com/data#history-json). Each point is the median of the cheapest listed regional on-demand rate per provider. The dashboard shows weeks with at least two providers and includes GPUs with at least two weeks of collected quotes.
- Solid lines come from published provider quotes collected by GPU Economy. Dashed lines show prices GPU Economy reconstructed from dated versions of the [SkyPilot catalog](https://github.com/skypilot-org/skypilot-catalog). Source coverage can change over time. Missing weeks remain gaps. The chart data table shows each week’s provider count, data source, and, where available, a link to the lowest reported quote. The separate [H100 SXM Price Index](https://gpueconomy.com/price-index) uses its own panel rules.
- Provider curves use the lowest observed offer for the selected period and billing market. Check the source link for current rental terms and capacity.

## Data sources

- [GPU Economy public data](https://gpueconomy.com/data), [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). GPU Economy supplies normalized current quotes and weekly per-GPU history, including the SkyPilot catalog reconstruction.
- [Cloud GPU Rental Price Histories from Versioned Public Sources, Rahil Mittal](https://github.com/rahilmittal1/gpu-price-history), [data license](https://github.com/rahilmittal1/gpu-price-history/blob/main/DATA_LICENSE.md). The research panel supplies reconstructed monthly provider prices where available.
- [GPU Rental Prices](https://gpurentalprices.com/data), [CC BY 4.0 daily archive](https://github.com/adriannutiu/gpu-rental-prices/tree/main/data/snapshots). The archive supplies additional provider observations and supplemental quotes.

The dashboard links to each data publication and to original provider pricing when the source includes it. The frontend uses the graphite design tokens from [Unslop by Damir Sokolovsky](https://github.com/heydamir/unslop).

## Updates and local setup

[GitHub Actions](https://github.com/cnwenf/gpu-rates/actions/workflows/prices.yml) refreshes the data every day at **20:43 UTC**, commits the snapshot, publishes the site to GitHub Pages, and checks the public file against the generated snapshot. Prices are versioned in Git. The workflow can also run on demand.

```sh
python3 scripts/update.py
python3 -m unittest discover -s tests
node --test tests/*.test.mjs
python3 -m http.server 8382 --directory public
```

Open [localhost:8382](http://localhost:8382). The site and the data refresh use public sources and require no API keys.
