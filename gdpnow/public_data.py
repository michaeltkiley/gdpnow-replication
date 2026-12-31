"""Public data access (FRED/ALFRED, BEA, Census) with an archive of every pull (decision D5).

Every fetch is stored in DuckDB table `raw_pulls` (source, series, asof, retrieved_at, date, value). A fetch
for (source, series, asof) already in the archive is served from it unless refresh=True.
"""
import datetime as dt
import hashlib
import http.client
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import pandas as pd

from . import store
from .config import load_env

load_env()
FRED = 'https://api.stlouisfed.org/fred/'
BEA = 'https://apps.bea.gov/api/data'


# ------------------------------------------------------------------------------------- fetch layer
# Every request that feeds the public inputs goes through _get / get_bytes / bea_trade_xlsx / bls_flat / census_bulk. In a
# production run (recording on) each is logged with a digest of its response in table `fetch_log`; the daily probe
# (gdpnow/probe.py) replays the logged requests and compares digests, so "did any raw input change?" is answered
# without running the build.
UA = {'User-Agent': 'Mozilla/5.0'}
SECRETS = ('FRED_API_KEY', 'BEA_API_KEY', 'CENSUS_API_KEY')
VOLATILE = {'realtime_start', 'realtime_end', 'responseTime', 'Request', 'UTCProductionTime'}   # request echoes and response timestamps, not data
_REC = {'asof': None, 'items': {}}


def _norm(o):
    if isinstance(o, dict):
        return {k: _norm(v) for k, v in o.items() if k not in VOLATILE}
    if isinstance(o, list):
        return [_norm(v) for v in o]
    return o


def digest_json(o):
    return hashlib.sha256(json.dumps(_norm(o), sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def digest_bytes(b):
    return hashlib.sha256(b).hexdigest()


def tokenise(text, asof):
    """Make a request replayable on another day and free of secrets."""
    if text is None:
        return None
    for name in SECRETS:
        if os.environ.get(name):
            text = text.replace(os.environ[name], '{ENV:' + name + '}')
    return text.replace(str(asof), '{ASOF}')


def detokenise(text, asof):
    if text is None:
        return None
    for name in SECRETS:
        text = text.replace('{ENV:' + name + '}', os.environ.get(name, ''))
    return text.replace('{ASOF}', str(asof))


def begin_recording(asof):
    _REC['asof'], _REC['items'] = str(asof), {}


def _record(kind, url, body, digest):
    if _REC['asof'] is None:
        return
    url, body = tokenise(url, _REC['asof']), tokenise(body, _REC['asof'])
    key = hashlib.sha1(f'{kind}|{url}|{body}'.encode()).hexdigest()
    _REC['items'][key] = dict(key=key, kind=kind, url=url, body=body, digest=digest)


def save_recording(con):
    """Store this run's request log under its as-of date (replaces any earlier log for the date)."""
    if _REC['asof'] is None or not _REC['items']:
        return 0
    df = pd.DataFrame(list(_REC['items'].values()))
    df.insert(0, 'as_of', _REC['asof'])
    store.replace_rows(con, 'fetch_log', df, {'as_of': _REC['asof']})
    return len(df)


# Replay (the probe) sends a few hundred requests in minutes; the build spreads them over a long run. Per-host minimum
# gaps keep the probe under the providers' limits (BEA 100 requests a minute, FRED 120).
MIN_GAP = {'apps.bea.gov': 0.8, 'api.stlouisfed.org': 0.6}
_GATE = {}
_GATE_LOCK = threading.Lock()


def _throttle(url):
    host = urllib.parse.urlparse(url).netloc
    gap = MIN_GAP.get(host)
    if gap is None:
        return
    with _GATE_LOCK:
        gate = _GATE.setdefault(host, [threading.Lock(), 0.0])
    with gate[0]:
        wait = gate[1] - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        gate[1] = time.monotonic() + gap


def _get_core(url, tries=4, throttle=False):
    for k in range(tries):
        try:
            if throttle:
                _throttle(url)
            with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'gdpnow-replication'}),
                                        timeout=120) as r:
                return json.loads(r.read().decode())
        except Exception as e:
            code = getattr(e, 'code', None)
            if k == tries - 1 or code in (401, 403, 404):    # auth / not-found won't heal: fail fast
                raise
            # 429, 5xx and FRED's occasional spurious 400 need minutes, not seconds, to clear
            slow = code == 429 or code == 400 or (code or 0) >= 500
            time.sleep(30 * (k + 1) if code == 429 else 15 * (k + 1) if slow else 2 * (k + 1))


def _get(url, tries=4):
    d = _get_core(url, tries)
    _record('GET_JSON', url, None, digest_json(d))
    return d


def head(url, timeout=60):
    """(Last-Modified, ETag, Content-Length) of any file from a header-only request."""
    req = urllib.request.Request(url, method='HEAD', headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        h = r.headers
        return h.get('Last-Modified'), h.get('ETag'), h.get('Content-Length')


def _fetch(url, timeout, tries=4, wait=2):
    """GET with retries on server errors (5xx, 429), dropped connections and timeouts: a publisher's momentary 500 (census.gov,
    2026-10-27) must not fail a day. Other client errors (404, 403) are not retried."""
    for i in range(tries):
        try:
            return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout).read()
        except urllib.error.HTTPError as e:
            if (e.code < 500 and e.code != 429) or i == tries - 1:
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.IncompleteRead):
            if i == tries - 1:
                raise
        time.sleep(wait * 2 ** i)


def get_bytes(url, timeout=120):
    """A file's bytes. The change signal for the daily probe is the file's header (Last-Modified, ETag, length) when the server sends a
    Last-Modified together with an ETag, so the probe repeats a header-only request; any other server is checked by a digest of the
    content (census.gov sits behind a CDN whose HEAD answers carry no ETag, and whose Last-Modified differs between its servers by
    seconds to minutes)."""
    try:
        h = head(url)
    except Exception:
        h = None
    raw = _fetch(url, timeout)
    if h and h[0] and h[1]:
        record_head(url, h)
    else:
        _record('GET_BYTES', url, None, digest_bytes(raw))
    return raw


def _bea_get(url, timeout, tries=10):
    """GET from bea.gov, retrying a 404 as well as the transient errors _fetch retries. On 2026-12-30 bea.gov answered the same file
    (trad1026-time-series.xlsx, published 2026-12-08) with 404 on about 60% of requests, HEAD and GET alike, and two daily runs
    failed on it. The attempts are spread over about four minutes: the server caches each answer for 60 seconds."""
    for i in range(tries):
        try:
            return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout).read()
        except urllib.error.HTTPError as e:
            if (e.code not in (403, 404, 429) and e.code < 500) or i == tries - 1:
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.IncompleteRead):
            if i == tries - 1:
                raise
        time.sleep(min(10 * (i + 1), 40))


BEA_LAST_GOOD = os.path.join('data', 'bea_trade_last_good.xlsx')   # the last workbook downloaded in full; kept in the workflow's state cache
BEA_STALE_DAYS = 45                    # a copy older than this is not used: it would miss more than one release
FALLBACK_NOTES = []                    # warnings for the day's status.json (the daily run publishes them)


class BeaTradeUnreachable(RuntimeError):
    """The BEA trade workbook could not be downloaded (after the retries of _bea_get) and no recent copy exists."""


def bea_trade_xlsx(allow_stale=True):
    """The BEA trade-release time-series workbook (its file name carries the release month, so the link is read off
    the release page each time). Every full download is kept as BEA_LAST_GOOD. If bea.gov cannot be reached after the retries
    (it answered a published file with 404 on most requests on 2026-12-30), the copy from the last good download is used, if
    it is under BEA_STALE_DAYS old, and the day publishes a warning: the trade and travel inputs may then be one release
    behind. The daily probe passes allow_stale=False: an unreachable file reads as a change there (it forces a build), never as
    "no change". With no usable copy the error is raised."""
    import re
    try:
        page = _bea_get('https://www.bea.gov/data/intl-trade-investment/international-trade-goods-and-services', 120).decode()
        link = re.search(r'href="([^"]*trad\d{4}-time-series\.xlsx)"', page).group(1)
        raw = _bea_get('https://www.bea.gov' + link, 300)
    except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.IncompleteRead, AttributeError) as e:
        why = f'{type(e).__name__}: {e}'
        if not allow_stale:
            raise BeaTradeUnreachable(why) from e
        if not os.path.exists(BEA_LAST_GOOD):
            raise
        age = (time.time() - os.path.getmtime(BEA_LAST_GOOD)) / 86400
        if age > BEA_STALE_DAYS:
            raise BeaTradeUnreachable(f'{why}; the saved copy is {age:.0f} days old') from e
        raw = open(BEA_LAST_GOOD, 'rb').read()
        FALLBACK_NOTES.append(f'BEA trade workbook unreachable ({why}); used the copy saved {age:.1f} days ago, so goods and '
                              f'services trade and travel may be one release behind until bea.gov answers again')
        print('::warning::' + FALLBACK_NOTES[-1])
    else:
        os.makedirs(os.path.dirname(BEA_LAST_GOOD), exist_ok=True)
        tmp = BEA_LAST_GOOD + '.tmp'
        open(tmp, 'wb').write(raw)
        os.replace(tmp, BEA_LAST_GOOD)
    _record('BEA_TRADE', '', None, digest_bytes(raw))
    return raw


def head_digest(last_modified, etag, length=None):
    """Digest of a file's header signal: Last-Modified and ETag. Content-Length is deliberately left out: some servers (BLS for its large
    files) send it on one answer and not on the next, which would read as a change."""
    return hashlib.sha256(f'{last_modified}|{etag}'.encode()).hexdigest()


def record_head(url, head):
    """Log a header-only check of a bulk file (Last-Modified, ETag, length) so the probe can repeat it. `url` is the file's
    full URL (a BLS flat-file name given without a scheme is expanded)."""
    if not url.startswith('http'):
        url = 'https://download.bls.gov/pub/time.series/' + url
    _record('BULK_HEAD', url, None, head_digest(*head))


def strip_realtime(url):
    """The URL without its realtime_start / realtime_end parameters (current vintage)."""
    u = urllib.parse.urlsplit(url)
    q = [(k, v) for k, v in urllib.parse.parse_qsl(u.query, keep_blank_values=True) if k not in ('realtime_start', 'realtime_end')]
    return urllib.parse.urlunsplit(u._replace(query=urllib.parse.urlencode(q)))


def _replay_head(url):
    if '/pub/time.series/' in url:
        from . import bls_flat
        return head_digest(*bls_flat.head(url.split('/pub/time.series/', 1)[1]))
    if 'federalreserve.gov/releases/g17/' in url:
        from . import fed_g17
        return head_digest(*fed_g17.head(url.rsplit('/', 1)[1]))
    if 'apps.bea.gov/national/Release/TXT/' in url:
        from . import bea_bulk
        return head_digest(*bea_bulk.head(url.rsplit('/', 1)[1]))
    return head_digest(*head(url))


def replay(kind, url, body):
    """Fetch a logged request again (no recording); returns the digest of the response."""
    if kind == 'GET_JSON':
        return digest_json(_get_core(url, tries=6, throttle=True))
    if kind == 'GET_BYTES':
        for k in range(4):                         # census.gov answers an occasional transient 500
            try:
                return digest_bytes(urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=300).read())
            except Exception:
                if k == 3:
                    raise
                time.sleep(5 * (k + 1))
    if kind in ('BLS_HEAD', 'BULK_HEAD'):          # BLS_HEAD: requests logged by the previous version
        for k in range(4):                         # bea.gov/bls.gov/federalreserve.gov answer an occasional transient 403/5xx to a runner IP
            try:
                return _replay_head(url)
            except Exception:
                if k == 3:
                    raise
                time.sleep(10 * (k + 1))
    if kind == 'CENSUS_ZIP':
        from . import census_bulk
        return census_bulk.digest(url.split('programCode=', 1)[1])
    if kind == 'BEA_TRADE':
        saved, _REC['asof'] = _REC['asof'], None          # replay is not recorded
        try:
            return digest_bytes(bea_trade_xlsx(allow_stale=False))
        except BeaTradeUnreachable:
            return 'unreachable'                          # differs from any recorded digest: the day builds (and may use the saved copy)
        finally:
            _REC['asof'] = saved
    raise ValueError(kind)


# GDPNOW_REFRESH=1 (daily change check): every pull is fetched again once per process, replacing the archive for
# its as-of date, instead of being served from the archive (which is what makes a re-run of a day repeatable).
REFRESH = os.environ.get('GDPNOW_REFRESH') == '1'
_SEEN = set()


def refresh_once(key):
    """True once per process and key when GDPNOW_REFRESH is on (re-download a cached file once)."""
    if REFRESH and key not in _SEEN:
        _SEEN.add(key)
        return True
    return False

_OVR = {}


def _override():
    """Mixed-vintage runs (scripts/11_release_effects.py): env GDPNOW_OVERRIDE names a JSON file
    {new, prev, release: [[source, series], ...]}: the listed series are read as of `new`, every other series
    as of `prev` (if archived then, else `new`)."""
    if 'cfg' not in _OVR:
        f = os.environ.get('GDPNOW_OVERRIDE')
        _OVR['cfg'] = json.load(open(f)) if f else None
        if _OVR['cfg']:
            _OVR['rel'] = {tuple(x) for x in _OVR['cfg']['release']}
            _OVR['prev'] = None
    return _OVR['cfg']


def _prev_keys(con):
    if _OVR['prev'] is None:
        r = con.execute('SELECT DISTINCT source, series FROM raw_pulls WHERE as_of = ?', [_OVR['cfg']['prev']]).fetchall()
        _OVR['prev'] = set(r)
    return _OVR['prev']


def _as_of_for(con, source, series, asof):
    """The archive date to read (source, series) from."""
    c = _override()
    if not c:
        return str(asof)
    if (source, series) in _OVR['rel']:
        return c['new']
    return c['prev'] if (source, series) in _prev_keys(con) else c['new']


def _as_of_for_table(con, key, asof):
    c = _override()
    if not c:
        return str(asof)
    if any(sr == 'bea' and se.startswith(key + '|') for sr, se in _OVR['rel']):
        return c['new']
    return c['prev'] if any(sr == 'bea' and se.startswith(key + '|') for sr, se in _prev_keys(con)) else c['new']


def _archived(con, source, series, asof):
    if not store.table_exists(con, 'raw_pulls'):
        return None
    asof = _as_of_for(con, source, series, asof)
    if REFRESH and (source, series, str(asof)) not in _SEEN:
        _SEEN.add((source, series, str(asof)))
        return None
    df = store.query(con, 'SELECT date, value FROM raw_pulls WHERE source = ? AND series = ? AND as_of = ?',
                     (source, series, str(asof)))
    if df.empty:
        return None
    s = pd.Series(df.value.to_numpy(), index=pd.to_datetime(df.date)).sort_index()
    return s


def _archive(con, source, series, asof, s):
    if os.environ.get('GDPNOW_OVERRIDE'):       # release-effect runs read mixed vintages: never write the shared store
        return
    df = pd.DataFrame({'source': source, 'series': series, 'as_of': str(asof), 'retrieved_at': dt.datetime.now(),
                       'date': s.index, 'value': s.to_numpy()})
    store.replace_rows(con, 'raw_pulls', df, {'source': source, 'series': series, 'as_of': str(asof)})


class PastVintageError(RuntimeError):
    """A current-vintage-only source was asked for another vintage than the build's own as-of date."""


_BUILD = {'asof': None}


def _day(asof):
    return pd.Timestamp(str(asof)).date().isoformat()


def begin_build(asof):
    """Record the as-of date of the input build in progress (public_monthly.Ctx). Readers of primary-source files then refuse
    any other date: see current_vintage_only."""
    _BUILD['asof'] = _day(asof)


def current_vintage_only(source, series, asof):
    """Guard for the readers of primary-source files (census_bulk, bls_flat, bea_bulk, bea_trade, bea_vehicles, fed_g17, BEA
    tables). Those files carry only the vintage current on the download day, so during a build they serve only the build's own
    as-of date. A request for another date (e.g. "as known a month earlier" for a revision term) would silently get today's data,
    which is how the retail revision terms were zero from 2026-10-06 to 2026-11-19 (PR 81). It raises instead. Use alfred() for an
    earlier vintage, after checking that FRED's copy of the series equals the primary source (FRED rounds BEA values and some of
    its mirrors differ; DESIGN.md, 2026-10-06). A whole build for a past date (backdated recompute, README quick start) is not
    affected: its readers are all asked for that date. Outside a build (tests, tools) nothing is checked."""
    b = _BUILD['asof']
    if b is not None and _day(asof) != b:
        raise PastVintageError(
            f'{source} {series}: asked for the vintage of {asof} during the build as of {b}, but this source holds only the '
            f'current vintage, so it would return today\'s data. Use public_data.alfred() for an earlier vintage (check that '
            f'FRED\'s copy equals the primary source first).')


def fred(con, series_id, asof, refresh=False):
    """Observations of a FRED series as known on `asof` (ALFRED real-time period). Series listed in
    config/bls_series.toml come from BLS's flat files (gdpnow/bls_flat.py), those in config/census_series.toml from Census's bulk files (gdpnow/census_bulk.py); BEA tables come from BEA's bulk files (gdpnow/bea_bulk.py)."""
    from . import bea_bulk, bea_trade, bea_vehicles, bls_flat, census_bulk, fed_g17
    if bls_flat.covers(series_id):
        return bls_flat.series(con, series_id, asof)
    if census_bulk.covers(series_id):
        return census_bulk.series(con, series_id, asof)
    if bea_bulk.covers(series_id):
        return bea_bulk.series(con, series_id, asof)
    if bea_trade.covers(series_id):
        return bea_trade.series(con, series_id, asof)
    if bea_vehicles.covers(series_id):
        return bea_vehicles.series(con, series_id, asof)
    if fed_g17.covers(series_id):
        return fed_g17.series(con, series_id, asof)
    if not refresh:
        s = _archived(con, 'fred', series_id, asof)
        if s is not None:
            return s
    s = _alfred_get(series_id, asof)
    _archive(con, 'fred', series_id, asof, s)
    return s


def alfred(con, series_id, asof):
    """Observations of a FRED series as known on a past date `asof`, always from ALFRED, never from a primary-source file.

    The bulk files (census_bulk, bls_flat, bea_bulk, ...) carry only the vintage current on the download day, so `fred()` returns
    today's data whatever `asof` it is given for a series they cover. Use this for an earlier vintage (e.g. the previous-vintage
    retail series of the revision terms, IMPLEMENTATION.md DD6). Archived as source 'alfred' under `asof` itself: a past ALFRED
    vintage never changes, so it is read back exactly (not through the mixed-vintage override, which remaps run dates) and the
    daily refresh does not re-download it."""
    if store.table_exists(con, 'raw_pulls'):
        df = store.query(con, "SELECT date, value FROM raw_pulls WHERE source = 'alfred' AND series = ? AND as_of = ?",
                         (series_id, str(asof)))
        if not df.empty:
            return pd.Series(df.value.to_numpy(), index=pd.to_datetime(df.date)).sort_index()
    s = _alfred_get(series_id, asof, current_fallback=False)
    if s.empty:
        raise RuntimeError(f'ALFRED returned no observations for {series_id} as of {asof}')
    _archive(con, 'alfred', series_id, asof, s)
    return s


def _alfred_get(series_id, asof, current_fallback=True):
    """FRED observations with real-time period `asof`. With `current_fallback`, a series without usable real-time history
    (e.g. licensed NAR data) falls back to the current vintage; without it the error is raised."""
    q = dict(series_id=series_id, api_key=os.environ['FRED_API_KEY'], file_type='json',
             realtime_start=str(asof), realtime_end=str(asof), observation_start='1947-01-01')
    try:
        d = _get(FRED + 'series/observations?' + urllib.parse.urlencode(q))
    except Exception:
        if not current_fallback:
            raise
        q.pop('realtime_start'), q.pop('realtime_end')
        d = _get(FRED + 'series/observations?' + urllib.parse.urlencode(q))
    obs = [(o['date'], float(o['value'])) for o in d.get('observations', []) if o['value'] not in ('.', '')]
    return pd.Series({pd.Timestamp(a): b for a, b in obs}, dtype=float).sort_index()


def fred_info(series_id):
    q = dict(series_id=series_id, api_key=os.environ['FRED_API_KEY'], file_type='json')
    try:
        d = _get(FRED + 'series?' + urllib.parse.urlencode(q), tries=1)
    except Exception:
        return {}
    return d.get('seriess', [{}])[0]


def fred_search(text, limit=10):
    q = dict(search_text=text, api_key=os.environ['FRED_API_KEY'], file_type='json', limit=limit,
             order_by='popularity')
    d = _get(FRED + 'series/search?' + urllib.parse.urlencode(q))
    return [(s['id'], s['title'], s['frequency_short'], s['observation_end'], s.get('seasonal_adjustment_short'))
            for s in d.get('seriess', [])]


def bea_table(con, dataset, table, frequency, asof, refresh=False):
    """All lines of a BEA NIPA / underlying-detail table (current vintage, from BEA's bulk files; archived under `asof`).
    Returns DataFrame indexed by period end with columns 'line|description'."""
    key = f'{dataset}:{table}:{frequency}'
    current_vintage_only('bea', key, asof)
    if REFRESH and (key, str(asof)) not in _SEEN:
        _SEEN.add((key, str(asof)))
        refresh = True
    if not refresh and store.table_exists(con, 'raw_pulls'):
        df = store.query(con, "SELECT series, date, value FROM raw_pulls WHERE source = 'bea' AND series LIKE ? AND as_of = ?",
                         (key + '|%', _as_of_for_table(con, key, asof)))
        if not df.empty:
            w = df.pivot(index='date', columns='series', values='value')
            w.index = pd.to_datetime(w.index)
            w.columns = [c[len(key) + 1:] for c in w.columns]
            return w.sort_index()
    from . import bea_bulk
    df = bea_bulk.table(table, frequency)
    if dataset != 'NIPA':          # the API path asked underlying-detail tables from 1959 on
        df = df[df.date >= '1959-01-01']
    df = df.drop_duplicates(['series', 'date'])
    for ser, g in df.groupby('series'):
        _archive(con, 'bea', f'{key}|{ser}', asof, pd.Series(g.value.to_numpy(), index=g.date))
    w = df.pivot(index='date', columns='series', values='value')
    return w.sort_index()

