'''
Tool Bilancio simulato: stesse forme delle risposte reali, nessuna chiamata al servizio vero.
'''
import datetime

import jwt
import pytest
import responses

from agesci_tool_bilancio_pyhelper.main import API_BASE_URL

B = API_BASE_URL
CODICE_SOCIO = '123456'
PASSWORD = 'password-finta'
OGGI = datetime.date.today()
INIZIO_ANNO = OGGI.year if OGGI.month >= 10 else OGGI.year - 1


def make_token(exp_in=datetime.timedelta(days=7)):
    now = datetime.datetime.now(datetime.timezone.utc)
    claims = {'Username': CODICE_SOCIO, 'iat': int(now.timestamp()), 'exp': int((now + exp_in).timestamp())}
    return jwt.encode(claims, 'chiave-finta-di-almeno-64-byte-per-hs512-' + 'x' * 32, algorithm='HS512')


def incarico(tipo_incarico, accesso_tipo, nome):
    return {
        'tipoIncarico': tipo_incarico, 'accessoTipo': accesso_tipo, 'codiceUnita': None, 'selected': False,
        'dati': {'creg': 'F', 'czona': 1, 'ord': 17, 'nome': nome, 'nomeGruppo': nome,
                 'nomeRegione': 'EMILIA ROMAGNA', 'nomeZona': 'ZONA PROVA', 'codiceFiscale': '00000000000'},
    }


def login_payload(token=None):
    return {
        'accessToken': token or make_token(), 'username': CODICE_SOCIO, 'version': '1',
        'userInfo': {
            'codiceSocio': int(CODICE_SOCIO), 'tipoIncarico': 0,
            'incarichiSocio': [
                incarico(2, 3, 'GRUPPO PROVA 1'),
                incarico(1, 2, 'COM ZONA PROVA'),
                incarico(0, 13, 'COM ZONA PROVA'),
            ],
        },
    }


def anno(value, inizio, edit_until):
    return {
        'value': value, 'label': str(value), 'order': value,
        'start': f'{inizio}-10-01T00:00:00', 'end': f'{inizio + 1}-09-30T23:59:59',
        'lastDateForEdit': edit_until, 'sstart': f'01/10/{inizio}', 'send': f'30/09/{inizio + 1}',
    }


def anni_payload():
    return [
        anno(6, INIZIO_ANNO, f'{INIZIO_ANNO + 2}-01-14T23:59:59'),
        anno(5, INIZIO_ANNO - 1, f'{INIZIO_ANNO + 1}-01-14T23:59:59'),
        anno(4, INIZIO_ANNO - 2, f'{INIZIO_ANNO - 1}-01-31T23:59:59'),
    ]


def conto(value, label, idtipoconto=2, tipoconto='Banca', nolongeractive=False):
    return {
        'value': value, 'label': label, 'idtipoconto': idtipoconto, 'tipoconto': tipoconto,
        'descrizione': label, 'contanti': None, 'nomeRegione': '', 'cReg': 'F', 'nomeZona': '',
        'cZona': 1, 'ordinale': 17, 'nomeGruppo': '', 'codiceUnita': None, 'nomeUnita': None,
        'nomeUnitaEsteso': None, 'idcontoparent': None, 'isdummy': False,
        'nolongeractive': nolongeractive, 'canbedeleted': False, 'idrendiconto': None,
        'data_inizio_attivita': '2020-01-01T00:00:00', 'data_fine_attivita': None,
    }


def voce(id, data, idconto=233, entrata=None, uscita=None, idtipo=None, descrizione='voce'):
    return {
        'id': id, 'idconto': idconto, 'conto': 'CONTO BANCA', 'idcategoria': None, 'categoria': None,
        'descrizione': descrizione, 'data_operazione': f'{data}T00:00:00', 'data_inserimento': f'{data}T10:00:00',
        'e_importo': entrata, 'e_idtipo': idtipo if entrata else None, 'e_codicetipo': 'A.1' if entrata else None,
        'e_descrizionetipo': 'A.1 Quote' if entrata else None,
        'u_importo': uscita, 'u_idtipo': idtipo if uscita else None, 'u_codicetipo': 'A.2' if uscita else None,
        'u_descrizionetipo': 'A.2 Oneri bancari' if uscita else None,
        'saldo': 0, 'is_saldoiniziale': False, 'is_saldoiniziale_manuale': False,
        'isdummy': False, 'consolidata': None, 'contanti': False,
    }


def tipo(value, i_o, codice, label, voce_ministero_id=None, gruppo_zona=None):
    return {
        'value': value, 'label': f'{codice} {label}', 'nome': label, 'codice': codice, 'i_o': i_o,
        'idrendiconto': 6, 'voceMinisteroId': voce_ministero_id, 'gruppoZona': gruppo_zona,
        'voceMinistero': None if voce_ministero_id is None else f'{codice} voce ministero',
        'codiceVoceMinistero': None if voce_ministero_id is None else codice,
        'selezionabile': True, 'disabled': None,
    }


VOCI = [
    voce(1, f'{INIZIO_ANNO}-10-15', entrata=120.0, idtipo=242, descrizione='Censimenti'),
    voce(2, f'{INIZIO_ANNO}-11-20', idconto=238, uscita=45.5, idtipo=300, descrizione='Bolletta luce'),
    voce(3, f'{INIZIO_ANNO}-12-05', uscita=1.0, idtipo=300, descrizione='Spese bancarie'),
    {**voce(0, f'{INIZIO_ANNO}-10-01', entrata=261.1, descrizione='Saldo Iniziale Calcolato'),
     'is_saldoiniziale': True},
]


@pytest.fixture
def anyio_backend():
    return 'asyncio'


@pytest.fixture
def tb():
    '''Tool Bilancio simulato con risposte standard'''
    with responses.RequestsMock(assert_all_requests_are_fired=False) as rsps:
        rsps.post(f'{B}/login', json=login_payload())
        rsps.get(f'{B}/rendiconto/list', json=anni_payload())
        rsps.get(f'{B}/conto/tipi_conto', json=[{'value': 1, 'label': 'Cassa'}, {'value': 2, 'label': 'Banca'}])
        rsps.post(f'{B}/conto/listbyparams', json=[
            conto(233, 'CONTO BANCA'),
            conto(238, 'CASSA CONTANTI', 1, 'Cassa'),
            conto(234, 'CHIUSO', nolongeractive=True),
        ])
        rsps.post(f'{B}/vocecassa/categorie', json=[{'value': 10, 'label': 'CENSIMENTI', 'nomeUnita': None}])
        rsps.post(f'{B}/vocecassa/listbyparams', json=VOCI)
        rsps.get(f'{B}/vocecassa/tipi_entrata', json=[
            tipo(1, 'i', 'A.1', 'Quote associative'),
            tipo(242, 'i', 'A.1', 'Quota di Gruppo', 1, 'g'),
            tipo(249, 'i', 'A.1', 'Quota censiti in zona', 1, 'z'),
        ])
        rsps.get(f'{B}/vocecassa/tipi_uscita', json=[
            tipo(2, 'o', 'A.2', 'Servizi'),
            tipo(300, 'o', 'A.2', 'Oneri bancari - gruppo', 2, 'g'),
            tipo(323, 'o', 'A.2', 'Oneri bancari - zona', 2, 'z'),
        ])
        rsps.post(f'{B}/rendiconto/checkifnoteditable', json=False)
        rsps.post(f'{B}/conto/girocontibyparams', json=[])
        yield rsps


def giroconto(id, da, a, importo, data, da_voce=None, a_voce=None, note=None):
    nomi = {233: 'CONTO BANCA', 238: 'CASSA CONTANTI'}
    return {
        'girocontoId': id, 'fromVoceCassaId': da_voce or id * 10, 'fromContoId': da, 'fromConto': nomi.get(da),
        'toVoceCassaId': a_voce or id * 10 + 1, 'toContoId': a, 'toConto': nomi.get(a), 'importo': importo,
        'dataEffettuazione': f'{data}T00:00:00', 'note': note,
    }
