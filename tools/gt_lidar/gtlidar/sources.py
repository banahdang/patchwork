"""Static facts about the two national airborne LiDAR sources.

Every value here was checked against the provider's own pages on 2026-11-21.
The evidence URLs are kept next to the values so QA can re-check them.
Items that could not be confirmed carry ``verified=False`` in ``UNVERIFIED``
and are reported as "확인 필요" in the README and in attribution.json.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass(frozen=True)
class Dataset:
    """One downloadable point-cloud product of a source."""

    key: str                      # CLI key, e.g. "pnoa-cob3"
    source: str                   # "pnoa" | "lantmateriet"
    title: str                    # product name as shown by the provider
    provider: str
    distributor: str
    horizontal_epsg: Optional[int]   # None -> derived from region (PNOA UTM zone)
    vertical_epsg: Optional[int]     # None -> derived from region (PNOA island/mainland)
    compound_crs: Optional[str]      # e.g. "EPSG:5845"; None -> built from the two codes
    height_reference: str
    geoid_grid: Optional[str]        # PROJ grid file name; None -> derived from region
    tile_size_m: float
    tile_naming: str
    density: str
    file_format: str
    noise_classes: tuple
    license: str
    license_urls: tuple
    attribution_text: str
    derived_attribution_text: str
    evidence: tuple
    unverified: tuple = field(default_factory=tuple)
    auto_download: bool = False
    # first-run sanity checks (README 6 / QA report FR-2, FR-5, FR-6)
    geoid_plausible_m: tuple = ()        # broad country-wide range of N (h - H)
    density_expected: tuple = ()         # (min, max) kept points per m2, all returns; None = open
    las_expected: tuple = ()             # (las_version, point_format or None, copc or None)


# --------------------------------------------------------------------------
# Spain - PNOA-LiDAR (IGN / CNIG)
# --------------------------------------------------------------------------

PNOA_EVIDENCE_COMMON = (
    # product page in the CNIG download centre (tile size, CRS, heights, LAZ, licence)
    "https://centrodedescargas.cnig.es/CentroDescargas/catalogo.do?Serie=LIDA3",
    "https://centrodedescargas.cnig.es/CentroDescargas/detalleArchivo?sec=13010017",
    # coverage status per region (Illes Balears flown mar-24..may-24, NPC03 published)
    "https://pnoa.ign.es/web/portal/pnoa-lidar/tercera-cobertura",
    "https://pnoa.ign.es/web/portal/pnoa-lidar/segunda-cobertura",
    # technical specs table: ETRS89 UTM 28-31, orthometric heights (EGM08), LAS 1.4 fmt 8
    "https://pnoa.ign.es/web/portal/pnoa-lidar/especificaciones-tecnicas",
    # LID3 classification spec: 1x1 km tiles, upper-left corner on whole km, EGM2008-REDNAP
    "https://pnoa.ign.es/resources/archivos/EspTec/Especificaciones_tecnicas_clasificacion-LID3.pdf",
    # IGN licence conditions (CC BY 4.0 compatible, attribution formula)
    "https://www.ign.es/resources/licencia/Condiciones_licenciaUso_IGN.pdf",
    "https://www.boe.es/boe/dias/2015/12/26/pdfs/BOE-A-2015-14129.pdf",
    # download manual (Java bulk downloader, identification required)
    "https://desarrolloweb.ign.es/CentroDescargasV3IHM/txtInfoDesc/ManualDescargaAutomatica_ES.pdf",
)

PNOA_COB3 = Dataset(
    key="pnoa-cob3",
    source="pnoa",
    title="LiDAR - 3ª Cobertura (2022-2025) (PNOA-LiDAR)",
    provider="Instituto Geográfico Nacional (IGN), Spain",
    distributor="Centro Nacional de Información Geográfica (CNIG) - Centro de Descargas",
    horizontal_epsg=None,          # ETRS89 / UTM zone of the area (Balearics: 31 -> EPSG:25831)
    vertical_epsg=None,            # orthometric; Mallorca -> EPSG:9392 "Mallorca height"
    compound_crs=None,
    height_reference="Orthometric heights from geoid EGM08-REDNAP (EPSG op 9411 for Mallorca)",
    geoid_grid="es_ign_egm08-rednap.tif",
    tile_size_m=1000.0,
    tile_naming="PNOA_<year>_<lot>_<EEE>-<NNNN>_H<zone>_NPC0<n>.LAZ  (EEE/NNNN = UTM km)",
    density="5 points/m2 nominal (third coverage)",
    file_format="LAZ (LAS 1.4, point format 8, RGB+NIR)",
    noise_classes=(7,),
    license="CC BY 4.0 compatible IGN licence (Orden FOM/2807/2015)",
    license_urls=(
        "https://www.ign.es/resources/licencia/Condiciones_licenciaUso_IGN.pdf",
        "https://www.boe.es/boe/dias/2015/12/26/pdfs/BOE-A-2015-14129.pdf",
    ),
    attribution_text="LiDAR-PNOA-cob3 2022-2025 CC-BY 4.0 scne.es",
    derived_attribution_text="Obra derivada de LiDAR-PNOA-cob3 2022-2025 CC-BY 4.0 scne.es",
    evidence=PNOA_EVIDENCE_COMMON,
    geoid_plausible_m=(35.0, 60.0),
    density_expected=(5.0, None),
    las_expected=("1.4", 8, None),
    unverified=(
        "producer part 'scne.es' of the attribution formula (IGN licence example uses "
        "scne.es for PNOA; the LiDAR-specific wording is only shown in the CNIG licence "
        "drop-down 'LiDAR-PNOA-cob3 - 2022-2025')",
        "meaning of EEE-NNNN in the file name: assumed upper-left (NW) corner in UTM km "
        "(LID3 spec says tiles are cut with the upper-left corner on whole km); the tool "
        "re-checks every file by its LAS header bounds",
        "year/lot tokens of the Balearic third-coverage file names (assumed 2024 / BAL)",
    ),
    auto_download=False,
)

PNOA_COB2 = Dataset(
    key="pnoa-cob2",
    source="pnoa",
    title="LiDAR - 2ª Cobertura (2015-2021) (PNOA-LiDAR)",
    provider="Instituto Geográfico Nacional (IGN), Spain",
    distributor="Centro Nacional de Información Geográfica (CNIG) - Centro de Descargas",
    horizontal_epsg=None,
    vertical_epsg=None,
    compound_crs=None,
    height_reference="Orthometric heights from geoid EGM08-REDNAP",
    geoid_grid="es_ign_egm08-rednap.tif",
    tile_size_m=2000.0,
    tile_naming="PNOA_<year>_<lot>_<EEE>-<NNNN>_ORT-CLA-<RGB|CIR>.LAZ  (EEE/NNNN = UTM km)",
    density="Illes Balears lot BAL: 1 point/m2 (flown nov-19..feb-20)",
    file_format="LAZ (LAS 1.2, point format 3)",
    noise_classes=(7,),
    license="CC BY 4.0 compatible IGN licence (Orden FOM/2807/2015)",
    license_urls=PNOA_COB3.license_urls,
    attribution_text="LiDAR-PNOA-cob2 2019 CC-BY 4.0 scne.es",
    derived_attribution_text="Obra derivada de LiDAR-PNOA-cob2 2019 CC-BY 4.0 scne.es",
    evidence=PNOA_EVIDENCE_COMMON + (
        "https://centrodedescargas.cnig.es/CentroDescargas/catalogo.do?Serie=LIDA2",
    ),
    geoid_plausible_m=(35.0, 60.0),
    density_expected=(0.5, None),
    las_expected=("1.2", 3, None),
    unverified=PNOA_COB3.unverified,
    auto_download=False,
)


# --------------------------------------------------------------------------
# Sweden - Lantmäteriet Laserdata Nedladdning, skog
# --------------------------------------------------------------------------

LM_STAC_ROOT = "https://api.lantmateriet.se/stac-hojd/v1"
LM_COLLECTION = "dsm-skoglig-copc"

LM_SKOG = Dataset(
    key="lm-skog",
    source="lantmateriet",
    title="Laserdata Nedladdning, skog (STAC collection 'dsm-skoglig-copc', title 'Laserdata Skog')",
    provider="Lantmäteriet, Sweden",
    distributor="Lantmäteriet STAC API (api.lantmateriet.se/stac-hojd/v1) + Geotorget account",
    horizontal_epsg=3006,          # SWEREF 99 TM
    vertical_epsg=5613,            # RH 2000
    compound_crs="EPSG:5845",      # SWEREF99 TM + RH2000 height (proj:code of every item)
    height_reference="RH 2000 normal heights; ellipsoidal via geoid SWEN17_RH2000",
    geoid_grid="se_lantmateriet_SWEN17_RH2000.tif",
    tile_size_m=2500.0,
    tile_naming="y<scan>-<N/100>_<E/100>_25.copc.laz, e.g. y25a003-61625_3725_25.copc.laz "
                "(SW corner 372500 E / 6162500 N, from STAC proj:bbox)",
    density="1-2 points/m2 (product sheet); Malmö tile 61625_3725_25: 1.8 (2025 scan), 1.2 (2018 scan)",
    file_format="COPC LAZ (application/vnd.laszip+copc)",
    noise_classes=(7, 18),
    license="CC BY 4.0",
    license_urls=(
        "https://www.lantmateriet.se/globalassets/geodata/geodataprodukter/"
        "anvandningsvillkor-for-laserdata-nedladdning-skog.pdf",
    ),
    attribution_text="Laserdata Nedladdning, skog ©Lantmäteriet, CC BY 4.0",
    derived_attribution_text=(
        "Innehåller Laserdata Nedladdning, skog ©Lantmäteriet. Informationen har bearbetats "
        "(beskuren och koordinattransformerad). CC BY 4.0 gäller för Laserdata Nedladdning, skog."
    ),
    evidence=(
        LM_STAC_ROOT + "/",
        LM_STAC_ROOT + "/collections/" + LM_COLLECTION,
        LM_STAC_ROOT + "/collections/" + LM_COLLECTION + "/items?bbox=12.99,55.60,13.01,55.61&limit=20",
        "https://www.lantmateriet.se/globalassets/geodata/geodataprodukter/hojddata/pb_laserdata_nedladdning_skog.pdf",
        "https://www.lantmateriet.se/globalassets/geodata/geodataprodukter/"
        "anvandningsvillkor-for-laserdata-nedladdning-skog.pdf",
        "https://www.lantmateriet.se/contentassets/6b85c93c6954407e855c896da5a415f2/"
        "guide_radiant_earth_laserdata_nedladdning_skog.pdf",
        "https://lantmateriet.se/en/geodata/geodata-products/product-list/laser-data-download-forest",
    ),
    geoid_plausible_m=(15.0, 45.0),
    density_expected=(1.0, 2.5),
    las_expected=(None, None, True),
    unverified=(
        "HTTP authentication scheme of dl1.lantmateriet.se (guide only says 'username and "
        "password'; the tool uses HTTP Basic)",
        "licence wording conflict: English product page says CC0, the usage terms linked "
        "from the STAC collection (v1.0, 2026-05-20) say CC BY 4.0 -> the tool follows CC BY 4.0",
    ),
    auto_download=True,
)

DATASETS = {d.key: d for d in (PNOA_COB3, PNOA_COB2, LM_SKOG)}


# --------------------------------------------------------------------------
# PNOA vertical CRS by area (EPSG extents of the EGM08-REDNAP operations)
# --------------------------------------------------------------------------

# (name, vertical EPSG, south, north, west, east) - usage extents of EPSG operations
# 9411/9412/9413/9410 ("ETRS89 to <X> height (1)") as stored in proj.db of PROJ 9.8.1.
SPAIN_VERTICAL_AREAS = (
    ("Mallorca", 9392, 39.07, 40.02, 2.23, 3.55),
    ("Menorca", 9393, 39.75, 40.15, 3.73, 4.39),
    ("Ibiza", 9394, 38.77, 39.17, 1.12, 1.68),
    ("Spain mainland (Alicante height)", 5782, 35.95, 43.82, -9.37, 3.39),
)


def pnoa_vertical_epsg(lat: float, lon: float) -> int:
    """Return the orthometric vertical CRS used by EGM08-REDNAP at a location."""
    for _name, code, s, n, w, e in SPAIN_VERTICAL_AREAS:
        if s <= lat <= n and w <= lon <= e:
            return code
    raise ValueError(
        f"No PNOA vertical CRS known for lat={lat}, lon={lon} "
        "(Canary Islands use REGCAN95 and are not supported)"
    )


def utm_zone_for_lon(lon: float) -> int:
    return int((lon + 180.0) // 6.0) + 1


@dataclass(frozen=True)
class ResolvedSource:
    """Dataset + the CRS codes that apply to one AOI."""

    dataset: Dataset
    horizontal_crs: str
    compound_crs: str
    geoid_grid: str
    utm_zone: Optional[int] = None

    @property
    def key(self) -> str:
        return self.dataset.key


def resolve(dataset_key: str, lat: float, lon: float,
            utm_zone: Optional[int] = None,
            vertical_epsg: Optional[int] = None) -> ResolvedSource:
    ds = DATASETS[dataset_key]
    if ds.source == "lantmateriet":
        return ResolvedSource(ds, f"EPSG:{ds.horizontal_epsg}", ds.compound_crs, ds.geoid_grid)
    zone = utm_zone or utm_zone_for_lon(lon)
    if zone not in (28, 29, 30, 31):
        raise ValueError(f"UTM zone {zone} is outside PNOA zones 28-31")
    if zone == 28:
        raise ValueError("Canary Islands (REGCAN95, zone 28) are not supported")
    vert = vertical_epsg or pnoa_vertical_epsg(lat, lon)
    hor = 25800 + zone            # ETRS89 / UTM zone N -> EPSG:258zz
    return ResolvedSource(ds, f"EPSG:{hor}", f"EPSG:{hor}+{vert}", ds.geoid_grid, zone)


# --------------------------------------------------------------------------
# Region presets (ids follow the region registry in 01 doc 9.1)
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class RegionPreset:
    region_id: str
    center_lat: float
    center_lon: float
    radius_m: float
    dataset: str
    note: str
    # mean geoid undulation N over the 500 m circle, from the real PROJ grids
    # (S8 QA T-004 review 1, own GeoTIFF reader: 48.951 / 35.701 m)
    expected_geoid_mean_m: tuple = ()


REGIONS = {
    "es-sapobla": RegionPreset("es-sapobla", 39.770, 3.023, 500.0, "pnoa-cob3",
                               "Sa Pobla (Mallorca) town centre, T-004 card",
                               (48.94, 48.96)),
    "se-malmo": RegionPreset("se-malmo", 55.605, 13.000, 500.0, "lm-skog",
                             "Malmö centre, T-004 card", (35.69, 35.71)),
}

# contracts/regions.json 'gt_lidar' value -> Dataset.source (T-001 v1.1 is the source of
# truth for region ids; 'none' = no national LiDAR ground truth, e.g. kr-seoul, zz-misc)
GT_SOURCE_DEFAULT_DATASET = {"pnoa": "pnoa-cob3", "lantmateriet": "lm-skog"}
