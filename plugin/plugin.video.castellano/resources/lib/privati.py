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
import time
from urllib.parse import urljoin, urlsplit

import netutil

API_BASE = 'https://syntorq.com/api/channels/stream/%s'

# User-Agent Android: lo stesso che Vaqueflix (syntorq/iptvpanel) usa
# per ottenere e riprodurre questi feed; va passato anche al player.
UA = ('Mozilla/5.0 (Linux; Android 14; Mobile) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36')

# secondi massimi per la risoluzione di un canale (API + probe candidati)
RESOLVE_DEADLINE = 15

# canale: nome pulito (senza simboli del catalogo), gruppo, logo e id
# candidati in ordine di preferenza (verifiche con /api/search + probe;
# gli id duplicati in catalogo ruotano, il resolver li prova tutti).
CHANNELS = [
    {'name': 'Antena 3', 'group': 'Atresmedia',
     'logo': 'https://upload.wikimedia.org/wikipedia/commons/thumb/8/89/Logo_Antena_3_2025_%28Naranja%29.svg/960px-Logo_Antena_3_2025_%28Naranja%29.svg.png',
     # prima i candidati .ts (player nativo, fluidi; 217099 e' molto
     # piu' veloce del panel HLS di 250091, che laggava), HLS in coda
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
     # i .ts di questo canale vengono chiusi dal server dopo ~15-25 MB
     # (20-30 s): i candidati HLS vanno provati prima, .ts solo fallback
     'prefer_hls': True,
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
    Ritorna (status, bytes) letti fino a `limit`, o (None, b'') su errore."""
    headers = {'User-Agent': UA}
    if range_header:
        headers['Range'] = 'bytes=0-%d' % (limit - 1)
    try:
        resp = netutil.request('GET', url, headers=headers, timeout=timeout,
                               retries=0, stream=True)
    except Exception:
        return None, b''
    try:
        if resp.status_code not in (200, 206):
            return resp.status_code, b''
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
        return resp.status_code, b''.join(chunks)[:limit]
    except Exception:
        return None, b''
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
    livello variant (master -> media playlist)."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return False
    status, data = _fetch(url, timeout=min(5, remaining))
    if status not in (200, 206) or not _is_manifest(data):
        return False
    text = data.decode('utf-8', 'ignore')
    uri = _first_uri(text, url)
    if uri and '.m3u8' in urlsplit(uri).path.lower():
        # master playlist: scendi nella prima variante
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        status, data = _fetch(uri, timeout=min(5, remaining))
        if status not in (200, 206) or not _is_manifest(data):
            return False
        uri = _first_uri(data.decode('utf-8', 'ignore'), uri)
        url = uri
    if not uri:
        return False
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return False
    status, data = _fetch(uri, timeout=min(5, remaining), limit=1024,
                          range_header=True)
    return status in (200, 206) and bool(data)


def _probe_candidate(url, deadline):
    """Classifica un candidato: 'hls', 'ts' o None (non riproducibile).
    Un URL .ts puo' restituire in realta' un manifest: in tal caso vale
    come HLS (stesso trucco di Vaqueflix ``_probe_ts_or_manifest``)."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    status, data = _fetch(url, timeout=min(4, remaining), limit=1024,
                          range_header=True)
    if status not in (200, 206) or not data:
        return None
    if _is_manifest(data):
        return 'hls' if _probe_hls(url, deadline) else None
    if _is_ts(data):
        return 'ts'
    # un .m3u8 puo' non iniziare con #EXTM3U nel primo byte per colpa del
    # Range: riprova col probe HLS completo prima di scartarlo
    if '.m3u8' in urlsplit(url).path.lower() and _probe_hls(url, deadline):
        return 'hls'
    return None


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
    return out, ''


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
        if channel.get('prefer_hls'):
            # HLS prima (se reggono il probe), .ts grezzi in coda
            urls = ([u for u in urls if '.m3u8' in urlsplit(u).path.lower()] +
                    [u for u in urls if '.m3u8' not in urlsplit(u).path.lower()])
        for url in urls:
            if time.monotonic() >= deadline:
                break
            tried_hosts.append(_host(url))
            kind = _probe_candidate(url, deadline)
            if kind:
                return url, kind, ''
        last_err = 'nessun candidato raggiungibile (%s)' % (
            ', '.join(sorted(set(tried_hosts[:3]))))
    return None, None, ('Impossibile ottenere uno stream funzionante per '
                        '"%s": %s. Feed sperimentale di terze parti, '
                        'riprova piu tardi.' % (name, last_err or 'timeout'))
