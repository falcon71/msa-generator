# MSA generator

This project generates a msa.json file for flight simulators. It is based on elevation data (DEM) from Copernicus and obstacles from OpenStreetMap. No data from Aviation Authorities are used and thus it is for flight simulation only, never for real world aviation.

Only the tools to download and convert the source data are part of this repo. The DEM, the OSM data and the resulting MSA file are never commited to the repo.

The source files are large. Only keep them temporarily while processing a region and delete them as soon as they are not needed anymore.

## Commands

- Setup: `python -m venv .venv`, then `.venv\Scripts\pip install -e .[dev]`.
- Tests: `.venv\Scripts\pytest -q`. The suite must pass with pristine output.
- Run the tool: `.venv\Scripts\python -m msagen COMMAND`; `--help` lists the commands. The README describes each one and the full-run order.
- Run `smoke` before a full run. It needs the network and works only in `work/smoke`.

## Where data lives

`work/` (temporary), `store/` (permanent sector store), `output/` (`msa.json`) and `config.toml` (local settings) are git-ignored and all live in the project folder on E:. Never commit them. Never put temporary files on the SSDs.

## Reference dataset

`validate` reads a local reference grid (`paths.reference` and `[reference] table` in `config.toml`), strictly read-only. It fits nothing and prints only whole-dataset aggregates. Never write, log or commit per-sector reference values, never name the vendor of the reference dataset (say "reference dataset"), and never add region- or agency-specific rule parameters.

## Licensing

The code is CC0. `msa.json` is ODbL 1.0 with Copernicus notices; see `DATA_LICENSE.md`. The flight-simulation-only warning stays in `msa.json`, the README, `DATA_LICENSE.md` and the CLI help.
