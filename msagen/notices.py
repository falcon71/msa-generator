"""Attribution, liability and warning texts that travel with msa.json."""

WARNING = "FOR FLIGHT SIMULATION ONLY. NOT FOR REAL-WORLD NAVIGATION."
SOURCE_URL = "https://github.com/falcon71/msa-generator"
OSM_ATTRIBUTION = "© OpenStreetMap contributors (ODbL 1.0)"

_COPERNICUS = (
    "produced using Copernicus {name} © DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH "
    "2014-2018 provided under COPERNICUS by the European Union and ESA; all rights reserved"
)
_LIABILITY = (
    "The organisations in charge of the Copernicus programme by law or by delegation do not "
    "incur any liability for any use of the Copernicus {name}"
)
_GLO30 = "WorldDEM-30"
_GLO90 = "WorldDEM™-90"


def _names(products: set[str]) -> list[str]:
    names = []
    if "glo30" in products:
        names.append(_GLO30)
    if products & {"glo90", "glo90-fallback"}:
        names.append(_GLO90)
    return names


def attribution(products: set[str]) -> list[str]:
    return [OSM_ATTRIBUTION] + [_COPERNICUS.format(name=n) for n in _names(products)]


def liability(products: set[str]) -> list[str]:
    return [_LIABILITY.format(name=n) for n in _names(products)]
