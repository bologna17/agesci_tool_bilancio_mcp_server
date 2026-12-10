'''Strumenti per saldi, categorie, conti e giroconti'''
import json

import pytest
from mcp import Client

from bilancio_mcp.server import crea_server
from bilancio_mcp.sessioni import Sessione

from .conftest import B, CODICE_SOCIO, INIZIO_ANNO, OGGI, PASSWORD, VOCI, conto, giroconto, voce

pytestmark = pytest.mark.anyio


@pytest.fixture
async def mcp(tb):
    sessione = Sessione.da_login(CODICE_SOCIO, PASSWORD)
    async with Client(crea_server(lambda: sessione)) as client:
        yield client


async def chiama(mcp, strumento, **argomenti):
    risultato = await mcp.call_tool(strumento, argomenti)
    assert not risultato.is_error, risultato.content
    return risultato.structured_content


async def errore(mcp, strumento, **argomenti):
    risultato = await mcp.call_tool(strumento, argomenti)
    assert risultato.is_error
    return risultato.content[0].text


def inviati(tb, path):
    return [json.loads(c.request.body) for c in tb.calls if c.request.url == f'{B}{path}']


def elenco_che_cambia(tb, path_elenco, path_scrittura, prima, dopo):
    '''L'elenco restituisce `prima` finché non arriva una chiamata a path_scrittura, poi `dopo`'''
    tb.remove('POST', f'{B}{path_elenco}')
    tb.add_callback('POST', f'{B}{path_elenco}', content_type='application/json',
                    callback=lambda r: (200, {}, json.dumps(dopo if inviati(tb, path_scrittura) else prima)))


async def test_elenca_conti(mcp, tb):
    r = await chiama(mcp, 'elenca_conti')
    assert [c['id'] for c in r['conti']] == [233, 238]
    assert r['conti'][0]['attivo_dal'] == '2020-01-01' and r['conti'][0]['chiuso'] is False
    assert {'id': 2, 'nome': 'Banca'} in r['tipi_conto']
    assert r['conti_aperti'] == 2 and r['massimo_conti_aperti'] is None  # gruppo senza unità
    r = await chiama(mcp, 'elenca_conti', anche_chiusi=True)
    assert [c['id'] for c in r['conti']] == [233, 238, 234]


async def test_saldi_conti(mcp, tb):
    r = await chiama(mcp, 'saldi_conti')
    # Saldo iniziale calcolato 261.10 + 120 - 1 sulla banca, -45.5 sulla cassa
    assert [(c['id'], c['saldo']) for c in r['conti']] == [(233, 380.1), (238, -45.5)]
    assert r['totale'] == 334.6
    r = await chiama(mcp, 'saldi_conti', data_a=f'{INIZIO_ANNO}-10-31')
    assert [(c['id'], c['saldo']) for c in r['conti']] == [(233, 381.1), (238, 0.0)]


async def test_crea_e_rinomina_categoria(mcp, tb):
    tb.post(f'{B}/vocecassa/saveCategoria', json={'label': 'Tende reparto'})
    prima = [{'value': 10, 'label': 'CENSIMENTI', 'nomeUnita': None}]
    elenco_che_cambia(tb, '/vocecassa/categorie', '/vocecassa/saveCategoria',
                      prima, prima + [{'value': 11, 'label': 'Tende reparto'}])
    r = await chiama(mcp, 'crea_categoria', nome='Tende reparto')
    assert r['categoria'] == {'id': 11, 'nome': 'Tende reparto'}
    assert inviati(tb, '/vocecassa/saveCategoria')[0]['categoria'] == {'label': 'Tende reparto'}
    assert 'Esiste già' in await errore(mcp, 'rinomina_categoria', categoria_id=10, nome='tende reparto')


async def test_elimina_categoria(mcp, tb):
    tb.post(f'{B}/vocecassa/deleteCategoria', json=10)
    elenco_che_cambia(tb, '/vocecassa/categorie', '/vocecassa/deleteCategoria',
                      [{'value': 10, 'label': 'CENSIMENTI', 'nomeUnita': None}], [])
    r = await chiama(mcp, 'elimina_categoria', categoria_id=10)
    assert r['categoria'] == {'id': 10, 'nome': 'CENSIMENTI'}
    assert inviati(tb, '/vocecassa/deleteCategoria')[0]['categoriaToDeleteId'] == 10


async def test_crea_conto(mcp, tb):
    tb.post(f'{B}/conto/save', json={})
    nuovo = {**conto(300, 'Tende reparto', 2, 'Banca'), 'descrizione': 'Fondi tende'}
    elenco_che_cambia(tb, '/conto/listbyparams', '/conto/save',
                      [conto(233, 'CONTO BANCA')], [conto(233, 'CONTO BANCA'), nuovo])
    r = await chiama(mcp, 'crea_conto', nome='Tende reparto', descrizione='Fondi tende', tipo_id=2,
                     data_inizio=f'{INIZIO_ANNO}-10-01')
    assert r['conto']['id'] == 300 and r['conto']['nome'] == 'Tende reparto'
    dati = inviati(tb, '/conto/save')[0]['conto']
    assert (dati['label'], dati['idtipoconto'], dati['data_inizio_attivita']) == (
        'Tende reparto', 2, f'{INIZIO_ANNO}-10-01T00:00:00.000Z')


async def test_crea_conto_tipo_inesistente(mcp, tb):
    messaggio = await errore(mcp, 'crea_conto', nome='X', descrizione='x', tipo_id=9, data_inizio=str(OGGI))
    assert 'Tipo di conto 9' in messaggio
    assert inviati(tb, '/conto/save') == []


async def test_chiudi_conto(mcp, tb):
    tb.post(f'{B}/conto/save', json={})
    r = await chiama(mcp, 'modifica_conto', conto_id=238, chiudi_dal=str(OGGI))
    assert inviati(tb, '/conto/save')[0]['conto']['data_fine_attivita'] == f'{OGGI}T00:00:00.000Z'
    assert r['prima']['id'] == 238


@pytest.mark.parametrize('argomenti, messaggio', [
    ({}, 'Nessuna modifica'),
    ({'chiudi_dal': '2026-01-01', 'riapri': True}, 'non entrambi'),
    ({'chiudi_dal': '1/1/2026'}, 'AAAA-MM-GG'),
])
async def test_modifica_conto_non_valida(mcp, tb, argomenti, messaggio):
    assert messaggio in await errore(mcp, 'modifica_conto', conto_id=238, **argomenti)


async def test_elimina_conto_con_voci(mcp, tb):
    assert 'voci' in await errore(mcp, 'elimina_conto', conto_id=238)
    assert inviati(tb, '/conto/delete') == []


async def test_elimina_conto_vuoto(mcp, tb):
    tb.post(f'{B}/conto/delete', json=234)
    tb.replace('POST', f'{B}/vocecassa/listbyparams', json=[])
    conti = [conto(233, 'CONTO BANCA'), conto(234, 'CHIUSO', nolongeractive=True)]
    elenco_che_cambia(tb, '/conto/listbyparams', '/conto/delete', conti, conti[:1])
    r = await chiama(mcp, 'elimina_conto', conto_id=234)
    assert r['messaggio'] == 'Conto eliminato'
    assert inviati(tb, '/conto/delete')[0]['contoToDeleteId'] == 234


async def test_giroconti(mcp, tb):
    tb.replace('POST', f'{B}/conto/girocontibyparams', json=[giroconto(5, 233, 238, 105.0, OGGI)])
    r = await chiama(mcp, 'elenca_giroconti', conto_id=238)
    assert r['giroconti'][0]['importo'] == 105.0 and r['giroconti'][0]['voci_collegate'] == [50, 51]
    r = await chiama(mcp, 'elenca_giroconti', conto_id=999)
    assert r['giroconti'] == []


async def test_crea_giroconto(mcp, tb):
    tb.post(f'{B}/conto/saveGiroconto', json={})
    tb.replace('POST', f'{B}/conto/girocontibyparams', json=[])
    tb.add('POST', f'{B}/conto/girocontibyparams', json=[giroconto(7, 233, 238, 50.0, OGGI, note='prelievo')])
    r = await chiama(mcp, 'crea_giroconto', da_conto_id=233, a_conto_id=238, importo=50, data=str(OGGI),
                     note='prelievo')
    assert r['giroconto']['id'] == 7
    g = inviati(tb, '/conto/saveGiroconto')[0]['giroconto']
    assert (g['fromContoId'], g['toContoId'], g['importo'], g['note']) == (233, 238, 50.0, 'prelievo')


async def test_crea_giroconto_stesso_conto(mcp, tb):
    assert 'coincidono' in await errore(mcp, 'crea_giroconto', da_conto_id=233, a_conto_id=233, importo=1,
                                        data=str(OGGI))


async def test_modifica_ed_elimina_giroconto(mcp, tb):
    tb.replace('POST', f'{B}/conto/girocontibyparams', json=[giroconto(5, 233, 238, 105.0, OGGI)])
    tb.post(f'{B}/conto/saveGiroconto', json={})
    r = await chiama(mcp, 'modifica_giroconto', giroconto_id=5, importo=105.0)
    assert r['prima']['id'] == 5
    assert inviati(tb, '/conto/saveGiroconto')[0]['giroconto']['girocontoId'] == 5
    assert 'Nessuna modifica' in await errore(mcp, 'modifica_giroconto', giroconto_id=5)

    tb.post(f'{B}/conto/deleteGiroconto', json=5)
    elenco_che_cambia(tb, '/conto/girocontibyparams', '/conto/deleteGiroconto',
                      [giroconto(5, 233, 238, 105.0, OGGI)], [])
    r = await chiama(mcp, 'elimina_giroconto', giroconto_id=5)
    assert r['messaggio'] == 'Giroconto eliminato'


async def test_voce_di_giroconto_protetta(mcp, tb):
    tb.replace('POST', f'{B}/conto/girocontibyparams', json=[giroconto(5, 238, 233, 1.0, OGGI, da_voce=2, a_voce=3)])
    assert 'giroconto 5' in await errore(mcp, 'elimina_voce', voce_id=2)
    assert 'giroconto 5' in await errore(mcp, 'modifica_voce', voce_id=3, descrizione='x')
    assert inviati(tb, '/vocecassa/delete') == [] and inviati(tb, '/vocecassa/save') == []


async def test_incarico_sola_lettura(mcp, tb):
    await chiama(mcp, 'scegli_incarico', indice=2)
    assert 'sola lettura' in await errore(mcp, 'crea_categoria', nome='X')
    assert 'sola lettura' in await errore(mcp, 'crea_giroconto', da_conto_id=233, a_conto_id=238, importo=1,
                                          data=str(OGGI))


def test_voce_fixture():
    assert voce(1, str(OGGI), uscita=1.0)['u_importo'] == 1.0


async def test_saldi_conti_con_parti_e_raccolte_fondi(mcp, tb):
    rf = {**voce(0, f'{INIZIO_ANNO}-12-10', idconto=238, entrata=200.0), 'descrizione': 'Vendita torte',
          'idRaccoltaFondi': 4, 'is_movimento_rf': True, 'denominazioneEventoRF': 'Torte'}
    tb.replace('POST', f'{B}/vocecassa/listbyparams', json=VOCI + [rf])
    r = await chiama(mcp, 'saldi_conti')
    banca, cassa = r['conti']
    assert (banca['saldo_iniziale'], banca['entrate'], banca['uscite'], banca['saldo']) == (261.1, 120.0, 1.0, 380.1)
    assert (cassa['saldo_iniziale'], cassa['entrate'], cassa['uscite'], cassa['saldo']) == (0.0, 200.0, 45.5, 154.5)
    assert r['totale_saldi_iniziali'] == 261.1 and r['totale'] == 534.6
    assert json.loads(tb.calls[-1].request.body)['loadMovimentiGroupedRF'] is True
    v = await chiama(mcp, 'cerca_voci', conto_id=238)
    assert [x.get('raccolta_fondi') for x in v['voci']][:2] == [{'id': 4, 'nome': 'Torte'}, None]
