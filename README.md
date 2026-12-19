# Vworld Flood Risk to MOCTLINK

[한국어](#korean) · [English](#english)

<a id="korean"></a>
## 프로젝트 소개

브이월드 침수위험지구 폴리곤을 수집해 국토교통부 표준 도로 링크와 교차하는 구간을 찾는 공간 처리 파이프라인입니다. 결과를 GeoPackage로 저장하고 PostGIS로 적재할 수 있습니다.

<a id="english"></a>
## Project Overview

A geospatial pipeline that retrieves Vworld flood-risk polygons and intersects them with Korea’s standard road links. It exports the result as a GeoPackage and supports loading it into PostGIS.

---

Vworld 2D Data API의 `LT_C_UP201` 재해위험지구 중 `침수위험지구` polygon을 수집하고, PostGIS `MOCTLINKALL` 링크와 `intersects` 되는 행만 남긴 공간 데이터셋입니다.

## Contents

- `data/input/vworld_flood_risk_raw_all_chung.gpkg`
  - Vworld `LT_C_UP201` 원천 polygon 수집 결과
  - `MOCTLINKALL.CHUNG` unique extent 기준으로 수집
- `data/output/FLOODRISK.gpkg`
  - 최종 산출물
  - Vworld polygon과 MOCTLINKALL line이 `intersects` 되는 경우만 유지
  - 모든 속성 컬럼은 대문자
  - 필수 컬럼: `CHUNG`, `LINK_ID`
- `src/download_vworld_to_gpkg.py`
  - Vworld 수집, CHUNG별 처리, MOCTLINKALL intersect 매칭 코드
- `src/upload_floodrisk_to_postgis.py`
  - 최종 GPKG를 PostGIS `public."FLOODRISK"`로 업로드하는 코드
- `tests/test_vworld_downloader.py`
  - 핵심 공간 매칭 로직 테스트

## Final Output Summary

- File: `data/output/FLOODRISK.gpkg`
- Layer: `FLOODRISK`
- CRS: `EPSG:4326`
- Geometry: `MultiPolygon`
- Rows: `857`
- Missing `CHUNG`: `0`
- Missing `LINK_ID`: `0`

## Reproduce

Set credentials as environment variables. Do not hard-code keys or passwords.

```powershell
$env:VWORLD_API_KEY="YOUR_VWORLD_API_KEY"
$env:MOCT_DB_PASSWORD="YOUR_MOCT_DB_PASSWORD"
```

Run the Vworld download and MOCTLINK intersect matching:

```powershell
python src/download_vworld_to_gpkg.py `
  --all-chungs `
  --layer LT_C_UP201:FLOODRISK `
  --output data/output/FLOODRISK.gpkg `
  --attr-filter "uname:like:침수위험지구" `
  --match-intersect-link `
  --exclude-link-chung IKSAN2 `
  --tile-size-m 1000000 `
  --sleep 0 `
  --overwrite
```

Upload to PostGIS:

```powershell
$env:TARGET_DB_HOST="IPnumbers"
$env:TARGET_DB_PORT="5432"
$env:TARGET_DB_NAME="****"
$env:TARGET_DB_USER="******"
$env:TARGET_DB_PASSWORD="YOUR_TARGET_DB_PASSWORD"

python src/upload_floodrisk_to_postgis.py `
  --input data/output/FLOODRISK.gpkg `
  --layer FLOODRISK `
  --table FLOODRISK
```

## Notes

- Matching is `intersects`, not nearest distance.
- Distance columns are intentionally not created.
- The MOCTLINKALL source table is external PostGIS data and is not included in this repository.
