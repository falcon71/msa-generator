# MSA generator — design

Date: 2026-12-14, updated 2026-12-15 (validation and OSM peaks added) and 2026-12-16 (plausibility rules, review
list). Status: approved.

## Intent

The KLN 90B and KLN 89 simulations ([falcon71/kln90b](https://github.com/falcon71/kln90b)) show an MSA (used
interchangeably with Grid MORA here) and an ESA from a 1°×1° grid, `msa.json`. Today's grid is terrain only, ends at
56° S, and its origin is undocumented ([issue #196](https://github.com/falcon71/kln90b/issues/196)). The real units
cover 74° N to 60° S, and their data is a Grid MORA that also clears obstacles.

This project produces that grid from freely licensed sources: the Copernicus DEM for terrain and OpenStreetMap for
obstacles. It is for flight simulation only and must never be used for real-world aviation. The buffer above
terrain/obstacles follows the published Grid MORA convention. An optional validation step measures how close the result
is to a reference dataset, without fitting anything and without reproducing it.

## Goals

- A `msa.json` of 1°×1° MORA values for a configurable region; the default and only tested region is 74° N to 60° S,
  180° W to 180° E.
- Small and easily parsable output that carries its own license, attribution and "simulation only" warning.
- A clear statement, in this repo, of how the sources must be attributed and which license `msa.json` carries, for this
  project and for any project using `msa.json`.
- A slow collection pass that is resumable per 1° sector, followed by fast build and validation steps that never
  download again.
- No stray files: only the permanent sector store, the output, and (while a run is in progress) its resumable state.
- Smoke tests before the full run, including a comparison of the DEM resolutions over mountains.
- A README explaining how to use the project; CLAUDE.md updated where useful.

## Non-goals

- Changing the KLN code. The new layout and the 60° S extension need a reader change in
  `klncore/src/services/MSA.ts` of the kln90b repo; that is a separate follow-up there.
- Regions crossing the antimeridian as one block, or reaching the poles; bounds are `west < east`, latitudes within the
  DEM's coverage.
- Grids finer than 1° in the output (the sector store keeps a 6′ sub-grid, but `msa.json` is 1°).
- Any data source other than the Copernicus DEM and OSM.
- Localized updates (e.g. obstacles for a few sectors via the Overpass API). A possible future feature; the store's
  per-sector metadata should not get in its way, but nothing is built for it now.

## Anti-goals (failure even if it technically works)

- Committing any source data, sector store, output file, or per-sector values of the reference dataset.
- Reproducing the reference values: no per-sector correction, no region- or agency-specific rule, no lookup of
  reference values at build time, no fitting of rule parameters to the reference. Only a generic rule.
- Naming the vendor of the reference dataset anywhere in the repo: it is always "the reference dataset".
- Filling the disk: the full DEM never sits on disk; a DEM tile lives only until its sector is processed.
- Large temporary files on the SSDs: everything temporary goes to the project folder on E:.

## Constraints and facts found

- **Copernicus DEM, free and open.** GLO-30-F and GLO-90-F (the last two licenses in the Copernicus license PDF) allow
  reproduction, distribution and modification without an account. Both are on AWS as 1° Cloud-Optimized GeoTIFF tiles,
  anonymous HTTPS:
  - `https://copernicus-dem-30m.s3.amazonaws.com/Copernicus_DSM_COG_10_N47_00_E011_00_DEM/Copernicus_DSM_COG_10_N47_00_E011_00_DEM.tif`
  - `https://copernicus-dem-90m.s3.amazonaws.com/Copernicus_DSM_COG_30_N47_00_E011_00_DEM/Copernicus_DSM_COG_30_N47_00_E011_00_DEM.tif`
  - `tileList.txt` at each bucket root lists the existing tiles; sectors without a tile are open water (sea level).
  - GLO-30 lacks some tiles that GLO-90 has (Armenia/Azerbaijan, e.g. N40 E044–E046).
  - Sizes (60-tile sample, 2026-12-14): GLO-30 ≈ 28 MB/tile, ≈ 760 GB total; GLO-90 ≈ 3 MB/tile, ≈ 90 GB total.
  - Heights are relative to EGM2008 (≈ MSL), in meters. It is a surface model: forest canopy and some buildings are in
    the heights.
  - Tiles above 50° latitude have fewer columns (e.g. 2400, 1800, 1200, 720, 360 for GLO-30); every width and the
    height are divisible by 10.
- **OSM planet.** ≈ 90 GB PBF from planet.openstreetmap.org (or a mirror), md5 published alongside. OSM is ODbL 1.0.
  Height tags are sparse (taginfo, 2026-12-14): ≈ 15 % of `man_made=mast` (83k of 539k), ≈ 8 % of wind turbines (39k of
  482k), almost no `power=tower` (18.7M) and no `aerialway=pylon`.
- **Machine.** Windows 11, 32 cores, 62 GB RAM, E: is an HDD with 427 GB free. Python 3.12; `rasterio` and `osmium`
  (pyosmium) have Windows wheels. A full-planet node location index does not fit in RAM; the OSM filter must resolve way
  locations without one (see Collection).
- **Reference dataset.** An SQLite table in the ARINC 424 grid MORA layout: columns `starting_latitude` (the south
  edge of its sectors), `starting_longitude` (multiples of 30), `mora01`…`mora30` as 3-character text in hundreds of
  feet (`010` = 1000 ft, `UNK` = unknown); `moraNN` covers longitude `starting_longitude + NN − 1`. Copyrighted: read for
  validation only. Its path and table name are set in the local `config.toml` only.
- **Existing KLN layout** (for reference only): an array of 131 rows from 56° S, 361 columns from 180° W in feet, the
  361st a filler; `getMSA` indexes `floor(lat)+56`, `(floor(lon)+180) % 360`.
- **Repo.** Code is CC0 (`LICENSE`). Data is never committed.

## Approaches considered

**Obstacle source** (terrain is the same in all: download one DEM tile, extract, delete):

- **A. OSM planet file, filtered once — chosen.** Download the planet to E:, filter it once into a small obstacle
  extract, delete the planet. One consistent, dated OSM snapshot for every sector; reproducible; no dependence on public
  servers. Costs ≈ 90 GB on E: for a few hours plus one filter pass.
- B. Overpass API per 10°×10° block. Light on disk, but a different OSM date per block, time-outs in dense regions, and
  dependence on a volunteer server's fair use. Rejected for the dated, reproducible snapshot the metadata needs.
- C. Geofabrik regional extracts. Smaller peak disk, but overlapping borders and stitching for no gain. Dropped.

**DEM resolution:** a run setting (`glo30` | `glo90`), not a design decision. The smoke test compares both over
mountains; the user picks the default from its numbers.

## Design

### Overview

```
msagen smoke            # smoke tests (small, before anything large)
msagen osm              # download planet -> filter -> obstacle extract -> delete planet   (resumable)
msagen collect          # per 1° sector: DEM tile + obstacles -> sector store             (resumable per sector)
msagen peaks            # OSM peak elevations -> peak grid in the store, beside the terrain (safe to interrupt: the download resumes, the node pass restarts, the store write is atomic; ~45 min)
msagen status           # progress, metadata summary, what may need updating
msagen build            # sector store + rule -> msa.json (seconds)
msagen validate         # compare msa.json with the reference dataset (local, read-only, aggregates only)
msagen clean            # remove the run's temporary state (planet, extract, partial tiles)
```

Python package `msagen` (run as `python -m msagen …`), configuration in a TOML file. Python dependencies: `rasterio`,
`numpy`, `osmium`, `requests`; tests with `pytest`.

### Configuration

A committed `config.default.toml` with every setting documented; an optional git-ignored `config.toml` overrides it.
Settings:

- `region`: `south`, `north`, `west`, `east` in whole degrees (default −60, 74, −180, 180).
- `dem`: `glo30` | `glo90`.
- `paths`: `work` (temporary, default `work/`), `store` (default `store/sectors.sqlite`), `output` (default
  `output/msa.json`), `reference` (path to the reference database, no default in the committed file).
- `download`: parallel workers (default 4), retries.
- `obstacles`: per type a default height in meters for untagged objects (0 = ignore untagged); building threshold
  (fetch only buildings with `height` ≥ 30 m or `building:levels` ≥ 10); meters per level (3).
- `reference`: `table`, the table to read from `paths.reference`; set only in the local `config.toml`.
- `rule`: the buffer rule and the chart-making allowances (see Build). It holds the published convention: 1000 ft,
  2000 ft above 5000 ft, 300 ft terrain and 100 ft obstacle allowance, 100 ft steps, floor 1000 ft, no margin,
  default heights 0. Rule variants are tried by editing `config.toml`, running
  `build` and `validate`; nothing writes the rule.

`work/`, `store/`, `output/` and `config.toml` are git-ignored. All live in the project folder on E:.

### Sector store (`store/sectors.sqlite`)

One SQLite file, permanent on the user's machine, never committed. One row per 1° sector, committed atomically when the
sector is complete; that commit is the resume point.

Per sector (keyed by its south-west corner, integer `lat`, `lon`):

- `terrain`: 10×10 sub-grid (6′ cells) of the maximum DEM height in meters (rounded up to whole meters), int16;
  0 where the sector has no DEM tile (open water).
- `peaks` (a separate table, filled by `msagen peaks`, not by `collect`): 10×10 sub-grid of the highest accepted OSM
  peak elevation in meters (rounded up), int16, −32768 where none; plus counts of accepted and rejected peaks.
- For each obstacle type: `tagged_top`, 10×10 maximum of ground + known height; `untagged_ground`, 10×10 maximum of the
  ground under objects of that type without a known height. A sentinel (e.g. −32768) where none.
- Counts per type (tagged, untagged) for diagnostics.
- `sector_highest` (a separate table, written with the sector): the obstacle with a known height whose top is the
  highest of the sector (OSM id, type, height, ground, position), so the object that sets a sector can be looked up.
- `doubtful` (a separate table, keyed by OSM id and source): every object whose claimed height or elevation was not
  believed, with source (`obstacle` or `peak`), type, position, claimed and used height and the reason. `collect`
  replaces the obstacle entries of a sector together with its row; `peaks` replaces all peak entries in its
  transaction. Entries of objects that are no longer doubted therefore disappear on the next run.
- Metadata: DEM product actually used (`glo30`, `glo90`, `glo90-fallback`, `none`), tile name, tile `ETag` and
  `Last-Modified`, OSM snapshot timestamp (from the planet header/replication timestamp) and the filter version, the
  generator version, processing time.

A `meta` table holds the run-wide facts (OSM planet file name, date and md5, filter settings, the peaks snapshot and
filter version, store schema version). The schema version is 3; opening an older store read-write adds the tables it
lacks (peaks in version 2, `sector_highest` and `doubtful` in version 3) without touching existing rows, and a
read-only open of an older store works and reads the missing tables as empty. Sectors already in the store are skipped
by `collect`, so a complete re-collection (for example after a change of the plausibility rules) starts from an empty
store. `collect` refuses (`CollectError`) to add sectors to a store that holds sectors of another obstacle filter version
than the extract's, and `status` prints a warning line when the stored sectors carry different ones.

`msagen status` reports progress and can check DEM tiles for changes (a HEAD request comparing `ETag`), and compares the
OSM snapshot date with today, so the user can judge what needs updating. `status` only advises: obstacle points are
not kept once a run is complete, so an update means a new planet file and a new `collect` of the region (the user's
decision: the planet file is for quick iteration during development and for whole-world updates). Re-collecting a
sector, which replaces its row, is only possible while the run's obstacle extract still exists, i.e. to finish or redo
sectors within a run.

Obstacle types: `mast`, `tower` (`man_made=tower`), `communications_tower`, `chimney`, `wind_turbine`
(`power=generator` + `generator:source=wind`), `power_tower`, `aerialway_pylon`, `building`.

### OSM step (`msagen osm`)

1. Download the planet PBF to `work/` with HTTP range resume; verify the md5.
2. Filter it into `work/obstacles.*` (a small file: points with type, height or "unknown", and lat/lon). Ways (buildings,
   some chimneys/towers) become one point: the centroid of their nodes. Because a planet-wide location index does not fit
   in RAM, do it in passes: collect the matching ways and their node IDs, then read the coordinates of only those nodes.
3. Height parsing: `height` in meters (accept `m`, `ft`/`'` with conversion, decimal comma); `building:levels` × meters
   per level counts as a known height for buildings; anything unparsable counts as unknown. `ele` is ignored here; peaks
   have their own step (see Peaks).
   Tall buildings are then judged among themselves, and wind turbines by their rotor (see Plausible heights): the
   extract holds the height to use, the claimed height and the reason for each changed one, plus the OSM id, whether the
   object is named, and how well a judged height is supported (`support`: `strong`, `weak` or none).
4. Write the extract atomically (temp name, rename), record the snapshot metadata, delete the planet.

The extract stays in `work/` until `collect` has finished every sector of the region, then `collect` deletes it (or
`msagen clean` does).

### Collection (`msagen collect`)

For each sector of the region that is not in the store yet (plus a one-sector ring around the region if the rule
uses a margin, see Build):

1. Pick the tile: the configured product; if the tile is missing from GLO-30 but exists in GLO-90, use GLO-90 and record
   `glo90-fallback`; if neither has it, `none` (sea level).
2. Download the tile into `work/tiles/` under a temporary name, read it with `rasterio`, compute the 10×10 sub-grid
   maxima, delete the file. DEM no-data is ignored.
3. For each obstacle in the sector from the extract: ground = the lowest DEM value within about 100 m of the point (so
   the surface model's roof or canopy is not counted as ground; sea level where there is no tile). Tagged: top = ground +
   height; untagged: record the ground per type.
4. Apply the rules that need the ground (see Plausible heights); a doubted height counts as
   unknown. Record the highest obstacle and the doubtful objects with the sector.
5. Commit the sector row.

Downloads run in parallel (configured workers); writes go through one writer. On start, leftover temporary tiles in
`work/tiles/` are deleted. An interrupted run resumes at the next uncommitted sector.

### Plausible heights (`msagen/plausible.py`)

A wrong tall object raises its whole sector, so a claimed height needs support before it counts. All rules live in the
pure module `plausible.py`; a doubted height counts as unknown (untagged ground only) and is never an error. The
doubtful object is kept in the review list.

Buildings are judged in `osm` among themselves, without terrain; a claim below 150 m is never judged. From 150 m a
claim needs support. A building is self-supported when any of these holds:

- Height and floors fit: 2.2 to 8.0 m per floor, above 400 m at most 6.5 m per floor. More than 170 floors count as no
  usable floor count.
- It is notable (`wikidata` or `wikipedia`).
- It is a `building:part` (value not `no`).
- It has a `name` and claims at most 400 m.

Otherwise a self-supported building of at least half its height (and at least 75 m) within 1000 m supports it, within
100 m when the claim is above 400 m. A building supported only by a neighbor supports nobody, so equal errors in a row
do not vouch for each other.

- Height too large for the floors: the height read as feet (× 0.3048) is used if it fits the floors, else floors ×
  `meters_per_level`. A notable building with fewer than 10 floors and at most 400 m (a cathedral) keeps its height.
- Height too small for the floors: judged as if there were no floors.
- Floors only: they support themselves up to 60 floors and 400 m. A neighbor does not support a value above 400 m.
- Support is weak when the used height comes from the `height` tag and the claim stands only on its name or on a
  neighbor, else strong; a height derived from the floors is never weak. Weak support says that something tall stands
  there, not that the number is its height.

Wind turbines above 200 m with a usable `rotor:diameter` are also judged in `osm`: a height of more than 2.2 rotor
diameters is doubted ("height does not fit the rotor"); otherwise the support is strong and the limits for land and sea
below do not apply.

The rules that need the ground are applied in `collect`:

- The per-type cap `MAX_HEIGHT_M` stays the outer limit; a tagged height above it is doubted with the reason
  "above the tallest known structure".
- A wind turbine without strong support counts up to 260 m on ground above 5 m, else up to 320 m.
- A building of at least 150 m with weak support, on ground above 100 m and with a height within 60 m of the ground
  elevation, is doubted: the elevation was typed into `height`.
- An unnamed tower, mast or communications tower from 350 m, or power tower from 250 m, on ground above 100 m, whose
  height is within 40 m of the ground elevation, is doubted: the elevation was typed into `height`. Named means `name`,
  `wikidata` or `wikipedia`.

`collect` with nothing left to do but a store from another filter version than the extract prints one line saying so and
exits 0.

`FILTER_VERSION` of the extract is 4. Known gaps: a named object or a `building:part` with a wrong height passes; a tall
unnamed building without floors, Wikidata or a supported neighbor does not count, so its sector can read low; a mast
without a height tag does not count; and structure kinds that are not extracted are not covered.

### Peaks (`msagen peaks`)

The surface model reads sharp summits too low (Everest comes out near 8738 m against 8849 m), so OSM peak elevations are
added. They are stored beside the terrain so they can be refreshed without a new DEM collection.

1. Download the planet (same resume, md5 and free-space handling as `osm`) or take `--input` PBFs. One pass over the
   nodes with a tag filter for `natural=peak` and `natural=volcano`.
2. Parse `ele` with the height parser rules (meters; feet with a unit converted), without the obstacle caps; the plausible
   range is −500…9000 m. A peak whose `ele` is unreadable or outside it is rejected with the reason "unusable
   elevation".
3. For each peak whose sector is in the store: the stored terrain maximum `t` of its 6′ cell. A peak at most 30 m above
   `t` is accepted without a check. A higher one is checked against the terrain model around it (`msagen/probe.py`):
   a window of about 500 m on each side is read from the DEM tile on the server (a `/vsicurl/` windowed read, clipped
   to the tile; the window has fewer columns above 50° latitude), together with the same window of the tile's filling
   mask. Mask codes 3 and above mark pixels filled from other sources, where the model can be far too low; their share
   of the window is `filled`, the highest terrain in the window `L`.
   - `|L| ≤ 1` m, or a sector without a DEM tile: the terrain model has no land there (open water reads 0, and it
     lacks some small islands), so there is nothing to compare with: accepted. Dry land below sea level (`L < −1`) is
     land and follows the limits below.
   - `filled ≥ 0.2`: accepted up to `L + 800` m.
   - Otherwise accepted up to `L + 250` m, unless `L ≥ 60`, `ele − L > 100` and
     `|ele × 0.3048 − L| ≤ max(10, 0.05 × L)`: feet entered as meters, rejected.
   A rejected peak is counted, listed in the review list and never raises anything. The peak grid cell keeps the
   maximum accepted `ele`.
4. A network failure while reading windows aborts the run (`ProbeError`) with the stored peaks unchanged and the planet
   file kept; it never rejects a peak.
5. A `peaks` run replaces all peak grids and peak review entries in one transaction, so an interrupted run leaves the
   previous grids intact; a run with a regional `--input` removes peaks outside that region. The planet is deleted
   afterwards (not `--input`). `PEAKS_FILTER_VERSION` is 3.
6. `build` uses the effective terrain `max(terrain, peak grid)` before obstacles and margin. `msa.json` `data` carries the
   peaks snapshot (`"none"` without a `peaks` run), and `status` shows it with the counts.

### Review list (`output/osm-review.csv`)

`collect` and `peaks` write the store's `doubtful` table to `osm-review.csv` beside `msa.json`, replacing the file
atomically. A write error (the file open in a spreadsheet) is reported and does not fail the run. The columns are
`source`, `type`, `reason`, `claimed_m`, `used_m`, `lat`, `lon`, `osm_id` and `url` (the object on openstreetmap.org);
the rows are sorted by the highest claim first, unreadable claims last. The list exists so that a wrong object can be
corrected in OSM itself; after that, `osm`, `collect` (on an empty store) and `peaks` are run again with a newer
planet. `status` shows the number of doubtful objects.

### Validation (`msagen validate`)

Compares the built `msa.json` with the reference dataset (read-only, `mode=ro`). The buffer, threshold and allowance
values are adopted from published charting conventions; the validation does not contradict them. It fits nothing,
writes nothing and prints aggregates over the whole dataset only: no band, histogram or per-sector value, so no single
reference value can be derived from the output.

- Reference cells that are unknown, or whose duplicate records disagree, are left out and only counted.
- Compared sectors: every sector of `msa.json` with a known reference value, except those where both values are
  1000 ft. A match is a difference within ±100 ft. Only sectors present in both are compared.
- Output: the number of compared sectors; the share within ±100 ft; the share lower and the share higher by more than
  100 ft; the mean absolute difference; the number of left-out reference cells.
- It refuses fewer than `MIN_SECTORS` compared sectors (`msagen/validate.py`, currently 500); that message carries
  only the count and the minimum. A missing `msa.json` or a table name that is not a plain, existing table is a
  `ValidationError`; nothing is executed from the name.
- Trying a rule variant: edit `[rule]` in `config.toml`, `build` (seconds), `validate`.

### Build (`msagen build`)

Applies the `rule` from the configuration to the sector store (terrain raised by the peak grid, if any) and writes `msa.json` atomically.

The rule per sector: `T` is the highest terrain (DEM merged with peaks) and `O` the highest obstacle (tagged tops, plus
untagged ground plus the default height where the default is above 0), over the sector and the `margin` neighbor
sub-cells; either may be absent. If `T > 0` m or `O` exists: `h_raw = max(T, O)` in feet; the buffer is `b_low` if
`h_raw <= threshold`, else `b_high`; `allowed = max(T + terrain_allowance, O + obstacle_allowance)` over the present
ones (terrain counts only above sea level); MORA = `max(floor, ceil((allowed + buffer) / step) * step)`. Otherwise MORA =
`floor`. The allowances are the FAA Chart User's Guide rule for maximum elevation figures, cited via
https://en.wikipedia.org/wiki/Maximum_elevation_figure: natural terrain + 100 ft vertical error + 200 ft for obstacles
too small to be charted, a man-made obstacle + 100 ft, rounded up to the next 100 ft. With both allowances 0 and `T > 0`
the result is the plain buffer rule. Fails if a sector of
the region (or its margin ring, when needed) is missing from the store. Runs in seconds.

`msa.json` layout (minified, UTF-8):

```json
{
  "format": "msa-grid",
  "version": 1,
  "warning": "FOR FLIGHT SIMULATION ONLY. NOT FOR REAL-WORLD NAVIGATION. ...",
  "license": "ODbL-1.0",
  "attribution": ["© OpenStreetMap contributors (ODbL 1.0)", "produced using Copernicus WorldDEM-30 © DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018 provided under COPERNICUS by the European Union and ESA; all rights reserved"],
  "liability": ["The organisations in charge of the Copernicus programme by law or by delegation do not incur any liability for any use of the Copernicus WorldDEM-30"],
  "source": "https://github.com/... (this generator)",
  "generated": "2026-12-14",
  "data": {"dem": "glo30", "osm": "2026-12-08", "peaks": "2026-12-10"},
  "rule": {"b_low": 1000, "b_high": 2000, "threshold": 5000, "step": 100, "floor": 1000, "margin": 0, "terrain_allowance": 300, "obstacle_allowance": 100, "defaults_m": {"wind_turbine": 150, "...": 0}, "obstacles": {"building_min_height_m": 30, "...": "...", "max_height_m": {"building": 830, "...": "..."}}},
  "south": -60, "north": 74, "west": -180, "east": 180,
  "unit": "100ft",
  "rows": [[10, 10, ...], ...]
}
```

- `rows[i][j]` is the sector with south edge `south + i` and west edge `west + j`, in hundreds of feet. `rows` has
  `north − south` rows of `east − west` columns. No filler column.
- `attribution` and `liability` are lists, one entry per product (plus the OSM attribution); they follow the DEM
  product used (WorldDEM-30 or WorldDEM™-90; both when GLO-90 filled GLO-30 gaps).
- Size ≈ 150 KB for the default region.

### Licensing and attribution

- `DATA_LICENSE.md` in the repo states, for anyone producing or using `msa.json`:
  - `msa.json` is a derivative database of OSM and is licensed under **ODbL 1.0**; attribution
    "© OpenStreetMap contributors". ODbL 4.6's offer of the method to recreate it is met by this open-source generator
    together with the rule parameters, which are committed and also recorded in the file's `rule` block.
  - The Copernicus notice for adapted data (GLO-30-F or GLO-90-F, text as in the licenses), the liability sentence, no
    implied endorsement, and that subsequent users are bound by the same obligations.
  - The simulation-only warning.
  - What a project embedding `msa.json` must do: keep the file's header intact, and reproduce the attribution in its own
    credits or license notice.
  - That this is the project's reading of the licenses, not legal advice.
- The repo code stays CC0; the data license applies to generated data only.
- The reference dataset is not distributed, not referenced in output, and only whole-dataset aggregates leave the
  validation step.

### Smoke tests (`msagen smoke`)

Run before the full run, each on a handful of sectors, into a separate smoke store (`work/smoke/smoke.sqlite`, deleted with
`clean`):

1. **Resolution comparison.** Mont Blanc (N45 E006), Everest (N27 E086), Aconcagua (S33 W070), Colorado Rockies
   (N39 W106), Denali (N63 W152): both resolutions; report per sector the peak difference in meters and the resulting
   MORA difference. The user picks the default resolution from this.
2. **Edge cases.** Open water without a tile, a GLO-30 gap filled from GLO-90 (N40 E044), a reduced-width tile above
   50° (e.g. N70 E020), a sector on the antimeridian (e.g. N65 W180 / N65 E179).
3. **Obstacles.** On a small OSM extract (e.g. the Geofabrik extract for the United Arab Emirates, a few hundred MB)
   before downloading the planet: Dubai (N25 E055) must come out near 3900 ft (Burj Khalifa 828 m, plus the 100 ft obstacle allowance); also an offshore wind
   farm sector (North Sea) to check obstacles over water.
4. **End to end.** A small region (e.g. 5°×5° in the Alps) through collect → build; the output parses and
   has the expected shape; `work/` holds no leftover files afterwards. `peaks` and `validate` are not part of the smoke
   test.

Unit tests (pytest) cover height parsing, the sub-grid maxima (including reduced-width tiles), the rule and rounding,
the JSON layout, and resuming after an interrupted sector.

### Full run (order)

`osm` (download, filter, delete planet) → `collect` (all sectors; deletes the extract when done) → `peaks` → `build` →
`validate` (optional). The user can stop and restart any step; `peaks` can be repeated alone to refresh peaks.

## Left to the builder

- Module layout, CLI framework, logging and progress display.
- The exact OSM filter mechanics within the constraint above (no planet-wide location index), and the extract format.
- How the "lowest DEM within ≈ 100 m" ground is computed, and the exact pixel-to-sub-cell assignment at tile edges.
- Module boundaries for the peak pass (reuse the `osm` download helpers) and the exact wording of the validation output.
- The wording of the warning and of `DATA_LICENSE.md`, within the content listed above.
- The README content beyond: purpose and warning, setup, configuration, each command, the full-run order, disk/time
  expectations, licensing, how to judge whether data needs updating.
