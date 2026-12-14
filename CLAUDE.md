# MSA generator

This project generates a msa.json file for flight simulators. It is based on elevation data (DEM) from Copernicus and obstacles from OpenStreetMap. No data from Aviation Authorities are used and thus it is for flight simulation only, never for real world aviation.

Only the tools to download and convert the source data are part of this repo. The DEM, the OSM data and the resulting MSA file are never commited to the repo.

The source files are large. Only keep them temporarily while processing a region and delete them as soon as they are not needed anymore.