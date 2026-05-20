# Vworld Flood Risk to MOCTLINK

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
$env:TARGET_DB_HOST="192.168.4.21"
$env:TARGET_DB_PORT="5432"
$env:TARGET_DB_NAME="tams"
$env:TARGET_DB_USER="postgres"
$env:TARGET_DB_PASSWORD="YOUR_TARGET_DB_PASSWORD"

python src/upload_floodrisk_to_postgis.py `
  --input data/output/FLOODRISK.gpkg `
  --layer FLOODRISK `
  --table FLOODRISK
```

## Notes

- `MOCTLINKALL[CHUNG == 'IKSAN2']` rows are excluded from link candidates.
- Matching is `intersects`, not nearest distance.
- Distance columns are intentionally not created.
- The MOCTLINKALL source table is external PostGIS data and is not included in this repository.
