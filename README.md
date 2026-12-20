# skyward-weather

Live weather feed for Skyward Dispatch (marker WXF2). A scheduled GitHub Action runs `wx_feed.py`
every 30 minutes and publishes to GitHub Pages:

- `wx/metar.json`, `wx/taf.json`: NOAA Aviation Weather Center cache files
- `wx/g/<lat>_<lon>.json`: NOAA GFS 1 degree model, 10x10 degree tiles, 0 to 18 h
- `wx/run.json`: build info

All data is U.S. Government work (public domain). Source of truth: `skyward/tools/wx_feed.py`
and `skyward/tools/wx_repo/` in AmauryDoux/skyward-dispatch; copy both here.
