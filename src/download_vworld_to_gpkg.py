from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import os
import re
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import geopandas as gpd
import pandas as pd
import psycopg2
from psycopg2 import sql
import requests
from pyproj import Transformer
from shapely.geometry import shape


LOGGER = logging.getLogger("vworld_downloader")
VWORLD_DATA_API_URL = "https://api.vworld.kr/req/data"
DEFAULT_QUERY_CRS = "EPSG:5179"
DEFAULT_OUTPUT_CRS = "EPSG:4326"
DEFAULT_MATCH_CRS = "EPSG:32652"
DEFAULT_TILE_SIZE_M = 1_350.0


@dataclass(frozen=True)
class LayerSpec:
    data_id: str
    layer_name: str


DEFAULT_LAYERS = (
    LayerSpec("LT_C_UP201", "disaster_risk_zone"),
)


def sanitize_layer_name(value: str) -> str:
    cleaned = re.sub(r"[^0-9A-Za-z_가-힣]+", "_", value).strip("_")
    return cleaned[:60] or "vworld_layer"


def parse_epsg(value: str) -> int:
    match = re.fullmatch(r"(?:EPSG:)?(\d+)", value.strip(), flags=re.IGNORECASE)
    if not match:
        raise argparse.ArgumentTypeError("CRS must look like EPSG:4326 or 4326")
    return int(match.group(1))


def make_tiles(bbox: tuple[float, float, float, float], tile_size: float) -> Iterator[tuple[float, float, float, float]]:
    minx, miny, maxx, maxy = bbox
    if not (maxx > minx and maxy > miny):
        raise ValueError(f"Invalid bbox: {bbox}")
    if tile_size <= 0:
        raise ValueError("tile_size must be positive")

    x_steps = math.ceil((maxx - minx) / tile_size)
    y_steps = math.ceil((maxy - miny) / tile_size)
    for ix in range(x_steps):
        xmin = minx + ix * tile_size
        xmax = min(maxx, xmin + tile_size)
        for iy in range(y_steps):
            ymin = miny + iy * tile_size
            ymax = min(maxy, ymin + tile_size)
            yield (xmin, ymin, xmax, ymax)


def extract_feature_collection(payload: dict[str, Any]) -> dict[str, Any]:
    response = payload.get("response") or {}
    status = response.get("status")
    if status == "ERROR":
        error = response.get("error") or {}
        raise RuntimeError(f"{error.get('code', 'ERROR')}: {error.get('text', '')}")
    if status == "NOT_FOUND":
        return {"type": "FeatureCollection", "features": []}

    collection = (response.get("result") or {}).get("featureCollection")
    if not collection:
        raise RuntimeError(f"Unexpected Vworld response shape: {json.dumps(payload, ensure_ascii=False)[:500]}")
    return collection


def transform_bbox(
    bbox: tuple[float, float, float, float],
    source_crs: str,
    target_crs: str,
) -> tuple[float, float, float, float]:
    transformer = Transformer.from_crs(source_crs, target_crs, always_xy=True)
    minx, miny, maxx, maxy = bbox
    points = [
        transformer.transform(minx, miny),
        transformer.transform(minx, maxy),
        transformer.transform(maxx, miny),
        transformer.transform(maxx, maxy),
    ]
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return min(xs), min(ys), max(xs), max(ys)


def split_table_name(value: str) -> tuple[str, str]:
    parts = value.split(".", 1)
    if len(parts) == 1:
        return "public", parts[0]
    return parts[0], parts[1]


def get_chung_bboxes(
    host: str,
    port: int,
    dbname: str,
    user: str,
    password: str,
    table_name: str,
    chungs: list[str],
    padding_m: float,
) -> dict[str, tuple[float, float, float, float]]:
    schema, table = split_table_name(table_name)
    query = sql.SQL(
        """
        with extent_by_chung as (
            select
                "CHUNG" as chung,
                ST_SRID(geom) as srid,
                ST_Extent(geom)::box2d as extent
            from {}.{}
            where geom is not null
              and "CHUNG" = any(%s)
            group by "CHUNG", ST_SRID(geom)
        )
        select
            chung,
            srid,
            ST_XMin(extent),
            ST_YMin(extent),
            ST_XMax(extent),
            ST_YMax(extent)
        from extent_by_chung
        order by chung;
        """
    ).format(sql.Identifier(schema), sql.Identifier(table))

    with psycopg2.connect(
        host=host,
        port=port,
        dbname=dbname,
        user=user,
        password=password,
        connect_timeout=10,
    ) as conn:
        conn.set_session(readonly=True, autocommit=True)
        with conn.cursor() as cur:
            cur.execute(query, (chungs,))
            rows = cur.fetchall()

    bboxes: dict[str, tuple[float, float, float, float]] = {}
    for chung, srid, minx, miny, maxx, maxy in rows:
        padded = (
            float(minx) - padding_m,
            float(miny) - padding_m,
            float(maxx) + padding_m,
            float(maxy) + padding_m,
        )
        bboxes[str(chung)] = transform_bbox(padded, f"EPSG:{int(srid)}", DEFAULT_OUTPUT_CRS)
    return bboxes


def get_unique_chungs(
    host: str,
    port: int,
    dbname: str,
    user: str,
    password: str,
    table_name: str,
) -> list[str]:
    schema, table = split_table_name(table_name)
    query = sql.SQL(
        """
        select distinct "CHUNG"
        from {}.{}
        where "CHUNG" is not null
          and geom is not null
        order by "CHUNG";
        """
    ).format(sql.Identifier(schema), sql.Identifier(table))

    with psycopg2.connect(
        host=host,
        port=port,
        dbname=dbname,
        user=user,
        password=password,
        connect_timeout=10,
    ) as conn:
        conn.set_session(readonly=True, autocommit=True)
        with conn.cursor() as cur:
            cur.execute(query)
            return [str(row[0]) for row in cur.fetchall()]


def read_moct_links(
    host: str,
    port: int,
    dbname: str,
    user: str,
    password: str,
    table_name: str,
    chungs: list[str],
    target_epsg: int,
    columns: list[str],
    exclude_chungs: list[str] | None,
) -> gpd.GeoDataFrame:
    schema, table = split_table_name(table_name)
    selected_columns = sql.SQL(", ").join(sql.Identifier(column) for column in columns)
    where_parts = [sql.SQL("geom is not null"), sql.SQL('"CHUNG" = any(%s)')]
    if exclude_chungs:
        where_parts.append(sql.SQL('not ("CHUNG" = any(%s))'))

    query = sql.SQL(
        """
        select
            {columns},
            ST_Transform(geom, %s) as geom
        from {schema}.{table}
        where {where_clause}
        """
    ).format(
        columns=selected_columns,
        schema=sql.Identifier(schema),
        table=sql.Identifier(table),
        where_clause=sql.SQL(" and ").join(where_parts),
    )

    with psycopg2.connect(
        host=host,
        port=port,
        dbname=dbname,
        user=user,
        password=password,
        connect_timeout=10,
    ) as conn:
        conn.set_session(readonly=True, autocommit=True)
        params: tuple[object, ...] = (target_epsg, chungs)
        if exclude_chungs:
            params = (target_epsg, chungs, exclude_chungs)
        links = gpd.read_postgis(query.as_string(conn), conn, params=params, geom_col="geom")
    if not links.empty:
        links = links.set_crs(epsg=target_epsg, allow_override=True)
    return links


def nearest_link_by_chung(
    vworld_gdf: gpd.GeoDataFrame,
    links_gdf: gpd.GeoDataFrame,
    match_epsg: int,
    max_distance_m: float | None,
    strict_same_chung: bool,
) -> gpd.GeoDataFrame:
    if vworld_gdf.empty or links_gdf.empty:
        return vworld_gdf
    if "CHUNG" not in vworld_gdf.columns:
        raise ValueError("nearest link matching requires a CHUNG column on Vworld features")

    hazard = vworld_gdf.copy().to_crs(epsg=match_epsg)
    hazard["_vworld_row_id"] = range(len(hazard))
    hazard["_hazard_geometry"] = hazard.geometry.copy()
    hazard.geometry = hazard.geometry.representative_point()

    links = links_gdf.to_crs(epsg=match_epsg)
    joined_parts: list[gpd.GeoDataFrame] = []
    for chung, hazard_part in hazard.groupby("CHUNG", sort=False):
        link_part = links.loc[links["CHUNG"] == chung] if strict_same_chung else links
        if link_part.empty:
            missing = hazard_part.copy()
            missing["nearest_link_distance_m"] = None
            joined_parts.append(missing)
            continue

        joined = gpd.sjoin_nearest(
            hazard_part,
            link_part,
            how="left",
            distance_col="nearest_link_distance_m",
            max_distance=max_distance_m,
            rsuffix="link",
        )
        joined = (
            joined.sort_values(["_vworld_row_id", "nearest_link_distance_m", "LINK_ID"])
            .drop_duplicates("_vworld_row_id", keep="first")
        )
        joined_parts.append(joined)

    joined_all = gpd.GeoDataFrame(
        pd.concat(joined_parts, ignore_index=True),
        geometry="geometry",
        crs=f"EPSG:{match_epsg}",
    )
    joined_all["geometry"] = joined_all["_hazard_geometry"]
    joined_all = joined_all.set_geometry("geometry", crs=f"EPSG:{match_epsg}")
    if "CHUNG_left" in joined_all.columns and "CHUNG" not in joined_all.columns:
        joined_all = joined_all.rename(columns={"CHUNG_left": "CHUNG"})
    if "CHUNG" not in joined_all.columns:
        joined_all["CHUNG"] = None
    if "LINK_ID" not in joined_all.columns:
        joined_all["LINK_ID"] = None
    joined_all = joined_all.drop(
        columns=["_hazard_geometry", "_vworld_row_id", "index_link", "CHUNG_link"],
        errors="ignore",
    )
    return joined_all.to_crs(DEFAULT_OUTPUT_CRS)


def intersect_links_by_chung(
    vworld_gdf: gpd.GeoDataFrame,
    links_gdf: gpd.GeoDataFrame,
    match_epsg: int,
    strict_same_chung: bool,
) -> gpd.GeoDataFrame:
    if vworld_gdf.empty or links_gdf.empty:
        return vworld_gdf.iloc[0:0].copy()
    if "CHUNG" not in vworld_gdf.columns:
        raise ValueError("intersect link matching requires a CHUNG column on Vworld features")

    hazard = vworld_gdf.copy().to_crs(epsg=match_epsg)
    hazard["_vworld_row_id"] = range(len(hazard))
    hazard["_hazard_geometry"] = hazard.geometry.copy()
    links = links_gdf.to_crs(epsg=match_epsg)

    joined_parts: list[gpd.GeoDataFrame] = []
    for chung, hazard_part in hazard.groupby("CHUNG", sort=False):
        link_part = links.loc[links["CHUNG"] == chung] if strict_same_chung else links
        if link_part.empty:
            continue

        joined = gpd.sjoin(
            hazard_part,
            link_part,
            how="inner",
            predicate="intersects",
            rsuffix="link",
        )
        if not joined.empty:
            joined_parts.append(joined)

    if not joined_parts:
        return hazard.iloc[0:0].drop(columns=["_hazard_geometry", "_vworld_row_id"], errors="ignore").to_crs(
            DEFAULT_OUTPUT_CRS
        )

    joined_all = gpd.GeoDataFrame(
        pd.concat(joined_parts, ignore_index=True),
        geometry="geometry",
        crs=f"EPSG:{match_epsg}",
    )
    joined_all["geometry"] = joined_all["_hazard_geometry"]
    joined_all = joined_all.set_geometry("geometry", crs=f"EPSG:{match_epsg}")
    if "CHUNG_left" in joined_all.columns:
        joined_all = joined_all.drop(columns=["CHUNG"], errors="ignore").rename(columns={"CHUNG_left": "CHUNG"})
    if "CHUNG" not in joined_all.columns:
        joined_all["CHUNG"] = None
    if "LINK_ID" not in joined_all.columns:
        joined_all["LINK_ID"] = None
    joined_all = joined_all.drop(
        columns=["_hazard_geometry", "_vworld_row_id", "index_link", "CHUNG_link", "nearest_link_distance_m"],
        errors="ignore",
    )
    return joined_all.to_crs(DEFAULT_OUTPUT_CRS)


def assert_required_result_columns(gdf: gpd.GeoDataFrame) -> None:
    missing = {"CHUNG", "LINK_ID"} - set(gdf.columns)
    if missing:
        raise ValueError(f"Final Vworld result is missing required columns: {', '.join(sorted(missing))}")


def feature_key(feature: dict[str, Any]) -> str:
    fid = feature.get("id")
    if fid:
        return str(fid)
    payload = json.dumps(feature, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


def request_tile(
    session: requests.Session,
    api_key: str,
    data_id: str,
    tile: tuple[float, float, float, float],
    crs: str,
    page: int,
    size: int,
    timeout: float,
    domain: str | None,
    attr_filter: str | None,
    buffer_m: float,
    columns: str | None,
) -> dict[str, Any]:
    minx, miny, maxx, maxy = tile
    params: dict[str, Any] = {
        "service": "data",
        "version": "2.0",
        "request": "GetFeature",
        "format": "json",
        "errorFormat": "json",
        "key": api_key,
        "data": data_id,
        "geomFilter": f"BOX({minx:.3f},{miny:.3f},{maxx:.3f},{maxy:.3f})",
        "crs": crs,
        "geometry": "true",
        "attribute": "true",
        "size": size,
        "page": page,
    }
    if domain:
        params["domain"] = domain
    if attr_filter:
        params["attrFilter"] = attr_filter
    if buffer_m:
        params["buffer"] = buffer_m
    if columns:
        params["columns"] = columns

    response = session.get(VWORLD_DATA_API_URL, params=params, timeout=timeout)
    response.raise_for_status()
    return response.json()


def fetch_layer(
    api_key: str,
    layer: LayerSpec,
    bbox_wgs84: tuple[float, float, float, float],
    query_crs: str,
    page_size: int,
    tile_size_m: float,
    sleep_seconds: float,
    timeout: float,
    domain: str | None,
    attr_filter: str | None,
    buffer_m: float,
    columns: str | None,
    max_tiles: int | None,
) -> gpd.GeoDataFrame:
    query_bbox = transform_bbox(bbox_wgs84, DEFAULT_OUTPUT_CRS, query_crs)
    tiles = list(make_tiles(query_bbox, tile_size_m))
    if max_tiles is not None:
        tiles = tiles[:max_tiles]

    seen: set[str] = set()
    records: list[dict[str, Any]] = []
    geometries = []

    with requests.Session() as session:
        for tile_idx, tile in enumerate(tiles, start=1):
            page = 1
            while True:
                payload = request_tile(
                    session=session,
                    api_key=api_key,
                    data_id=layer.data_id,
                    tile=tile,
                    crs=query_crs,
                    page=page,
                    size=page_size,
                    timeout=timeout,
                    domain=domain,
                    attr_filter=attr_filter,
                    buffer_m=buffer_m,
                    columns=columns,
                )
                collection = extract_feature_collection(payload)
                features = collection.get("features") or []
                for feature in features:
                    key = feature_key(feature)
                    if key in seen:
                        continue
                    seen.add(key)
                    properties = dict(feature.get("properties") or {})
                    properties["vworld_data_id"] = layer.data_id
                    properties["vworld_feature_id"] = feature.get("id")
                    records.append(properties)
                    geometries.append(shape(feature["geometry"]))

                response = payload.get("response") or {}
                page_info = response.get("page") or {}
                current_page = int(page_info.get("current") or page)
                total_pages = int(page_info.get("total") or current_page)
                LOGGER.info(
                    "%s tile %s/%s page %s/%s: +%s features",
                    layer.data_id,
                    tile_idx,
                    len(tiles),
                    current_page,
                    total_pages,
                    len(features),
                )
                if current_page >= total_pages or not features:
                    break
                page += 1
                if sleep_seconds:
                    time.sleep(sleep_seconds)
            if sleep_seconds:
                time.sleep(sleep_seconds)

    gdf = gpd.GeoDataFrame(records, geometry=geometries, crs=query_crs)
    if gdf.empty:
        return gpd.GeoDataFrame(records, geometry=[], crs=DEFAULT_OUTPUT_CRS)

    gdf = gdf.to_crs(DEFAULT_OUTPUT_CRS)
    representative_points = gdf.geometry.representative_point()
    gdf["lon"] = representative_points.x
    gdf["lat"] = representative_points.y
    return gdf


def parse_bbox(value: str) -> tuple[float, float, float, float]:
    parts = [float(part.strip()) for part in value.split(",")]
    if len(parts) != 4:
        raise argparse.ArgumentTypeError("bbox must be 'min_lon,min_lat,max_lon,max_lat'")
    minx, miny, maxx, maxy = parts
    if not (-180 <= minx <= 180 and -180 <= maxx <= 180 and -90 <= miny <= 90 and -90 <= maxy <= 90):
        raise argparse.ArgumentTypeError("bbox must be WGS84 lon/lat values")
    if not (maxx > minx and maxy > miny):
        raise argparse.ArgumentTypeError("bbox max values must be greater than min values")
    return minx, miny, maxx, maxy


def parse_layer(value: str) -> LayerSpec:
    if ":" in value:
        data_id, layer_name = value.split(":", 1)
    else:
        data_id = value
        layer_name = value
    return LayerSpec(data_id.strip(), sanitize_layer_name(layer_name.strip()))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Download Vworld 2D Data API features into a WGS84 GeoPackage.",
    )
    parser.add_argument("--api-key", default=os.getenv("VWORLD_API_KEY"), help="Vworld API key. Defaults to VWORLD_API_KEY.")
    parser.add_argument(
        "--layer",
        action="append",
        type=parse_layer,
        help="Vworld data id, optionally 'DATA_ID:gpkg_layer_name'. Repeatable. Default: LT_C_UP201:disaster_risk_zone.",
    )
    parser.add_argument("--bbox", type=parse_bbox, help="WGS84 bbox: min_lon,min_lat,max_lon,max_lat.")
    parser.add_argument("--chung", action="append", help="MOCTLINKALL CHUNG value. Repeatable. Uses DB extent as bbox.")
    parser.add_argument("--all-chungs", action="store_true", help="Use every non-null distinct MOCTLINKALL CHUNG value.")
    parser.add_argument("--output", type=Path, required=True, help="Output .gpkg path.")
    parser.add_argument("--query-crs", default=DEFAULT_QUERY_CRS, help="Metric CRS for API geomFilter. Default: EPSG:5179.")
    parser.add_argument("--tile-size-m", type=float, default=DEFAULT_TILE_SIZE_M, help="Tile size in meters. Default keeps cells under 2 km2.")
    parser.add_argument("--page-size", type=int, default=1000, help="Vworld page size. Max 1000.")
    parser.add_argument("--sleep", type=float, default=0.05, help="Seconds to wait between API requests.")
    parser.add_argument("--timeout", type=float, default=30.0, help="HTTP timeout seconds.")
    parser.add_argument("--domain", help="Vworld key domain, if your key requires it.")
    parser.add_argument("--attr-filter", help="Vworld attrFilter, e.g. 'uname:like:침수위험지구'.")
    parser.add_argument("--buffer-m", type=float, default=0.0, help="Buffer meters applied to each geomFilter.")
    parser.add_argument("--columns", help="Comma-separated Vworld columns to request.")
    parser.add_argument("--match-nearest-link", action="store_true", help="Attach nearest MOCTLINKALL LINK_ID per CHUNG.")
    parser.add_argument("--match-intersect-link", action="store_true", help="Attach intersecting MOCTLINKALL LINK_ID per CHUNG.")
    parser.add_argument(
        "--exclude-link-chung",
        action="append",
        default=[],
        help="Exclude MOCTLINKALL rows with this CHUNG from nearest-link candidates. Repeatable.",
    )
    parser.add_argument(
        "--allow-cross-chung-link",
        action="store_true",
        help="Allow nearest-link matching against other CHUNG candidates when link rows are excluded.",
    )
    parser.add_argument("--match-crs", type=parse_epsg, default=parse_epsg(DEFAULT_MATCH_CRS), help="CRS for nearest distance. Default: EPSG:32652.")
    parser.add_argument("--max-link-distance-m", type=float, help="Optional nearest link distance cutoff in meters.")
    parser.add_argument("--max-tiles", type=int, help="Debug limit for number of tiles.")
    parser.add_argument("--overwrite", action="store_true", help="Delete existing output before writing.")
    parser.add_argument("--log-level", default="INFO", choices=("DEBUG", "INFO", "WARNING", "ERROR"))
    parser.add_argument("--moct-host", default=os.getenv("MOCT_DB_HOST", "112.216.244.61"))
    parser.add_argument("--moct-port", type=int, default=int(os.getenv("MOCT_DB_PORT", "15432")))
    parser.add_argument("--moct-db", default=os.getenv("MOCT_DB_NAME", "tams"))
    parser.add_argument("--moct-user", default=os.getenv("MOCT_DB_USER", "tams"))
    parser.add_argument("--moct-password", default=os.getenv("MOCT_DB_PASSWORD"))
    parser.add_argument("--moct-table", default=os.getenv("MOCT_LINK_TABLE", "public.MOCTLINKALL"))
    parser.add_argument("--bbox-padding-m", type=float, default=200.0, help="Padding around MOCTLINKALL CHUNG extent.")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(level=args.log_level, format="%(asctime)s %(levelname)s %(message)s")

    if not args.api_key:
        parser.error("--api-key or VWORLD_API_KEY is required")
    if args.all_chungs and args.chung:
        parser.error("Use either --all-chungs or repeated --chung values, not both")
    if not args.bbox and not args.chung and not args.all_chungs:
        parser.error("Either --bbox, --chung, or --all-chungs is required")
    if (args.chung or args.all_chungs) and not args.moct_password:
        parser.error("--moct-password or MOCT_DB_PASSWORD is required when CHUNG-based mode is used")
    if args.match_nearest_link and not (args.chung or args.all_chungs):
        parser.error("--match-nearest-link requires --chung or --all-chungs")
    if args.match_intersect_link and not (args.chung or args.all_chungs):
        parser.error("--match-intersect-link requires --chung or --all-chungs")
    if args.match_nearest_link and args.match_intersect_link:
        parser.error("Use either --match-nearest-link or --match-intersect-link, not both")
    if not (1 <= args.page_size <= 1000):
        parser.error("--page-size must be between 1 and 1000")

    layers = args.layer or list(DEFAULT_LAYERS)
    requested_chungs = args.chung
    if args.all_chungs:
        requested_chungs = get_unique_chungs(
            host=args.moct_host,
            port=args.moct_port,
            dbname=args.moct_db,
            user=args.moct_user,
            password=args.moct_password,
            table_name=args.moct_table,
        )
        if not requested_chungs:
            parser.error("No non-null CHUNG values found in MOCTLINKALL")
        LOGGER.info("Loaded %s unique CHUNG values from %s", len(requested_chungs), args.moct_table)

    if requested_chungs:
        chung_bboxes = get_chung_bboxes(
            host=args.moct_host,
            port=args.moct_port,
            dbname=args.moct_db,
            user=args.moct_user,
            password=args.moct_password,
            table_name=args.moct_table,
            chungs=requested_chungs,
            padding_m=args.bbox_padding_m,
        )
        missing = sorted(set(requested_chungs) - set(chung_bboxes))
        if missing:
            parser.error(f"No MOCTLINKALL bbox found for CHUNG: {', '.join(missing)}")
        bbox_jobs = [(chung, bbox) for chung, bbox in chung_bboxes.items()]
    else:
        bbox_jobs = [(None, args.bbox)]

    moct_links: gpd.GeoDataFrame | None = None
    if args.match_nearest_link or args.match_intersect_link:
        moct_links = read_moct_links(
            host=args.moct_host,
            port=args.moct_port,
            dbname=args.moct_db,
            user=args.moct_user,
            password=args.moct_password,
            table_name=args.moct_table,
            chungs=requested_chungs,
            target_epsg=args.match_crs,
            columns=["LINK_ID", "CHUNG", "SIDO_NM", "SGG_NM"],
            exclude_chungs=args.exclude_link_chung,
        )
        if moct_links.empty:
            parser.error("No MOCTLINKALL rows found for requested CHUNG values")

    output: Path = args.output
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists() and args.overwrite:
        output.unlink()

    for layer in layers:
        safe_layer_name = sanitize_layer_name(layer.layer_name)
        layer_parts: list[gpd.GeoDataFrame] = []
        for chung, bbox in bbox_jobs:
            LOGGER.info("Fetching %s into layer %s for bbox %s", layer.data_id, safe_layer_name, bbox)
            gdf = fetch_layer(
                api_key=args.api_key,
                layer=LayerSpec(layer.data_id, safe_layer_name),
                bbox_wgs84=bbox,
                query_crs=args.query_crs,
                page_size=args.page_size,
                tile_size_m=args.tile_size_m,
                sleep_seconds=args.sleep,
                timeout=args.timeout,
                domain=args.domain,
                attr_filter=args.attr_filter,
                buffer_m=args.buffer_m,
                columns=args.columns,
                max_tiles=args.max_tiles,
            )
            if gdf.empty:
                LOGGER.warning("%s returned no features for bbox %s", layer.data_id, bbox)
                continue
            if chung is not None:
                gdf["CHUNG"] = chung
            layer_parts.append(gdf)

        if not layer_parts:
            LOGGER.warning("%s produced no features for requested area", layer.data_id)
            continue

        layer_gdf = gpd.GeoDataFrame(pd.concat(layer_parts, ignore_index=True), crs=layer_parts[0].crs)
        if args.match_nearest_link:
            layer_gdf = nearest_link_by_chung(
                vworld_gdf=layer_gdf,
                links_gdf=moct_links,
                match_epsg=args.match_crs,
                max_distance_m=args.max_link_distance_m,
                strict_same_chung=not args.allow_cross_chung_link,
            )
            assert_required_result_columns(layer_gdf)
        if args.match_intersect_link:
            layer_gdf = intersect_links_by_chung(
                vworld_gdf=layer_gdf,
                links_gdf=moct_links,
                match_epsg=args.match_crs,
                strict_same_chung=not args.allow_cross_chung_link,
            )
            assert_required_result_columns(layer_gdf)
        layer_gdf.to_file(output, layer=safe_layer_name, driver="GPKG", engine="pyogrio")
        LOGGER.info("Wrote %s features to %s:%s", len(layer_gdf), output, safe_layer_name)

    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
