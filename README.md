# GPU Rates

[Open the GPU rental dashboard](https://cnwenf.github.io/gpu-rates/)

Compare public cloud GPU rental prices per GPU-hour. Filter the current offers by GPU, provider, region, and billing market. The history view shows how prices have moved for a selected GPU and provider alongside a worldwide H100 market benchmark.

## Reading the prices

- Rates are displayed in USD per GPU-hour. A multi-GPU instance may have a minimum quantity and include CPU, memory, or networking in the listed price.
- On-demand prices, spot or preemptible prices, marketplace capacity, and other billing markets are identified separately.
- The H100 SXM market benchmark is a reference for the worldwide rental market. Each GPU and provider series shows its own observations, with gaps for missing periods. Provider curves use the lowest observed offer for a given period and billing market.
- Historical reconstruction and measured prices have distinct provenance. Use the dates and source links shown on the site to check the observation period or the current provider terms. Listed rates do not establish capacity availability.

## Data sources

- [GPU Economy public data](https://gpueconomy.com/data), [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). GPU Economy supplies normalized current quotes, its worldwide H100 price index, and weekly per-GPU history, including a separately identified reconstruction from the SkyPilot catalog.
- [Cloud GPU Rental Price Histories from Versioned Public Sources, Rahil Mittal](https://github.com/rahilmittal1/gpu-price-history), [data license](https://github.com/rahilmittal1/gpu-price-history/blob/main/DATA_LICENSE.md). The research panel supplies reconstructed monthly provider prices where available.
- [GPU Rental Prices](https://gpurentalprices.com/data), [CC BY 4.0 daily archive](https://github.com/adriannutiu/gpu-rental-prices/tree/main/data/snapshots). The archive supplies additional provider observations and supplemental quotes.

The dashboard links to each data publication and to original provider pricing when the source includes it. The frontend uses the graphite design tokens from [Unslop by Damir Sokolovsky](https://github.com/heydamir/unslop).

## Updates and local setup

[GitHub Actions](https://github.com/cnwenf/gpu-rates/actions/workflows/prices.yml) refreshes the data every day at **20:43 UTC**, commits the snapshot, publishes the site to GitHub Pages, and checks the public file against the generated snapshot. Prices are versioned in Git. The workflow can also run on demand.

```sh
python3 scripts/update.py
python3 -m unittest discover -s tests
node --check public/app.mjs
python3 -m http.server 8382 --directory public
```

Open [localhost:8382](http://localhost:8382). The site and the data refresh use public sources and require no API keys.
