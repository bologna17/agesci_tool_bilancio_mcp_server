'''
Flusso OAuth completo come lo fa un client MCP (es. un connettore personalizzato):
scoperta, registrazione dinamica, autorizzazione con PKCE, login, token, chiamata degli strumenti.
'''
import base64
import hashlib
import json
import re
import secrets
from urllib.parse import parse_qs, urlparse

import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from bilancio_mcp.config import ConfigHTTP
from bilancio_mcp.server import crea_app_http, crea_server_http

from .conftest import B, CODICE_SOCIO, PASSWORD

pytestmark = pytest.mark.anyio

URL = 'https://mcp.esempio.it'
REDIRECT = 'https://assistente.esempio.org/callback'


@pytest.fixture
def config(tmp_path):
    return ConfigHTTP(url_pubblico=URL, cartella_dati=tmp_path, gestore='Zona di Prova', contatto='zona@esempio.it')


@pytest.fixture
async def app(config, tb):
    app = crea_app_http(config)
    async with app.router.lifespan_context(app):
        yield app


@pytest.fixture
async def http(app):
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=URL) as client:
        yield client


def pkce():
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
    return verifier, challenge


async def registra(http):
    r = await http.post('/register', json={
        'redirect_uris': [REDIRECT], 'client_name': 'Assistente <di prova>',
        'token_endpoint_auth_method': 'none', 'grant_types': ['authorization_code'], 'response_types': ['code'],
    })
    assert r.status_code == 201, r.text
    return r.json()['client_id']


async def autorizza(http, client_id, challenge, state='stato-123'):
    r = await http.get('/authorize', params={
        'response_type': 'code', 'client_id': client_id, 'redirect_uri': REDIRECT, 'state': state,
        'code_challenge': challenge, 'code_challenge_method': 'S256', 'scope': 'bilancio',
        'resource': f'{URL}/mcp',
    })
    assert r.status_code == 302, r.text
    destinazione = r.headers['location']
    assert destinazione.startswith(f'{URL}/login?richiesta=')
    return parse_qs(urlparse(destinazione).query)['richiesta'][0]


async def login(http, richiesta, password=PASSWORD, codice=CODICE_SOCIO):
    return await http.post('/login', data={'richiesta': richiesta, 'codice_socio': codice, 'password': password})


async def ottieni_token(http):
    client_id = await registra(http)
    verifier, challenge = pkce()
    richiesta = await autorizza(http, client_id, challenge)
    r = await login(http, richiesta)
    assert r.status_code == 302, r.text
    codice = parse_qs(urlparse(r.headers['location']).query)['code'][0]
    r = await http.post('/token', data={
        'grant_type': 'authorization_code', 'code': codice, 'redirect_uri': REDIRECT,
        'client_id': client_id, 'code_verifier': verifier, 'resource': f'{URL}/mcp',
    })
    assert r.status_code == 200, r.text
    return {**r.json(), 'client_id': client_id}


async def test_metadati(http):
    r = await http.get('/.well-known/oauth-authorization-server')
    meta = r.json()
    assert meta['issuer'] == URL
    assert meta['authorization_endpoint'] == f'{URL}/authorize'
    assert meta['registration_endpoint'] == f'{URL}/register'
    assert 'S256' in meta['code_challenge_methods_supported']
    r = await http.get('/.well-known/oauth-protected-resource/mcp')
    assert r.json()['resource'] == f'{URL}/mcp'


async def test_mcp_senza_token(http):
    r = await http.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'},
                        headers={'Accept': 'application/json, text/event-stream'})
    assert r.status_code == 401
    assert 'resource_metadata' in r.headers.get('www-authenticate', '')


async def test_pagina_login(http, tb):
    client_id = await registra(http)
    richiesta = await autorizza(http, client_id, pkce()[1])
    r = await http.get(f'/login?richiesta={richiesta}')
    assert r.status_code == 200
    pagina = r.text
    assert 'Assistente &lt;di prova&gt;' in pagina  # nome del client mostrato ma con escape
    assert 'non vengono salvate' in pagina
    assert 'Zona di Prova' in pagina and 'mcp.esempio.it' in pagina
    assert r.headers['x-frame-options'] == 'DENY'
    assert r.headers['cache-control'] == 'no-store'
    assert not any(c.request.url.startswith(B) for c in tb.calls)  # nessun login prima dell'invio


async def test_richiesta_sconosciuta(http):
    r = await http.get('/login?richiesta=inventata')
    assert r.status_code == 400 and 'scaduta' in r.text


async def test_flusso_completo_e_strumenti(app, http, tb):
    token = await ottieni_token(http)
    assert token['token_type'] == 'Bearer'
    assert 7 * 86400 - 120 < token['expires_in'] <= 7 * 86400
    assert 'refresh_token' not in token or token['refresh_token'] is None

    # Un solo login verso Tool Bilancio, fatto al momento dell'invio del modulo
    login_tb = [c for c in tb.calls if c.request.url == f'{B}/login']
    assert len(login_tb) == 1

    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=URL,
                                  headers={'Authorization': f'Bearer {token["access_token"]}'}) as autenticato:
        async with Client(streamable_http_client(f'{URL}/mcp', http_client=autenticato)) as mcp:
            risultato = await mcp.call_tool('elenca_incarichi', {})
            assert not risultato.is_error, risultato.content
            assert risultato.structured_content['incarichi'][0]['descrizione'] == 'Capo gruppo - GRUPPO PROVA 1'


async def test_codice_usabile_una_volta(http):
    client_id = await registra(http)
    verifier, challenge = pkce()
    r = await login(http, await autorizza(http, client_id, challenge))
    codice = parse_qs(urlparse(r.headers['location']).query)['code'][0]
    assert parse_qs(urlparse(r.headers['location']).query)['state'] == ['stato-123']
    dati = {'grant_type': 'authorization_code', 'code': codice, 'redirect_uri': REDIRECT,
            'client_id': client_id, 'code_verifier': verifier}
    assert (await http.post('/token', data=dati)).status_code == 200
    assert (await http.post('/token', data=dati)).status_code == 400


async def test_pkce_sbagliato(http):
    client_id = await registra(http)
    _, challenge = pkce()
    r = await login(http, await autorizza(http, client_id, challenge))
    codice = parse_qs(urlparse(r.headers['location']).query)['code'][0]
    r = await http.post('/token', data={'grant_type': 'authorization_code', 'code': codice, 'redirect_uri': REDIRECT,
                                        'client_id': client_id, 'code_verifier': pkce()[0]})
    assert r.status_code == 400


async def test_password_sbagliata_e_limite_tentativi(http, tb):
    tb.replace('POST', f'{B}/login', status=401, body='no')
    client_id = await registra(http)
    richiesta = await autorizza(http, client_id, pkce()[1])
    for _ in range(5):
        r = await login(http, richiesta, password='sbagliata')
        assert r.status_code == 401 and 'non corretti' in r.text
        assert 'sbagliata' not in r.text  # la password non viene mai riproposta nella pagina
    r = await login(http, richiesta, password='sbagliata')
    assert r.status_code == 429
    assert len([c for c in tb.calls if c.request.url == f'{B}/login']) == 5  # bloccato prima di chiamare Tool Bilancio


async def test_tool_bilancio_irraggiungibile(http, tb):
    tb.replace('POST', f'{B}/login', status=503, body='down')
    r = await login(http, await autorizza(http, await registra(http), pkce()[1]))
    assert r.status_code == 502 and 'non risponde' in r.text


async def lista_strumenti_http(app, access_token):
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=URL) as c:
        r = await c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'},
                         headers={'Accept': 'application/json, text/event-stream',
                                  'Authorization': f'Bearer {access_token}'})
    return r.status_code


async def test_revoca_da_altro_client_ignorata(app, http):
    token = await ottieni_token(http)
    altro = await registra(http)
    await http.post('/revoke', data={'token': token['access_token'], 'client_id': altro, 'client_secret': ''})
    assert await lista_strumenti_http(app, token['access_token']) != 401


async def test_revoca(app, http):
    token = await ottieni_token(http)
    # L'SDK richiede il campo client_secret anche per i client pubblici (vuoto)
    r = await http.post('/revoke', data={'token': token['access_token'], 'client_id': token['client_id'],
                                         'client_secret': ''})
    assert r.status_code == 200, r.text
    assert await lista_strumenti_http(app, token['access_token']) == 401


async def test_client_registrati_salvati_senza_credenziali(config, http):
    await ottieni_token(http)
    salvati = (config.cartella_dati / 'client_oauth.json').read_text()
    assert json.loads(salvati)[0]['client_name'] == 'Assistente <di prova>'
    assert PASSWORD not in salvati
    assert not re.search(r'eyJ[\w-]+\.', salvati)  # nessun JWT


async def test_pagina_iniziale(http):
    r = await http.get('/')
    assert r.status_code == 200
    assert f'{URL}/mcp' in r.text and 'Zona di Prova' in r.text


async def test_pagina_iniziale_nome_e_icona(http):
    r = await http.get('/')
    assert '<h1>Tool Bilancio MCP</h1>' in r.text and 'href="/icona.svg"' in r.text
    assert 'noindex' in r.headers['x-robots-tag']


@pytest.mark.parametrize('percorso, tipo, inizio', [
    ('/robots.txt', 'text/plain', b'User-agent: *\nDisallow: /'),
    ('/favicon.ico', 'image/x-icon', b'\x00\x00\x01\x00'),
    ('/icona.png', 'image/png', b'\x89PNG'),
    ('/icona.svg', 'image/svg+xml', b'<svg'),
])
async def test_file_statici(http, percorso, tipo, inizio):
    r = await http.get(percorso)
    assert r.status_code == 200 and r.headers['content-type'].startswith(tipo)
    assert r.content.startswith(inizio)


def test_icone_nei_metadati_mcp(config):
    server, _ = crea_server_http(config)
    assert server.title == 'Tool Bilancio MCP' and server.website_url == URL
    assert [i.src for i in server.icons] == [f'{URL}/icona.svg', f'{URL}/icona.png']


async def test_health(http):
    r = await http.get('/health')
    assert r.json()['stato'] == 'ok'


async def test_host_non_ammesso(app):
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url='https://altro.esempio.it') as c:
        r = await c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'},
                         headers={'Accept': 'application/json, text/event-stream', 'Authorization': 'Bearer x'})
    assert r.status_code in (401, 421)
