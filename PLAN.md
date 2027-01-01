# Piano: voce sperimentale canali generalisti privati spagnoli (Atresmedia + Mediaset)

## Context

In Kodi, con Vaqueflix (`plugin.video.vaquexflix` 1.3.3 in
`C:\Users\IO\AppData\Roaming\Kodi\addons\plugin.video.vaquexflix`) l'utente
vede in diretta Cuatro, Telecinco e La Sexta. Obiettivo: capire come li
ottiene e aggiungere a Castellano una voce sperimentale equivalente.

### Correzione sui gruppi

Non sono tutti Atresmedia:

- **Atresmedia**: Antena 3, La Sexta, Neox, Nova, Mega.
- **Mediaset Espana**: Telecinco, Cuatro, Boing, FDF, Energy, Divinity, Be Mad.

Portata approvata dall'utente: generalisti **e** secondari di entrambi
i gruppi, in un'unica voce sperimentale (vedi Decisioni).

## Come fa Vaqueflix (verificato su codice installato + probe dal vivo)

1. Non usa stream ufficiali Atresplayer/Mitele ne' la lista TDT per questi
   canali, e non ha URL hardcoded per loro: in `tv_en_vivo.py` i canali
   pre-caricati sono solo RTVE/Pluto/TDT; `tv_epg.py` cita i nomi solo per
   l'EPG da `tdtchannels.com/epg/TV.json`.
2. Provider **NOVA** (`nova_sources.py`), API pubblica JSON senza auth:
   `https://syntorq.com/api/`
   - catalogo: `GET /api/channels/?skip=..&limit=500&country=ES`
   - ricerca: `GET /api/search?q=<nome>` -> `channels[]` con `id`, `name`
   - stream: `GET /api/channels/stream/<id>` ->
     `{primary_url, backup_urls[{url}], channel_name, quality, is_iframe}`
3. Nel menu TV (`tv_en_vivo.resolver_canal_stream`) gli URL sono
   `novatv://<id>`; al click `nova_sources.channel_stream(id)` interroga
   l'API, prova in ordine primary + backup (max 20) con User-Agent Android,
   valida ogni candidato (`_public_channel_url`: solo http/https, path
   `.m3u8`/`.ts`, niente credenziali IP/host non validi, scarta IP privati/
   riservati) e **prova il primo segmento reale** entro deadline 15s:
   - HLS: `stream_metadata.inspect_stream`;
   - `.ts`: `_probe_ts_or_manifest` accetta manifest `#EXTM3U` oppure
     MPEG-TS (byte sync `0x47` a 0/188/376).
   Il primo candidato che risponde viene passato a Kodi con lo UA Android.
4. ID trovati nella cronologia Vaqueflix dell'utente
   (`userdata/.../plugin.video.vaquexflix/userdata.json`, `tv_historial`):
   Telecinco Spain `217743`, Cuatro `251435`, Telecinco `309064`,
   La Sexta `312625`, Antena 3 Internacional `277450`.
5. Probe dal vivo (dall'Italia) in questa sessione:
   - `GET /api/channels/stream/<id>` risponde 200 per tutti gli ID sopra
     e per Antena 3 `250091`.
   - I candidati sono **restream non ufficiali** tipo Xtream/Iptvpanel:
     `http://<host-dinamico>:<porta>/live/<user>/<pass>/<id>.ts|.m3u8`
     (spesso http in chiaro, credenziali nel path). Diversi backup
     rispondono 200 con vero MPEG-TS (`0x47...`) o manifest HLS
     (`#EXTM3U`); alcuni danno 401/403/timeout -> serve il probing.
   - Nella stessa risposta compaiono anche vecchi URL ufficiali
     (es. `a3live-lh.akamaihd.net/.../lasexta_1@35272/master.m3u8`,
     una `.mpd` su jsdelivr): provati ora danno 400/404, non sono la via.
   - Duplicati in catalogo: La Sexta ha ID `312625`, `312672`, `217451`;
     Antena 3 `250091`, `293328`, `312182`, `277450` (Internacional);
     Telecinco Spain `217743` e `309064`. Vanno scelti/verificati a
     runtime, non ciecamente.
6. Escluso TDT Channels come fonte: la lista live
   `tdtchannels.com/lists/tv.m3u8` (gia' usata da Castellano) oggi non
   contiene Antena 3/Telecinco/Cuatro/La Sexta. Ed e' filtrata GEO in
   `tdt.py::_is_geo`. Pluto/Plex/Samsung FAST di Castellano non portano
   i generalisti principali. Gli ufficiali Atresplayer/Mitele richiedono
   account/geo/DRM: non riproducibili con Kodi base (gia' documentato
   in README, sezione DRM/geoblock).

## Limiti / rischi (da accettare esplicitamente perche' "sperimentale")

- Stream di terze parti non ufficiali: affidabilita' variabile, host che
  ruotano, probabile violazione dei ToS dei titolari; uso personale,
  disclaimer in README/addon.xml. Nessun bypass DRM/account.
- Molti URL sono `http://` con user/pass nel path: non loggarli mai per
  intero (errori/messaggi solo con hostname), non salvarli in settings.
- Dipendenza da una singola API esterna (`syntorq.com`): puo' sparire o
  cambiare; la voce va isolata in un modulo proprio come gli altri
  (`telemadrid.py`, `samsung.py`) cosi' da poterla disattivare/rimuovere.

## Approach

Nuovo modulo `resources/lib/privati.py` sul modello di
`telemadrid.py`/`samsung.py`, nessun import `xbmc*` nel resolver
(cosi' da essere testabile fuori da Kodi). Voce menu unica
`Canali privati Spagna (sperimentale)`:

1. `CHANNELS`: lista curata `{name, ids:[...], logo, group}` con gruppi
   `Atresmedia` / `Mediaset`: Antena 3, La Sexta, Neox, Nova, Mega e
   Telecinco, Cuatro, Boing, FDF, Energy, Divinity, Be Mad. Per canale,
   1-2 ID candidati in ordine di preferenza (da riverificare al momento
   dell'implementazione con `/api/search?q=` + probe, perche' gli ID
   duplicati ruotano). I secondari che in catalogo ES non risultano o
   non superano il probe vengono esclusi e segnalati all'utente, non
   inseriti morti.
2. `resolve(name)`:
   - per ogni ID: `GET https://syntorq.com/api/channels/stream/<id>`
     via `netutil.request/get_text` (gia' con redirect sicuri e
     `validate_url`), parse JSON difensivo (come telemadrid `_pick_url`);
   - candidati = `primary_url` + `backup_urls` (cap ~6 per ID), filtrati
     con `netutil.validate_url` + path che contiene `.m3u8` o `.ts`,
     lunghezza max, niente userinfo (gia' in `validate_url`);
   - probe reale con UA Android (lo stesso Vaqueflix) e deadline totale
     ~15s: per `.ts` GET `Range: bytes=0-1023` e controllo sync TS o
     `#EXTM3U`; per `.m3u8` riusare l'idea di `rtve._probe_segments`
     (manifest + primo segmento, non solo il 200 del manifest);
   - ritorna `(url, kind, headers)` con `kind in {hls, ts}`, oppure
     `(None, None, errore)` con messaggio senza URL completi.
3. `default.py`:
   - nuova voce menu azzurra `Canali privati Spagna (sperimentale)`
     in `show_main_menu()`, azioni `privati` / `play_privati` come
     `play_telemadrid`/`play_plex`;
   - `play_privati`: se `kind==hls` -> `play_resolved(..., mime=HLS,
     live=True, headers=UA Android)`; se `kind==ts` -> mime/link nativo
     (verificare in Kodi: `_configure_stream_item` tratta i non-manifest
     senza inputstream; in alternativa `ffmpegdirect`), da confermare
     col test reale su entrambi i tipi.
4. `addon.xml` -> **1.2.0** (nuova funzione) con `<news>` IT/EN/ES;
   README: nuova sezione + disclaimer aggiornato (fonte terza parte).
   Nessuna nuova dipendenza Kodi, nessuna nuova impostazione (eventuale
   toggle on/off solo se richiesto).
5. Build/release come da `note.txt`: `python build.py`, tag, copia zip
   in repo `burlesco` e push (solo dopo approvazione separata).

## Files to modify

- `plugin/plugin.video.castellano/resources/lib/privati.py` — NUOVO
  (catalogo curato + resolver API NOVA/syntorq + probe).
- `plugin/plugin.video.castellano/default.py` — voce di menu, azioni
  `privati`/`play_privati`, import modulo.
- `plugin/plugin.video.castellano/addon.xml` — versione 1.2.0 + news.
- `README.md` — sezione nuova voce + disclaimer/limiti.
- `PLAN.md` — questo piano (solo markdown).

## Reuse

- `resources/lib/netutil.py`: `validate_url/is_valid_url`,
  `request/get_text` (redirect sicuri, retry), `guess_mime` (da estendere
  per `.ts` se serve), `probe_url` come base del probe a campione.
- `resources/lib/telemadrid.py`: pattern del resolver runtime con
  `(url, errore)`, lista `CHANNELS`, `headers_string()`.
- `resources/lib/rtve.py::_probe_segments`: verifica manifest + primo
  segmento reale per scartare feed morti/geobloccati.
- `default.py::play_resolved/_configure_stream_item/add_video_item/
  add_dir_item`: playback HLS live con header e motore gia' gestiti;
  pattern menu di `show_samsung_channels/show_plex_group`.
- Da Vaqueflix (`nova_sources.py`) si **reimplementa l'idea**, non si
  copia il file: endpoint API, ordine primary/backup, probe TS/HLS,
  UA Android. Niente `novatv://`, niente dipendenze da altri addon.

## Steps

- [x] 1. Riverificare catalogo ES su `syntorq.com/api/search` per ogni
      nome desiderato; fissare `CHANNELS` con ID candidati multipli.
- [x] 2. Scrivere `privati.py` (`CHANNELS`, `resolve()` con probe
      HLS/TS, filtro URL, errori senza credenziali).
- [x] 3. Aggiornare `netutil.guess_mime` o il mapping mime per `.ts`
      se il test Kodi lo richiede.
- [x] 4. Menu + routing in `default.py` (`privati`, `play_privati`).
- [x] 5. Bump 1.2.0 + news in `addon.xml`; aggiornare README/disclaimer.
- [x] 6. `python build.py` e verifica contenuti zip.

## Verification

1. Fuori da Kodi (script usa-e-getta, `privati.py` non importa xbmc):
   per ogni canale, `resolve()` restituisce un URL il cui primo
   segmento risponde (TS sync `0x47` o `#EXTM3U`+segmento HLS 200) e
   il fallback passa al backup quando il primary e' morto (401/403).
2. In Kodi 21 (Windows, rete italiana): menu -> nuova voce ->
   ogni canale parte; distinguere i casi HLS e `.ts`; controllare
   `kodi.log` che non compaiano URL completi con credenziali nei
   messaggi di errore del plugin.
3. Regressione: RTVE, TDT, Pluto, Plex, Samsung, Telemadrid invariati;
   zip 1.2.0 installabile da file.

## Decisioni confermate dall'utente

1. **Portata**: anche i secondari (Atresmedia: Neox, Nova, Mega;
   Mediaset: Boing, FDF, Energy, Divinity, Be Mad), oltre ai generalisti
   Antena 3, La Sexta, Telecinco, Cuatro.
2. **Fonte**: accetta la fonte non ufficiale syntorq/restream http con
   disclaimer "sperimentale" (rischi ToS/affidabilita' espliciti in
   README e addon.xml), uso personale, nessun bypass DRM/account.
3. **Voce di menu**: unica, `Canali privati Spagna (sperimentale)`, in
   fondo al blocco TV in diretta (dopo Samsung), con sottogruppi
   Atresmedia/Mediaset al suo interno se utile alla lettura.
