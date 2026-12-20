#!/usr/bin/env python3
"""Live weather feed for the game (marker WXF2), built by a scheduled GitHub Action in the public repo
AmauryDoux/skyward-weather and published on its Pages site. Only free U.S. government data, public domain:

  wx/metar.json   every current METAR in the world (aviationweather.gov cache file, refreshed every minute there),
                  in the aviationweather.gov JSON shape the game already reads (icaoId, obsTime, temp, dewp, wdir,
                  wspd, wgst, visib, altim hPa, clouds[{cover,base}], wxString, rawOb).
  wx/taf.json     every current TAF as raw text [{icaoId, rawTAF}]; the game parses it (WXL.parseTaf).
  wx/g/<la>_<lo>.json   NOAA GFS 1 degree model, 10 x 10 degree tiles (south-west corner la, lo), forecast hours 0 to 18
                  every 3 h of the newest complete run: the same variables and units as the Open-Meteo grid the game
                  used before (WXL VARS), so cloudsAt, gridAt, gridDbz and modelObs work unchanged.
  wx/run.json     {metar: obs count and time, taf: count, gfs: run id, built}.

Usage: python3 wx_feed.py OUT_DIR [--no-grid] [--grid-only] [--tiles 40_0,50_0] [--keep-grid DIR]
Needs: numpy, eccodes (pip install eccodes; the wheel brings the library).
"""
import calendar, re, csv, gzip, io, json, math, os, sys, time, urllib.request, xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
import numpy as np

UA = {'User-Agent': 'skyward-weather-feed (github.com/AmauryDoux/skyward-weather)'}
AWC = 'https://aviationweather.gov/data/cache/'
GFS = 'https://noaa-gfs-bdp-pds.s3.amazonaws.com/'
LEV = [925, 850, 700, 600, 500, 400, 300, 250, 200]
# same order as WXL VARS in the game
VARS = ['temperature_2m', 'dew_point_2m', 'precipitation', 'weather_code', 'cloud_cover_low', 'cloud_cover_mid', 'cloud_cover_high',
        'visibility', 'wind_speed_10m', 'wind_direction_10m', 'wind_gusts_10m', 'pressure_msl', 'cape', 'freezing_level_height',
        'wind_speed_850hPa', 'wind_direction_850hPa', 'wind_speed_700hPa', 'wind_direction_700hPa', 'wind_speed_500hPa',
        'wind_direction_500hPa', 'wind_speed_300hPa', 'wind_direction_300hPa', 'wind_speed_250hPa', 'wind_direction_250hPa',
        'wind_speed_925hPa', 'wind_direction_925hPa', 'wind_speed_600hPa', 'wind_direction_600hPa', 'wind_speed_400hPa',
        'wind_direction_400hPa', 'wind_speed_200hPa', 'wind_direction_200hPa']
FH = [0, 3, 6, 9, 12, 15, 18]
KT = 1.943844


def get(url, tries=4, rng=None, timeout=60):
    for k in range(tries):
        try:
            h = dict(UA)
            if rng: h['Range'] = 'bytes=%d-%d' % rng
            with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=timeout) as r:
                return r.read()
        except Exception as e:
            if k == tries - 1: raise
            time.sleep(2 * (k + 1))


def num(x):
    try:
        return float(x)
    except Exception:
        return None


# ---------------- METAR ----------------
import re
def from_raw(raw):
    """fields read from the METAR text itself, used where the CSV column is missing or empty"""
    o = {'clouds': [], 'wx': []}
    toks = raw.split()[2:]
    for i, x in enumerate(toks):
        prev = toks[i - 1] if i else None
        if x in ('RMK', 'TEMPO', 'BECMG', 'NOSIG'): break
        m = re.match(r'^(\d{3}|VRB)(\d{2,3})(G(\d{2,3}))?(KT|MPS)$', x)
        if m:
            k = 1.943844 if m.group(5) == 'MPS' else 1
            o['wdir'] = 'VRB' if m.group(1) == 'VRB' else int(m.group(1)); o['wspd'] = round(int(m.group(2)) * k)
            o['wgst'] = round(int(m.group(4)) * k) if m.group(4) else None; continue
        if x == 'CAVOK': o['visib'] = '6+'; o['clouds'].append({'cover': 'CLR', 'base': None}); continue
        if x == 'P6SM': o['visib'] = '6+'; continue
        m = re.match(r'^M?(\d+)(/(\d+))?SM$', x)
        if m:
            v = int(m.group(1)) / int(m.group(3)) if m.group(3) else int(m.group(1))
            if m.group(3) and prev and prev.isdigit() and len(prev) == 1: v += int(prev)
            o['visib'] = round(v, 2); continue
        if re.match(r'^\d{4}$', x) and 'visib' not in o: o['visib'] = '6+' if x == '9999' else round(int(x) / 1609.34, 2); continue
        m = re.match(r'^(FEW|SCT|BKN|OVC|VV)(\d{3}|///)(CB|TCU)?', x)
        if m: o['clouds'].append({'cover': m.group(1), 'base': None if m.group(2) == '///' else int(m.group(2)) * 100, 'type': m.group(3)}); continue
        if x in ('SKC', 'CLR', 'NSC', 'NCD'): o['clouds'].append({'cover': 'CLR', 'base': None}); continue
        m = re.match(r'^(M?\d{2})/(M?\d{2})?$', x)
        if m:
            o['temp'] = int(m.group(1).replace('M', '-')); o['dewp'] = int(m.group(2).replace('M', '-')) if m.group(2) else None; continue
        m = re.match(r'^([AQ])(\d{4})$', x)
        if m: o['altim'] = round(int(m.group(2)) * .338639, 1) if m.group(1) == 'A' else int(m.group(2)); continue
        if re.match(r'^(\+|-|VC)?(MI|PR|BC|DR|BL|SH|TS|FZ)?(DZ|RA|SN|SG|IC|PL|GR|GS|UP|BR|FG|FU|VA|DU|SA|HZ|PO|SQ|FC|SS|DS)+$|^(\+|-)?TS$', x): o['wx'].append(x)
    o['wxString'] = ' '.join(o.pop('wx')) or None
    return o


def metars():
    raw = gzip.decompress(get(AWC + 'metars.cache.csv.gz')).decode('utf-8', 'replace').splitlines()
    i = next(k for k, l in enumerate(raw) if l.startswith('raw_text'))
    rows = list(csv.reader(raw[i:]))
    H = rows[0]
    col = {}
    for k, n in enumerate(H): col.setdefault(n, []).append(k)
    one = lambda r, n: (r[col[n][0]] if n in col and col[n][0] < len(r) else '')
    out = []
    print('METAR file:', len(raw), 'lines, header', H[:14], 'first row', rows[1][:14] if len(rows) > 1 else None)
    for r in rows[1:]:
        if not r or len(r) < 5: continue
        c = one(r, 'station_id').strip()
        if not c: continue
        m = re.match(r'(\d{4})-(\d\d)-(\d\d)[T ](\d\d):(\d\d)', one(r, 'observation_time').strip())
        if not m: continue
        t = int(calendar.timegm(tuple(int(x) for x in m.groups()) + (0, 0, 0, 0)))
        clouds = []
        for a, b in zip(col.get('sky_cover', []), col.get('cloud_base_ft_agl', [])):
            cv = r[a].strip() if a < len(r) else ''
            if not cv: continue
            if cv in ('CLR', 'SKC', 'NSC', 'CAVOK'): clouds.append({'cover': 'CLR', 'base': None}); continue
            bs = num(r[b]) if b < len(r) else None
            clouds.append({'cover': 'OVC' if cv == 'OVX' else cv, 'base': None if bs is None else int(bs)})
        wd = one(r, 'wind_dir_degrees').strip()
        al = num(one(r, 'altim_in_hg'))
        vis = one(r, 'visibility_statute_mi').strip()
        o = {'icaoId': c, 'obsTime': t, 'temp': num(one(r, 'temp_c')), 'dewp': num(one(r, 'dewpoint_c')),
             'wdir': 'VRB' if wd == 'VRB' else (None if num(wd) is None else int(num(wd))),
             'wspd': num(one(r, 'wind_speed_kt')), 'wgst': num(one(r, 'wind_gust_kt')),
             'visib': None if not vis else (vis if '+' in vis else num(vis)),
             'altim': None if al is None else round(al * 33.8639, 1), 'clouds': clouds,
             'wxString': one(r, 'wx_string').strip() or None, 'rawOb': one(r, 'raw_text').strip()}
        R = from_raw(o['rawOb'])
        for k, v in R.items():
            if (o.get(k) in (None, [], '') or k == 'clouds') and v not in (None, []): o[k] = v
        out.append(o)
    return out


def tafs():
    x = gzip.decompress(get(AWC + 'tafs.cache.xml.gz'))
    root = ET.fromstring(x)
    out = []
    for t in root.iter('TAF'):
        c, raw = t.findtext('station_id'), t.findtext('raw_text')
        if c and raw: out.append({'icaoId': c.strip(), 'rawTAF': ' '.join(raw.split())})
    return out


# ---------------- GFS ----------------
WANT = {('PRMSL', 'mean sea level'): 'prmsl', ('VIS', 'surface'): 'vis', ('GUST', 'surface'): 'gust',
        ('TMP', '2 m above ground'): 't2', ('DPT', '2 m above ground'): 'td2', ('UGRD', '10 m above ground'): 'u10',
        ('VGRD', '10 m above ground'): 'v10', ('PRATE', 'surface'): 'prate', ('CSNOW', 'surface'): 'csnow',
        ('CFRZR', 'surface'): 'cfrzr', ('CRAIN', 'surface'): 'crain', ('CAPE', 'surface'): 'cape',
        ('LCDC', 'low cloud layer'): 'lcc', ('MCDC', 'middle cloud layer'): 'mcc', ('HCDC', 'high cloud layer'): 'hcc',
        ('HGT', '0C isotherm'): 'fzl'}
for p in LEV:
    WANT[('UGRD', '%d mb' % p)] = 'u%d' % p
    WANT[('VGRD', '%d mb' % p)] = 'v%d' % p


def base(day, cyc, fh):
    return f'{GFS}gfs.{day}/{cyc:02d}/atmos/gfs.t{cyc:02d}z.pgrb2.1p00.f{fh:03d}'


def newest_run():
    now = time.time()
    for back in range(0, 48, 6):
        t = now - back * 3600
        g = time.gmtime(t); cyc = g.tm_hour // 6 * 6; day = time.strftime('%Y%m%d', g)
        try:
            get(base(day, cyc, FH[-1]) + '.idx', tries=1, timeout=20)
            return day, cyc
        except Exception:
            continue
    raise SystemExit('no complete GFS run found')


def read_hour(day, cyc, fh):
    import eccodes
    idx = get(base(day, cyc, fh) + '.idx').decode().splitlines()
    ent = []
    for k, l in enumerate(idx):
        f = l.split(':')
        if len(f) < 7: continue
        key = (f[3], f[4])
        if key not in WANT: continue
        # instantaneous fields only ("N hour fcst" / "anl"), not averages or accumulations
        if not (f[5].endswith('hour fcst') or f[5] == 'anl'): continue
        a = int(f[1]); b = int(idx[k + 1].split(':')[1]) - 1 if k + 1 < len(idx) else None
        ent.append((WANT[key], a, b))
    out = {}
    for name, a, b in ent:
        if name in out: continue
        g = get(base(day, cyc, fh), rng=(a, b if b is not None else a + 4_000_000))
        h = eccodes.codes_new_from_message(g)
        try:
            ni, nj = eccodes.codes_get(h, 'Ni'), eccodes.codes_get(h, 'Nj')
            v = eccodes.codes_get_values(h).reshape(nj, ni)
            if eccodes.codes_get(h, 'latitudeOfFirstGridPointInDegrees') > 0: v = v[::-1]  # rows south -> north
            out[name] = v.astype(np.float32)  # lat -90..90 (181), lon 0..359 (360)
        finally:
            eccodes.codes_release(h)
    return out


def wcode(pr, cape, cs, cf, cr, vis, lcc, mcc, hcc):
    w = np.zeros(pr.shape, np.int16)
    tot = np.maximum(np.maximum(lcc, mcc), hcc)
    w[tot >= 20] = 1; w[tot >= 50] = 2; w[tot >= 85] = 3
    w[vis < 1000] = 45
    rain = (pr >= .1) & ~(cs > .5) & ~(cf > .5)
    show = rain & (cape >= 300)
    w[rain & ~show] = 61; w[rain & ~show & (pr >= 2.5)] = 63; w[rain & ~show & (pr >= 7.6)] = 65
    w[show] = 80; w[show & (pr >= 2.5)] = 81; w[show & (pr >= 7.6)] = 82
    sn = (cs > .5) & (pr >= .05)
    w[sn] = 71; w[sn & (pr >= .5)] = 73; w[sn & (pr >= 2.5)] = 75
    w[(cf > .5) & (pr >= .05)] = 66
    w[(cape >= 800) & (pr >= 1.5)] = 95
    w[(cape >= 2000) & (pr >= 5)] = 96
    return w


def spd_dir(u, v):
    s = np.hypot(u, v) * KT
    d = (np.degrees(np.arctan2(-u, -v)) + 360) % 360
    return np.round(s), np.round(d)


def grid(out_dir, only=None):
    day, cyc = newest_run()
    run = f'{day}{cyc:02d}'
    t0 = int(time.mktime(time.strptime(run, '%Y%m%d%H')) - time.timezone)
    gd = os.path.join(out_dir, 'wx', 'g')
    try:  # tiles restored from the Actions cache are already this run: keep them
        if not only and json.load(open(os.path.join(gd, '0_0.json')))['run'] == run and len(os.listdir(gd)) >= 648:
            return run, 0
    except Exception: pass
    with ThreadPoolExecutor(7) as ex:
        hours = list(ex.map(lambda fh: read_hour(day, cyc, fh), FH))
    # f000 has no cloud cover, precipitation rate or categorical types: take them from f003
    for k in ('lcc', 'mcc', 'hcc', 'prate', 'csnow', 'cfrzr', 'crain', 'gust', 'vis'):
        for i in range(len(hours)):
            if k not in hours[i]:
                j = next((j for j in range(len(hours)) if k in hours[j]), None)
                if j is not None: hours[i][k] = hours[j][k]
    F = []
    for H in hours:
        pr = H['prate'] * 3600
        ws, wd = spd_dir(H['u10'], H['v10'])
        cols = {'temperature_2m': np.round(H['t2'] - 273.15, 1), 'dew_point_2m': np.round(H['td2'] - 273.15, 1),
                'precipitation': np.round(pr, 2), 'cloud_cover_low': np.round(H['lcc']), 'cloud_cover_mid': np.round(H['mcc']),
                'cloud_cover_high': np.round(H['hcc']), 'visibility': np.round(np.minimum(H['vis'], 24000), -1),
                'wind_speed_10m': ws, 'wind_direction_10m': wd, 'wind_gusts_10m': np.round(H['gust'] * KT),
                'pressure_msl': np.round(H['prmsl'] / 100, 1), 'cape': np.round(H['cape']), 'freezing_level_height': np.round(H['fzl'], -1)}
        cols['weather_code'] = wcode(pr, H['cape'], H['csnow'], H['cfrzr'], H['crain'], H['vis'], H['lcc'], H['mcc'], H['hcc'])
        for p in LEV:
            s, d = spd_dir(H['u%d' % p], H['v%d' % p]); cols['wind_speed_%dhPa' % p] = s; cols['wind_direction_%dhPa' % p] = d
        F.append(np.stack([cols[v] for v in VARS]).astype(np.float32))  # var, lat 181, lon 360
    A = np.stack(F, 1)  # var, time, lat, lon
    T = [(t0 + fh * 3600) // 60 for fh in FH]
    gd = os.path.join(out_dir, 'wx', 'g'); os.makedirs(gd, exist_ok=True)
    n = 0
    for la0 in range(-90, 90, 10):
        for lo0 in range(-180, 180, 10):
            name = f'{la0}_{lo0}'
            if only and name not in only: continue
            pts = []
            for la in range(la0, la0 + 10):
                for lo in range(lo0, lo0 + 10):
                    v = A[:, :, la + 90, lo % 360]
                    h = [[(int(x) if x == int(x) else round(x, 2)) for x in row] for row in v.astype(np.float64).tolist()]
                    pts.append([la, lo, h])
            with open(os.path.join(gd, name + '.json'), 'w') as f:
                json.dump({'v': 1, 'run': run, 't': T, 'vars': VARS, 'p': pts}, f, separators=(',', ':'))
            n += 1
    return run, n


def main():
    a = sys.argv; out = a[1]; os.makedirs(os.path.join(out, 'wx'), exist_ok=True)
    info = {'built': int(time.time())}
    if '--grid-only' not in a:
        m = metars()
        if len(m) < 1500: raise SystemExit(f'only {len(m)} METARs parsed: refusing to publish')
        json.dump(m, open(os.path.join(out, 'wx', 'metar.json'), 'w'), separators=(',', ':'))
        info['metar'] = {'n': len(m), 'newest': max(o['obsTime'] for o in m)}
        try:
            t = tafs()
            json.dump(t, open(os.path.join(out, 'wx', 'taf.json'), 'w'), separators=(',', ':'))
            info['taf'] = {'n': len(t)}
        except Exception as e:
            print('TAF failed:', e)
    if '--no-grid' not in a:
        only = set(a[a.index('--tiles') + 1].split(',')) if '--tiles' in a else None
        run, n = grid(out, only)
        info['gfs'] = {'run': run, 'tiles': n}
    json.dump(info, open(os.path.join(out, 'wx', 'run.json'), 'w'))
    print(json.dumps(info))


if __name__ == '__main__':
    main()
