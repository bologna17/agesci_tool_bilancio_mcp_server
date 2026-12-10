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
        'modifica_voce', 'elimina_voce', 'saldi_conti', 'crea_categoria', 'rinomina_categoria',
        'elimina_categoria', 'crea_conto', 'modifica_conto', 'elimina_conto', 'elenca_giroconti',
        'crea_giroconto', 'modifica_giroconto', 'elimina_giroconto', 'analizza_movimenti', 'inserisci_voci',
        'modifica_voci',
    }


async def test_annotazioni(mcp):
    strumenti = {t.name: t for t in (await mcp.list_tools()).tools}
    assert strumenti['cerca_voci'].annotations.read_only_hint is True
    assert strumenti['inserisci_voce'].annotations.read_only_hint is False
    assert strumenti['inserisci_voce'].annotations.destructive_hint is False
    for nome in ('modifica_voce', 'elimina_voce', 'elimina_categoria', 'elimina_conto', 'elimina_giroconto'):
        assert strumenti[nome].annotations.read_only_hint is False
        assert strumenti[nome].annotations.destructive_hint is True
        assert 'conferma esplicita' in strumenti[nome].description
    for nome in ('rinomina_categoria', 'modifica_conto', 'modifica_giroconto'):
        assert strumenti[nome].annotations.destructive_hint is True
    for nome in ('saldi_conti', 'elenca_giroconti', 'elenca_conti'):
        assert strumenti[nome].annotations.read_only_hint is True


async def test_nome_del_server(mcp):
    assert mcp.server_info.title == 'Tool Bilancio MCP'
    assert 'giroconto' in mcp.instructions and 'una sola conferma' in mcp.instructions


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


# --- Modifica

async def test_modifica_voce(mcp, tb):
    tb.post(f'{B}/vocecassa/save', json=voce(3, f'{INIZIO_ANNO}-12-05', uscita=1.0, idtipo=300,
                                             descrizione='Commissioni bancarie'))
    r = await chiama(mcp, 'modifica_voce', voce_id=3, descrizione=' Commissioni bancarie ', togli_categoria=True)
    assert r['messaggio'] == 'Voce modificata'
    assert r['prima']['descrizione'] == 'Spese bancarie' and r['dopo']['descrizione'] == 'Commissioni bancarie'
    body = json.loads(salvataggi(tb)[0].request.body)
    assert body['vocecassa']['id'] == 3 and body['vocecassa']['descrizione'] == 'Commissioni bancarie'
    assert body['vocecassa']['idcategoria'] is None
    assert body['vocecassa']['u_importo'] == 1.0 and body['req']['contoid'] == 233


async def test_modifica_voce_cambio_verso(mcp, tb):
    tb.post(f'{B}/vocecassa/save', json=voce(3, f'{INIZIO_ANNO}-12-05', entrata=1.0, idtipo=242))
    await chiama(mcp, 'modifica_voce', voce_id=3, verso='entrata', importo=1.0, tipo_id=242)
    inviata = json.loads(salvataggi(tb)[0].request.body)['vocecassa']
    assert (inviata['e_importo'], inviata['e_idtipo'], inviata['u_importo'], inviata['u_idtipo']) == (
        1.0, 242, None, None)


@pytest.mark.parametrize('argomenti, messaggio', [
    ({}, 'Nessuna modifica'),
    ({'importo': 0}, 'maggiore di zero'),
    ({'descrizione': ' '}, 'vuota'),
    ({'data': '5/12/2026'}, 'AAAA-MM-GG'),
    ({'categoria_id': 10, 'togli_categoria': True}, 'non entrambi'),
    ({'verso': 'entrata'}, 'importo e tipo'),
    ({'tipo_id': 323}, 'tipo 323'),
    ({'conto_id': 999}, 'conti attivi'),
    ({'data': f'{INIZIO_ANNO - 3}-01-01'}, "fuori dall'anno"),
])
async def test_modifica_voce_rifiutata_prima_dell_invio(mcp, tb, argomenti, messaggio):
    assert messaggio in await errore(mcp, 'modifica_voce', voce_id=3, **argomenti)
    assert salvataggi(tb) == []


async def test_modifica_voce_inesistente_o_saldo(mcp, tb):
    assert '999' in await errore(mcp, 'modifica_voce', voce_id=999, descrizione='x')
    assert 'non è tra le voci' in await errore(mcp, 'modifica_voce', voce_id=0, descrizione='x')
    assert salvataggi(tb) == []


async def test_modifica_voce_consolidata(mcp, tb):
    tb.replace('POST', f'{B}/vocecassa/listbyparams', json=[{**voce(3, f'{INIZIO_ANNO}-12-05', uscita=1.0,
                                                                    idtipo=300), 'consolidata': True}])
    assert 'consolidata' in await errore(mcp, 'modifica_voce', voce_id=3, descrizione='x')
    assert salvataggi(tb) == []


# --- Eliminazione

def eliminazioni(tb):
    return [c for c in tb.calls if c.request.url == f'{B}/vocecassa/delete']


async def test_elimina_voce(mcp, tb):
    tb.post(f'{B}/vocecassa/delete', json=2)
    r = await chiama(mcp, 'elimina_voce', voce_id=2)
    assert r['messaggio'] == 'Voce eliminata'
    assert (r['voce_eliminata']['id'], r['voce_eliminata']['descrizione']) == (2, 'Bolletta luce')
    body = json.loads(eliminazioni(tb)[0].request.body)
    assert body['voceCassaToDeleteId'] == 2 and body['req']['contoid'] == 238


async def test_elimina_voce_inesistente(mcp, tb):
    assert '999' in await errore(mcp, 'elimina_voce', voce_id=999)
    assert eliminazioni(tb) == []


async def test_elimina_voce_incarico_sola_lettura(mcp, tb):
    await chiama(mcp, 'scegli_incarico', indice=2)
    assert 'sola lettura' in await errore(mcp, 'elimina_voce', voce_id=2)
    assert eliminazioni(tb) == []


async def test_elimina_voce_anno_bloccato(mcp, tb):
    tb.replace('POST', f'{B}/rendiconto/checkifnoteditable', json=True)
    assert 'bloccato' in await errore(mcp, 'elimina_voce', voce_id=2)
    assert eliminazioni(tb) == []


async def test_elimina_voce_rifiutata(mcp, tb):
    tb.post(f'{B}/vocecassa/delete', json='Voce non eliminabile')
    msg = await errore(mcp, 'elimina_voce', voce_id=2)
    assert 'rifiutato' in msg and 'non eliminabile' in msg
