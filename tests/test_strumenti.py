import json

import pytest
from mcp import Client

from bilancio_mcp.server import crea_server
from bilancio_mcp.sessioni import Sessione

from .conftest import B, CODICE_SOCIO, INIZIO_ANNO, OGGI, PASSWORD, voce

pytestmark = pytest.mark.anyio


@pytest.fixture
def sessione(tb):
    return Sessione.da_login(CODICE_SOCIO, PASSWORD)


@pytest.fixture
async def mcp(sessione):
    async with Client(crea_server(lambda: sessione)) as client:
        yield client


async def chiama(mcp, nome, **argomenti):
    risultato = await mcp.call_tool(nome, argomenti)
    assert not risultato.is_error, risultato.content
    return risultato.structured_content


async def errore(mcp, nome, **argomenti):
    risultato = await mcp.call_tool(nome, argomenti)
    assert risultato.is_error
    return risultato.content[0].text


def salvataggi(tb):
    return [c for c in tb.calls if c.request.url == f'{B}/vocecassa/save']


async def test_elenco_strumenti(mcp):
    nomi = {t.name for t in (await mcp.list_tools()).tools}
    assert nomi == {
        'elenca_incarichi', 'scegli_incarico', 'elenca_anni_esercizio', 'scegli_anno_esercizio',
        'elenca_conti', 'elenca_categorie', 'elenca_tipi_entrata_uscita', 'cerca_voci', 'inserisci_voce',
    }


async def test_annotazioni(mcp):
    strumenti = {t.name: t for t in (await mcp.list_tools()).tools}
    assert strumenti['cerca_voci'].annotations.read_only_hint is True
    assert strumenti['inserisci_voce'].annotations.read_only_hint is False


async def test_incarichi(mcp):
    r = await chiama(mcp, 'elenca_incarichi')
    assert [(i['descrizione'], i['attivo'], i['sola_lettura']) for i in r['incarichi']] == [
        ('Capo gruppo - GRUPPO PROVA 1', True, False),
        ('Tesoriere di zona - COM ZONA PROVA', False, False),
        ('Consultazione dati - COM ZONA PROVA', False, True),
    ]
    assert 'codiceFiscale' not in json.dumps(r) and '00000000000' not in json.dumps(r)


async def test_scegli_incarico(mcp):
    r = await chiama(mcp, 'scegli_incarico', indice=1)
    assert r['incarico'] == 'Tesoriere di zona - COM ZONA PROVA'
    r = await chiama(mcp, 'elenca_tipi_entrata_uscita', verso='uscita')
    assert [t['id'] for t in r['tipi']] == [2, 323]


async def test_scegli_incarico_inesistente(mcp):
    assert 'inesistente' in await errore(mcp, 'scegli_incarico', indice=9)


async def test_anni(mcp):
    r = await chiama(mcp, 'elenca_anni_esercizio')
    assert [(a['id'], a['attivo'], a['modificabile']) for a in r['anni']] == [
        (6, True, True), (5, False, True), (4, False, False)]
    r = await chiama(mcp, 'scegli_anno_esercizio', id=5)
    assert r['anno_esercizio'] == f'01/10/{INIZIO_ANNO - 1}-30/09/{INIZIO_ANNO}'


async def test_conti_e_categorie(mcp):
    r = await chiama(mcp, 'elenca_conti')
    assert [(c['id'], c['tipo']) for c in r['conti']] == [(233, 'Banca'), (238, 'Cassa')]
    r = await chiama(mcp, 'elenca_categorie')
    assert r['categorie'] == [{'id': 10, 'nome': 'CENSIMENTI'}]


async def test_tipi_gruppo(mcp):
    r = await chiama(mcp, 'elenca_tipi_entrata_uscita', verso='entrata')
    assert [(t['id'], t['specie']) for t in r['tipi']] == [(1, 'ministero'), (242, 'scout')]
    r = await chiama(mcp, 'elenca_tipi_entrata_uscita', verso='entrata', solo_voci_scout=True)
    assert [t['id'] for t in r['tipi']] == [242]


async def test_cerca_voci(mcp):
    r = await chiama(mcp, 'cerca_voci')
    assert r['voci_trovate'] == 3  # senza la riga di saldo calcolato
    assert [v['id'] for v in r['voci']] == [3, 2, 1]  # più recenti per prime
    assert (r['totale_entrate'], r['totale_uscite'], r['differenza']) == (120.0, 46.5, 73.5)
    assert r['voci'][1] == {
        'id': 2, 'data': f'{INIZIO_ANNO}-11-20', 'descrizione': 'Bolletta luce', 'verso': 'uscita',
        'importo': 45.5, 'conto': {'id': 238, 'nome': 'CASSA CONTANTI'},
        'tipo': {'id': 300, 'codice': 'A.2', 'descrizione': 'A.2 Oneri bancari'},
        'categoria': None, 'consolidata': False,
    }


async def test_cerca_voci_filtri(mcp):
    r = await chiama(mcp, 'cerca_voci', verso='uscita', testo='BANCARIE')
    assert [v['id'] for v in r['voci']] == [3]
    r = await chiama(mcp, 'cerca_voci', data_da=f'{INIZIO_ANNO}-11-01', limite=1)
    assert (r['voci_trovate'], r['voci_mostrate'], r['voci'][0]['id']) == (2, 1, 3)


async def test_cerca_voci_data_non_valida(mcp):
    assert 'AAAA-MM-GG' in await errore(mcp, 'cerca_voci', data_da='05/12/2026')


async def test_inserisci_voce(mcp, tb):
    tb.post(f'{B}/vocecassa/save', json=voce(555, str(OGGI), uscita=0.01, idtipo=300, descrizione='TEST MCP'))
    r = await chiama(mcp, 'inserisci_voce', conto_id=233, data=str(OGGI), descrizione='TEST MCP',
                     importo=0.01, verso='uscita', tipo_id=300)
    assert r['messaggio'] == 'Voce inserita'
    assert (r['voce']['id'], r['voce']['importo'], r['voce']['verso']) == (555, 0.01, 'uscita')
    inviata = json.loads(salvataggi(tb)[0].request.body)['vocecassa']
    assert (inviata['u_importo'], inviata['u_idtipo'], inviata['idconto']) == (0.01, 300, 233)


@pytest.mark.parametrize('argomenti, messaggio', [
    ({'importo': 0}, 'maggiore di zero'),
    ({'importo': -5}, 'maggiore di zero'),
    ({'descrizione': '  '}, 'obbligatoria'),
    ({'data': '9/12/2026'}, 'AAAA-MM-GG'),
    ({'conto_id': 999}, 'conti attivi'),
    ({'tipo_id': 323}, 'tipo 323'),  # tipo di zona con incarico di gruppo
    ({'tipo_id': 242}, 'tipo 242'),  # tipo di entrata usato per un'uscita
    ({'categoria_id': 77}, 'categoria 77'),
    ({'data': f'{INIZIO_ANNO - 3}-01-01'}, "fuori dall'anno"),
])
async def test_inserisci_voce_rifiutata_prima_dell_invio(mcp, tb, argomenti, messaggio):
    base = dict(conto_id=233, data=str(OGGI), descrizione='TEST MCP', importo=1.0, verso='uscita', tipo_id=300)
    assert messaggio in await errore(mcp, 'inserisci_voce', **{**base, **argomenti})
    assert salvataggi(tb) == []


async def test_inserisci_voce_incarico_sola_lettura(mcp, tb):
    await chiama(mcp, 'scegli_incarico', indice=2)
    msg = await errore(mcp, 'inserisci_voce', conto_id=233, data=str(OGGI), descrizione='x',
                       importo=1.0, verso='uscita', tipo_id=300)
    assert 'sola lettura' in msg or 'conti attivi' in msg
    assert salvataggi(tb) == []


async def test_rifiuto_del_servizio(mcp, tb):
    tb.post(f'{B}/vocecassa/save', json='Rendiconto chiuso')
    msg = await errore(mcp, 'inserisci_voce', conto_id=233, data=str(OGGI), descrizione='x',
                       importo=1.0, verso='uscita', tipo_id=300)
    assert 'rifiutato' in msg and 'Rendiconto chiuso' in msg


async def test_servizio_irraggiungibile(mcp, tb):
    tb.replace('POST', f'{B}/vocecassa/listbyparams', status=503, body='down')
    assert 'non è raggiungibile' in await errore(mcp, 'cerca_voci')


async def test_sessione_scaduta(tb):
    import datetime
    from .conftest import login_payload, make_token
    payload = login_payload(make_token(exp_in=datetime.timedelta(minutes=-1)))
    scaduta = Sessione(token=payload['accessToken'], user_info=payload['userInfo'])
    async with Client(crea_server(lambda: scaduta)) as client:
        msg = await errore(client, 'elenca_conti')
    assert 'scaduta' in msg and 'login' in msg
    assert payload['accessToken'] not in msg
