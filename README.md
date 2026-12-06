# Basic Made Simple – price data

Daily price files for the "Basic Made Simple – Shopping" app, derived from
[Open Prices](https://prices.openfoodfacts.org) (Open Food Facts) and, where
a licence allows it, from official retailer price lists (currently Serbia:
[data.gov.rs](https://data.gov.rs), Serbian Open Data Licence).

* **Data licence:** ODbL 1.0 (see `LICENSE-ODbL.txt`, `ATTRIBUTION.txt`).
  The published feed is a derived database and is released under the same
  licence. The app itself is a separate work and only *reads* these files over
  HTTPS; no app code is in this repository.
* **Scripts** (`tools/`): join the official daily dumps, compute typical chain
  prices per country, write `manifest.json` + `ref_<CC>.json`.
  Licence of the scripts: MIT (`LICENSE`). The data keeps its own licences.
* **Schedule:** `.github/workflows/daily-feed.yml` runs daily and publishes with
  GitHub Pages (free for public repositories). Published files are not committed.
* **Privacy:** the app downloads `manifest.json` and one country file with plain
  GET requests. Nothing about the user is sent. GitHub, as host, sees the IP address
  like for any web request.
* **Price kinds** (column 6 of each row): 0 observed, 1 observed on offer only,
  2 estimate from a chain's price level, 3 retailer's own regular price,
  4 retailer's sale price with end date, 5 national average, 6 regional average.
  Averages are never the price of a particular shop and the app shows them
  separately.
* **Data protection:** this repository contains no personal data, no accounts,
  no keys and no certificates. The app is free of tracking and advertising.
* **Not invented:** a price exists only where Open Prices contains real
  observations; rows estimated from the price level of a chain are marked
  (kind 2) and shown as estimates in the app.

Local run:

    python3 tools/join_dump.py --dump <dir with the 3 jsonl.gz> --out work/joined
    python3 tools/build_reference.py --data work/joined --taxonomy categories.json --out work/ref
    python3 tools/build_rs.py --cache work/rs_cache --out work/parts      # optional: Serbia
    python3 tools/build_feed.py --src work/ref --extra work/parts --out site/feed
    python3 tools/check_feed.py site/feed
