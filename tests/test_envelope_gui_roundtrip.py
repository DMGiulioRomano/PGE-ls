"""
tests/test_envelope_gui_roundtrip.py

Andata e ritorno di un envelope compatto nell'editor grafico (#83): aperto dal
file e confermato senza toccare niente, il valore riscritto deve dire la stessa
cosa di quello che c'era.

La strada e' quella intera — `pge.getEnvelopeAtCursor`, gli argomenti che
`extension.js` passa al sottoprocesso, `envelope_gui.main()`, conferma — perche'
i difetti della #83 stavano nelle giunture: ogni pezzo, preso da solo, era
coerente. Le durate non sono mai 100 secondi: a 100 una percentuale e un
secondo sono lo stesso numero, e lo scambio di unita' non si vede.

matplotlib gira con `Agg`, senza finestra. Senza matplotlib il modulo salta; la
CI lo installa.
"""
import json
import re
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml

matplotlib = pytest.importorskip('matplotlib')
matplotlib.use('Agg')

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import envelope_gui as gui  # noqa: E402
import server as srv  # noqa: E402
from tests.pge_engine import ABSENT_REASON, PGE_SRC  # noqa: E402

_EXTENSION_JS = (Path(__file__).resolve().parent.parent
                 / 'clients' / 'vscode' / 'extension.js')

DURATA = 30.0
P = '[[0, -20], [50, -5], [100, -12]]'


# =============================================================================
# La strada
# =============================================================================

def _dati(valore: str, durata: float = DURATA):
    """La risposta di `pge.getEnvelopeAtCursor`, com'e' dopo il filo JSON."""
    testo = ('streams:\n'
             '  - stream_id: s1\n'
             f'    duration: {durata}\n'
             f'    volume: {valore}')
    ls = MagicMock()
    ls.workspace.get_text_document.return_value.source = testo
    dati = srv.handle_get_envelope_at_cursor(ls, ['file:///PGE_x.yml', 3, 15])
    return json.loads(json.dumps(dati))


def _argomenti_del_client(dati: dict) -> list:
    """Copia di `openEnvelopeEditorForEditing` in extension.js.

    `test_gli_argomenti_sono_quelli_del_client` la tiene ferma sui nomi.
    """
    args = [f"--ymin={dati['y_min']}", f"--ymax={dati['y_max']}",
            f"--end_time={dati['end_time']}"]
    if dati['param_name']:
        args.append(f"--param={dati['param_name']}")
    if dati['segments']:
        args.append(f"--segments={json.dumps(dati['segments'])}")
    else:
        args.append(f"--points={json.dumps(dati['points'])}")
        args.append(f"--interp={dati['interp']}")
        if dati['bp_group']:
            args.append('--bp-group')
    if dati['time_unit']:
        args.append(f"--time-unit={dati['time_unit']}")
    return args


@pytest.fixture
def apri(monkeypatch, capsys):
    """`apri(valore, gesti)` → il testo salvato alla conferma."""
    def _apri(valore, gesti=None, durata=DURATA):
        dati = _dati(valore, durata)
        assert dati is not None, f"l'editor non si apre su {valore}"

        def run(editor):
            if gesti is not None:
                gesti(editor)
            editor._on_ok(None)
            return editor._result

        monkeypatch.setattr(gui.EnvelopeEditor, 'run', run)
        monkeypatch.setattr(sys, 'argv',
                            ['envelope_gui.py', *_argomenti_del_client(dati)])
        capsys.readouterr()
        gui.main()
        return capsys.readouterr().out.strip()
    yield _apri
    import matplotlib.pyplot as plt
    plt.close('all')


# =============================================================================
# Aperto e confermato senza modifiche
# =============================================================================

# Letti come YAML, il valore scritto e quello salvato sono lo stesso dato.
FEDELI = [
    # la tabella della issue
    f'[{P}, 10.0, 4]',
    f"[{P}, 10.0, 4, 'step']",
    f"[{P}, 10.0, 4, 'cubic', 'exponential']",
    '[[[0, -20], [12.5, -5], [100, -12]], 10.0, 4]',
    f'[[0, -20], [1, -5], [{P}, 10.0, 4]]',
    # l'unico caso che a 100 s gia' tornava, meno la durata
    f'[{P}, 100.0, 4]',
    # durate: sotto il secondo, piu' di quattro cifre, oltre lo stream
    f'[{P}, 0.25, 4]',
    f'[{P}, 23.45678, 4]',
    f'[{P}, 45, 2]',
    # percentuali e valori che l'arrotondamento a quattro decimali rovina
    '[[[0, 0.00012], [33.333333, 0.5], [100, 0.00025]], 7.5, 3]',
    # una percentuale ripetuta e' la discontinuita', un pattern puo' finire
    # prima del 100, e puo' avere un punto solo
    '[[[0, 0], [50, 1], [50, 3], [80, 2]], 7.5, 3]',
    '[[[0, -6]], 7.5, 3]',
    # interpolazione × distribuzione
    f"[{P}, 10.0, 4, 'linear']",
    f"[{P}, 10.0, 4, 'cubic']",
    f"[{P}, 10.0, 4, 'step', 'logarithmic']",
    f"[{P}, 10.0, 4, 'linear', 'exponential']",
    f"[{P}, 10.0, 4, null, 'exponential']",
    f"[{P}, 10.0, 4, 'step', {{type: geometric, ratio: 1.23456}}]",
    f"[{P}, 10.0, 4, 'cubic', {{type: power, exponent: 3}}]",
    # distribuzioni che i pulsanti non sanno dire per intero
    f"[{P}, 10.0, 4, 'linear', 'exp']",
    f"[{P}, 10.0, 4, 'linear', 'geometric']",
    f"[{P}, 10.0, 4, 'linear', 'power']",
    f"[{P}, 10.0, 4, 'linear', 'linear']",
    f"[{P}, 10.0, 4, 'linear', {{type: exponential, rate: 3.5}}]",
    f"[{P}, 10.0, 4, 'linear', {{type: logarithmic, base: 4}}]",
    f"[{P}, 10.0, 4, 'linear', {{type: Geo, ratio: 0.5}}]",
    # il sesto slot, wrap
    '[[[0, -20], [80, -5]], 10.0, 4, null, null, true]',
    "[[[0, -20], [80, -5]], 10.0, 4, 'cubic', 'exponential', true]",
    "[[[0, -20], [80, -5]], 10.0, 4, 'cubic', null, false]",
    # misti: piu' cicli, la durata del secondo non e' il suo end_time
    f'[[{P}, 10.0, 4], [{P}, 25.0, 3]]',
    f"[[0, -20], [1, -5], [{P}, 10.0, 4, 'step', 'exponential']]",
    f"[[{P}, 10.0, 4], [{P}, 25.0, 3, 'cubic']]",
    f"[[{P}, 10.0, 4, 'linear'], [{P}, 25.0, 3, 'cubic']]",
    f"[[[[0, -20], [2, -5]], 'step'], [{P}, 10.0, 4, null, null, true]]",
    # un misto che finisce coi breakpoint prima della fine dello stream
    f"[[{P}, 10.0, 4, 'cubic'], [12, -3], [15, -9]]",
    f"[[{P}, 10.0, 4], [[[12, -3], [15, -9]], 'cubic']]",
]


PIENO = ("[[[0, -20], [12.5, -5], [80, -12]], 10.0, 4, 'step', "
         "{type: geometric, ratio: 1.3}, true]")


@pytest.mark.parametrize('valore', FEDELI)
def test_senza_modifiche_il_valore_non_cambia(apri, valore):
    assert yaml.safe_load(apri(valore)) == yaml.safe_load(valore)


@pytest.mark.parametrize('valore', [
    '{points: [[0, -20], [0.5, -5], [1, -12]], time_unit: normalized}',
    '{type: cubic, points: [[0, -20], [0.85, -5], [1, -12]], '
    'time_unit: normalized}',
    '{points: [[0, -20], [3, -5], [30, -12]], time_unit: absolute}',
])
def test_l_unita_dei_tempi_resta_scritta(apri, valore):
    """Senza `time_unit: normalized` gli stessi numeri sono secondi, e un
    envelope lungo tutto lo stream finisce nel primo secondo."""
    assert yaml.safe_load(apri(valore)) == yaml.safe_load(valore)


def test_l_unita_resta_anche_cambiando_forma(apri):
    salvato = yaml.safe_load(apri(
        '{points: [[0, -20], [0.5, -5], [1, -12]], time_unit: normalized}',
        lambda ed: ed._on_struttura_change('Loop')))
    assert salvato == {'points': [[[0, -20], [50, -5], [100, -12]], 1.0, 4],
                       'time_unit': 'normalized'}


@pytest.mark.parametrize('punti', [
    f'[{P}, 1.0, 6, linear, exponential]', '[[0, -20, step], [1, -5]]', 'null',
])
def test_un_dict_che_l_editor_non_sa_riscrivere_non_si_apre(punti):
    assert _dati(f'{{points: {punti}, time_unit: normalized}}') is None


@pytest.mark.parametrize('valore', [
    PIENO,
    f"[[0, -20], [1, -5], [{P}, 10.0, 4, 'step', 'exp'],"
    f" [{P}, 23.45678, 3, 'cubic'], [24, -3], [25, -9]]",
])
def test_guardare_non_cambia_niente(apri, valore):
    """Passare per ogni segmento, l'anteprima del ciclo e quella totale."""
    def gira(ed):
        for i in range(len(ed._segments)):
            ed._on_seg_click(i)
            if ed._struttura == 'loop':
                ed._on_tab_click(True)
                ed._on_tab_click(False)
        ed._on_total_preview_click()
        ed._on_total_preview_click()
        ed._on_seg_click(0)

    assert yaml.safe_load(apri(valore, gira)) == yaml.safe_load(valore)


def test_il_nome_del_tipo_esce_canonico(apri):
    """`' CUBIC '` e' la cubica per il motore (#72), e si salva `cubic`."""
    salvato = yaml.safe_load(apri(f"[{P}, 10.0, 4, ' CUBIC ', 'exponential']"))
    assert salvato == yaml.safe_load(f"[{P}, 10.0, 4, cubic, exponential]")


def test_i_numeri_piccoli_restano_numeri(apri):
    """`1e-05` senza punto, per YAML 1.1, e' una stringa."""
    salvato = yaml.safe_load(apri('[[[0, 0.00001], [100, 1]], 10.0, 4]'))
    assert salvato == [[[0, 0.00001], [100, 1]], 10.0, 4]


# =============================================================================
# Che cosa vede chi apre
# =============================================================================

def test_la_casella_end_time_segue_il_segmento(apri):
    visti = []

    def guarda(ed):
        visti.append((ed.txt_endtime.text, ed.ax.get_xlim()))
        for i in (1, 2, 0):
            ed._on_seg_click(i)
            visti.append((ed.txt_endtime.text, ed.ax.get_xlim()))

    apri(f'[[{P}, 10.125, 4], [{P}, 23.45678, 3], [24, -6], [30, -6]]', guarda)
    assert [float(t) for t, _ in visti] == [10.125, 23.45678, 30, 10.125]
    # il pattern di un ciclo si disegna in percentuale, dall'apertura
    assert [x for _, x in visti[:2]] == [(0.0, 100.0)] * 2
    assert visti[0] == visti[3]


def test_i_pulsanti_dicono_interpolazione_e_distribuzione(apri):
    visti = []

    def guarda(ed):
        for i in range(3):
            ed._on_seg_click(i)
            visti.append((ed.radio_interp.value_selected,
                          ed.radio_loop.value_selected))

    apri(f"[[{P}, 5, 4, 'step', 'exponential'], [{P}, 10, 4, 'cubic', 'geo'],"
         f" [{P}, 15, 4]]", guarda)
    assert visti == [('Step', 'Accelerando'), ('Cubic', 'Geometrico'),
                     ('Linear', 'Base')]


# =============================================================================
# Una modifica cambia solo quello che tocca
# =============================================================================

def _con(slot: int, valore) -> list:
    atteso = yaml.safe_load(PIENO)
    atteso[slot] = valore
    return atteso


@pytest.mark.parametrize('gesto, atteso', [
    (lambda ed: ed.txt_endtime.set_val('12.5'), _con(1, 12.5)),
    (lambda ed: ed.txt_nreps.set_val('7'), _con(2, 7)),
    (lambda ed: ed.radio_interp.set_active(2), _con(3, 'cubic')),
    (lambda ed: ed.txt_extra.set_val('2.5'),
     _con(4, {'type': 'geometric', 'ratio': 2.5})),
], ids=['end_time', 'n_reps', 'interp', 'ratio'])
def test_una_modifica_tocca_uno_slot(apri, gesto, atteso):
    assert yaml.safe_load(apri(PIENO, gesto)) == atteso


@pytest.mark.parametrize('etichetta, spec', [
    ('Accelerando', 'exponential'), ('Ritardando', 'logarithmic'),
    ('Power law', {'type': 'power', 'exponent': 2.0}), ('Base', None),
])
def test_cambiare_distribuzione_tiene_il_tipo(apri, etichetta, spec):
    def gesto(ed):
        nomi = [l.get_text() for l in ed.radio_loop.labels]
        ed.radio_loop.set_active(nomi.index(etichetta))

    assert yaml.safe_load(apri(PIENO, gesto)) == _con(4, spec)


def test_trascinare_un_punto_muove_solo_quello(apri):
    """Il numero nato dal mouse si arrotonda; gli altri restano com'erano."""
    from matplotlib.backend_bases import MouseEvent

    def gesto(ed):
        ed.y_min = -60.0   # senza bridge la finestra sarebbe (0, 1)
        ed._reset_view()
        ed.fig.canvas.draw()
        for nome, punto in (('button_press_event', (12.5, -5)),
                            ('motion_notify_event', (41.23456, -7.123456)),
                            ('button_release_event', (41.23456, -7.123456))):
            x, y = ed.ax.transData.transform(punto)
            ed.fig.canvas.callbacks.process(
                nome, MouseEvent(nome, ed.fig.canvas, x, y, button=1))

    salvato = yaml.safe_load(apri(PIENO, gesto))
    x, y = salvato[0][1]
    assert (x, y) == (pytest.approx(41.23, abs=0.2),
                      pytest.approx(-7.12, abs=0.2))
    assert (x, y) == (round(x, 2), round(y, 4))
    salvato[0][1] = [12.5, -5]
    assert salvato == yaml.safe_load(PIENO)


def test_annulla_riporta_com_era(apri):
    def gesto(ed):
        ed.radio_interp.set_active(0)
        ed._undo()

    assert yaml.safe_load(apri(PIENO, gesto)) == yaml.safe_load(PIENO)


def test_un_end_time_prima_dell_inizio_non_si_prende(apri):
    """Scrivere «12» passa per «1», che per un ciclo che parte a 5 non e' una
    fine: il segmento tiene l'ultimo valore buono."""
    valore = f'[[0, -20], [5, -5], [{P}, 10.0, 4]]'

    def gesto(ed):
        ed._on_seg_click(1)
        for testo in ('', '1', 'nan', 'inf'):
            ed.txt_endtime.set_val(testo)

    assert yaml.safe_load(apri(valore, gesto)) == yaml.safe_load(valore)


def test_la_casella_n_reps_ha_il_tetto_del_motore(apri):
    """Oltre 100 000 la casella tiene l'ultimo valore buono (#85): scritto nel
    file il motore lo rifiuterebbe, e l'anteprima riempirebbe la memoria. Mai
    piu' di 100 001 qui: se il controllo sparisse, la riempirebbe il test."""
    assert yaml.safe_load(apri(
        PIENO, lambda ed: ed.txt_nreps.set_val('100000'))) == _con(2, 100_000)

    def gesto(ed):
        ed.txt_nreps.set_val('7')
        ed.txt_nreps.set_val('100001')

    assert yaml.safe_load(apri(PIENO, gesto)) == _con(2, 7)


def test_da_ciclo_a_breakpoint_i_tempi_sono_secondi(apri):
    salvato = yaml.safe_load(apri(
        f"[[0, -20], [2, -5], [{P}, 10.0, 4, 'step']]",
        lambda ed: (ed._on_seg_click(1),
                    ed._on_struttura_change('Breakpoints'))))
    assert salvato == [[0, -20], [2, -5],
                       [[[2, -20], [6, -5], [10, -12]], 'step']]


def test_aggiungere_un_segmento_dopo_un_ciclo(apri):
    """La divisione a meta' accorcia il ciclo; il suo pattern non cambia."""
    def gesto(ed):
        ed._on_add_segment()
        ed._on_overlay_click(2)   # + Loop
        ed._on_overlay_click(1)   # Aggiungi

    salvato = yaml.safe_load(apri(f"[{P}, 10.0, 4, 'step']", gesto))
    assert salvato[0] == yaml.safe_load(f'[{P}, 5.0, 4, step]')
    assert salvato[1][1:] == [10.0, 4]


# =============================================================================
# Dove l'editor non sa mostrare, non si apre
# =============================================================================

@pytest.mark.parametrize('valore', [
    "[[[0, 0, 'step'], [100, 1]], 10.0, 4]",       # tipo per-punto nel pattern
    '[[[0, 0], [100, 1]], 10.0, 4.5]',             # n_reps non intero
    '[[[0, 0], [100, 1]], 10.0, 0]',
    '[[[0, 0], [100, 1]], 10.0, 100001]',          # oltre il tetto (#85)
    '[[0, 0], [1, 1], [[[0, 0], [100, 1]], 10.0, 100001]]',
    '[[[0, 0], [100, 1]], -1, 4]',
    '[[[0, 0], [150, 1]], 10.0, 4]',               # percentuale fuori
    '[[[50, 0], [20, 1]], 10.0, 4]',               # che torna indietro
    '[[0, 0], [12, 1], [[[0, 0], [100, 1]], 10.0, 4]]',  # finisce prima
])
def test_non_si_apre(valore):
    """Aprirlo vorrebbe dire riscriverlo diverso: l'errore lo dice la
    diagnostica, sul testo com'e' scritto."""
    assert _dati(valore) is None


def test_al_tetto_delle_ripetizioni_si_apre():
    """100 000 il motore le accetta: solo oltre l'editor resta chiuso (#85)."""
    dati = _dati('[[[0, 0], [100, 1]], 10.0, 100000]')
    assert dati['segments'][0]['n_reps'] == 100_000


# =============================================================================
# Il client
# =============================================================================

def test_gli_argomenti_sono_quelli_del_client():
    """La copia qui sopra passa gli stessi nomi di extension.js."""
    js = _EXTENSION_JS.read_text(encoding='utf-8')
    corpo = js[js.index('async function openEnvelopeEditorForEditing'):]
    corpo = corpo[:corpo.index('runEnvelopeGui(')]
    qui = set()
    for valore in (f'[{P}, 10.0, 4]', "[[[0, 0], [1, 1]], 'step']",
                   '{points: [[0, 0], [1, 1]], time_unit: normalized}'):
        qui |= {a.split('=')[0] for a in _argomenti_del_client(_dati(valore))}
    assert set(re.findall(r'--[a-z_-]+', corpo)) == qui


# =============================================================================
# Il motore ci legge la stessa curva
# =============================================================================

@pytest.fixture(scope='module')
def Envelope():
    if PGE_SRC is None:
        pytest.skip(ABSENT_REASON)
    prima, percorso = set(sys.modules), list(sys.path)
    sys.path.insert(0, PGE_SRC)
    from pge.envelopes.envelope import Envelope as classe
    yield classe
    sys.path[:] = percorso
    for nome in set(sys.modules) - prima:
        if nome.split('.')[0] == 'pge':
            del sys.modules[nome]


# La tabella della issue, il nome che esce canonico, e i breakpoint finali di
# una cubica, dove il punto implicito dell'editor sposterebbe le tangenti.
@pytest.mark.parametrize('valore', [
    *FEDELI[:5],
    f"[{P}, 10.0, 4, ' CUBIC ', 'exponential']",
    f"[[{P}, 10.0, 4, 'cubic'], [12, -3], [15, -9]]",
])
def test_il_motore_legge_la_stessa_curva(apri, Envelope, valore,
                                         monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)  # il logger del builder scrive in logs/
    scritto = Envelope(yaml.safe_load(valore))
    salvato = Envelope(yaml.safe_load(apri(valore)))
    istanti = [i * 50.0 / 997 for i in range(998)]
    assert ([salvato.evaluate(t) for t in istanti]
            == pytest.approx([scritto.evaluate(t) for t in istanti], abs=1e-9))
