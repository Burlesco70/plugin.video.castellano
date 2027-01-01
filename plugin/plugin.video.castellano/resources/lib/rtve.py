# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Burlesco70
# Castellano - TV spagnola. GNU GPL v3 - vedi file LICENSE.
"""
Supporto per i canali in diretta di RTVE Play (rtve.es/play).

Come funziona la risoluzione (verificato sulle API pubbliche di RTVE):
  1. Ogni canale in diretta ha un "player id" numerico (La 1=1, La 2=2,
     Teledeporte=3, 24h=4, Clan=558, ...).
  2. L'endpoint pubblico
        https://api.rtve.es/api/lives/broadcasts/{player_id}.json
     restituisce il campo "idGolumi" (es. "rtvesec/la2/la2_main_").
  3. Lo stream HLS si ottiene come:
        https://rtvelivestream.rtve.es/{idGolumi}dvr.m3u8

Nota importante sul geoblock:
  I flussi rtvelivestream.rtve.es sono soggetti a geolocalizzazione: fuori
  dalla Spagna molti canali rispondono HTTP 451. Alcuni contenuti (sport,
  ecc.) possono richiedere login e/o DRM. Il login RTVE viene gestito qui
  come cookie di sessione opzionale: se il tuo IP puo' vedere i canali sul
  sito, il plugin li riproduce; altrimenti vanno usati da rete spagnola/VPN.
"""

import requests
import xbmcaddon

_ADDON = None  # inizializzato pigromente per evitare crash su Android
               # durante il caricamento dell'add-on prima che sia registrato

def _addon():
    global _ADDON
    if _ADDON is None:
        _ADDON = xbmcaddon.Addon()
    return _ADDON

USER_AGENT = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
    '(KHTML, like Gecko) Chrome/120.0 Safari/537.36'
)

SESSION = requests.Session()
SESSION.headers.update({
    'User-Agent': USER_AGENT,
    'Accept': 'application/json, text/plain, */*',
})

STREAM_BASE = 'https://rtvelivestream.rtve.es/'
BROADCASTS_API = 'https://api.rtve.es/api/lives/broadcasts/{0}.json'
# Endpoint di riserva (usati anche da Vaquexflix e dal sito rtve.es/play):
# dal canale lineare si ricava l'idAsset della diretta corrente, da riprodurre
# con ztnr.rtve.es (che reindirizza 302 al master HLS reale).
DIRECTOS_API = 'https://api.rtve.es/api/lives/directos.json'
ZINR_API = 'https://ztnr.rtve.es/ztnr/{0}.m3u8'

# Canali lineari in diretta. "id" = player id usato dalle API broadcasts.
RTVE_CHANNELS = [
    {'id': '1',   'name': 'La 1',         'slug': 'la-1', 'icon': 'https://css.rtve.es/css/rtve.directos/logos_cadenas/tv-la1_nac.png'},
    {'id': '2',   'name': 'La 2',         'slug': 'la-2', 'icon': 'https://css.rtve.es/css/rtve.directos/logos_cadenas/tv-la2_nac.png'},
    {'id': '3',   'name': 'Teledeporte',  'slug': 'tdp',  'icon': 'https://css.rtve.es/css/rtve.directos/logos_cadenas/tv-teledeporte_nac.png'},
    {'id': '4',   'name': '24h',          'slug': '24h',  'icon': 'https://css.rtve.es/css/rtve.directos/logos_cadenas/tv-24-horas_nac.png'},
    {'id': '558', 'name': 'Clan',         'slug': 'clan', 'icon': 'https://css.rtve.es/css/rtve.directos/logos_cadenas/tv-clan_nac.png'},
]

# Fallback FAST (Samsung TV Plus / LG Channels) per i canali RTVE che su
# rtvelivestream.rtve.es sono geobloccati fuori dalla Spagna (i segmenti .ts
# rispondono HTTP 403). Questi feed FAST non sono geobloccati e usano lo stesso
# segnale lineare. La variante e' un HLS diretto con parametri device nel
# manifest: va riprodotto con ffmpegdirect (non con InputStream Adaptive, che
# non inoltra i parametri dei segmenti). risolta da Vaquexflix.
#
# Il valore e' il network_id Ottera: la playlist viene risolta dinamicamente
# perche' lo stream id cambia nel tempo (gli URL statici scadono con HTTP 400).
FAST_FALLBACK = {
    'la-1': '15619',
    'la-2': '15618',
    'tdp': '15601',
    '24h': '15621',
    'clan': '15620',
}

# Vecchio URL statico, tenuto solo come ultima riserva se la playlist dinamica
# non risponde piu' (i segmenti .ts sono comunque non geobloccati).
FAST_STATIC_FALLBACK = {
    'tdp': 'https://stream.ads.ottera.tv/cl/261205dca0prfhmi4s73a06uj0/1920x1080_4215200_4_f.m3u8?i=475_15601',
}

# Endpoint playlist Ottera: restituisce i variant HLS correnti per il network.
FAST_PLAYLIST_URL = 'https://stream.ads.ottera.tv/playlist.m3u8'

# Endpoint di login (best-effort). Se RTVE cambia endpoint, adeguare qui.
LOGIN_URL = 'https://api.rtve.es/api/login'


def _read_config():
    import os
    import json
    path = os.path.join(_addon().getAddonInfo('path'), 'config.json')
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {}


def get_credentials(email='', password=''):
    """Ritorna (email, password): dalle impostazioni, altrimenti da config.json."""
    if not email or not password:
        cfg = _read_config()
        email = email or cfg.get('rtve_email', '')
        password = password or cfg.get('rtve_password', '')
    return email, password


def get_channel_list():
    return RTVE_CHANNELS


def login(email, password):
    """
    Tenta il login su RTVE (best-effort).
    Ritorna True se il server imposta un cookie di sessione.

    Nota: molti canali in diretta sono riproducibili anche senza login se
    l'IP e' autorizzato. Il login serve soprattutto per contenuti on-demand.
    """
    email, password = get_credentials(email, password)
    if not email or not password:
        return False
    try:
        resp = SESSION.post(
            LOGIN_URL,
            json={'email': email, 'password': password},
            timeout=20,
            headers={'Referer': 'https://www.rtve.es/'},
        )
        return bool(resp.cookies)
    except Exception:
        return False


def _broadcast_item(player_id):
    """Item JSON del broadcast corrente per il canale (o None)."""
    try:
        resp = SESSION.get(
            BROADCASTS_API.format(player_id),
            timeout=20,
            headers={'Referer': 'https://www.rtve.es/'},
        )
        resp.raise_for_status()
        items = resp.json().get('page', {}).get('items', [])
        if items:
            return items[0]
    except Exception:
        pass
    return None


def _get_idgolumi(player_id):
    """Legge idGolumi dall'endpoint broadcasts per il canale."""
    it = _broadcast_item(player_id)
    if it and it.get('idGolumi'):
        return it['idGolumi']
    return None


def _get_idasset(player_id):
    """Legge idAsset dall'endpoint broadcasts per il canale."""
    it = _broadcast_item(player_id)
    if it and it.get('idAsset'):
        return str(it['idAsset'])
    return None


def _get_idasset_from_directos(player_id):
    """Risoluzione di riserva via /lives/directos.json (canale lineare).

    Usata anche da Vaquexflix: dal feed dei canali lineari si trova la voce
    del canale (permalink == slug) e si legge il suo idAsset, che identifica
    la diretta corrente da riprodurre con ztnr.rtve.es.
    """
    slug = None
    for ch in RTVE_CHANNELS:
        if ch['id'] == player_id:
            slug = ch['slug']
            break
    if not slug:
        return None
    try:
        resp = SESSION.get(
            DIRECTOS_API,
            timeout=20,
            headers={'Referer': 'https://www.rtve.es/'},
        )
        resp.raise_for_status()
        items = resp.json().get('page', {}).get('items', [])
        for it in items:
            if it.get('permalink') == slug and it.get('idAsset'):
                return str(it['idAsset'])
    except Exception:
        pass
    return None


def _candidates(player_id):
    """Coppie (url, mime) candidate per il canale, in ordine di preferenza."""
    out = []
    # 1) via idGolumi (rtvelivestream, variante DVR con restart/timeshift)
    idgolumi = _get_idgolumi(player_id)
    if idgolumi:
        out.append((STREAM_BASE + idgolumi + 'dvr.m3u8',
                    'application/vnd.apple.mpegurl'))
    # 2) via idAsset del broadcast -> ztnr (redirect 302 al master reale)
    asset = _get_idasset(player_id)
    if asset:
        out.append((ZINR_API.format(asset),
                    'application/vnd.apple.mpegurl'))
    # 3) via idAsset del canale lineare (directos) -> ztnr
    asset2 = _get_idasset_from_directos(player_id)
    if asset2 and asset2 != asset:
        out.append((ZINR_API.format(asset2),
                    'application/vnd.apple.mpegurl'))
    return out


def _resolve_fast_variant(network_id):
    """Ritorna l'URL del variant FAST (1080p) corrente per il network Ottera.

    La playlist `playlist.m3u8?network_id=...` contiene i variant con lo
    stream id aggiornato: va scelta la banda piu' alta (1080p) e restituita
    al chiamante, che ne verifica il primo segmento reale.
    """
    from urllib.parse import urljoin as _urljoin

    params = {
        'network_id': str(network_id),
        'avod': '1',
        'coppa': '0',
        'td': '6',
        'is_lat': 'IT',
        'dnt': '0',
        'us_privacy': '1YNN',
        'did': '0000',
        'ip': '0.0.0.0',
        'ua': 'Mozilla',
        'ifa_type': '0',
        'app_bundle': 'com.kodi',
    }
    try:
        resp = SESSION.get(
            FAST_PLAYLIST_URL,
            params=params,
            timeout=20,
            headers={'Referer': 'https://www.rtve.es/'},
        )
        resp.raise_for_status()
        if '#EXTM3U' not in resp.text[:64].upper():
            return None
        best_url = None
        best_bw = -1
        lines = resp.text.splitlines()
        for i, line in enumerate(lines):
            line = line.strip()
            if not line.startswith('#EXT-X-STREAM-INF'):
                continue
            bw = 0
            for part in line.split(':', 1)[-1].split(','):
                if part.strip().startswith('BANDWIDTH='):
                    try:
                        bw = int(part.split('=', 1)[1].strip())
                    except ValueError:
                        bw = 0
                    break
            for nxt in lines[i + 1:]:
                nxt = nxt.strip()
                if nxt and not nxt.startswith('#'):
                    if bw > best_bw:
                        best_bw = bw
                        best_url = _urljoin(resp.url, nxt)
                    break
        return best_url
    except Exception:
        return None


def _probe_segments(url):
    """True se il manifest HLS e il suo primo segmento video rispondono 200.

    Non basta che il manifest carichi: fuori dalla Spagna i canali RTVE
    servono il manifest ma negano i segmenti (HTTP 403 'Geoblock'). Qui
    verifichiamo il primo segmento video reale, cosi' da scartare i flussi
    geobloccati e passare al fallback FAST.

    Attenzione: nei manifest RTVE la prima URI non commentata e' spesso una
    traccia sottotitoli (es. *_es.m3u8) che non contiene segmenti .ts. Va
    ignorata, altrimenti un canale non geobloccato verrebbe scartato.
    """
    import re as _re
    from urllib.parse import urljoin as _urljoin

    def _first_ts(manifest_url, depth=0):
        """Ritorna l'URL del primo segmento .ts del primo variant video."""
        if depth > 3:
            return None
        r = SESSION.get(manifest_url, timeout=15, allow_redirects=True,
                        headers={'Referer': 'https://www.rtve.es/'})
        if r.status_code != 200 or '#EXTM3U' not in r.text[:64].upper():
            return None
        base = r.url
        for line in r.text.splitlines():
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            nxt = _urljoin(base, line)
            low = nxt.lower()
            # salta le tracce sottotitoli: non hanno segmenti video
            if '.m3u8' in low and not any(
                    x in low for x in ('_es.m3u8', '_en.m3u8', '_gl.m3u8',
                                       '_ca.m3u8', '_eu.m3u8', '/sub', 'subtitle')):
                got = _first_ts(nxt, depth + 1)
                if got:
                    return got
                continue
            if '.ts' in low:
                return nxt
        return None

    try:
        seg_url = _first_ts(url)
        if not seg_url:
            return False, url
        rs = SESSION.get(seg_url, timeout=15, allow_redirects=True,
                         headers={'Referer': 'https://www.rtve.es/'})
        return (rs.status_code in (200, 206)), url
    except Exception:
        return False, url


def resolve_stream(channel_id, email='', password=''):
    """
    Risolve l'URL HLS (.m3u8) del canale in diretta.

    Prova in ordine le catene note (idGolumi DVR, idAsset via ztnr, canale
    lineare via directos) e restituisce il primo URL il cui manifest E il cui
    primo segmento rispondono (esclude i flussi geobloccati fuori dalla
    Spagna). Se nessuno e' riproducibile, usa il fallback FAST (non geobloccato)
    quando disponibile. Ritorna (url, engine) dove engine = 'hls' | 'ffmpegdirect',
    oppure (None, None).
    """
    player_id = None
    slug = None
    for ch in RTVE_CHANNELS:
        if ch['id'] == channel_id or ch['slug'] == channel_id:
            player_id = ch['id']
            slug = ch['slug']
            break
    if player_id is None:
        return None, None

    for url, _mime in _candidates(player_id):
        ok, final = _probe_segments(url)
        if ok:
            return final, 'hls'

    # Fallback FAST non geobloccato (stesso segnale, via Samsung/LG FAST).
    # Prima la playlist dinamica (stream id sempre valido), poi l'URL statico.
    fast = FAST_FALLBACK.get(slug)
    if fast:
        dynamic = _resolve_fast_variant(fast)
        if dynamic:
            ok, final = _probe_segments(dynamic)
            if ok:
                return final, 'ffmpegdirect'
            # se il probe fallisce ma il manifest risponde, lascio tentare
            return dynamic, 'ffmpegdirect'
    static = FAST_STATIC_FALLBACK.get(slug)
    if static:
        ok, final = _probe_segments(static)
        if ok:
            return final, 'ffmpegdirect'
        # se il probe fallisce ma il manifest risponde, lascio comunque tentare
        return static, 'ffmpegdirect'

    return None, None
