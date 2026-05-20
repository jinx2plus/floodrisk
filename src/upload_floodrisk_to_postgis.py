from __future__ import annotations

import argparse
import os
from pathlib import Path

import geopandas as gpd
import shapely
from geoalchemy2 import Geometry
from shapely.ops import transform
from sqlalchemy import create_engine, text


def to_2d(geom):
    if geom is None or geom.is_empty:
        return geom
    if hasattr(shapely, "force_2d"):
        return shapely.force_2d(geom)
    return transform(lambda x, y, z=None: (x, y), geom)


def uppercase_columns(gdf: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    geom_col = gdf.geometry.name
    renamed = gdf.rename(columns={col: col.upper() for col in gdf.columns if col != geom_col})
    renamed["GEOM"] = renamed.geometry.apply(to_2d)
    return renamed.drop(columns=[geom_col]).set_geometry("GEOM")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Upload FLOODRISK GPKG to PostGIS.")
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--layer", default="FLOODRISK")
    parser.add_argument("--table", default="FLOODRISK")
    parser.add_argument("--schema", default=os.getenv("TARGET_DB_SCHEMA", "public"))
    parser.add_argument("--host", default=os.getenv("TARGET_DB_HOST", "192.168.4.21"))
    parser.add_argument("--port", default=os.getenv("TARGET_DB_PORT", "5432"))
    parser.add_argument("--dbname", default=os.getenv("TARGET_DB_NAME", "tams"))
    parser.add_argument("--user", default=os.getenv("TARGET_DB_USER", "postgres"))
    parser.add_argument("--password", default=os.getenv("TARGET_DB_PASSWORD"))
    parser.add_argument("--if-exists", default="replace", choices=("fail", "replace", "append"))
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if not args.password:
        raise SystemExit("TARGET_DB_PASSWORD or --password is required")

    gdf = gpd.read_file(args.input, layer=args.layer)
    gdf = gdf.to_crs(4326) if gdf.crs else gdf.set_crs(4326)
    gdf = uppercase_columns(gdf)
    gdf = gdf.loc[:, ~gdf.columns.duplicated(keep="last")]

    missing = {"CHUNG", "LINK_ID", "GEOM"} - set(gdf.columns)
    if missing:
        raise ValueError(f"Missing required columns: {sorted(missing)}")

    geom_type = gdf.geom_type.mode().iloc[0].upper()
    url = f"postgresql+psycopg2://{args.user}:{args.password}@{args.host}:{args.port}/{args.dbname}"
    engine = create_engine(url)
    try:
        gdf.to_postgis(
            name=args.table,
            con=engine,
            schema=args.schema,
            if_exists=args.if_exists,
            index=False,
            dtype={"GEOM": Geometry(geometry_type=geom_type, srid=4326, dimension=2)},
        )
        with engine.begin() as conn:
            count = conn.execute(text(f'select count(*) from "{args.schema}"."{args.table}"')).scalar_one()
        print(f'Uploaded {count} rows to {args.schema}."{args.table}"')
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
