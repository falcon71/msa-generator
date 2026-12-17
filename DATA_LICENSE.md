# License of the generated data (`msa.json`)

**FOR FLIGHT SIMULATION ONLY. NOT FOR REAL-WORLD NAVIGATION.**

This file describes the license of the data that this generator produces, `msa.json`. The generator's source code is
released under CC0 (see `LICENSE`); that does not apply to the generated data, which this document covers. The data
is never part of this repository.

This is our reading of the licenses involved, not legal advice. If you need certainty, read the original licenses
yourself.

## What `msa.json` is

`msa.json` is a derived database. It is built from two sources:

- **OpenStreetMap** (obstacles such as masts, towers, chimneys, wind turbines and tall buildings, and peak
  elevations), which is licensed under the Open Database License (ODbL) 1.0.
- **The Copernicus DEM** (terrain), GLO-30 or GLO-90, which is provided under the Copernicus license for the
  "-F" (free) products.

No data from aviation authorities or navigation data providers is used in the data. The optional `validate` command
compares the result with a reference dataset that you hold locally; that dataset is never part of the generated data.

## License of `msa.json`

`msa.json` is licensed under the **Open Database License (ODbL) 1.0**
(<https://opendatacommons.org/licenses/odbl/1-0/>). In short, you may copy, distribute, use and adapt it, if you:

- **Attribute.** Credit the sources as given below.
- **Share alike.** Offer any adapted version of the database under the ODbL as well.
- **Keep it open.** Do not use technical measures that restrict the use the ODbL permits.

The ODbL requires that anyone who publicly uses an adapted database can obtain the means to recreate it (section 4.6).
This is met by this generator, which is open source, together with the rule parameters. Those are committed in
`config.default.toml` and also recorded, with the obstacle filter settings, in the `rule` block of every `msa.json`.

## Attribution

The file carries these notices in its header. They must stay with the data. The exact strings are the ones in the
file's `attribution` and `liability` fields; the following are the texts as of this writing.

OpenStreetMap, always:

> © OpenStreetMap contributors (ODbL 1.0)

Copernicus, depending on the DEM product used (a file built from GLO-30 with GLO-90 filling gaps carries both):

> produced using Copernicus WorldDEM-30 © DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018 provided under COPERNICUS by the European Union and ESA; all rights reserved

> produced using Copernicus WorldDEM™-90 © DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018 provided under COPERNICUS by the European Union and ESA; all rights reserved

Liability notice, with the same product names:

> The organisations in charge of the Copernicus programme by law or by delegation do not incur any liability for any use of the Copernicus WorldDEM-30

> The organisations in charge of the Copernicus programme by law or by delegation do not incur any liability for any use of the Copernicus WorldDEM™-90

## Further obligations

- **No implied endorsement.** Nothing in this data or in how you use it may suggest that the European Union, ESA, DLR,
  Airbus or OpenStreetMap endorse your product or this data.
- **Subsequent users are bound.** Whoever receives `msa.json` from you, in the original or in an adapted form, is bound
  by the same obligations: the ODbL, the attribution and the liability notice. Pass them on.
- **No warranty.** The data is derived from a surface model and from volunteer-mapped obstacles. It is incomplete and
  can be wrong. Do not use it for flight planning or navigation in the real world.

## If you embed `msa.json` in a project

- Keep the file's header intact: `warning`, `license`, `attribution`, `liability`, `source`, `generated`, `data`
  and `rule`.
- Reproduce the attribution and liability notices in your project's own credits or license notice, and state that the
  data is licensed under the ODbL 1.0.
- Keep the flight-simulation-only warning visible to users of your project.
- If you adapt the data and publish the result, license that under the ODbL 1.0 too.

## Source

Generator and rule parameters: <https://github.com/falcon71/msa-generator>
