# MSA generator

**FOR FLIGHT SIMULATION ONLY. NOT FOR REAL-WORLD NAVIGATION.**

Builds `msa.json`, a 1°×1° grid of minimum off-route altitudes (Grid MORA) for flight simulators, from freely
licensed data: the Copernicus DEM for terrain and OpenStreetMap for obstacles. No data from aviation authorities
is used, so the result is for flight simulation only and must never be used for real-world aviation.

The consumer is the KLN 90B / KLN 89 simulation ([falcon71/kln90b](https://github.com/falcon71/kln90b)). Its reader
still expects the old 131-row layout and needs a change for this format and for the extension down to 60° S.

The generator source is at <https://github.com/falcon71/msa-generator> and is CC0 (`LICENSE`). The generated data has
its own license: see [`DATA_LICENSE.md`](DATA_LICENSE.md).

## How it works

1. `osm` downloads the OSM planet file once, filters it into a small file of obstacle points and deletes the planet.
2. `collect` walks the sectors of the region. For each 1° sector it streams one DEM tile, records the maxima of terrain
   and obstacles on a 10×10 sub-grid in a permanent local store, and deletes the tile.
3. `peaks` reads OSM peak elevations and keeps them in the store beside the DEM terrain, because the surface model
   reads sharp summits too low. Each peak well above the terrain is checked against the terrain model around it, which
   needs the network. It can be refreshed alone, without a new `collect`.
4. `build` applies the rule to the store and writes `msa.json` in seconds.
5. `validate` (optional) compares `msa.json` with a reference grid you have locally and prints aggregate statistics.

The slow part is `collect`, and it is resumable per sector. Build and validate never download anything.

## Requirements

- Python 3.12 (dependencies: numpy, rasterio, osmium, requests; pytest for development).
- Disk space on E: (the project folder): about 90 GB during `osm` for the planet file, which is deleted after
  filtering. `osm` checks the free space before it downloads and stops with a message naming the space needed
  (the remaining download plus a 5 GB reserve) if the drive has less. During `collect` only a few DEM tiles exist at
  a time. The store is small.
- An internet connection. DEM tiles are anonymous HTTPS downloads from AWS; the planet comes from
  planet.openstreetmap.org.

## Setup

```
python -m venv .venv
.venv\Scripts\pip install -e .[dev]
.venv\Scripts\pytest -q
```

Run the tool as `.venv\Scripts\python -m msagen COMMAND` or, with the environment active, as `msagen COMMAND`.
`msagen --help` lists the commands.

## Configuration

`config.default.toml` documents every setting and holds the defaults. Do not edit it for local settings: create a
git-ignored `config.toml` next to it. Its keys replace the default keys, table by table. `--config PATH` overrides
the configuration file for one run. The settings:

- `dem`: `glo30` (default) or `glo90`.
- `[region]`: `south`, `north`, `west`, `east` in whole degrees. The default is 60° S to 74° N, the whole longitude
  range.
- `[paths]`: `work` (temporary files), `store` (permanent sector store), `output` (the generated file) and
  `reference` (only for validation, no default). Relative paths resolve against the project root.
- `[download]`: parallel workers and retries. A failed tile download or tile list is retried with doubling waits
  (1 s, 2 s, 4 s ...); the default rides out an outage of about four minutes. HTTP 429, server errors and connection
  errors are retried, other client errors (such as 403 or 404) are not.
- `[obstacles]`: which buildings are fetched and how building levels convert to meters.
- `[reference]`: `table`, the table to read from `paths.reference`, see Validation. No default.
- `[rule]`: the buffer rule and the chart-making allowances, see The rule. To try a variant, see Validation.

Which DEM: GLO-30 is the default. The smoke test compared the two products over five mountain sectors, and the GLO-30
terrain maxima were 5 to 18 m above GLO-90 in all of them. Both resolutions read summits below their true height,
because the surface model smooths sharp peaks (Everest comes out near 8738 m against 8849 m).

Obstacles: masts, towers, communications towers, chimneys, wind turbines, power towers, aerialway pylons and tall
buildings (the types listed in `[rule.defaults_m]`). Tall buildings include OSM `building:part` objects (Simple 3D
Buildings), which is how Dubai's Burj Khalifa reaches 828 m. Only nodes and ways are read: a building mapped only as
a multipolygon relation is not included. An obstacle without a height tag counts only through its type's default
height in `[rule.defaults_m]`; a default of 0 means that only objects with a tagged height count. OSM height tags
sometimes hold absurd values, so each type has a plausibility cap at or a little above the tallest known structure of
its kind (`MAX_HEIGHT_M` in `msagen/heights.py`); a tagged height above the cap counts as unknown. The caps are
recorded in the store at collection time (so a changed cap takes effect on the next `collect`) and in
`rule.obstacles.max_height_m` of the output. Heights below the cap can still be wrong, see Doubtful heights.

## Doubtful heights

One wrong tag can raise a whole 1° sector by thousands of feet, so a tall claim needs support before it counts. Typical
mistakes are a height in feet or above sea level typed into `height`, a missing decimal point (a 60 m tower tagged
600 m), and a floor count that no building has. A doubtful height is ignored: the object counts as one without a
height, which means it adds nothing unless its type has a default height. Where the floors of a building tell its
height, that height is used instead. A doubt is never an error. The rules (`msagen/plausible.py`):

- Buildings with a claimed height below 150 m are never judged. From 150 m, a building counts if one of these holds:
  - its height and its `building:levels` fit: 2.2 to 8 m per floor, above 400 m at most 6.5 m;
  - it is notable (a `wikidata` or `wikipedia` tag);
  - it is a `building:part`;
  - it has a `name` and claims at most 400 m;
  - a building of at least half its height that meets one of the conditions above stands within 1000 m (within 100 m
    for a claim above 400 m). Neighbors that stand only by their own neighbors support nobody.
- A height too large for the floors is read as feet. If that fits the floors, it is used; otherwise floors times
  `meters_per_level` replaces the height. A notable building with few floors and at most 400 m (a cathedral) keeps its
  height. A height too small for the floors is judged as if the building had no floors.
- A building with floors only counts up to 60 floors and 400 m. With more floors it needs one of the other grounds, and
  above 400 m it must be notable or a `building:part`. A count above 170 floors is ignored, because no building has that
  many.
- A building whose `height` tag counts only because of its name or a neighbor is doubted after all on ground above
  100 m when the height is within 60 m of the ground elevation. A height derived from the floors is exempt, because it is
  no number that could be the elevation.
- Wind turbines above 200 m with a `rotor:diameter` count if the height is at most 2.2 times the rotor diameter, on
  land and at sea. Without a rotor diameter they count up to 260 m where the ground is above 5 m, otherwise up to
  320 m.
- Unnamed towers, masts and communications towers from 350 m, and power towers from 250 m, are doubted on ground above
  100 m when the height is within 40 m of the ground elevation, because that is the elevation typed into `height`.
  "Named" means a `name`, `wikidata` or `wikipedia` tag.

`osm` judges buildings among themselves and turbines by their rotor, which needs no terrain. The rules that need the
ground are applied by `collect`.

### The review list

`osm` marks the doubtful buildings and turbines in its extract, `collect` records them and the other doubtful obstacles in the
store, and `peaks` records every rejected peak. `collect` and `peaks` write the list to `output/osm-review.csv`, the
highest claim first. The columns:

- `source`: `obstacle` or `peak`.
- `type`: the obstacle type, or `peak`.
- `reason`: why it is doubted, for example "height equals the ground elevation", "feet entered as meters",
  "height does not fit the rotor", "unusable elevation" (a peak whose `ele` cannot be read or lies outside the
  plausible range) or "above the tallest known structure" (a tagged height above the cap of its type, or above 320 m
  for a turbine at sea without a rotor diameter).
- `claimed_m`: the height or elevation the tags claim, in meters. Empty if it could not be read.
- `used_m`: the height used instead. Empty means the object counts as unknown.
- `lat`, `lon`: the position.
- `osm_id`: `n` (node) or `w` (way) and the OSM id.
- `url`: the object on openstreetmap.org.

The best fix is to correct the object in OpenStreetMap itself, so that every user of the data benefits. After the
change reaches the planet file, run `osm`, `collect` and `peaks` again with a newer planet. `collect` skips sectors
already in the store, so for a complete new collection first move or delete `store/sectors.sqlite`, which also drops
the stored peaks (run `peaks` again after `collect`). After an update of `msagen` that changes the obstacle rules this
is required (a complete store that comes from another filter makes `collect` say so in one line): `collect` refuses to add sectors to a store whose sectors come from another version of the obstacle
filter. Entries of objects that are no longer doubtful disappear from the
list when it is rewritten.

## Data on disk

`work/`, `store/`, `output/` and `config.toml` are git-ignored and live in the project folder. Source data, the store
and the output are never committed. The store is permanent on your machine. Obstacle points are not kept after a
run, so an update to newer OSM data means a new planet file and a new `collect`. (Localized updates through the
Overpass API would be possible but are not built.)

## Commands

Every command accepts the global `--config PATH`.

| Command | Purpose |
| --- | --- |
| `smoke` | Network checks on a handful of sectors, working only in `work/smoke`; `--keep` keeps that folder. |
| `osm` | Download the planet, verify its md5, extract obstacles, delete the planet. Resumable. `--input PBF` (repeatable) uses your own OSM files instead of the planet. |
| `collect` | Fill the sector store, one sector at a time. Resumable; `--limit N` stops after N sectors. Deletes the obstacle extract when the region is complete. A sector that still fails after the retries is logged and skipped; at the end `collect` lists the failed sectors and exits with status 2, keeping the extract, and the next run retries only those. |
| `status` | Progress, DEM products, OSM snapshot age and the state of `work/`, and a warning if the stored sectors come from different versions of the obstacle filter. It opens the store read-only, so it can run while `collect` does. `--check-tiles` sends a HEAD request for every stored DEM tile and lists those changed upstream and, separately, those whose check failed. |
| `peaks` | Download the planet (or use `--input PBF`, repeatable), read the `natural=peak` and `natural=volcano` nodes with an `ele` tag and store the accepted ones as a peak grid beside the terrain. Needs `collect` done for the sectors and the network for the terrain check. Replaces all stored peak grids and rewrites the review list; see Peaks. |
| `build` | Write `msa.json` from the store and the rule. Fails if a sector of the region is missing. |
| `validate` | Compare `msa.json` with the reference grid and print aggregate statistics. Needs `paths.reference` and `[reference] table`; see Validation. |
| `clean` | Delete everything in `work/`. Do not run it while a download is in progress. It refuses if `work` contains the store or output paths. |

## Full run

Run `smoke` first and read its output, then:

```
msagen smoke
msagen osm
msagen collect
msagen peaks
msagen build
msagen validate               # optional, needs paths.reference
```

You can stop and restart `osm`, `collect` and `peaks` at any point. A killed run leaves partial files that the next run
removes, and only uncommitted sectors are redone.

### Time and size

- `osm`: the planet is about 90 GB to download, then one filter pass. Plan for hours.
- `peaks`: the same planet download plus one node pass, roughly 45 minutes with a fast connection. No DEM is
  downloaded; only small windows of the terrain model are read for the peaks that need a check.
- `collect` with GLO-30 streams about 760 GB of tiles in total, one deleted tile at a time. With GLO-90 it is about
  90 GB. Plan for many hours to days, depending on your connection.
- The store and `msa.json` are small (`msa.json` is on the order of 150 KB for the default region).

### Does the data need an update?

Run `msagen status`. It shows the OSM snapshot and its age, the peaks snapshot, and how many sectors were collected
with which DEM product. `msagen status --check-tiles` compares the stored ETag of each DEM tile with the server's
and lists changed
tiles. The Copernicus DEM changes rarely; OSM obstacles change continuously, so the OSM age is the number to judge.

## Peaks

The surface model smooths sharp summits, so the terrain reads them too low. `peaks` adds OSM peak elevations:

- It reads only nodes tagged `natural=peak` or `natural=volcano` that have an `ele` tag (meters, or feet with a unit;
  plausible range -500 to 9000 m).
- A peak at most 30 m above the stored terrain maximum of its 6' cell is accepted at once. A higher one is checked
  against the terrain model within about 500 m of it. Beside each DEM tile lies a filling mask that tells measured
  pixels from those filled in from other sources where the radar saw nothing; a filled summit can be hundreds of
  meters too low. Where at least a fifth of the window is filled, the peak is accepted up to 800 m above the highest
  terrain there. Elsewhere it is accepted up to 250 m above it, and an elevation that equals the terrain (of at least
  60 m) when read as feet is rejected as feet entered as meters.
- The terrain model lacks some small islands. Where it has no land around the peak (terrain within 1 m of 0, like open
  water, or no tile at all), there is nothing to compare with and the peak is accepted. Dry land below sea level is
  land and follows the normal limits.
- The check reads small windows of the tiles over the network, so `peaks` needs an internet connection. If a read
  fails, the run stops and leaves the stored peaks unchanged; it never rejects a peak because of a network problem.
  Rejected peaks are counted, listed in the review list and never raise the terrain. Progress is printed to stderr,
  one line per 1000 peaks checked.
- Accepted peaks are kept as a peak grid per sector beside the DEM terrain in the store. `build` raises the terrain
  of each cell to its peak before it adds obstacles.
- Peaks can be refreshed alone: `peaks` needs the planet download and one node pass (roughly 45 minutes with a fast
  connection) but no DEM download or `collect`.
- Every `peaks` run replaces all stored peak grids, in one transaction. Running it with a regional `--input` therefore
  removes the peaks outside that region.
- The peaks snapshot is shown by `status` and recorded in the `data` block of `msa.json` ("none" if `peaks` never ran).

## The rule

For each sector, `T` is the highest terrain (the DEM raised by the peaks) and `O` the highest obstacle, each over the
sector and, with `margin`, its neighbors' outer sub-cells. Either can be absent. Where `T` is above sea level or an
obstacle exists, the result is the larger of `T + terrain_allowance` and `O + obstacle_allowance`, plus a buffer of
1000 ft (`b_low`) or, when the highest point itself (`max(T, O)`, before the allowances) is above 5000 ft
(`threshold`), 2000 ft (`b_high`), rounded up to the next 100 ft (`step`) and not below 1000 ft (`floor`). Open
water, land at or below sea level without an obstacle, and sectors without data get the floor, and the allowances
apply only where there is land or an obstacle.

The allowances (300 ft for terrain, 100 ft for obstacles) follow the chart-making rule for maximum elevation figures
of the FAA Chart User's Guide, as summarized at https://en.wikipedia.org/wiki/Maximum_elevation_figure (the guide
itself is cited via Wikipedia): natural terrain plus 100 ft for vertical error plus 200 ft for obstacles too small to
be charted, a man-made obstacle plus 100 ft, rounded up to the next 100 ft. Both can be set to 0 in `[rule]`; with
`terrain_allowance = 0` the terrain result is the plain buffer rule. The `rule` block of `msa.json` records them.

## Validation

`validate` measures how close `msa.json` is to a reference grid. It fits nothing and changes nothing: the rule is the
published convention above (1000 ft above terrain, 2000 ft above 5000 ft, the chart-making allowances, rounded up to
100 ft, minimum 1000 ft), and `[rule]` is only changed by hand. The buffer, threshold and allowance values are
adopted from published charting conventions; the validation does not contradict them.

- The reference grid is an SQLite table in the ARINC 424 grid MORA layout: one record per 1° latitude row and 30°
  longitude block, with `starting_latitude` (the south edge), `starting_longitude`, and `mora01` to `mora30` as text in
  hundreds of feet (`UNK` for unknown). Point to it in your git-ignored `config.toml`; there are no defaults:

  ```
  [paths]
  reference = "path/to/reference.sqlite"

  [reference]
  table = "your_table"
  ```

- The database is opened read-only. Unknown reference cells are left out, and so are cells whose duplicate records
  disagree. Sectors where both grids read 1000 ft are not compared, because open water would dominate the result.
  Only sectors present in both the reference and `msa.json` are compared.
- It prints aggregates over the whole dataset only: the number of compared sectors, the share within 100 ft of the
  reference, the share lower and the share higher by more than 100 ft, the mean absolute difference, and the number of
  left-out reference cells. There is no breakdown by band, region or sector.
- It refuses to run with fewer than `MIN_SECTORS` compared sectors (`msagen/validate.py`; currently 500), and then
  prints only the count and the minimum.
- The reference grid is copyrighted: it is not distributed, and no per-sector reference value is ever written
  anywhere. The limits above guard against disclosing reference values in output that is shared, such as a report
  pasted into an issue. They do not stop a determined local user, who already holds the reference grid.

To try a rule variant: edit `[rule]` in your `config.toml`, run `msagen build`, then `msagen validate`.

## Known limitations

- Named objects with a wrong height can still pass: a tower with a name and a plausible-looking wrong height is
  believed. Check `osm-review.csv` for what was caught, not for what was missed.
- The same holds for buildings: a name or the tag `building:part` is enough for a wrong height to count, up to 400 m
  for a name.
- A tall building without a name, floors, Wikidata or Wikipedia tag or a supported neighbor, and not mapped as a
  `building:part`, does not count. If it is real, its sector can read too low.
- Masts and towers without a height tag do not count (unless the type has a default height), so tall untagged ones
  are missed.
- Multipolygon buildings, bridge pylons, offshore platforms and cranes are not covered.
- Sharp summits can still read low where OSM has no usable elevation for them, since the terrain model smooths them.
  A wrong `ele` within the allowed distance above the terrain is accepted, and any readable one where the terrain model
  has no land. A true `ele` that happens to equal the terrain when read as feet is rejected.

## Output layout

`msa.json` is a minified UTF-8 JSON object. Besides the data it carries `format`, `version`, `warning`, `license`,
`attribution`, `liability`, `source`, `generated`, `data` (the DEM product or products, the OSM snapshot and the
peaks snapshot), `rule` (the rule parameters and, under `obstacles`, the `[obstacles]` filter settings the obstacles
were extracted with, or `"unknown"`), the bounds `south`, `north`, `west`, `east`, and `unit` (`100ft`).
`attribution` and `liability` are lists of strings: one liability entry per DEM product present.

`rows[i][j]` is the sector whose south edge is `south + i` and whose west edge is `west + j`. There are
`north - south` rows of `east - west` values and no filler column. A value is in hundreds of feet.

Indexing example for a point at latitude `lat` and longitude `lon` inside the region:

```
value = rows[floor(lat) - south][floor(lon) - west]
mora_ft = value * 100
```

With the default region (`south = -60`, `west = -180`), Zurich at 47.46° N, 8.55° E is
`rows[47 - (-60)][8 - (-180)]`, that is `rows[107][188]`.

## License

The code is CC0. The generated `msa.json` is licensed under the ODbL 1.0 and carries Copernicus and OpenStreetMap
notices; see [`DATA_LICENSE.md`](DATA_LICENSE.md) for what that requires of you and of any project that embeds the
file.
