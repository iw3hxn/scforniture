"""Rapporto Tecnico (fsm.order) e Ordine di Lavoro (repair.order) come li stampava OpenERP 6.1.

Il 6.1 stampava con Aeroo due modelli ODT impaginati da LibreOffice:

- «Rapporto Tecnico» (report Rapporto_Tecnico, profile_sc/repair_machine/report/rapporto_tecnico4.odt) sul
  rapporto tecnico, in 19 la visita fsm.order;
- «Ordine di Lavoro» e «Ordine di Lavoro Nuovo» (Richiesta_Intervento e Richiesta_Intervento2, lo stesso
  richiesta_intervento4.odt) sulla riparazione repair.order.

Come per l'ordine fornitore (report/purchase_order), l'impaginazione di LibreOffice e' rifatta qui in Python e
QWeb disegna le pagine con elementi a coordinate assolute, in mm: le tabelle dell'ODT diventano righe con la loro
altezza (minima dell'ODT o quella del testo, che va a capo con le larghezze dei caratteri lette dai TrueType), e
le righe passano alla pagina dopo intere, come in LibreOffice; un testo lungo si spezza fra due pagine a riga
intera. Le misure vengono dai PDF del 6.1 (rapporti RT/16827, RT/7046 su due pagine, RT/7864; ordini 26/1017,
26/1021, 26/0815, 17/0809 su dodici pagine).

I dati sono quelli migrati dal passo «repairs» dell'ETL (fornitureospedaliere/migration/fo_etl/repairs.py). Dove
il 19 li tiene in un'altra forma, la stampa li riporta alla forma del 6.1, dedotta dai dati:

- il presidio (OSPEDALE) e' il nome dell'indirizzo 6.1 (`res.partner.address.name_get`): «P: » per gli indirizzi
  di tipo «altro», il nome se diverso da quello del cliente, poi citta' (provincia), via;
- lo strumento e' il nome della macchina 6.1, cioe' il nome dell'attrezzatura senza il suffisso « - Matr. …» che
  l'ETL aggiunge perche' in 19 il nome e' unico;
- i prodotti usati sono la tabella della visita (used_products_html), l'unica che tiene anche le righe 6.1
  senza movimento di magazzino;
- i tipi d'intervento sono le etichette fsm.tag senza figli, nell'ordine e con l'attivazione del 6.1
  (`repair_type_category.sequence/active`, non migrati: SEQUENCE_61).
"""

import base64
import logging
import re
from datetime import datetime

import pytz
from lxml import html as lxml_html

from odoo import api, models
from odoo.tools import file_open

try:
    from PIL import ImageFont
except ImportError:  # pragma: no cover - Pillow e' una dipendenza di Odoo
    ImageFont = None

_logger = logging.getLogger(__name__)

PAGE_W = 210.0
PT = 25.4 / 72  # mm per punto tipografico

FONT_FILES = {
    ("dejavu", False): "DejaVuSans.ttf",
    ("dejavu", True): "DejaVuSans-Bold.ttf",
    ("serif", False): "LiberationSerif-Regular.ttf",
}
FONT_CSS = {
    "dejavu": "'DejaVu Sans', sans-serif",
    "serif": "'Liberation Serif', 'Times New Roman', serif",
}
# Distanza fra il bordo alto del riquadro CSS (line-height 1) e la linea di base, in em.
BASELINE_EM = {"dejavu": 0.846, "serif": 0.838}
_FONT_CACHE = {}

# Filetti: il bordo 0,5 pt delle tabelle dell'ODT e il capello (0,05 pt) delle tabelle annidate, che
# wkhtmltopdf disegna largo un px del dispositivo (0,13 mm a 192 dpi).
THICK = 0.18
THIN = 0.14
GRAY = "#cccccc"
FRAME_GRAY = "#808080"  # i bordi della testata (Tabella1)

# Interlinea di LibreOffice per DejaVu Sans (ascendente + discendente = 1,164 em), in mm per corpo.
LINE = {size: size * 1.1641 * PT for size in (8, 9, 10, 11, 14, 15, 18)}

# 6.1 repair_type_category: sequenza e attivazione, non migrate su fsm.tag. La stampa elenca le categorie
# senza figli attive in quest'ordine (Parser._line_description2: search order='sequence'). Chiave: l'id 6.1
# (xmlid fo61.repair_type_category_<id>); valore: (sequenza, attiva).
SEQUENCE_61 = {
    11: (5, True), 14: (6, True), 9: (10, True), 20: (10, True), 19: (15, True), 12: (20, True), 7: (30, True),
    13: (35, True), 8: (40, False), 21: (40, True), 15: (45, True), 22: (50, True), 23: (60, True),
}


def _font(family, bold):
    key = (family, bold)
    if key not in _FONT_CACHE:
        font = None
        if ImageFont is not None:
            try:
                font = ImageFont.truetype(FONT_FILES[key], 1000)
            except OSError:
                _logger.warning("Repair print: font %s not found, line breaks are estimated", FONT_FILES[key])
        _FONT_CACHE[key] = font
    return _FONT_CACHE[key]


def text_width(text, size, family="dejavu", bold=False):
    """Larghezza in mm di `text` al corpo `size` (pt)."""
    font = _font(family, bold)
    if font is None:
        return len(text) * size * 0.55 * PT
    return font.getlength(text) / 1000 * size * PT


def _split_tokens(paragraph):
    """Le unita' che LibreOffice non spezza: una parola con gli spazi che la seguono, e dopo un trattino fra due
    caratteri alfanumerici («AF-101P» si spezza dopo «AF-»)."""
    result = []
    for token in re.findall(r"[^ ]* *", paragraph):
        if token:
            result.extend(t for t in re.split(r"(?<=[0-9A-Za-z]-)(?=[0-9A-Za-z])", token) if t)
    return result


def wrap(text, width, size, bold=False, first_width=None):
    """Le righe in cui LibreOffice manda a capo `text` in una cella larga `width` mm (la prima riga larga
    `first_width`, quando un'etichetta in grassetto la precede). Gli a capo del testo restano; una parola piu'
    lunga della riga si spezza dove non ci sta piu'."""
    lines = []
    for paragraph in (text or "").split("\n"):
        line = ""
        for token in _split_tokens(paragraph):
            limit = first_width if (first_width is not None and not lines) else width
            if text_width((line + token).rstrip(" "), size, bold=bold) <= limit:
                line += token
                continue
            if line:
                lines.append(line)
                line = ""
            word = token
            while True:
                limit = first_width if (first_width is not None and not lines) else width
                if text_width(word.rstrip(" "), size, bold=bold) <= limit:
                    break
                cut = len(word.rstrip(" "))
                while cut > 1 and text_width(word[:cut], size, bold=bold) > limit:
                    cut -= 1
                lines.append(word[:cut])
                word = word[cut:]
            line = word
        lines.append(line)
    return lines


def _aeroo(value):
    """Un valore come Aeroo lo mette nell'ODT: se contiene a capo, gli a capo spariscono e gli spazi restano;
    se no, gli spazi ripetuti diventano uno (lo spazio bianco dell'XML). Misurato sui PDF del 6.1: RT/15274,
    ordini 26/0896 e 17/0809."""
    value = value or ""
    if "\n" in value:
        return value.replace("\r", "").replace("\n", "")
    return re.sub(" {2,}", " ", value)


def _html_to_text(value):
    """Il testo 6.1 da un campo html scritto dall'ETL con plaintext2html: <br/> torna a capo, i paragrafi
    (due o piu' a capo nel 6.1) tornano a una riga vuota."""
    if not value:
        return ""
    root = lxml_html.fragment_fromstring(str(value), create_parent="div")
    parts = []

    def walk(node):
        if node.tag == "br":
            parts.append("\n")
        elif node.tag == "p" and parts and not "".join(parts).endswith("\n\n"):
            parts.append("\n\n" if "".join(parts).strip() else "")
        if node.tag != "br" and node.text:
            parts.append(node.text)
        for child in node:
            walk(child)
            if child.tail:
                parts.append(child.tail)

    walk(root)
    return "".join(parts).strip("\n")


def _used_products(value):
    """Le righe «Prodotti usati» del 6.1 dalla tabella della visita: codice, descrizione, seriale, quantita'.

    Colonne della tabella dell'ETL: Prodotto («[codice] nome»), Descrizione, Quantita' (1,5), Lotto, Movimento.
    La quantita' torna nella forma del 6.1 (float Python: «1.0», «20.0»)."""
    if not value:
        return []
    root = lxml_html.fragment_fromstring(str(value), create_parent="div")
    rows = []
    for tr in root.iter("tr"):
        cells = [td.text_content() for td in tr.findall("td")]
        if len(cells) < 4:
            continue
        match = re.match(r"\[([^\]]*)\]", cells[0])
        qty = cells[2].strip()
        try:
            qty = str(float(qty.replace(".", "").replace(",", "."))) if qty else ""
        except ValueError:
            pass
        rows.append({"code": match.group(1) if match else "", "name": cells[1], "lot": cells[3], "qty": qty})
    return rows


class RepairCanvas:
    """Le pagine di una stampa, con i loro elementi a coordinate in mm."""

    def __init__(self):
        self.pages = []
        self.page = None

    def new_page(self):
        self.page = {"items": []}
        self.pages.append(self.page)
        return self.page

    def text(self, x, y, text, size, bold=False, family="dejavu", align="left", page=None):
        """Un testo con la linea di base a `y`. `x` e' il bordo sinistro, il destro o il centro."""
        if text in (None, False, ""):
            return
        page = page or self.page
        top = y - BASELINE_EM[family] * size * PT
        # QtWebKit disegna i corpi a mezzo px CSS: corpo arrotondato e riportato alla misura con una scala.
        px = size * 96 / 72
        px_round = max(round(px * 2) / 2, 0.5)
        fix = px / px_round
        style = [f"top: {top:.2f}mm", f"font-size: {px_round}px", f"font-family: {FONT_CSS[family]}",
                 f"font-weight: {'bold' if bold else 'normal'}"]
        if align == "right":
            style.append(f"left: 0; width: {x:.2f}mm; text-align: right")
            origin = "100% 0"
        elif align == "center":
            style.append(f"left: {x - 50:.2f}mm; width: 100mm; text-align: center")
            origin = "50% 0"
        else:
            style.append(f"left: {x:.2f}mm; width: {PAGE_W - x:.2f}mm")
            origin = "0 0"
        if re.search("f[filt]", str(text)):
            # why: con optimizeLegibility QtWebKit fonde «ffi», «fi», «fl» in una legatura che LibreOffice non fa
            style.append("text-rendering: optimizeSpeed")
        if abs(fix - 1) > 1e-4:
            style.append(f"-webkit-transform: scale({fix:.4f}); -webkit-transform-origin: {origin}")
        page["items"].append({"kind": "text", "text": str(text), "style": "; ".join(style)})

    def hline(self, y, x0, x1, weight=THICK, color="#000"):
        self.page["items"].append({"kind": "rule", "style": f"left: {x0:.2f}mm; top: {y - weight / 2:.2f}mm; "
                                                            f"width: {x1 - x0:.2f}mm; height: {weight}mm; background: {color}"})

    def vline(self, x, y0, y1, weight=THICK, color="#000"):
        self.page["items"].append({"kind": "rule", "style": f"left: {x - weight / 2:.2f}mm; top: {y0:.2f}mm; "
                                                            f"width: {weight}mm; height: {y1 - y0:.2f}mm; background: {color}"})

    def box(self, x0, y0, x1, y1, color=GRAY):
        self.page["items"].append({"kind": "rule", "style": f"left: {x0:.2f}mm; top: {y0:.2f}mm; width: {x1 - x0:.2f}mm; "
                                                            f"height: {y1 - y0:.2f}mm; background: {color}"})

    def img(self, src, x0, y0, x1, y1):
        self.page["items"].append({"kind": "img", "src": src,
                                   "style": f"left: {x0:.2f}mm; top: {y0:.2f}mm; width: {x1 - x0:.2f}mm; height: {y1 - y0:.2f}mm"})


_IMAGE_CACHE = {}


def _logo_src():
    """Il logo dell'ODT incorporato nella pagina (data URI): wkhtmltopdf non deve scaricarlo dal server."""
    if "logo" not in _IMAGE_CACHE:
        with file_open("fornitureospedaliere_report/static/src/img/repair/company_logo.jpg", "rb") as image:
            _IMAGE_CACHE["logo"] = "data:image/jpeg;base64," + base64.b64encode(image.read()).decode()
    return _IMAGE_CACHE["logo"]


def _intervention_line(types, selected):
    """`Parser._line_description2` del 6.1: «  □ NOME» per ogni tipo, « ■ NOME» per quelli della riparazione,
    a righe di meno di 130 caratteri."""
    lines = [""]
    for name in types:
        item = "{} {}".format(" ■" if name in selected else "  □", name.upper())
        if len(lines[-1]) + len(item) < 130:
            lines[-1] += item
        else:
            lines.append(item)
    return lines


# ----------------------------------------------------------------------
# Rapporto Tecnico (rapporto_tecnico4.odt)
# ----------------------------------------------------------------------

class RtGeometry:
    """Misure del Rapporto Tecnico, in mm dal bordo della pagina (margini dell'ODT 0,5 cm)."""

    TOP, LIMIT = 4.99, 291.99  # area utile della pagina
    LEFT, RIGHT = 5.95, 205.06  # Tabella2: bordi sinistro e destro
    MID = 98.02  # colonna destra delle righe anagrafiche
    LABEL_X, RIGHT_X = 7.2, 99.3
    GRAY_X1 = 54.02  # fine della cella grigia delle intestazioni
    FULL_W = 196.6  # testo su tutta la larghezza
    HALF_W, RIGHT_W = 89.45, 104.4  # 9,208 cm meno rientri e bordo: 89,43 mm
    ROW = 8.12  # riga minima (0,811 cm piu' il bordo)
    # prodotti: colonne della tabella annidata e del blocco ore
    COLS = (5.26, 40.24, 133.21, 160.23, 175.33)
    ORE_X0, ORE_X1, ORE_MID = 175.44, 205.32, 195.51


def _rt_lines(canvas, y, height, label=False):
    """Bordi di una riga di Tabella2: in alto e ai lati; le intestazioni hanno la cella grigia."""
    g = RtGeometry
    if label:
        canvas.box(5.93, y, g.GRAY_X1, y + height)
        canvas.vline(g.GRAY_X1, y, y + height)
    canvas.hline(y, g.LEFT, g.RIGHT)
    canvas.vline(g.LEFT, y, y + height)
    canvas.vline(g.RIGHT, y, y + height)


def build_rapporto(data):
    """Le pagine del Rapporto Tecnico. `data`: i valori gia' nella forma del 6.1 (stringhe)."""
    g = RtGeometry
    c = RepairCanvas()
    c.new_page()
    # Tabella1: logo, titolo, ordine di lavoro, data
    c.img(_logo_src(), 7.0, 5.2, 50.7, 28.7)
    for x in (5.77, 77.0, 137.36, 164.76, 205.06):
        c.vline(x, 5.12, 38.16, color=FRAME_GRAY)
    c.hline(5.12, 5.68, 205.14, color=FRAME_GRAY)
    c.hline(38.16, 5.68, 205.14, color=FRAME_GRAY)
    c.text(108.71, 13.9, "RAPPORTO", 14, bold=True, align="center")
    c.text(108.71, 19.6, "TECNICO", 14, bold=True, align="center")
    c.text(107.18, 33.1, "Nr. " + (data["name"] or " " * 14), 11, bold=True, align="center")
    c.text(151.06, 10.9, "Ordine di", 11, bold=True, align="center")
    c.text(151.06, 15.4, "Lavoro", 11, bold=True, align="center")
    c.text(151.06, 19.9, data["repair_name"], 11, bold=True, align="center")
    c.text(184.91, 10.9, "Del", 11, bold=True, align="center")
    c.text(184.91, 17.5, data["repair_date"], 11, bold=True, align="center")

    state = {"y": 38.36}

    def need(height, split=None):
        """Porta il cursore alla pagina dopo se la riga non ci sta."""
        if state["y"] + height > g.LIMIT:
            c.hline(state["y"], g.LEFT, g.RIGHT)
            c.new_page()
            state["y"] = g.TOP + 0.13

    def pair_row(left_label, left_value, right_label=None, right_value=None, right_bold=False):
        left = wrap(left_value, g.HALF_W if right_label is not None else g.FULL_W, 10) if left_value else []
        right = wrap(right_value, g.RIGHT_W, 10, bold=right_bold) if right_value else []
        n = max(len(left), len(right), 1)
        height = max(g.ROW, 3.70 + n * LINE[10] + 0.2)
        need(height)
        y = state["y"]
        _rt_lines(c, y, height)
        c.text(g.LABEL_X, y + 3.04, left_label, 9, bold=True)
        for i, line in enumerate(left):
            c.text(g.LABEL_X, y + 7.04 + i * LINE[10], line, 10)
        if right_label is not None:
            c.vline(g.MID, y, y + height)
            c.text(g.RIGHT_X, y + 3.04, right_label, 9, bold=True)
            for i, line in enumerate(right):
                c.text(g.RIGHT_X, y + 7.04 + i * LINE[10], line, 10, bold=right_bold)
        state["y"] += height

    def label_row(label, size=9, height=g.ROW, dy=2.96):
        need(height)
        y = state["y"]
        _rt_lines(c, y, height, label=True)
        c.text(g.LABEL_X, y + dy, label, size, bold=True)
        state["y"] += height

    def text_row(value):
        """Un testo su tutta la larghezza: va a capo, e si spezza fra due pagine a riga intera."""
        lines = wrap(value, g.FULL_W, 9) if value else []
        while True:
            fit = len(lines)
            height = max(g.ROW, fit * LINE[9] + 0.2)
            while fit > 1 and state["y"] + max(g.ROW, fit * LINE[9] + 0.2) > g.LIMIT:
                fit -= 1
            if state["y"] + max(g.ROW, fit * LINE[9] + 0.2) > g.LIMIT:
                need(g.LIMIT)  # nemmeno una riga: pagina nuova
                continue
            height = max(g.ROW, fit * LINE[9] + 0.2) if fit < len(lines) else height
            y = state["y"]
            _rt_lines(c, y, height)
            for i, line in enumerate(lines[:fit]):
                c.text(g.LABEL_X, y + 2.96 + i * LINE[9], line, 9)
            state["y"] += height
            lines = lines[fit:]
            if not lines:
                return
            need(g.LIMIT)

    pair_row("CLIENTE", data["customer"], "STRUMENTO", data["machine"])
    pair_row("OSPEDALE", data["site"], "MATRICOLA", data["serial"])
    pair_row("REPARTO", data["ward"], "INVENTARIO", data["inventory"], right_bold=True)
    pair_row("RIFERIMENTO CLIENTE", data["customer_ref"], "DATA RIFERIMENTO CLIENTE", data["customer_ref_date"], right_bold=True)
    pair_row("TECNICO ASSEGNATARIO", data["technician"])
    label_row("TIPO INTERVENTO", size=10, height=6.12, dy=3.3)
    # tipi d'intervento: nel Rapporto Tecnico gli a capo di _line_description2 si perdono (un'unica riga che
    # LibreOffice manda a capo), poi il paragrafo di _line_description3 (uno spazio)
    types = wrap("".join(data["intervention_lines"]), g.FULL_W, 8) + [" "]
    height = len(types) * LINE[8] + 0.2
    need(height)
    y = state["y"]
    _rt_lines(c, y, height)
    for i, line in enumerate(types):
        c.text(g.LABEL_X, y + 2.68 + i * LINE[8], line, 8)
    state["y"] += height
    label_row("DESCRIZIONE")
    text_row(data["description"])
    label_row("GUASTO RISCONTRATO")
    text_row(data["fault_found"])
    label_row("RICERCA GUASTO")
    text_row(data["fault_search"])
    text_row("")
    label_row("LAVORO ESEGUITO")
    text_row(data["work_done"])
    text_row("")
    label_row("VERIFICA FUNZIONALE")
    text_row(data["functional_check"])
    # riga di tre celle vuote
    need(g.ROW)
    y = state["y"]
    _rt_lines(c, y, g.ROW)
    c.vline(68.96, y, y + g.ROW)
    c.vline(132.84, y, y + g.ROW)
    state["y"] += g.ROW
    c.hline(state["y"], g.LEFT, g.RIGHT)

    _rt_products(c, state, data)
    _rt_signature(c, state, data)
    return c.pages


def _rt_hours_block(c, top, bottom, data, first):
    """La colonna delle ore a destra dei prodotti (Tabella3/5, colonne B e C)."""
    g = RtGeometry
    x0, x1, xm = g.ORE_X0, g.ORE_X1, g.ORE_MID
    c.vline(x0, top, bottom)
    c.vline(x1, top, bottom, weight=THIN)
    if not first:
        c.vline(xm, top, bottom, weight=THIN)
        return
    rows = (("gray", 9.35), ("value", 8.12), ("gray", 9.52), ("value", 8.12), ("gray", 9.52))
    y = top
    edges = []
    for kind, height in rows:
        if kind == "gray":
            c.box(x0, y, x1, y + height)
        edges.append(y)
        y += height
    edges.append(y)
    for e in edges:
        c.hline(e, x0, x1, weight=THIN)
    c.vline(xm, edges[4], bottom, weight=THIN)
    center = (x0 + x1) / 2
    c.text(center, edges[0] + 3.92, "ORE LAVORO IN", 9, bold=True, align="center")
    c.text(center, edges[0] + 3.92 + LINE[9], "LABORATORIO", 9, bold=True, align="center")
    _hours_value(c, center, edges[1] + 4.42, data["lab_hours"])
    c.text(center, edges[2] + 4.04, "ORE LAVORO", 9, bold=True, align="center")
    c.text(center, edges[2] + 4.04 + LINE[9], "DAL CLIENTE", 9, bold=True, align="center")
    _hours_value(c, center, edges[3] + 4.42, data["customer_hours"])
    c.text((x0 + xm) / 2, edges[4] + 4.1, "ORE", 9, bold=True, align="center")
    c.text((x0 + xm) / 2, edges[4] + 4.1 + LINE[9], "VIAGGIO", 9, bold=True, align="center")
    c.text((xm + x1) / 2, edges[4] + 4.1, "CAT", 9, bold=True, align="center")
    _hours_value(c, (x0 + xm) / 2, edges[5] + 4.36, data["travel_hours"])


def _hours_value(c, center, baseline, value):
    """Un valore delle ore, centrato, sul fondo grigio del segnaposto Aeroo (come nel PDF del 6.1)."""
    if not value:
        return
    width = text_width(value, 10)
    c.box(center - width / 2, baseline - 3.27, center + width / 2, baseline + 0.86, "#dddddd")
    c.text(center, baseline, value, 10, align="center")


HOURS_MIN = 9.35 + 8.12 + 9.52 + 8.12 + 9.52 + 8.12


def _rt_products(c, state, data):
    """Prodotti usati e ore (Tabella3 se il rapporto non ha righe, Tabella5 con le righe)."""
    g = RtGeometry
    cols = g.COLS
    top = state["y"] + 0.22
    if top + HOURS_MIN + 1 > g.LIMIT:
        c.new_page()
        top = g.TOP + 0.07
    c.hline(top, 5.29, g.ORE_X0)
    c.hline(top - 0.08, g.ORE_X0, g.ORE_X1, weight=THIN)
    lines = data["products"]
    header_top = top + 0.9
    # intestazione grigia
    c.box(cols[0] + 0.1, header_top, cols[4], header_top + 5.64)
    for x in cols:
        c.vline(x, header_top, header_top + 5.64, weight=THIN)
    c.hline(header_top, cols[0], cols[4], weight=THIN)
    for label, x0, x1 in (("Codice", cols[0], cols[1]), ("Descrizione", cols[1], cols[2]),
                          ("Seriale", cols[2], cols[3]), ("Q.tà", cols[3], cols[4])):
        c.text((x0 + x1) / 2, header_top + 3.88, label, 9, bold=True, align="center")
    y = header_top + 5.64
    page_top, first = top, True
    if not lines:
        # otto righe vuote e il paragrafo che chiude la cella
        for _i in range(8):
            c.hline(y, cols[0], cols[4], weight=THIN)
            for x in cols:
                c.vline(x, y, y + 5.66, weight=THIN)
            y += 5.66
        c.hline(y, cols[0], cols[4], weight=THIN)
        bottom = max(y + 3.5, top + HOURS_MIN)
    else:
        for line in lines:
            # le celle vanno a capo nella loro colonna (un seriale lungo, RT/15274), la riga si allunga
            cells = [wrap(line[key], cols[i + 1] - cols[i] - 1.94, 9) for i, key in enumerate(("code", "name", "lot", "qty"))]
            row_h = 5.64 + (max(len(cell) for cell in cells) - 1) * LINE[9] + 0.04
            if y + row_h + 1.06 > g.LIMIT:
                bottom = y + 1.06
                c.hline(y, cols[0], cols[4], weight=THIN)
                c.vline(5.38, page_top, bottom)
                _rt_hours_block(c, page_top, bottom, data, first)
                c.hline(bottom, 5.29, g.ORE_X0)
                c.hline(bottom, g.ORE_X0, g.ORE_X1, weight=THIN)
                c.new_page()
                first = False
                page_top = 5.06
                y = 6.16
            c.hline(y, cols[0], cols[4], weight=THIN)
            for x in cols:
                c.vline(x, y, y + row_h, weight=THIN)
            for x, cell in zip((cols[0] + 0.94, cols[1] + 0.96, cols[2] + 0.97, cols[3] + 0.97), cells, strict=True):
                for i, text in enumerate(cell):
                    c.text(x, y + 3.9 + i * LINE[9], text, 9)
            y += row_h
        c.hline(y, cols[0], cols[4], weight=THIN)
        bottom = y + 1.06
        if first:
            bottom = max(bottom, top + HOURS_MIN)
    c.vline(5.38, page_top, bottom)
    _rt_hours_block(c, page_top, bottom, data, first)
    c.hline(bottom, 5.29, g.ORE_X0)
    c.hline(bottom, g.ORE_X0, g.ORE_X1, weight=THIN)
    state["y"] = bottom


def _rt_signature(c, state, data):
    """Tabella9 (tecnico, data, firma del cliente) e il codice del modulo «MOD 14 02/7». Le due righe passano
    alla pagina dopo una per una, come in LibreOffice (RT/10311: la riga delle firme da sola in seconda pagina)."""
    g = RtGeometry
    y = state["y"] + 0.22
    for height, kind in ((8.38, "head"), (12.64, "sign")):
        if y + height > g.LIMIT:
            c.new_page()
            y = g.TOP + 0.16
        c.hline(y, 5.22, 205.42)
        c.hline(y + height, 5.22, 205.42)
        for x in (5.32, 54.02, 91.08, 205.34):
            c.vline(x, y, y + height)
        if kind == "head":
            c.text(6.6, y + 3.3, "TECNICO", 10, bold=True)
            c.text(55.3, y + 3.3, "DATA", 10, bold=True)
            c.text(92.3, y + 3.3, "CLIENTE", 10, bold=True)
        else:
            c.text(6.6, y + 3.32, "FIRMA", 10)
            c.text(72.55, y + 5.42, data["visit_date"], 10, bold=True, align="center")
            c.text(92.3, y + 3.32, "FIRMA E TIMBRO", 10)
        y += height
    baseline = y + 3.08
    if baseline + 0.75 > g.LIMIT:
        c.new_page()
        baseline = 8.0
    c.text(5.0, baseline, "MOD 14 02/7", 9, family="serif")


# ----------------------------------------------------------------------
# Ordine di Lavoro (richiesta_intervento4.odt)
# ----------------------------------------------------------------------

class RiGeometry:
    """Misure dell'Ordine di Lavoro (margini dell'ODT 0,8 cm in alto, 0,9 cm ai lati)."""

    TOP, LIMIT = 8.01, 291.99
    LEFT, RIGHT = 7.74, 198.96
    MID = 101.68
    X, RIGHT_X = 9.0, 102.9
    LEFT_W, RIGHT_W, FULL_W = 91.3, 94.8, 188.6
    ROW = 8.12
    LINE9 = 3.70


def _ri_lines(canvas, y, height, splits=()):
    g = RiGeometry
    canvas.hline(y, g.LEFT, g.RIGHT)
    canvas.vline(g.LEFT, y, y + height)
    canvas.vline(g.RIGHT, y, y + height)
    for x in splits:
        canvas.vline(x, y, y + height)


def build_ordine(data):
    """Le pagine dell'Ordine di Lavoro."""
    g = RiGeometry
    c = RepairCanvas()
    c.new_page()
    c.img(_logo_src(), 7.7, 8.2, 44.4, 28.0)
    for x in (6.44, 45.7, 141.48, 168.92, 201.46):
        c.vline(x, 8.1, 41.2, color=FRAME_GRAY)
    c.hline(8.1, 6.35, 201.54, color=FRAME_GRAY)
    c.hline(41.2, 6.35, 201.54, color=FRAME_GRAY)
    c.text(95.1, 21.3, "ORDINE DI LAVORO", 18, bold=True, align="center")
    c.text(95.1, 33.1, "per approvazione______________________", 9, align="center")
    c.text(152.2, 13.9, "Nr.", 11, bold=True)
    c.text(151.5, 18.4, data["name"], 11, bold=True, align="center")
    c.text(181.6, 13.9, "Del", 11, bold=True)
    c.text(185.2, 20.5, data["date"], 11, bold=True, align="center")

    state = {"y": 44.62}

    def need(height):
        if state["y"] + height > g.LIMIT:
            c.hline(state["y"], g.LEFT, g.RIGHT)
            c.new_page()
            state["y"] = g.TOP + 0.05

    def cells_row(cells, splits=(), min_height=g.ROW):
        """Celle con etichetta e valore sotto: [(x, larghezza, etichetta, valore)]."""
        wrapped = [wrap(value, width, 9) if value else [] for _x, width, _l, value in cells]
        n = max([len(w) for w in wrapped] + [0])
        height = max(min_height, g.LINE9 * (1 + n) + 0.18)
        need(height)
        y = state["y"]
        _ri_lines(c, y, height, splits)
        for (x, _w, label, _v), lines in zip(cells, wrapped, strict=True):
            if isinstance(label, tuple):  # «TEL» in grassetto e «.» in tondo
                c.text(x, y + 2.98, label[0], 9, bold=True)
                c.text(x + text_width(label[0], 9, bold=True), y + 2.98, label[1], 9)
            else:
                c.text(x, y + 2.98, label, 9, bold=True)
            for i, line in enumerate(lines):
                c.text(x, y + 6.68 + i * g.LINE9, line, 9)
        state["y"] += height

    def inline_row(parts, splits=(), height=g.ROW, dy=2.98):
        """Etichetta in grassetto e valore sulla stessa riga: [(x, etichetta, valore)]."""
        need(height)
        y = state["y"]
        _ri_lines(c, y, height, splits)
        for x, label, value in parts:
            c.text(x, y + dy, label, 9, bold=True)
            c.text(x + text_width(label, 9, bold=True), y + dy, value, 9)
        state["y"] += height

    def empty_row(height=g.ROW, splits=()):
        need(height)
        _ri_lines(c, state["y"], height, splits)
        state["y"] += height

    half = (g.MID,)
    cells_row([(g.X, g.LEFT_W, " CLIENTE", data["customer"]), (g.RIGHT_X, g.RIGHT_W, " STRUMENTO", data["machine"])], half)
    cells_row([(g.X, g.LEFT_W, " OSPEDALE", data["site"]), (g.RIGHT_X, g.RIGHT_W, " MATRICOLA", data["serial"])], half)
    cells_row([(g.X, g.LEFT_W, " REPARTO", data["ward"]), (g.RIGHT_X, g.RIGHT_W, " INVENTARIO", data["inventory"])], half)
    cells_row([(g.X, g.LEFT_W, " CONTATTARE", ""), (g.RIGHT_X, g.RIGHT_W, (" TEL", "."), data["phone"])], half)
    cells_row([(g.X, g.LEFT_W, " TECNICO", data["technician"]), (g.RIGHT_X, 46.3, " Contatto", data["contact"]),
               (151.7, 45.8, "Mail", data["email"])], (g.MID, 150.48))
    # tipi d'intervento: qui gli a capo di _line_description2 restano
    need(6.1)
    _ri_lines(c, state["y"], 6.1)
    c.text(g.X, state["y"] + 3.0, " TIPO INTERVENTO", 9, bold=True)
    state["y"] += 6.1
    types = []
    for line in data["intervention_lines"]:
        types += wrap(line, g.FULL_W, 9)
    height = max(g.ROW, len(types) * g.LINE9 + 0.2)
    need(height)
    y = state["y"]
    _ri_lines(c, y, height)
    for i, line in enumerate(types):
        c.text(g.X, y + 3.0 + i * g.LINE9, line, 9)
    state["y"] += height
    need(g.ROW)
    y = state["y"]
    _ri_lines(c, y, g.ROW, half)
    c.text(g.X, y + 2.98, " ORDINE", 9, bold=True)
    c.text(g.X + text_width(" ORDINE", 9, bold=True), y + 2.98, " " + data["customer_ref"], 9)
    c.text(101.9, y + 2.98, " DEL ", 9, bold=True)
    c.text(101.9 + text_width(" DEL ", 9, bold=True), y + 2.98, data["customer_ref_date"], 9)
    state["y"] += g.ROW
    inline_row([(g.X, " CNT N.:", data["contract"]), (g.RIGHT_X, "VALIDITA’ ", data["validity"])], half)
    empty_row(splits=half)
    inline_row([(g.X, " CLIENTE CON PROBLEMI DI PAGAMENTO:    ", data["payment_issue"])], height=6.4, dy=3.08)
    # descrizione: il testo segue l'etichetta sulla stessa riga, poi un paragrafo vuoto
    label = " DESCRIZIONE  "
    label_w = text_width(label, 9, bold=True)
    lines = wrap(data["description"], g.FULL_W, 9, first_width=g.FULL_W - label_w) if data["description"] else [""]
    lines.append("")
    while lines:
        fit = len(lines)
        while fit > 1 and state["y"] + max(g.ROW, fit * g.LINE9 + 0.2) > g.LIMIT:
            fit -= 1
        height = max(g.ROW, fit * g.LINE9 + 0.2)
        need(height)
        y = state["y"]
        _ri_lines(c, y, height)
        for i, line in enumerate(lines[:fit]):
            if label and i == 0:
                c.text(g.X, y + 2.98, label, 9, bold=True)
                c.text(g.X + label_w, y + 2.98, line, 9)
            else:
                c.text(g.X, y + 2.98 + i * g.LINE9, line, 9)
        label = None
        state["y"] += height
        lines = lines[fit:]
    for _i in range(3):
        empty_row()
    # «ATTIVITA' SVOLTA»: cella con i soli bordi laterali sottili
    need(8.04)
    y = state["y"]
    c.hline(y, g.LEFT, g.RIGHT)
    c.vline(g.LEFT, y, y + 8.04, weight=THIN)
    c.vline(g.RIGHT, y, y + 8.04, weight=THIN)
    c.text(g.X, y + 4.26, " ATTIVITA’ SVOLTA", 9, bold=True)
    state["y"] += 8.04
    if data["reports"]:
        _ri_reports(c, state, data["reports"])
    else:
        _ri_reports_empty(c, state)
    _ri_billing(c, state)
    return c.pages


def _ri_reports_empty(c, state):
    """Tabella3: cinque righe «RT N. … DEL» da compilare a mano e le azioni intraprese."""
    g = RiGeometry
    top = state["y"]
    rows = 5
    if top + rows * g.ROW > g.LIMIT:
        c.new_page()
        top = g.TOP + 0.05
    for i in range(rows + 1):
        y = top + i * g.ROW
        c.hline(y, g.LEFT, 103.2)
        c.hline(y - 0.02, 103.2, 198.92, weight=THIN)
    bottom = top + rows * g.ROW
    c.vline(g.LEFT, top, bottom)
    c.vline(103.2, top, bottom)
    c.vline(198.92, top, bottom, weight=THIN)
    c.text(104.2, top + 3.9, " AZIONI INTRAPRESE   ", 9, bold=True)
    for i in range(rows):
        c.text(g.X, top + i * g.ROW + 3.9, "RT N.                                       DEL", 9)
    state["y"] = bottom


def _ri_reports(c, state, reports):
    """Tabella5: un rapporto per riga («RT N. … DEL …»), la riga vuota di Tabella7, le azioni a destra."""
    g = RiGeometry
    x_mid = 103.76
    top = state["y"]
    page_top, first = top, True
    y = top + 0.98

    def close(bottom):
        c.hline(page_top, g.LEFT - 0.08, x_mid)
        c.hline(page_top - 0.02, x_mid, 198.8, weight=THIN)
        c.vline(g.LEFT, page_top, bottom)
        c.vline(x_mid, page_top, bottom)
        c.vline(198.8, page_top, bottom, weight=THIN)
        c.hline(bottom, g.LEFT - 0.08, x_mid)
        c.hline(bottom - 0.06, x_mid, 198.8, weight=THIN)

    def row(y, name, date):
        c.hline(y, 7.62, 103.68, weight=THIN)
        c.hline(y + 5.64, 7.62, 103.68, weight=THIN)
        c.vline(7.62, y, y + 5.64, weight=THIN)
        c.vline(103.68, y, y + 5.64, weight=THIN)
        c.text(8.6, y + 3.9, "RT N. " + name, 9)
        c.text(56.7, y + 3.9, "DEL " + date, 9)

    c.text(104.7, top + 3.88, " AZIONI INTRAPRESE   ", 9, bold=True)
    for name, date in reports:
        if y + 5.64 + 1.06 > g.LIMIT:
            close(y - 0.04 + 1.06)
            c.new_page()
            first = False
            page_top = g.TOP + 0.05
            y = page_top + 1.14
        row(y, name, date)
        y += 5.68
    y += -0.04 + 4.12
    if y + 5.64 + 1.16 > g.LIMIT:
        close(y - 4.12 + 1.06)
        c.new_page()
        first = False
        page_top = g.TOP + 0.05
        y = page_top + 1.14
    row(y, "", "")
    bottom = y + 5.64 + 1.16
    if first:
        bottom = max(bottom, top + 4 * g.ROW)
    close(bottom)
    state["y"] = bottom


def _ri_billing(c, state):
    """Tabella4: note per la fatturazione, Δt, i motivi del ritardo da spuntare a mano; poi «MOD 14 01/06»."""
    g = RiGeometry
    rows = [("label", " NOTE PER LA FATTURAZIONE", g.ROW), ("empty", "", g.ROW), ("label", " Δt ", 7.86),
            ("boxes", ("ricambi di difficile approvv.", "intervento non prioritario", "mancanza ricambi"), g.ROW),
            ("boxes", ("motivi amministrativi", "motivo tecnico", "necessari + interventi"), g.ROW),
            ("boxes", ("carico lavoro", "altro………………………………..", "intervento programmato"), g.ROW)]
    y = state["y"] + 0.2
    for kind, value, height in rows:
        if y + height > g.LIMIT:
            c.hline(y, g.LEFT, g.RIGHT)
            c.new_page()
            y = g.TOP + 0.05
        _ri_lines(c, y, height, (71.38, 135.0) if kind == "boxes" else ())
        if kind == "label":
            c.text(g.X, y + 2.97, value, 9, bold=True)
        elif kind == "boxes":
            for (bx, tx), text in zip(((10.1, 16.8), (72.7, 79.4), (136.3, 143.0)), value, strict=True):
                c.text(bx, y + 5.9, "□", 15, bold=True)
                c.text(tx, y + 5.9, text, 9)
        y += height
    c.hline(y, g.LEFT, g.RIGHT)
    baseline = y + 7.96
    if baseline + 0.75 > g.LIMIT:
        c.new_page()
        baseline = g.TOP + 3.0
    c.text(g.X, baseline, "MOD 14 01/06", 9, family="serif")


# ----------------------------------------------------------------------
# Dati: dal record 19 alla forma del 6.1
# ----------------------------------------------------------------------

class RepairPrintData(models.AbstractModel):
    _name = "fornitureospedaliere.repair.print.data"
    _description = "SC Forniture Ospedaliere - Repair print data (OpenERP 6.1 layout)"

    @api.model
    def _sync_report_names(self):
        """Nome e nome del file delle due stampe standard che questo modulo ridisegna, in ogni lingua attiva.

        Il traduttore non sovrascrive la traduzione che fieldservice e repair hanno gia' caricato sul loro
        record («Ordine assistenza», «Ordine di riparazione»): la scrive questo metodo, chiamato dal file dati a
        ogni installazione e aggiornamento (anche quello a catena dopo un -u di repair o fieldservice)."""
        langs = [code for code, _name in self.env["res.lang"].get_installed()]
        for xmlid, file_name in (("fieldservice.action_report_fsm_order", "(object.name or 'RT').replace('/', '-')"),
                                 ("repair.action_report_repair_order", "(object.name or 'OdL').replace('/', '-')")):
            action = self.env.ref(xmlid, raise_if_not_found=False)
            if not action:
                continue
            names = {}
            for lang in langs:
                env = self.with_context(lang=lang).env
                names[lang] = env._("Technical Report") if xmlid.startswith("fieldservice.") else env._("Work Order")
            action.update_field_translations("name", names)
            action.update_field_translations("print_report_name", dict.fromkeys(langs, file_name))

    def _local_date(self, value):
        """Una data come la vede chi stampa (fuso dell'utente, se no Roma), gg/mm/aaaa."""
        if not value:
            return ""
        if isinstance(value, datetime):
            tz = pytz.timezone(self.env.context.get("tz") or self.env.user.tz or "Europe/Rome")
            value = pytz.utc.localize(value).astimezone(tz)
        return value.strftime("%d/%m/%Y")

    def _legacy_id(self, record, prefix):
        """L'id 6.1 di un record migrato (xmlid fo61.<prefix><id>), o None."""
        data = self.env["ir.model.data"].sudo().search(  # why: xmlid di migrazione, letti solo per la forma della stampa
            [("module", "=", "fo61"), ("model", "=", record._name), ("res_id", "=", record.id), ("name", "=like", prefix + "%")], limit=1)
        suffix = data.name[len(prefix):] if data else ""
        return int(suffix) if suffix.isdigit() else None

    def _machine_name(self, equipment):
        """Il nome della macchina 6.1: l'ETL aggiunge « - Matr. <telaio>», « - Inv. <inventario>» o « - #<id>»
        (e « #<id>» se il nome era ripetuto) perche' in 19 il nome dell'attrezzatura e' unico."""
        name = equipment.name or ""
        legacy = self._legacy_id(equipment, "repair_machine_")
        tags = []
        if equipment.serial_number:
            tags.append(f" - Matr. {equipment.serial_number}")
        elif equipment.inventory_code:
            tags.append(f" - Inv. {equipment.inventory_code}")
        if legacy:
            tags.append(f" - #{legacy}")
        for candidate in (name, re.sub(rf" #{legacy}$", "", name) if legacy else name):
            for tag in tags:
                if candidate.endswith(tag):
                    return candidate[: -len(tag)]
        return name

    def _site_and_ward(self, location):
        """(presidio, reparto) di un luogo fsm: un reparto e' figlio del suo presidio."""
        if location and location.parent_id:
            return location.parent_id, location
        return location, location.browse()

    def _site_label(self, site):
        """`res.partner.address.name_get` del 6.1 per il presidio."""
        if not site:
            return ""
        address = site.partner_id
        owner = site.owner_id
        name = site.name or ""
        addr = ""
        if name and owner and name != owner.name:
            addr = name
            # 6.1: «if re.name and (re.city or re.country_id)»; nessun presidio delle riparazioni ha la
            # nazione senza la citta', e in 19 la nazione puo' essere stata completata: conta la citta'
            if address.city:
                addr += ", "
        if address.city:
            addr += address.city
        if address.state_id:
            addr += f" ({address.state_id.code})"
        addr += ", "
        addr += address.street or ""
        addr = addr.strip()
        legacy = self._legacy_id(site, "fsm_site_")
        legacy_partner = self.env.ref(f"fo61.res_partner_address_{legacy}", raise_if_not_found=False) if legacy else None
        if legacy_partner and legacy_partner.type == "other" and legacy_partner.parent_id:
            addr = "P: " + addr
        return addr

    def _intervention_types(self):
        """Le categorie 6.1 senza figli e attive, nell'ordine della sequenza 6.1."""
        tags = self.env["fsm.tag"].sudo().search([])  # why: elenco fisso della stampa, uguale per tutti
        parents = tags.mapped("parent_id")
        ordered = []
        for tag in tags - parents:
            legacy = self._legacy_id(tag, "repair_type_category_")
            sequence, active = SEQUENCE_61.get(legacy, (1000, True))
            if active:
                ordered.append((sequence, tag.name.upper(), tag))
        return [name for _s, name, _t in sorted(ordered, key=lambda t: (t[0], t[1]))]

    def _repair_common(self, repair):
        site, ward = self._site_and_ward(repair.fsm_location_id)
        equipment = repair.equipment_id
        types = self._intervention_types()
        selected = {t.name.upper() for t in repair.intervention_tag_ids}
        return {
            "customer": (repair.partner_id.name or "").upper(),
            "machine": self._machine_name(equipment) if equipment else "",
            "site": self._site_label(site),
            "serial": equipment.serial_number or equipment.inventory_code or "",
            "inventory": equipment.inventory_code or "",
            # il 6.1 stampa il reparto attuale della macchina
            "ward": ((equipment.location_id.name if equipment.location_id.parent_id else "") if equipment else ward.name or "").upper(),
            "customer_ref": repair.customer_ref or "",
            "intervention_lines": _intervention_line(types, selected),
        }

    def rapporto_data(self, visit):
        repair = visit.repair_id
        data = self._repair_common(repair) if repair else {k: "" for k in ("customer", "machine", "site", "serial", "inventory", "ward", "customer_ref")}
        if not repair:
            data["intervention_lines"] = []
        data.update({
            "name": visit.name or "",
            "repair_name": repair.name or "",
            "repair_date": self._local_date(repair.schedule_date) if repair else "",
            "customer_ref_date": self._local_date(repair.customer_ref_date) if repair.customer_ref_date else "...../...../.............",
            "technician": visit.person_id.name or "",
            "description": repair.fault_description or "",
            "fault_found": visit.fault_found or "",
            "fault_search": visit.fault_search or "",
            "work_done": _html_to_text(visit.resolution),
            "functional_check": visit.functional_check or "",
            "lab_hours": str(visit.lab_hours) if visit.lab_hours else "",
            "customer_hours": str(visit.customer_hours) if visit.customer_hours else "",
            "travel_hours": str(visit.travel_hours) if visit.travel_hours else "",
            "visit_date": self._local_date(visit.visit_date),
            "products": [{k: _aeroo(v) for k, v in line.items()} for line in _used_products(visit.used_products_html)],
        })
        return {k: _aeroo(v) if isinstance(v, str) else v for k, v in data.items()}

    def ordine_data(self, repair):
        data = self._repair_common(repair)
        agreement = repair.agreement_id
        contract = agreement.code or ""
        legacy = self._legacy_id(agreement, "repair_contract_") if agreement else None
        if legacy:
            contract = re.sub(rf" \({legacy}\)$", "", contract)
        no = "■" if repair.payment_issue == "no" else "□"
        yes = "■" if repair.payment_issue == "yes_authorized" else "□"
        # 6.1: _order "date desc" (in PostgreSQL i rapporti senza data per primi), a parita' di data l'id 6.1 piu' alto
        visits = self.env["fsm.order"].search([("repair_id", "=", repair.id)])
        legacy = {
            d.res_id: int(d.name.rsplit("_", 1)[1])
            for d in self.env["ir.model.data"].sudo().search(  # why: xmlid di migrazione, letti solo per l'ordine
                [("module", "=", "fo61"), ("model", "=", "fsm.order"), ("res_id", "in", visits.ids)])
            if d.name.rsplit("_", 1)[1].isdigit()
        }
        visits = visits.sorted(key=lambda v: (0, v.visit_date, legacy.get(v.id, v.id)) if v.visit_date else (1, None, legacy.get(v.id, v.id)),
                               reverse=True)
        data.update({
            "name": repair.name or "",
            "date": self._local_date(repair.schedule_date),
            "phone": repair.contact_phone or "",
            "technician": repair.user_id.name or "",
            "contact": repair.contact_name or "",
            "email": repair.contact_email or "",
            "customer_ref_date": self._local_date(repair.customer_ref_date),
            "contract": contract,
            "validity": agreement.end_date.strftime("%d/%m/%Y") if agreement.end_date else "",
            # i quattro spazi del parser 6.1 escono come uno: l'ODT non li conserva
            "payment_issue": f"{no} NO, {yes} SI - INTERVENTO AUTORIZZATO",
            "description": repair.fault_description or "",
            "reports": [(_aeroo(v.name), self._local_date(v.visit_date)) for v in visits],
        })
        return {k: _aeroo(v) if isinstance(v, str) else v for k, v in data.items()}


class ReportFoRapportoTecnico(models.AbstractModel):
    _name = "report.fornitureospedaliere_report.report_fo_rapporto_tecnico"
    _description = "SC Forniture Ospedaliere - Technical report print"

    @api.model
    def _get_report_values(self, docids, data=None):
        docs = self.env["fsm.order"].browse(docids)
        source = self.env["fornitureospedaliere.repair.print.data"]
        layouts = {doc.id: {"pages": build_rapporto(source.rapporto_data(doc))} for doc in docs}
        return {"doc_ids": docids, "doc_model": "fsm.order", "docs": docs, "data": data, "layouts": layouts}


class ReportFoOrdineLavoro(models.AbstractModel):
    _name = "report.fornitureospedaliere_report.report_fo_repair_order"
    _description = "SC Forniture Ospedaliere - Repair work order print"

    @api.model
    def _get_report_values(self, docids, data=None):
        docs = self.env["repair.order"].browse(docids)
        source = self.env["fornitureospedaliere.repair.print.data"]
        layouts = {doc.id: {"pages": build_ordine(source.ordine_data(doc))} for doc in docs}
        return {"doc_ids": docids, "doc_model": "repair.order", "docs": docs, "data": data, "layouts": layouts}
