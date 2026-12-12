# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Burlesco70
# Castellano - TV spagnola. GNU GPL v3 - vedi file LICENSE.
"""Canali privati spagnoli in diretta (SPERIMENTALE).

Atresmedia (Antena 3, La Sexta, Neox, Nova, Mega) e Mediaset Espana
(Telecinco, Cuatro, Boing, FDF, Energy, Divinity, Be Mad).

Come Vaqueflix, gli stream NON sono quelli ufficiali (Atresplayer e
Mitele richiedono account, sono geobloccati/DRM e non riproducibili con
Kodi base): vengono risolti a runtime dall'API pubblica NOVA
(https://syntorq.com/api/), che per ogni id canale restituisce un
primary_url piu' backup_url. Sono restream di terze parti, spesso
http:// con credenziali nel path e host che ruotano: la disponibilita'
e' variabile e si applicano i termini dei rispettivi titolari. Per
questo il resolver prova in ordine i candidati e verifica il PRIMO
segmento reale (manifest HLS + segmento, oppure sync MPEG-TS), scartando
feed morti/401/403 prima di passarli al player.

Gli URL completi (con le credenziali nel path) non vanno mai loggati
per intero ne' salvati nelle impostazioni: gli errori riportano solo
l'hostname. Nessun import xbmc*: il modulo e' testabile fuori da Kodi.
"""

import ipaddress
import json
import re
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urljoin, urlsplit, urlunsplit

import requests

import netutil

API_BASE = 'https://syntorq.com/api/channels/stream/%s'

# User-Agent Android: lo stesso che Vaqueflix (syntorq/iptvpanel) usa
# per ottenere e riprodurre questi feed; va passato anche al player.
UA = ('Mozilla/5.0 (Linux; Android 14; Mobile) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36')

# budget totale per la risoluzione di un canale (API + probe candidati)
RESOLVE_DEADLINE = 40
# budget per SINGOLO candidato: un host morto/lento non deve poter
# bruciare l'intera deadline impedendo di raggiungere i fallback
# (era il bug di Cuatro in v1.2.4/1.2.5: 5 HLS lenti esaurivano i 15 s
# prima del .ts che rispondeva in 0,5 s)
PROBE_BUDGET = 5
# secondi massimi spesi nella fase HLS di un singolo id prima di
# passare ai .ts dello stesso id
HLS_PHASE_BUDGET = 12

# canale: nome pulito (senza simboli del catalogo), gruppo, logo e id
# candidati in ordine di preferenza (verifiche con /api/search + probe;
# gli id duplicati in catalogo ruotano, il resolver li prova tutti).
CHANNELS = [
    {'name': 'Antena 3', 'group': 'Atresmedia',
     'logo': 'https://upload.wikimedia.org/wikipedia/commons/thumb/8/89/Logo_Antena_3_2025_%28Naranja%29.svg/960px-Logo_Antena_3_2025_%28Naranja%29.svg.png',
     'ids': [217099, 312649, 250091, 312618]},
    {'name': 'La Sexta', 'group': 'Atresmedia',
     'logo': 'https://i.imgur.com/aKV5voq.png',
     'ids': [217451, 312625]},
    {'name': 'Neox', 'group': 'Atresmedia',
     'logo': 'https://raw.githubusercontent.com/tv-logo/tv-logos/refs/heads/main/countries/spain/neox-es.png',
     'ids': [254094]},
    {'name': 'Nova', 'group': 'Atresmedia',
     'logo': 'https://raw.githubusercontent.com/tv-logo/tv-logos/refs/heads/main/countries/spain/nova-es.png',
     'ids': [272160]},
    {'name': 'Mega', 'group': 'Atresmedia',
     'logo': 'https://i.imgur.com/Udrt2eK.png',
     'ids': [239928]},
    {'name': 'Telecinco', 'group': 'Mediaset',
     'logo': 'https://i.imgur.com/ZDenyAE.png',
     'ids': [217743, 309064]},
    {'name': 'Cuatro', 'group': 'Mediaset',
     'logo': 'https://syntorq.com/logos/14b7e255f90b612ef0c03cddd0153228581714b9.webp',
     # HLS (inclusi i gemelli .m3u8 dei .ts) provati per primi da
     # resolve() per tutti i canali: i .ts grezzi vengono chiusi dai
     # panel dopo ~15-45 s, gli HLS via proxy di refresh reggono
     'ids': [251435]},
    {'name': 'Boing', 'group': 'Mediaset',
     'logo': 'https://i.imgur.com/nUYuCAP.png',
     'ids': [312709, 236868]},
    {'name': 'FDF', 'group': 'Mediaset',
     'logo': 'https://raw.githubusercontent.com/tv-logo/tv-logos/refs/heads/main/countries/spain/fdf-es.png',
     'ids': [252083]},
    {'name': 'Energy', 'group': 'Mediaset',
     'logo': 'https://raw.githubusercontent.com/tv-logo/tv-logos/refs/heads/main/countries/spain/energy-es.png',
     'ids': [279035]},
    {'name': 'Divinity', 'group': 'Mediaset',
     'logo': 'https://i.imgur.com/o7fvEr6.png',
     'ids': [301612]},
    {'name': 'Be Mad', 'group': 'Mediaset',
     'logo': 'https://upload.wikimedia.org/wikipedia/commons/thumb/7/70/Be_Mad_TV.svg/500px-Be_Mad_TV.svg.png',
     'ids': [259819]},
]


def get_channels():
    return CHANNELS


def headers_string():
    """Header per inputstream.adaptive/ffmpegdirect (come telemadrid)."""
    return 'User-Agent=%s' % UA


def _host(url):
    try:
        return urlsplit(url).hostname or '?'
    except Exception:
        return '?'


def _candidate_ok(url):
    """True se l'URL e' un candidato accettabile: http(s) valido secondo
    netutil (niente userinfo ne' '|'), path HLS/TS, lunghezza ragionevole
    e, se l'host e' un IP letterale, indirizzo globale (niente SSRF verso
    la LAN come in Vaqueflix ``_public_channel_url``)."""
    if not isinstance(url, str) or len(url) > 4096:
        return False
    if not netutil.is_valid_url(url):
        return False
    path = urlsplit(url).path.lower()
    if '.m3u8' not in path and not path.endswith('.ts'):
        return False
    try:
        ip = ipaddress.ip_address(urlsplit(url).hostname or '')
    except ValueError:
        return True  # hostname DNS: netutil.validate_url lo ha gia' accettato
    return ip.is_global


def _fetch(url, timeout, limit=65536, range_header=False):
    """GET con UA Android (niente retry: il probe deve essere rapido).
    Ritorna (status, bytes, url_finale) letti fino a `limit`, o
    (None, b'', url) su errore. `url_finale` e' l'URL DOPO i redirect:
    i panel con redirect auth/token spostano la playlist sotto un
    altro path (es. /auth/<token>/x.m3u8) e i segmenti relativi vanno
    risolti contro QUELLO, non contro l'origine (contro l'origine:
    404/403; verificato su camps.ink/dnsvod, 2026-12-12)."""
    headers = {'User-Agent': UA}
    if range_header:
        headers['Range'] = 'bytes=0-%d' % (limit - 1)
    try:
        resp = netutil.request('GET', url, headers=headers, timeout=timeout,
                               retries=0, stream=True)
    except Exception:
        return None, b'', url
    try:
        if resp.status_code not in (200, 206):
            return resp.status_code, b'', resp.url or url
        # lettura limitata a chunk: MAI resp.content sugli stream live
        # (i feed .ts sono infiniti e lo scaricherebbero tutto)
        chunks = []
        total = 0
        for chunk in resp.iter_content(chunk_size=1024):
            if not chunk:
                continue
            chunks.append(chunk)
            total += len(chunk)
            if total >= limit:
                break
        return resp.status_code, b''.join(chunks)[:limit], resp.url or url
    except Exception:
        return None, b'', url
    finally:
        try:
            resp.close()
        except Exception:
            pass


def _is_ts(data):
    """Sync MPEG-TS: byte 0x47 a inizio pacchetto e a 188/376."""
    if len(data) >= 377 and data[0] == 0x47 and data[188] == 0x47 \
            and data[376] == 0x47:
        return True
    return False


def _is_manifest(data):
    return data.lstrip(b'\xef\xbb\xbf \r\n').startswith(b'#EXTM3U')


def _first_uri(playlist_text, base_url):
    """Prima riga URI di una playlist (variante o segmento), assoluta."""
    for line in playlist_text.splitlines():
        line = line.strip()
        if line and not line.startswith('#'):
            return urljoin(base_url, line)
    return ''


def _probe_hls(url, deadline):
    """True se il manifest risponde ed e' raggiungibile il primo
    segmento reale (come rtve._probe_segments): segue al massimo un
    livello variant (master -> media playlist). Gli URI relativi sono
    risolti contro l'URL finale post-redirect (vedi _fetch): contro
    l'origine i segmenti dei panel auth/token danno 404/403. Il
    segmento e' provato SENZA Range: alcuni panel lo rifiutano o
    rispondono 206 con corpi non utilizzabili dal probe."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return False
    status, data, final_url = _fetch(url, timeout=min(3, remaining))
    if status not in (200, 206) or not _is_manifest(data):
        return False
    text = data.decode('utf-8', 'ignore')
    uri = _first_uri(text, final_url)
    if uri and '.m3u8' in urlsplit(uri).path.lower():
        # master playlist: scendi nella prima variante
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        status, data, final_url = _fetch(uri, timeout=min(3, remaining))
        if status not in (200, 206) or not _is_manifest(data):
            return False
        uri = _first_uri(data.decode('utf-8', 'ignore'), final_url)
    if not uri:
        return False
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return False
    status, data = _fetch(uri, timeout=min(3, remaining), limit=65536)[:2]
    if status not in (200, 206) or not data:
        return False
    # un segmento .ts deve avere la sync TS; altri tipi (fMP4 ecc.)
    # si accettano sulla base dei byte ricevuti
    if urlsplit(uri).path.lower().endswith('.ts') and len(data) >= 377:
        return _is_ts(data)
    return True


def _probe_candidate(url, deadline):
    """Classifica un candidato: 'hls', 'ts' o None (non riproducibile).
    Un URL .ts puo' restituire in realta' un manifest: in tal caso vale
    come HLS (stesso trucco di Vaqueflix ``_probe_ts_or_manifest``).
    Per gli .m3u8 si va dritti al probe HLS completo (niente Range sul
    manifest: puo' troncarlo o farlo rifiutare dal panel)."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    if '.m3u8' in urlsplit(url).path.lower():
        return 'hls' if _probe_hls(url, deadline) else None
    status, data = _fetch(url, timeout=min(3, remaining), limit=1024,
                          range_header=True)[:2]
    if status not in (200, 206) or not data:
        return None
    if _is_manifest(data):
        return 'hls' if _probe_hls(url, deadline) else None
    if _is_ts(data):
        return 'ts'
    return None


def _twin_url(url):
    """Gemello Xtream .ts<->.m3u8 dello stesso URL (stesso path con
    estensione scambiata, query conservata), o '' se non applicabile.
    I panel Xtream servono lo stesso canale su entrambi gli endpoint:
    il .m3u8 (via proxy di refresh) resta su oltre 100 s, il .ts grezzo
    viene chiuso dal server dopo ~15-45 s / 10-40 MB (misurato su
    Telecinco e Cuatro, 2026-12-12)."""
    parts = urlsplit(url)
    path = parts.path.lower()
    if path.endswith('.ts'):
        new_path = parts.path[:-3] + '.m3u8'
    elif path.endswith('.m3u8'):
        new_path = parts.path[:-5] + '.ts'
    else:
        return ''
    return urlunsplit((parts.scheme, parts.netloc, new_path,
                       parts.query, parts.fragment))


def _channel_candidates(channel_id, deadline):
    """(urls, errore): primary + backup dall'API, filtrati e deduplicati."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return [], 'timeout'
    try:
        text = netutil.get_text(API_BASE % channel_id,
                                timeout=min(10, remaining), retries=0,
                                headers={'Accept': 'application/json'})
        data = json.loads(text)
    except Exception as exc:
        return [], 'API non raggiungibile (%s)' % type(exc).__name__
    if not isinstance(data, dict) or data.get('is_iframe'):
        return [], 'risposta API non valida'
    urls = [data.get('primary_url')]
    for entry in (data.get('backup_urls') or [])[:20]:
        urls.append(entry.get('url') if isinstance(entry, dict) else entry)
    seen, out = set(), []
    for url in urls:
        if url and url not in seen and _candidate_ok(url):
            seen.add(url)
            out.append(url)
        if len(out) >= 10:  # cap per id: oltre, il probe diventa troppo lento
            break
    # gemelli .ts<->.m3u8: aggiungi per ogni candidato anche l'endpoint
    # gemello (se non gia' presente), subito dopo l'originale
    expanded, keys = [], set()
    for url in out:
        for cand in (url, _twin_url(url)):
            if not cand:
                continue
            p = urlsplit(cand)
            key = (p.netloc, re.sub(r'\.(ts|m3u8)$', '', p.path.lower()),
                   p.query)
            if key not in keys:
                keys.add(key)
                expanded.append(cand)
    return expanded, ''


# ---------------------------------------------------------------------------
# Proxy locale di refresh per le playlist HLS con redirect "auth/token".
#
# Alcuni panel (es. dnsvod per Cuatro) rispondono alla playlist con un
# redirect a un URL /auth/...?token=... a vita breve: i player seguono il
# redirect e riusano quell'URL per il refresh periodico, che dopo ~20 s
# va in 404 e la riproduzione si chiude a fine finestra DVR. Rifetchando
# invece l'URL ORIGINE a ogni richiesta di playlist si ottiene un token
# nuovo ogni volta (verificato: refresh manuali OK oltre 100 s).
# Il proxy sta in ascolto solo su 127.0.0.1, espone token opachi casuali
# e riscrive gli URL di segmenti/varianti verso se stesso; nessun relay
# arbitrario: gli upstream sono solo quelli restituiti dal resolver qui.
# ---------------------------------------------------------------------------

_ACTIVE_PROXY = []  # [server] al massimo uno attivo per volta


_URI_ATTR = re.compile(r'URI="([^"]+)"')


class _RefreshProxy(object):
    def __init__(self, origin_url, mode='hls'):
        self.origin = origin_url
        self.mode = mode  # 'hls': refresh playlist; 'ts': stream con riconnessione
        self.resources = {}  # token -> (url_assoluto, kind)
        self.lock = threading.Lock()
        self.server = None
        self.port = 0
        self.stop_event = threading.Event()

    # -- registrazione risorse -------------------------------------------
    def _register(self, url, kind):
        token = uuid.uuid4().hex
        with self.lock:
            self.resources[token] = (url, kind)
        return token

    def _local_url(self, absolute):
        if '.m3u8' in urlsplit(absolute).path.lower():
            token = self._register(absolute, 'variant')
            return 'http://127.0.0.1:%d/v/%s.m3u8' % (self.port, token)
        token = self._register(absolute, 'segment')
        return 'http://127.0.0.1:%d/s/%s.ts' % (self.port, token)

    def _rewrite_playlist(self, text, base_url):
        out = []
        for line in text.splitlines():
            stripped = line.strip()
            if stripped and not stripped.startswith('#'):
                line = self._local_url(urljoin(base_url, stripped))
            elif 'URI="' in line:
                # tag con URI (EXT-X-KEY/MAP/MEDIA/I-FRAME-STREAM-INF):
                # valgono le stesse regole (token/key a vita breve sui
                # panel auth) -> riscrivi anche gli attributi URI
                line = _URI_ATTR.sub(
                    lambda m: 'URI="%s"' % self._local_url(
                        urljoin(base_url, m.group(1))), line)
            out.append(line)
        return '\n'.join(out)

    def _fetch_playlist(self, url):
        """GET dell'URL origine (redirect seguiti): (status, testo_riscritto)."""
        try:
            resp = requests.get(url, headers={'User-Agent': UA}, timeout=10)
        except Exception:
            return 502, ''
        if resp.status_code != 200 or '#EXTM3U' not in resp.text:
            return resp.status_code if resp.status_code != 200 else 502, ''
        return 200, self._rewrite_playlist(resp.text, resp.url)

    def _fetch_variant(self, url):
        """Playlist variante registrata: se il suo token auth e' scaduto
        (404), riparti dall'origine: master fresco -> prima variante."""
        code, text = self._fetch_playlist(url)
        if code == 200:
            return code, text
        try:
            resp = requests.get(self.origin, headers={'User-Agent': UA},
                                timeout=10)
        except Exception:
            return code, ''
        if resp.status_code != 200 or '#EXTM3U' not in resp.text:
            return resp.status_code if resp.status_code != 200 else 502, ''
        uri = _first_uri(resp.text, resp.url)
        if uri and '.m3u8' in urlsplit(uri).path.lower():
            return self._fetch_playlist(uri)
        return 200, self._rewrite_playlist(resp.text, resp.url)

    def _fetch_segment(self, url):
        try:
            resp = requests.get(url, headers={'User-Agent': UA}, timeout=15,
                                stream=True)
        except Exception:
            return 502, b''
        if resp.status_code != 200:
            resp.close()
            return resp.status_code, b''
        try:
            chunks, total = [], 0
            for chunk in resp.iter_content(65536):
                if chunk:
                    chunks.append(chunk)
                    total += len(chunk)
                    if total >= 64 * 1024 * 1024:
                        break
            return 200, b''.join(chunks)
        except Exception:
            return 502, b''
        finally:
            resp.close()

    def _stream_ts(self, url, write):
        """Stream .ts grezzo con riconnessione: i panel chiudono la
        connessione dopo ~15-45 s (10-40 MB); una nuova GET riparte
        subito dal live edge, quindi si riapre e si continua a servire
        il client finche' non chiude lui (o il proxy viene fermato).
        `write(chunk)` ritorna False se il client e' andato via."""
        empty_rounds = 0
        while not self.stop_event.is_set() and empty_rounds < 10:
            try:
                resp = requests.get(url, headers={'User-Agent': UA},
                                    timeout=(10, 30), stream=True)
            except Exception:
                empty_rounds += 1
                time.sleep(1)
                continue
            if resp.status_code != 200:
                resp.close()
                empty_rounds += 1
                time.sleep(1)
                continue
            got = 0
            try:
                for chunk in resp.iter_content(65536):
                    if not chunk:
                        continue
                    got += len(chunk)
                    if not write(chunk) or self.stop_event.is_set():
                        return
            except Exception:
                pass
            finally:
                resp.close()
            if got:
                empty_rounds = 0  # chiusura "normale" del panel: reconnect
            else:
                empty_rounds += 1
                time.sleep(1)

    # -- avvio -------------------------------------------------------------
    def start(self):
        proxy = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *args):
                pass

            def _send(self, code, body=b'', ctype='application/octet-stream',
                      extra=None):
                self.send_response(code)
                self.send_header('Content-Type', ctype)
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Connection', 'close')
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                if self.command != 'HEAD' and body:
                    try:
                        self.wfile.write(body)
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass
                self.close_connection = True

            def _parts(self):
                path = urlsplit(self.path).path.strip('/')
                bits = path.split('/')
                if len(bits) == 2:
                    token = bits[1].rsplit('.', 1)[0]
                    return bits[0], token
                return None, None

            def _resource(self):
                kind_prefix, token = self._parts()
                if token is None:
                    return None, None, None
                with proxy.lock:
                    res = proxy.resources.get(token)
                if res is None:
                    return kind_prefix, None, None
                return kind_prefix, res[0], res[1]

            def do_HEAD(self):
                prefix, _url, kind = self._resource()
                if kind is None and prefix != 'p':
                    self._send(404)
                    return
                ctype = ('application/vnd.apple.mpegurl' if prefix in ('p', 'v')
                         else 'video/mp2t')
                self._send(200, b'', ctype)

            def do_GET(self):
                prefix, url, kind = self._resource()
                if prefix == 'p':
                    # la playlist "radice": fetch SEMPRE dall'origine,
                    # cosi' il redirect auth/token e' fresco a ogni refresh
                    code, text = proxy._fetch_playlist(proxy.origin)
                    self._send(code, text.encode('utf-8'),
                               'application/vnd.apple.mpegurl')
                    return
                if url is None:
                    self._send(404)
                    return
                if kind == 'ts':
                    # .ts grezzo: intestazioni SENZA Content-Length, poi
                    # stream continuo con riconnessioni lato proxy
                    self.send_response(200)
                    self.send_header('Content-Type', 'video/mp2t')
                    self.send_header('Connection', 'close')
                    self.send_header('Cache-Control', 'no-cache')
                    self.end_headers()
                    self.close_connection = True

                    def _write(chunk):
                        try:
                            self.wfile.write(chunk)
                            self.wfile.flush()
                            return True
                        except (BrokenPipeError, ConnectionResetError,
                                OSError):
                            return False
                    proxy._stream_ts(url, _write)
                    return
                if kind == 'variant':
                    code, text = proxy._fetch_variant(url)
                    self._send(code, text.encode('utf-8'),
                               'application/vnd.apple.mpegurl')
                    return
                code, body = proxy._fetch_segment(url)
                if code != 200:
                    self._send(code)
                    return
                range_h = self.headers.get('Range', '')
                if range_h.startswith('bytes='):
                    try:
                        start_s, end_s = range_h[6:].split('-', 1)
                        start = int(start_s or 0)
                        end = int(end_s) if end_s else len(body) - 1
                    except Exception:
                        start, end = 0, len(body) - 1
                    end = min(end, len(body) - 1)
                    if start > end:
                        self._send(416)
                        return
                    chunk = body[start:end + 1]
                    self._send(206, chunk, 'video/mp2t', {
                        'Content-Range': 'bytes %d-%d/%d' % (start, end, len(body)),
                        'Accept-Ranges': 'bytes'})
                    return
                self._send(200, body, 'video/mp2t', {'Accept-Ranges': 'bytes'})

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        thread = threading.Thread(target=self.server.serve_forever)
        thread.daemon = True
        thread.start()
        if self.mode == 'ts':
            token = self._register(self.origin, 'ts')
            return 'http://127.0.0.1:%d/t/%s.ts' % (self.port, token)
        token = self._register(self.origin, 'playlist')
        return 'http://127.0.0.1:%d/p/%s.m3u8' % (self.port, token)

    def stop(self):
        self.stop_event.set()
        try:
            if self.server is not None:
                self.server.shutdown()
                self.server.server_close()
        except Exception:
            pass


def start_local_proxy(origin_url, mode='hls'):
    """Avvia (sostituendo l'eventuale precedente) il proxy locale e
    ritorna l'URL da passare al player: mode='hls' (default) = proxy di
    refresh playlist per HLS con redirect auth/token; mode='ts' =
    stream .ts con riconnessione automatica quando il panel chiude."""
    global _ACTIVE_PROXY
    for old in _ACTIVE_PROXY:
        old.stop()
    proxy = _RefreshProxy(origin_url, mode=mode)
    local_url = proxy.start()
    _ACTIVE_PROXY = [proxy]
    return local_url


def resolve(name):
    """Risolve un canale per nome.

    Ritorna (url, kind, errore): url pronto per il player, kind in
    {'hls', 'ts'}; in caso di fallimento url/kind sono None e `errore`
    e' un messaggio per l'utente SENZA url completi (solo hostname).
    """
    channel = None
    for ch in CHANNELS:
        if ch['name'] == name:
            channel = ch
            break
    if channel is None:
        return None, None, 'Canale "%s" non trovato.' % name

    deadline = time.monotonic() + RESOLVE_DEADLINE
    last_err = ''
    tried_hosts = []
    for channel_id in channel['ids']:
        urls, err = _channel_candidates(channel_id, deadline)
        if err:
            last_err = err
            continue
        if not urls:
            last_err = 'nessun candidato valido'
            continue
        # Ordine di prova per questo id: prima TUTTI gli HLS (inclusi i
        # gemelli .m3u8 dei .ts: i .ts grezzi vengono chiusi dai panel
        # dopo ~15-45 s, gli HLS via proxy di refresh reggono), con un
        # budget per candidato e per fase; poi i .ts come fallback
        # (proxy di riconnessione in play_privati). Il budget per
        # candidato impedisce a un host lento/morto di consumare tutta
        # la deadline e di escludere i fallback successivi.
        def _is_hls(u):
            return '.m3u8' in urlsplit(u).path.lower()
        ordered = [u for u in urls if _is_hls(u)]
        hls_deadline = min(deadline, time.monotonic() + HLS_PHASE_BUDGET)
        ordered += [u for u in urls if not _is_hls(u)]
        for url in ordered:
            now = time.monotonic()
            phase_end = hls_deadline if _is_hls(url) else deadline
            if now >= phase_end or now >= deadline:
                continue
            tried_hosts.append(_host(url))
            kind = _probe_candidate(url, min(phase_end,
                                             now + PROBE_BUDGET))
            if kind:
                return url, kind, ''
        last_err = 'nessun candidato raggiungibile (%s)' % (
            ', '.join(sorted(set(tried_hosts[:3]))))
    return None, None, ('Impossibile ottenere uno stream funzionante per '
                        '"%s": %s. Feed sperimentale di terze parti, '
                        'riprova piu tardi.' % (name, last_err or 'timeout'))
