import unittest

import geopandas as gpd
from shapely.geometry import LineString, Polygon

from src.download_vworld_to_gpkg import (
    assert_required_result_columns,
    extract_feature_collection,
    intersect_links_by_chung,
    make_tiles,
    nearest_link_by_chung,
    parse_epsg,
    sanitize_layer_name,
)


class VworldDownloaderTests(unittest.TestCase):
    def test_make_tiles_covers_bbox_with_meter_sized_cells(self) -> None:
        tiles = list(make_tiles((0.0, 0.0, 2500.0, 1200.0), 1000.0))

        self.assertEqual(len(tiles), 6)
        self.assertEqual(tiles[0], (0.0, 0.0, 1000.0, 1000.0))
        self.assertEqual(tiles[-1], (2000.0, 1000.0, 2500.0, 1200.0))
        self.assertTrue(all(xmax > xmin and ymax > ymin for xmin, ymin, xmax, ymax in tiles))

    def test_extract_feature_collection_reads_vworld_json_shape(self) -> None:
        payload = {
            "response": {
                "status": "OK",
                "result": {
                    "featureCollection": {
                        "type": "FeatureCollection",
                        "features": [
                            {
                                "type": "Feature",
                                "id": "LT_C_UP201.1",
                                "geometry": {"type": "Point", "coordinates": [127.0, 37.5]},
                                "properties": {"uname": "자연재해위험지구"},
                            }
                        ],
                    }
                },
            }
        }

        collection = extract_feature_collection(payload)

        self.assertEqual(collection["type"], "FeatureCollection")
        self.assertEqual(collection["features"][0]["id"], "LT_C_UP201.1")

    def test_sanitize_layer_name_is_gpkg_safe(self) -> None:
        self.assertEqual(sanitize_layer_name("LT_C_UP201:재해위험지구"), "LT_C_UP201_재해위험지구")

    def test_parse_epsg_accepts_prefixed_and_numeric_values(self) -> None:
        self.assertEqual(parse_epsg("EPSG:4326"), 4326)
        self.assertEqual(parse_epsg("32652"), 32652)

    def test_nearest_link_by_chung_preserves_polygon_geometry_and_link_id(self) -> None:
        hazards = gpd.GeoDataFrame(
            [{"CHUNG": "A", "uname": "침수위험지구"}],
            geometry=[Polygon([(300000, 4100000), (300020, 4100000), (300020, 4100020), (300000, 4100020)])],
            crs="EPSG:32652",
        )
        links = gpd.GeoDataFrame(
            [{"CHUNG": "A", "LINK_ID": "L1"}],
            geometry=[LineString([(300030, 4100010), (300100, 4100010)])],
            crs="EPSG:32652",
        )

        matched = nearest_link_by_chung(hazards, links, 32652, None, True)

        self.assertEqual(matched.loc[0, "LINK_ID"], "L1")
        self.assertEqual(matched.loc[0, "CHUNG"], "A")
        self.assertEqual(matched.geom_type.iloc[0], "Polygon")
        self.assertIn("nearest_link_distance_m", matched.columns)

    def test_nearest_link_by_chung_keeps_one_link_when_tied(self) -> None:
        hazards = gpd.GeoDataFrame(
            [{"CHUNG": "A", "uname": "침수위험지구"}],
            geometry=[Polygon([(0, 0), (2, 0), (2, 2), (0, 2)])],
            crs="EPSG:32652",
        )
        links = gpd.GeoDataFrame(
            [{"CHUNG": "A", "LINK_ID": "L1"}, {"CHUNG": "A", "LINK_ID": "L2"}],
            geometry=[LineString([(3, 1), (4, 1)]), LineString([(-2, 1), (-1, 1)])],
            crs="EPSG:32652",
        )

        matched = nearest_link_by_chung(hazards, links, 32652, None, True)

        self.assertEqual(len(matched), 1)
        self.assertIn(matched.loc[0, "LINK_ID"], {"L1", "L2"})

    def test_nearest_link_by_chung_can_match_cross_chung_when_allowed(self) -> None:
        hazards = gpd.GeoDataFrame(
            [{"CHUNG": "IKSAN2", "uname": "침수위험지구"}],
            geometry=[Polygon([(0, 0), (2, 0), (2, 2), (0, 2)])],
            crs="EPSG:32652",
        )
        links = gpd.GeoDataFrame(
            [{"CHUNG": "IKSAN", "LINK_ID": "L1"}],
            geometry=[LineString([(3, 1), (4, 1)])],
            crs="EPSG:32652",
        )

        matched = nearest_link_by_chung(hazards, links, 32652, None, False)

        self.assertEqual(matched.loc[0, "CHUNG"], "IKSAN2")
        self.assertEqual(matched.loc[0, "LINK_ID"], "L1")

    def test_intersect_links_by_chung_drops_non_intersecting_features(self) -> None:
        hazards = gpd.GeoDataFrame(
            [
                {"CHUNG": "A", "uname": "침수위험지구"},
                {"CHUNG": "A", "uname": "침수위험지구"},
            ],
            geometry=[
                Polygon([(0, 0), (2, 0), (2, 2), (0, 2)]),
                Polygon([(10, 10), (12, 10), (12, 12), (10, 12)]),
            ],
            crs="EPSG:32652",
        )
        links = gpd.GeoDataFrame(
            [{"CHUNG": "A", "LINK_ID": "L1"}],
            geometry=[LineString([(1, -1), (1, 3)])],
            crs="EPSG:32652",
        )

        matched = intersect_links_by_chung(hazards, links, 32652, True)

        self.assertEqual(len(matched), 1)
        self.assertEqual(matched.loc[0, "LINK_ID"], "L1")
        self.assertEqual(matched.loc[0, "CHUNG"], "A")
        self.assertNotIn("nearest_link_distance_m", matched.columns)

    def test_required_result_columns_requires_chung_and_link_id(self) -> None:
        gdf = gpd.GeoDataFrame(
            [{"CHUNG": "A", "LINK_ID": "L1"}],
            geometry=[Polygon([(0, 0), (1, 0), (1, 1), (0, 1)])],
            crs="EPSG:4326",
        )

        assert_required_result_columns(gdf)


if __name__ == "__main__":
    unittest.main()
