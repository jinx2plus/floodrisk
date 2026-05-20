# Dataset Metadata

## Input

`data/input/vworld_flood_risk_raw_all_chung.gpkg`

- Source: Vworld 2D Data API
- API data id: `LT_C_UP201`
- Attribute filter: `uname:like:침수위험지구`
- Collection extent: non-null unique `MOCTLINKALL.CHUNG` extents
- CRS: `EPSG:4326`
- Rows: `750`

## Final Output

`data/output/FLOODRISK.gpkg`

- Layer: `FLOODRISK`
- CRS: `EPSG:4326`
- Rows: `857`
- Required columns: `CHUNG`, `LINK_ID`
- Matching rule: Vworld polygon intersects MOCTLINKALL line
- Excluded link candidates: `MOCTLINKALL.CHUNG == 'IKSAN2'`

## External Data Dependency

The final output depends on a private PostGIS table:

- Database: `tams`
- Schema/table: `public.MOCTLINKALL`
- Geometry CRS: `EPSG:32652`
- Required columns: `LINK_ID`, `CHUNG`, `SIDO_NM`, `SGG_NM`, `geom`

Credentials are intentionally not stored in this repository.
