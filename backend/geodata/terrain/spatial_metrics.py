"""Pure spatial-geometry metrics, proximity queries, and confidence scoring helpers."""
import logging
import math
from typing import Dict, Iterable, Optional

import geopandas as gpd
import numpy as np
from shapely.geometry import LineString, Point
from shapely.ops import unary_union

from geodata.terrain_config_service import terrain_config_service

logger = logging.getLogger(__name__)


def get_spatial_category_code_sets() -> Dict[str, set]:
    """Read configured CLC spatial extent category code sets."""
    influence = terrain_config_service.get_influence_percentages()
    spatial_categories = influence.get('spatial_extent_categories', {})
    return {
        'agriculture': set(spatial_categories.get('agriculture', {}).get('codes', ['211', '212', '213', '231'])),
        'complex_agriculture': set(spatial_categories.get('complex_agriculture', {}).get('codes', ['241', '242', '243', '244'])),
        'forest': set(spatial_categories.get('forest', {}).get('codes', ['311', '312', '313', '321', '322', '323', '324'])),
        'urban': set(spatial_categories.get('urban', {}).get('codes', ['111', '112', '121', '122', '123', '124', '131', '132', '133', '142'])),
        'coastal': set(spatial_categories.get('coastal', {}).get('codes', ['521', '522', '523', '423', '331'])),
    }


def aggregate_code_areas_to_percentages(code_areas: Dict[str, float]) -> Dict[str, float]:
    """Convert `{clc_code: area}` into `{category_name: percentage}`."""
    if not code_areas:
        return {}
    total_area = sum(code_areas.values())
    if total_area <= 0:
        return {}

    category_sets = get_spatial_category_code_sets()
    extent_percentages = {}
    for category_name, code_set in category_sets.items():
        cat_area = sum(area for code, area in code_areas.items() if code in code_set)
        extent_percentages[category_name] = (cat_area / total_area) * 100.0
    return extent_percentages


def compute_spatial_extent_from_gdf(
    longitude: float,
    latitude: float,
    gdf: gpd.GeoDataFrame,
    radius_km: float = 2.0,
) -> Dict[str, float]:
    """Fallback GeoPandas computation of spatial extent percentages when SQL pushdown isn't used."""
    if gdf is None or len(gdf) == 0:
        return {}

    point = Point(longitude, latitude)
    radius_deg_lat = radius_km / 111.0
    search_area = point.buffer(radius_deg_lat)
    intersects = gdf[gdf.geometry.intersects(search_area)]

    if len(intersects) == 0:
        return {}

    clipped = intersects.copy()
    clipped['geometry'] = clipped.geometry.intersection(search_area)
    if clipped.crs is None:
        clipped = clipped.set_crs(epsg=4326)
    clipped['geometry'] = clipped['geometry'].to_crs('EPSG:32631')
    clipped['area_km2'] = clipped.geometry.area / 1_000_000.0
    total_area = clipped['area_km2'].sum()
    if total_area <= 0:
        return {}

    code_areas = clipped.groupby('Code_18')['area_km2'].sum().to_dict()
    return aggregate_code_areas_to_percentages({str(k): float(v) for k, v in code_areas.items()})


def is_near_codes(
    longitude: float,
    latitude: float,
    gdf: gpd.GeoDataFrame,
    codes: Iterable[str],
    threshold_km: float,
    check_exact_distance: bool = True,
) -> bool:
    """Unified spatial-index-accelerated proximity check for any set of CLC codes."""
    if gdf is None or len(gdf) == 0:
        return False

    matching = gdf[gdf['Code_18'].isin(codes)]
    if len(matching) == 0:
        return False

    point = Point(longitude, latitude)
    lat_rad = math.radians(latitude)
    km_per_deg_lat = 111.0
    km_per_deg_lon = max(111.0 * math.cos(lat_rad), 1e-6)
    threshold_deg_lat = threshold_km / km_per_deg_lat
    threshold_deg_lon = threshold_km / km_per_deg_lon

    search_bounds = (
        longitude - threshold_deg_lon,
        latitude - threshold_deg_lat,
        longitude + threshold_deg_lon,
        latitude + threshold_deg_lat,
    )
    possible_matches_index = list(matching.sindex.intersection(search_bounds))
    if not possible_matches_index:
        return False

    possible_matches = matching.iloc[possible_matches_index]
    search_area = point.buffer(threshold_deg_lat)
    if len(possible_matches[possible_matches.geometry.intersects(search_area)]) > 0:
        return True

    if check_exact_distance:
        for _, feature in possible_matches.iterrows():
            try:
                if point.distance(feature.geometry) * 111.0 <= threshold_km:
                    return True
            except Exception:
                continue
    return False


def calculate_distance_to_codes(
    longitude: float,
    latitude: float,
    gdf: gpd.GeoDataFrame,
    codes: Iterable[str],
) -> float:
    """Return approximate distance in km to nearest polygon matching `codes`."""
    if gdf is None or len(gdf) == 0 or not codes:
        return float('inf')

    matching = gdf[gdf['Code_18'].isin(codes)]
    if len(matching) == 0:
        return float('inf')

    point = Point(longitude, latitude)
    min_distance_deg = matching.geometry.distance(point).min()
    return float(min_distance_deg) * 111.0


def optimized_spatial_query(point: Point, gdf: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Indexed point-in-polygon query with safe fallback."""
    try:
        possible_matches_index = list(gdf.sindex.intersection(point.bounds))
        if not possible_matches_index:
            return gpd.GeoDataFrame()
        possible_matches = gdf.iloc[possible_matches_index]
        return possible_matches[possible_matches.geometry.intersects(point)]
    except Exception as e:
        logger.debug("Error in optimized spatial query: %s", e)
        return gdf[gdf.geometry.intersects(point)]


def calculate_data_consistency(multi_scale_data: Dict[float, dict]) -> float:
    """Calculate data consistency across different radii."""
    if len(multi_scale_data) < 2:
        return 0.5

    scales = sorted(multi_scale_data.keys())
    consistency_scores = []
    categories = ['agriculture', 'complex_agriculture', 'forest', 'urban', 'coastal']

    for i in range(len(scales) - 1):
        s1 = multi_scale_data[scales[i]]
        s2 = multi_scale_data[scales[i + 1]]
        values1 = [s1.get(cat, 0) for cat in categories]
        values2 = [s2.get(cat, 0) for cat in categories]
        if sum(values1) > 0 and sum(values2) > 0:
            corr = sum(min(v1, v2) for v1, v2 in zip(values1, values2)) / max(sum(values1), sum(values2))
            consistency_scores.append(corr)

    return float(np.mean(consistency_scores)) if consistency_scores else 0.5


def calculate_terrain_clarity(terrain_type: str, multi_scale_data: Dict[float, dict]) -> float:
    """Calculate how clearly the terrain type is expressed in the spatial data."""
    terrain_signatures = {
        '0': {'coastal': 60.0},
        'II': {'agriculture': 50.0},
        'IIIa': {'complex_agriculture': 15.0, 'forest': 20.0},
        'IIIb': {'urban': 40.0},
        'IV': {'urban': 70.0},
    }
    signature = terrain_signatures.get(terrain_type, {})
    if not signature:
        return 0.5

    clarity_scores = []
    for _, data in multi_scale_data.items():
        scale_clarity = 0.0
        for category, expected_threshold in signature.items():
            actual_pct = data.get(category, 0)
            scale_clarity += 1.0 if actual_pct >= expected_threshold else (actual_pct / expected_threshold)
        clarity_scores.append(scale_clarity / len(signature))

    return float(np.mean(clarity_scores)) if clarity_scores else 0.5


def calculate_spatial_homogeneity(multi_scale_data: Dict[float, dict]) -> float:
    """Calculate spatial homogeneity via normalized inverse Shannon entropy."""
    homogeneity_scores = []
    categories = ['agriculture', 'complex_agriculture', 'forest', 'urban', 'coastal']

    for _, data in multi_scale_data.items():
        values = [data.get(cat, 0) for cat in categories]
        total = sum(values)
        if total == 0:
            homogeneity_scores.append(0.5)
            continue

        probabilities = [v / total for v in values if v > 0]
        if len(probabilities) <= 1:
            homogeneity_scores.append(1.0)
            continue

        entropy = -sum(p * math.log(p) for p in probabilities)
        max_entropy = math.log(len(probabilities))
        homogeneity_scores.append(1.0 - (entropy / max_entropy))

    return float(np.mean(homogeneity_scores)) if homogeneity_scores else 0.5


def compute_large_lake_fetch(
    longitude: float,
    latitude: float,
    lakes_gdf: gpd.GeoDataFrame,
    shoreline_distance_km: float = 1.0,
    min_fetch_km: float = 5.0,
    ray_count: int = 36,
) -> Optional[dict]:
    """
    Evaluate EC1 (NF EN 1991-1-4/NA Table 4.1) Category 0 exposure near a large lake:
    checks whether (longitude, latitude) is within `shoreline_distance_km` of a water body
    and has at least one direction with >= `min_fetch_km` of uninterrupted open-water fetch.

    All metric distances and ray intersections are computed in EPSG:3035 (ETRS89-LAEA Europe).
    Returns a metadata dict when within shoreline distance, or None otherwise.
    """
    if lakes_gdf is None or len(lakes_gdf) == 0:
        return None

    try:
        lakes_wgs84 = lakes_gdf if lakes_gdf.crs is not None else lakes_gdf.set_crs(epsg=4326)
        lakes_m = lakes_wgs84.to_crs(epsg=3035)
        pt_m = gpd.GeoSeries([Point(longitude, latitude)], crs='EPSG:4326').to_crs(epsg=3035).iloc[0]

        shoreline_m = float(shoreline_distance_km) * 1000.0
        min_fetch_m = float(min_fetch_km) * 1000.0

        dists = lakes_m.geometry.distance(pt_m)
        min_idx = dists.idxmin()
        min_dist_m = float(dists.loc[min_idx])
        if min_dist_m > shoreline_m:
            return None

        raw_name = lakes_m.loc[min_idx, 'Lake_name'] if 'Lake_name' in lakes_m.columns else None
        hylak_id = lakes_m.loc[min_idx, 'Hylak_id'] if 'Hylak_id' in lakes_m.columns else None
        if raw_name is not None and str(raw_name).strip() not in ('', 'nan', 'None'):
            lake_name = str(raw_name).strip()
        elif hylak_id is not None:
            lake_name = f"HydroLAKES #{int(hylak_id)}"
        else:
            lake_name = "Large lake"

        water_geom = unary_union(lakes_m.geometry.values)
        ray_len_m = shoreline_m + min_fetch_m + 2000.0
        num_rays = max(int(ray_count), 8)

        max_fetch_m = 0.0
        best_azimuth = None
        for i in range(num_rays):
            az_deg = i * (360.0 / num_rays)
            rad = math.radians(az_deg)
            end_pt = Point(pt_m.x + ray_len_m * math.sin(rad), pt_m.y + ray_len_m * math.cos(rad))
            ray = LineString([pt_m, end_pt])
            inter = ray.intersection(water_geom)
            if inter.is_empty:
                continue
            geoms = list(inter.geoms) if hasattr(inter, 'geoms') else [inter]
            for seg in geoms:
                if seg.geom_type == 'LineString':
                    if pt_m.distance(seg) <= shoreline_m and seg.length > max_fetch_m:
                        max_fetch_m = float(seg.length)
                        best_azimuth = az_deg

        return {
            'lake_name': lake_name,
            'hylak_id': int(hylak_id) if hylak_id is not None else None,
            'distance_m': round(min_dist_m, 1),
            'max_fetch_km': round(max_fetch_m / 1000.0, 2),
            'best_azimuth_deg': best_azimuth,
            'qualifies': max_fetch_m >= min_fetch_m,
        }
    except Exception as e:
        logger.debug("Error computing large lake fetch: %s", e)
        return None

