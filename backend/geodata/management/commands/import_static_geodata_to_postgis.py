import json
import os
from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import connection, transaction


class Command(BaseCommand):
    help = (
        "Import ec1_windCoeff.geojson, france_coastline.geojson, and europe_large_lakes.fgb "
        "into PostGIS (ec1_wind_coeff, france_coastline & europe_large_lakes) with GiST indexes "
        "so multi-worker Gunicorn processes avoid loading GeoDataFrames into per-worker RAM."
    )

    def handle(self, *args, **options):
        db_engine = settings.DATABASES.get("default", {}).get("ENGINE", "")
        if "sqlite" in db_engine:
            self.stderr.write(self.style.ERROR("PostGIS is required for import_static_geodata_to_postgis."))
            return

        wind_path = os.path.join(settings.BASE_DIR, "data", "ec1_windCoeff.geojson")
        coast_path = os.path.join(settings.BASE_DIR, "data", "france_coastline.geojson")
        lakes_path = os.path.join(settings.BASE_DIR, "data", "europe_large_lakes.fgb")

        if os.path.isfile(wind_path):
            self._import_wind_coeff(wind_path)
        else:
            self.stderr.write(self.style.WARNING(f"Missing wind file: {wind_path}"))

        if os.path.isfile(coast_path):
            self._import_coastline(coast_path)
        else:
            self.stderr.write(self.style.WARNING(f"Missing coastline file: {coast_path}"))

        if os.path.isfile(lakes_path):
            self._import_large_lakes(lakes_path)
        else:
            self.stderr.write(self.style.WARNING(f"Missing large lakes file: {lakes_path}"))

    def _import_wind_coeff(self, path: str):
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        features = data.get("features", [])
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS ec1_wind_coeff (
                        id SERIAL PRIMARY KEY,
                        v_b0 DOUBLE PRECISION NOT NULL,
                        geometry geometry(Geometry, 4326) NOT NULL
                    );
                """)
                cursor.execute("TRUNCATE TABLE ec1_wind_coeff RESTART IDENTITY;")
                for feat in features:
                    props = feat.get("properties") or {}
                    geom = feat.get("geometry")
                    vb0 = props.get("V_B0")
                    if vb0 is None or not geom:
                        continue
                    cursor.execute(
                        "INSERT INTO ec1_wind_coeff (v_b0, geometry) "
                        "VALUES (%s, ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326))",
                        [float(vb0), json.dumps(geom)],
                    )
                cursor.execute(
                    "CREATE INDEX IF NOT EXISTS ec1_wind_coeff_geom_idx "
                    "ON ec1_wind_coeff USING GIST (geometry);"
                )
        self.stdout.write(self.style.SUCCESS(f"Imported {len(features)} wind features into ec1_wind_coeff."))

    def _import_coastline(self, path: str):
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        features = data.get("features", [])
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS france_coastline (
                        id SERIAL PRIMARY KEY,
                        geometry geometry(Geometry, 4326) NOT NULL
                    );
                """)
                cursor.execute("TRUNCATE TABLE france_coastline RESTART IDENTITY;")
                for feat in features:
                    geom = feat.get("geometry")
                    if not geom:
                        continue
                    cursor.execute(
                        "INSERT INTO france_coastline (geometry) "
                        "VALUES (ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326))",
                        [json.dumps(geom)],
                    )
                cursor.execute(
                    "CREATE INDEX IF NOT EXISTS france_coastline_geom_2154_idx "
                    "ON france_coastline USING GIST (ST_Transform(geometry, 2154));"
                )
        self.stdout.write(self.style.SUCCESS(f"Imported {len(features)} coastline features into france_coastline."))

    def _import_large_lakes(self, path: str):
        import pyogrio
        from shapely import wkb

        gdf = pyogrio.read_dataframe(path)
        if gdf.crs is None:
            gdf = gdf.set_crs(epsg=4326)
        elif gdf.crs.to_epsg() != 4326:
            gdf = gdf.to_crs(epsg=4326)

        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS europe_large_lakes (
                        id SERIAL PRIMARY KEY,
                        hylak_id INTEGER,
                        lake_name TEXT,
                        country TEXT,
                        lake_area DOUBLE PRECISION,
                        shore_len DOUBLE PRECISION,
                        geometry geometry(Geometry, 4326) NOT NULL
                    );
                """)
                cursor.execute("TRUNCATE TABLE europe_large_lakes RESTART IDENTITY;")
                rows_to_insert = []
                for _, row in gdf.iterrows():
                    geom = row.geometry
                    if geom is None or geom.is_empty:
                        continue
                    hylak_id = int(row["Hylak_id"]) if row.get("Hylak_id") is not None else None
                    lake_name = row.get("Lake_name")
                    if lake_name is not None and str(lake_name).strip() in ("", "nan", "None"):
                        lake_name = None
                    country = row.get("Country")
                    lake_area = float(row["Lake_area"]) if row.get("Lake_area") is not None else None
                    shore_len = float(row["Shore_len"]) if row.get("Shore_len") is not None else None
                    rows_to_insert.append((
                        hylak_id,
                        lake_name,
                        country,
                        lake_area,
                        shore_len,
                        wkb.dumps(geom),
                    ))
                cursor.executemany(
                    "INSERT INTO europe_large_lakes (hylak_id, lake_name, country, lake_area, shore_len, geometry) "
                    "VALUES (%s, %s, %s, %s, %s, ST_SetSRID(ST_GeomFromWKB(%s), 4326))",
                    rows_to_insert,
                )
                cursor.execute(
                    "CREATE INDEX IF NOT EXISTS europe_large_lakes_geom_idx "
                    "ON europe_large_lakes USING GIST (geometry);"
                )
        self.stdout.write(
            self.style.SUCCESS(f"Imported {len(rows_to_insert)} large lake polygons into europe_large_lakes.")
        )
