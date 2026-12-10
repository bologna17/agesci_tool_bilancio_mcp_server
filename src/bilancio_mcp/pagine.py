'''Pagine web del server: login per il collegamento OAuth e stato del servizio.'''
import html
import logging
import struct
from importlib.resources import files

import anyio
from mcp.server.mcpserver import MCPServer
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from agesci_tool_bilancio_pyhelper import ToolBilancioHttpError, ToolBilancioLoginError

from . import __version__
from .config import ConfigHTTP
from .oauth import ProviderOAuth, RichiestaAccesso
from .sessioni import Sessione

logger = logging.getLogger(__name__)

INTESTAZIONI_SICUREZZA = {
    'Cache-Control': 'no-store',
    'Content-Security-Policy': ("default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; "
                                "frame-ancestors 'none'; base-uri 'none'"),
    'X-Frame-Options': 'DENY',
    'X-Content-Type-Options': 'nosniff',
    'Referrer-Policy': 'no-referrer',
    'X-Robots-Tag': 'noindex, nofollow',
}

NOME_SERVIZIO = 'Tool Bilancio MCP'

ROBOTS = 'User-agent: *\nDisallow: /\n'
'''Il servizio non ha niente da indicizzare: le pagine servono solo a chi si collega'''

_STATICI = files(__package__) / 'statici'
ICONA_SVG = (_STATICI / 'icona.svg').read_bytes()
ICONA_PNG = (_STATICI / 'icona.png').read_bytes()
ICONA_ICO = (struct.pack('<HHH', 0, 1, 1)
             + struct.pack('<BBBBHHII', 192, 192, 0, 0, 1, 32, len(ICONA_PNG), 22) + ICONA_PNG)
'''favicon.ico con dentro il PNG (formato accettato dai browser moderni)'''

STILE = '''
body { font-family: system-ui, sans-serif; background: #f4f4f4; color: #222; margin: 0; }
main { max-width: 26rem; margin: 3rem auto; background: #fff; padding: 2rem; border-radius: .5rem;
       box-shadow: 0 1px 4px rgba(0,0,0,.15); }
h1 { font-size: 1.3rem; margin-top: 0; }
label { display: block; margin-top: 1rem; font-weight: 600; }
input { width: 100%; box-sizing: border-box; padding: .6rem; margin-top: .3rem; font-size: 1rem;
        border: 1px solid #999; border-radius: .3rem; }
button { margin-top: 1.5rem; width: 100%; padding: .7rem; font-size: 1rem; border: 0; border-radius: .3rem;
         background: #333; color: #fff; cursor: pointer; }
.nota { font-size: .9rem; color: #444; background: #f0f0f0; padding: .8rem; border-radius: .3rem; }
.errore { color: #a00; background: #fee; padding: .8rem; border-radius: .3rem; }
footer { font-size: .8rem; color: #666; margin-top: 1.5rem; }
'''


def _pagina(titolo: str, corpo: str, status: int = 200) -> HTMLResponse:
    documento = f'''<!DOCTYPE html>
<html lang="it"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(titolo)}</title><link rel="icon" href="/icona.svg" type="image/svg+xml">
<style>{STILE}</style></head>
<body><main>{corpo}</main></body></html>'''
    return HTMLResponse(documento, status_code=status, headers=INTESTAZIONI_SICUREZZA)


def _piede(config: ConfigHTTP) -> str:
    gestore = html.escape(config.gestore) if config.gestore else 'un gruppo di volontari'
    contatto = f' Contatti: {html.escape(config.contatto)}.' if config.contatto else ''
    return (f'<footer>Servizio gestito da {gestore}, non è un servizio ufficiale di AGESCI.{contatto}'
            f'<br>Indirizzo del servizio: {html.escape(config.host_pubblico)}</footer>')


def pagina_login(config: ConfigHTTP, id_richiesta: str, richiesta: RichiestaAccesso,
                 errore: str = '', codice_socio: str = '', status: int = 200) -> HTMLResponse:
    nome_client = html.escape(richiesta.client.client_name or 'Un assistente')
    blocco_errore = f'<p class="errore">{html.escape(errore)}</p>' if errore else ''
    corpo = f'''
<h1>Collegamento a Tool Bilancio</h1>
<p><strong>{nome_client}</strong> chiede di leggere, inserire, modificare ed eliminare voci su
AGESCI Tool Bilancio a tuo nome, con i permessi dei tuoi incarichi. Prima di ogni scrittura
l'assistente deve chiederti conferma.</p>
{blocco_errore}
<form method="post" action="/login">
  <input type="hidden" name="richiesta" value="{html.escape(id_richiesta)}">
  <label for="codice_socio">Codice socio</label>
  <input id="codice_socio" name="codice_socio" inputmode="numeric" autocomplete="username" required
         value="{html.escape(codice_socio)}">
  <label for="password">Password BuonaStrada</label>
  <input id="password" name="password" type="password" autocomplete="current-password" required>
  <button type="submit">Collega</button>
</form>
<p class="nota">Le credenziali servono solo ad accedere a Tool Bilancio in questo momento e
<strong>non vengono salvate</strong>. Il collegamento resta valido 7 giorni, poi ti verrà chiesto
di nuovo di accedere.</p>
{_piede(config)}'''
    return _pagina('Collegamento a Tool Bilancio', corpo, status)


def pagina_messaggio(config: ConfigHTTP, titolo: str, messaggio: str, status: int) -> HTMLResponse:
    corpo = f'<h1>{html.escape(titolo)}</h1><p>{html.escape(messaggio)}</p>{_piede(config)}'
    return _pagina(titolo, corpo, status)


def pagina_iniziale(config: ConfigHTTP) -> HTMLResponse:
    url_mcp = html.escape(config.url_mcp)
    corpo = f'''
<h1>{NOME_SERVIZIO}</h1>
<p>Questo servizio permette a un assistente IA (per esempio Claude o Le Chat) di consultare il
bilancio e di inserire, modificare ed eliminare voci su AGESCI Tool Bilancio, con i permessi dei
tuoi incarichi.</p>
<p>Per usarlo aggiungi all'assistente un <strong>connettore personalizzato</strong> con nome
<strong>{NOME_SERVIZIO}</strong> e questo indirizzo:</p>
<p class="nota"><code>{url_mcp}</code></p>
<p>Al primo utilizzo l'assistente ti manda alla pagina di accesso di questo servizio: inserisci
codice socio e password BuonaStrada. Le credenziali servono solo ad accedere a Tool Bilancio e
non vengono salvate.</p>
<p>Prima di scrivere nel bilancio l'assistente riepiloga l'operazione e chiede conferma. Le voci
consolidate, i saldi iniziali e le raccolte fondi occasionali si gestiscono dall'app web
<a href="https://bilancio.agesci.it/">bilancio.agesci.it</a>.</p>
{_piede(config)}'''
    return _pagina(NOME_SERVIZIO, corpo)


def registra_pagine(server: MCPServer, provider: ProviderOAuth, config: ConfigHTTP):

    @server.custom_route('/', methods=['GET'], include_in_schema=False)
    async def iniziale(request: Request) -> Response:
        return pagina_iniziale(config)

    @server.custom_route('/login', methods=['GET', 'POST'], include_in_schema=False)
    async def login(request: Request) -> Response:
        if request.method == 'GET':
            id_richiesta = request.query_params.get('richiesta', '')
            form = None
        else:
            form = await request.form()
            id_richiesta = str(form.get('richiesta', ''))

        richiesta = provider.richiesta(id_richiesta)
        if richiesta is None:
            return pagina_messaggio(
                config, 'Richiesta scaduta',
                "La richiesta di collegamento non è valida o è scaduta. Torna nell'assistente e "
                'ricollega il connettore.', 400)
        if form is None:
            return pagina_login(config, id_richiesta, richiesta)

        codice = str(form.get('codice_socio', '')).strip()
        password = str(form.get('password', ''))
        ip = request.client.host if request.client else 'sconosciuto'
        chiavi = (f'ip:{ip}', f'socio:{codice}')

        if provider.limitatore.bloccato(*chiavi):
            return pagina_login(config, id_richiesta, richiesta,
                                'Troppi tentativi non riusciti: riprova tra 15 minuti.', codice, 429)
        if not codice.isdigit() or not password:
            return pagina_login(config, id_richiesta, richiesta, 'Inserisci codice socio (solo cifre) e password.',
                                codice, 400)
        try:
            sessione = await anyio.to_thread.run_sync(Sessione.da_login, codice, password)
        except ToolBilancioLoginError:
            provider.limitatore.fallito(*chiavi)
            logger.info('Login rifiutato da Tool Bilancio per socio %s', codice)
            return pagina_login(config, id_richiesta, richiesta,
                                'Codice socio o password non corretti.', codice, 401)
        except ToolBilancioHttpError:
            logger.warning('Tool Bilancio non raggiungibile durante il login')
            return pagina_login(config, id_richiesta, richiesta,
                                'Tool Bilancio non risponde in questo momento: riprova tra qualche minuto.',
                                codice, 502)
        except Exception:
            logger.exception('Errore durante il login')
            return pagina_login(config, id_richiesta, richiesta, 'Errore imprevisto: riprova più tardi.', codice, 500)
        finally:
            del password

        provider.limitatore.riuscito(*chiavi)
        logger.info('Login riuscito per socio %s (client %r)', codice, richiesta.client.client_name)
        return RedirectResponse(provider.completa_login(id_richiesta, sessione), status_code=302,
                                headers=INTESTAZIONI_SICUREZZA)

    def statico(contenuto, tipo: str, cache: str = 'public, max-age=86400'):
        async def risposta(request: Request) -> Response:
            return Response(contenuto, media_type=tipo,
                            headers={'Cache-Control': cache, 'X-Content-Type-Options': 'nosniff'})
        return risposta

    for percorso, contenuto, tipo in (
        ('/robots.txt', ROBOTS, 'text/plain'),
        ('/favicon.ico', ICONA_ICO, 'image/x-icon'),
        ('/icona.svg', ICONA_SVG, 'image/svg+xml'),
        ('/icona.png', ICONA_PNG, 'image/png'),
    ):
        server.custom_route(percorso, methods=['GET'], include_in_schema=False)(statico(contenuto, tipo))

    @server.custom_route('/health', methods=['GET'], include_in_schema=False)
    async def health(request: Request) -> Response:
        return JSONResponse({'stato': 'ok', 'versione': __version__}, headers={'Cache-Control': 'no-store'})
