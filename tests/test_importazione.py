'''Analisi dei movimenti di un estratto conto e operazioni in blocco'''
import datetime
import json

import pytest
from mcp import Client

from bilancio_mcp import importazione, strumenti
from bilancio_mcp.importazione import Movimento, VoceNota
from bilancio_mcp.server import crea_server
from bilancio_mcp.sessioni import Sessione

from .conftest import B, CODICE_SOCIO, INIZIO_ANNO, OGGI, PASSWORD, VOCI, giroconto, voce

G = datetime.date(2026, 3, 10)


def nota(id, giorni, importo, descrizione, conto=233, tipo_id=300, tipo='A.2 Oneri bancari', **altro):
    return VoceNota(id=id, data=G + datetime.timedelta(days=giorni), importo=importo, descrizione=descrizione,
                    conto_id=conto, tipo_id=tipo_id, tipo=tipo, **altro)


# --- Logica pura

def test_parole_ignora_formule_bancarie():
    assert importazione.parole('BONIFICO SEPA A VOSTRO FAVORE DA Rossi Mario CAUS: Censimento 2026') == {
        'rossi', 'mario', 'censim'}
    assert importazione.parole('Quota censimenti') == {'quota', 'censim'}
    assert importazione.parole('') == frozenset()


def test_gia_presenti_uno_a_uno_con_data_piu_vicina():
    movimenti = [Movimento(1, G, -1.0, 'COMMISSIONI'), Movimento(2, G + datetime.timedelta(days=5), -1.0, 'COMM')]
    voci = [nota(10, 4, -1.0, 'Commissioni'), nota(11, 1, -1.0, 'Commissioni'), nota(12, 0, -2.0, 'Altro')]
    abbinati = importazione.abbina_gia_presenti(movimenti, voci, 3)
    assert abbinati[1].id == 11 and abbinati[2].id == 10


def test_gia_presenti_rispetta_tolleranza():
    abbinati = importazione.abbina_gia_presenti([Movimento(1, G, 5.0, 'x')], [nota(10, 4, 5.0, 'x')], 3)
    assert abbinati == {}


def test_indizi_giroconto():
    m = Movimento(1, G, -100.0, 'PRELIEVO ATM BANCOMAT')
    indizio = importazione.indizio_giroconto(m, [], 3)
    assert any('prelievo' in x for x in indizio['motivi'])
    altra = nota(20, 1, 100.0, 'Versamento in cassa', conto=238)
    indizio = importazione.indizio_giroconto(Movimento(2, G, -100.0, 'Disposizione'), [altra], 3)
    assert indizio['voci_altro_conto'][0]['id'] == 20
    assert importazione.indizio_giroconto(Movimento(3, G, -7.0, 'Fattura cartoleria'), [altra], 3) is None


def test_suggerimenti_per_somiglianza_e_importo():
    storico = [
        nota(1, -30, -2.5, 'Commissioni bonifico'),
        nota(2, -60, -2.5, 'Commissioni bonifico'),
        nota(3, -10, -80.0, 'Materiale tende reparto', tipo_id=400, tipo='B.3 Materiale', categoria_id=7,
             categoria='Tende'),
        nota(4, -10, 50.0, 'Commissioni rimborsate'),  # entrata: verso diverso
    ]
    s = importazione.suggerisci(Movimento(1, G, -2.5, 'COMMISSIONI SU BONIFICO SEPA'), storico)
    assert s[0]['tipo_id'] == 300 and s[0]['voci_simili'] == 2 and s[0]['affidabilita'] > 0.8
    s = importazione.suggerisci(Movimento(2, G, -95.0, 'Decathlon tende'), storico)
    assert s[0]['tipo_id'] == 400 and s[0]['categoria'] == 'Tende'
    assert importazione.suggerisci(Movimento(3, G, -95.0, 'Pizzeria'), storico) == []


def test_suggerimento_giroconto_e_tipo_anno_precedente():
    storico = [
        nota(1, -5, -50.0, 'Prelievo per cassa', giroconto_id=9, altro_conto_id=238),
        nota(2, -400, -12.0, 'Canone conto', tipo_id=None, tipo='A.2 Canone vecchio', anno_precedente=True),
    ]
    s = importazione.suggerisci(Movimento(1, G, -50.0, 'PRELIEVO ATM'), storico)
    assert s[0] == {'giroconto_con_conto_id': 238, 'affidabilita': s[0]['affidabilita'], 'voci_simili': 1,
                    'esempi_descrizione': ['Prelievo per cassa']}
    s = importazione.suggerisci(Movimento(2, G, -12.0, 'CANONE MENSILE CONTO'), storico)
    assert s[0]['tipo_id'] is None and 'nota' in s[0]


def test_analizza_stati():
    movimenti = [
        Movimento(1, G, -1.0, 'COMMISSIONI'),
        Movimento(2, G, -100.0, 'PRELIEVO CONTANTI'),
        Movimento(3, G, 30.0, 'Bonifico da Rossi quota censimento'),
    ]
    voci = [nota(10, 1, -1.0, 'Commissioni'), nota(11, -40, 30.0, 'Quota censimento Bianchi', tipo_id=242,
                                                   tipo='A.1 Quota')]
    righe = importazione.analizza(movimenti, 233, voci, voci, 3)
    assert [r['stato'] for r in righe] == ['gia_presente', 'probabile_giroconto', 'nuovo']
    assert righe[0]['voce_esistente']['id'] == 10 and 'suggerimenti' not in righe[0]
    assert righe[2]['suggerimenti'][0]['tipo_id'] == 242


# --- Strumenti


@pytest.fixture
async def mcp(tb, monkeypatch):
    monkeypatch.setattr(strumenti, 'PAUSA_SCRITTURE', 0)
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


def giorno(mese, g):
    return f'{INIZIO_ANNO + (mese < 10)}-{mese:02d}-{g:02d}'


@pytest.mark.anyio
async def test_analizza_movimenti(mcp, tb):
    r = await chiama(mcp, 'analizza_movimenti', conto_id=233, saldo_estratto_conto=500.0, movimenti=[
        {'data': giorno(12, 6), 'importo': -1.0, 'causale': 'COMMISSIONI'},
        {'data': giorno(12, 20), 'importo': -1.0, 'causale': 'SPESE BANCARIE TENUTA CONTO'},
        {'data': giorno(12, 21), 'importo': -50.0, 'causale': 'PRELIEVO ATM'},
        {'data': f'{INIZIO_ANNO - 1}-05-01', 'importo': 3.0, 'causale': 'vecchio'},
    ])
    stati = [m['stato'] for m in r['movimenti']]
    assert stati == ['gia_presente', 'nuovo', 'probabile_giroconto', 'fuori_anno']
    assert r['movimenti'][0]['voce_esistente']['id'] == 3
    assert r['movimenti'][1]['suggerimenti'][0]['tipo_id'] == 300
    assert r['riepilogo'] == {'gia_presente': 1, 'nuovo': 1, 'probabile_giroconto': 1, 'fuori_anno': 1}
    assert r['anno_precedente_usato'] is not None
    c = r['controllo_saldo']
    # Banca: saldo iniziale 261.10 + 120 - 1 = 380.10; da registrare -51
    assert (c['saldo_tool_bilancio_ora'], c['movimenti_da_registrare'], c['saldo_dopo_importazione']) == (
        380.1, -51.0, 329.1)
    assert c['differenza'] == 170.9
    assert inviati(tb, '/vocecassa/save') == []
    corpi = inviati(tb, '/vocecassa/listbyparams')
    assert {b['rendicontoid'] for b in corpi} == {5, 6}


@pytest.mark.anyio
async def test_analizza_movimenti_errori(mcp, tb):
    assert 'Nessun movimento' in await errore(mcp, 'analizza_movimenti', conto_id=233, movimenti=[])
    assert 'non è tra i conti attivi' in await errore(
        mcp, 'analizza_movimenti', conto_id=999, movimenti=[{'data': str(OGGI), 'importo': 1, 'causale': 'x'}])
    assert 'riga 1: data' in await errore(
        mcp, 'analizza_movimenti', conto_id=233, movimenti=[{'data': '1/2/2026', 'importo': 1, 'causale': 'x'}])


def righe_valide():
    return [
        {'conto_id': 233, 'data': str(OGGI), 'descrizione': 'Commissioni', 'importo': 1.5, 'verso': 'uscita',
         'tipo_id': 300},
        {'conto_id': 233, 'data': str(OGGI), 'descrizione': 'Prelievo per cassa', 'importo': 50, 'verso': 'uscita',
         'giroconto_con_conto_id': 238},
        {'conto_id': 233, 'data': str(OGGI), 'descrizione': 'Quota censimento Rossi', 'importo': 30,
         'verso': 'entrata', 'tipo_id': 242, 'categoria_id': 10},
    ]


@pytest.mark.anyio
async def test_inserisci_voci_solo_verifica(mcp, tb):
    r = await chiama(mcp, 'inserisci_voci', voci=righe_valide(), solo_verifica=True)
    assert r['righe'] == 3
    t = r['tabella']
    assert t[0]['tipo'] == 'A.2 Oneri bancari - gruppo' and t[0]['conto'] == 'CONTO BANCA'
    assert (t[1]['operazione'], t[1]['da_conto'], t[1]['a_conto']) == ('giroconto', 'CONTO BANCA', 'CASSA CONTANTI')
    assert t[2]['categoria'] == 'CENSIMENTI'
    assert inviati(tb, '/vocecassa/save') == [] and inviati(tb, '/conto/saveGiroconto') == []


@pytest.mark.anyio
async def test_inserisci_voci_errori_nessuna_scrittura(mcp, tb):
    righe = righe_valide()
    righe[0]['tipo_id'] = 9999
    righe[1]['giroconto_con_conto_id'] = 233
    messaggio = await errore(mcp, 'inserisci_voci', voci=righe)
    assert 'Nessuna voce inserita' in messaggio and 'riga 1' in messaggio and 'riga 2' in messaggio
    assert 'riga 3' not in messaggio
    assert inviati(tb, '/vocecassa/save') == []


@pytest.mark.anyio
@pytest.mark.parametrize('modifica, messaggio', [
    ({'importo': -3}, 'maggiore di zero'),
    ({'tipo_id': None}, 'tipo_id oppure giroconto'),
    ({'giroconto_con_conto_id': 238}, 'tipo_id oppure giroconto'),
    ({'descrizione': ' '}, 'descrizione è obbligatoria'),
])
async def test_inserisci_voci_righe_malformate(mcp, tb, modifica, messaggio):
    righe = righe_valide()
    righe[0].update(modifica)
    assert messaggio in await errore(mcp, 'inserisci_voci', voci=righe)


@pytest.mark.anyio
async def test_inserisci_voci_doppione(mcp, tb):
    tb.replace('POST', f'{B}/vocecassa/listbyparams', json=VOCI + [
        voce(50, str(OGGI), uscita=1.5, idtipo=300, descrizione='commissioni')])
    assert 'esiste già una voce uguale' in await errore(mcp, 'inserisci_voci', voci=righe_valide()[:1])
    tb.replace('POST', f'{B}/conto/girocontibyparams', json=[giroconto(5, 233, 238, 50.0, OGGI)])
    assert 'esiste già un giroconto' in await errore(mcp, 'inserisci_voci', voci=righe_valide()[1:2])
    r = await chiama(mcp, 'inserisci_voci', voci=righe_valide()[:2], solo_verifica=True, ammetti_doppioni=True)
    assert r['righe'] == 2


@pytest.mark.anyio
async def test_inserisci_voci_scrive_in_ordine(mcp, tb):
    salvate = iter([{**voce(901, str(OGGI), uscita=1.5, idtipo=300, descrizione='Commissioni')},
                    {**voce(902, str(OGGI), entrata=30.0, idtipo=242, descrizione='Quota censimento Rossi')}])
    tb.add_callback('POST', f'{B}/vocecassa/save', content_type='application/json',
                    callback=lambda r: (200, {}, json.dumps(next(salvate))))
    tb.post(f'{B}/conto/saveGiroconto', json={})
    giroconti = [[], [], [giroconto(7, 233, 238, 50.0, OGGI)]]
    tb.remove('POST', f'{B}/conto/girocontibyparams')
    tb.add_callback('POST', f'{B}/conto/girocontibyparams', content_type='application/json',
                    callback=lambda r: (200, {}, json.dumps(giroconti.pop(0) if len(giroconti) > 1 else giroconti[0])))
    r = await chiama(mcp, 'inserisci_voci', voci=righe_valide())
    assert r['completato'] is True
    assert [x.get('voce', x.get('giroconto'))['id'] for x in r['inserite']] == [901, 7, 902]
    assert len(inviati(tb, '/vocecassa/save')) == 2 and len(inviati(tb, '/conto/saveGiroconto')) == 1


@pytest.mark.anyio
async def test_inserisci_voci_interruzione(mcp, tb):
    risposte = iter([voce(901, str(OGGI), uscita=1.5, idtipo=300, descrizione='Commissioni'), 'Errore servizio'])
    tb.add_callback('POST', f'{B}/vocecassa/save', content_type='application/json',
                    callback=lambda r: (200, {}, json.dumps(next(risposte))))
    righe = [righe_valide()[0], righe_valide()[2]]
    r = await chiama(mcp, 'inserisci_voci', voci=righe)
    assert r['completato'] is False
    assert [x['riga'] for x in r['inserite']] == [1] and r['righe_non_inserite'] == [2]
    assert 'Errore servizio' in r['errore']


@pytest.mark.anyio
async def test_modifica_voci(mcp, tb):
    modifiche = [{'voce_id': 3, 'descrizione': 'Commissioni dicembre'}, {'voce_id': 2, 'categoria_id': 10}]
    r = await chiama(mcp, 'modifica_voci', modifiche=modifiche, solo_verifica=True)
    assert r['tabella'][0]['prima']['descrizione'] == 'Spese bancarie'
    assert r['tabella'][0]['dopo']['descrizione'] == 'Commissioni dicembre'
    assert r['tabella'][1]['dopo']['categoria'] == 'CENSIMENTI'
    assert inviati(tb, '/vocecassa/save') == []

    tb.add_callback('POST', f'{B}/vocecassa/save', content_type='application/json',
                    callback=lambda req: (200, {}, json.dumps(json.loads(req.body)['vocecassa'])))
    r = await chiama(mcp, 'modifica_voci', modifiche=modifiche)
    assert r['completato'] is True and [v['id'] for v in r['modificate']] == [3, 2]
    assert [b['vocecassa']['id'] for b in inviati(tb, '/vocecassa/save')] == [3, 2]


@pytest.mark.anyio
async def test_modifica_voci_errori(mcp, tb):
    messaggio = await errore(mcp, 'modifica_voci', modifiche=[
        {'voce_id': 3, 'descrizione': 'ok'}, {'voce_id': 99, 'descrizione': 'x'}])
    assert 'Nessuna voce modificata' in messaggio and 'voce 99' in messaggio
    doppie = [{'voce_id': 3, 'importo': 2}, {'voce_id': 3, 'descrizione': 'x'}]
    assert 'più volte' in await errore(mcp, 'modifica_voci', modifiche=doppie)
    assert 'nessuna modifica' in await errore(mcp, 'modifica_voci', modifiche=[{'voce_id': 3}])
    assert inviati(tb, '/vocecassa/save') == []


def test_gia_presenti_non_confonde_raccolte_fondi_e_voci_con_lo_stesso_id():
    movimenti = [Movimento(1, G, 5.0, 'a'), Movimento(2, G, 5.0, 'b')]
    voci = [nota(10, 0, 5.0, 'voce'), nota(10, 0, 5.0, 'raccolta', raccolta_fondi=True)]
    abbinati = importazione.abbina_gia_presenti(movimenti, voci, 3)
    assert len(abbinati) == 2 and abbinati[1] is not abbinati[2]
