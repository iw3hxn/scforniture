"""Ordine fornitore e richiesta di preventivo come li stampava OpenERP 6.1.

Il 6.1 stampava `purchase.order` e `purchase.quotation` con Aeroo dallo
stesso modello ODT (profile_sc/purchase_order/templates/purchase_order.odt)
impaginato da LibreOffice. Qui l'impaginazione di LibreOffice e' rifatta in
Python e la pagina e' disegnata da QWeb con elementi a coordinate assolute,
in mm:

- testata e piede si ripetono su ogni pagina, come le due pagine maestre del
  modello ("First Page" sulla prima, "Standard" dalla seconda). Il piede porta
  i totali, l'indirizzo di spedizione, il vettore e le note, su ogni pagina;
- la testata si allunga quando un valore va a capo (un telefono lungo, un
  nome fornitore su due righe), il piede con le righe delle note; l'area
  delle righe d'ordine e' cio' che resta fra i due, e sulla prima pagina e'
  4,9 mm piu' corta (la pagina maestra "First Page" ha due paragrafi vuoti
  in piu' sopra la firma);
- una riga d'ordine si spezza fra due pagine a riga di testo intera, con il
  rientro della cella in cima e in fondo (i paragrafi del modello hanno
  orfane e vedove a zero); l'intestazione delle colonne c'e' solo sulla prima.

Le misure vengono dal PDF del 6.1 (PO0099/2024, PO1607/2016 su sette pagine,
PO0402/2025 richiesta di preventivo, PO0904/2024, PO0403/2025) e dal modello
ODT. Le parole vanno a capo con le larghezze dei caratteri lette dai file
TrueType (Pillow): nessuna parola e' lasciata a capo a wkhtmltopdf.
"""

import base64
import logging
import re
from datetime import datetime

import pytz

from odoo import api, models
from odoo.tools import file_open, html2plaintext, is_html_empty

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
    ("liberation", False): "LiberationSans-Regular.ttf",
    ("liberation", True): "LiberationSans-Bold.ttf",
}
FONT_CSS = {
    "dejavu": "'DejaVu Sans', sans-serif",
    "liberation": "'Liberation Sans', Arial, sans-serif",
}
# Distanza fra il bordo alto del riquadro CSS (line-height 1) e la linea di
# base, in em: (1 - ascendente - discendente) / 2 + ascendente, piu' la
# correzione misurata sul PDF di wkhtmltopdf.
BASELINE_EM = {"dejavu": 0.846, "liberation": 0.8465}
_FONT_CACHE = {}

CELL_PAD = 0.97  # rientro delle celle dell'ODT, 0,097 cm
LINE_75 = 7.5 * 1.1641 * PT  # una riga a 7,5 pt (interlinea DejaVu di LibreOffice)
LINE_9 = 9 * 1.1641 * PT
NOTE_LINE = 4.06  # una riga delle note (Liberation Sans Bold 10 pt al 105%)

# Le due pagine maestre: cio' che cambia fra la prima pagina e le seguenti.
VARIANTS = {
    "first": {
        "logo": (5.5, 4.7, 48.6, 27.9), "marks": (162.7, 5.3, 205.2, 24.6),
        "body_top": 91.55, "body_dx": 0.0, "foot_bottom": 267.9, "sign_y": 272.3, "sign_name_y": 272.1,
    },
    "std": {
        "logo": (5.5, 5.9, 48.6, 29.2), "marks": (162.5, 5.8, 205.0, 25.0),
        "body_top": 91.92, "body_dx": 0.05, "foot_bottom": 272.8, "sign_y": 277.2, "sign_name_y": 277.0,
    },
}
LEFT, RIGHT = 5.01, 205.03
# Carta intestata: testo fisso del modello ODT (pagina maestra), come il logo.
LETTERHEAD = (
    ("SC FORNITURE OSPEDALIERE S.R.L.", 7.6),
    ("Via Galileo Galilei, 33 - 63822 Porto San Giorgio (FM)", 10.9),
    ("Tel. 0734 673043 - Fax. 0734 672604", 14.2),
    ("Codice fiscale e Partita Iva 02025770443- REA: FM 191721", 17.5),
    ("www.scfornitureospedaliere.it - info@scfornitureospedaliere.it", 20.7),
)
COMPANY_PHONE = "0734/673043"  # accanto al nome del referente, fisso nel modello
FORM_CODE = "MOD 10 05/4"  # codice del modulo di qualita', fisso nel modello
SIGN_NAME = "SC Forniture Ospedaliere"

# Testata: colonne della griglia dati (Table3/Table7 dell'ODT).
GRID = (5.01, 21.98, 50.98, 79.97, 108.97, 137.97, 150.95, 173.95, 192.97, 205.03)
GRID_TOP = 57.61
SPETT_BOX = (140.33, 203.55, 38.45)  # sinistra, destra, alto del riquadro "Spett.le"
SPETT_TEXT_X = 141.4
SPETT_SHADOW = 1.8

# Righe d'ordine (Table2 del contenuto): bordi delle celle.
ROW_EDGES = (5.01, 34.85, 108.97, 119.03, 129.86, 151.02, 169.02, 196.0, 205.03)
CODE_X, DESC_X, UOM_X = 7.0, 35.9, 110.5
RIGHT_QTY, RIGHT_PRICE, RIGHT_DISC, RIGHT_SUBTOTAL, RIGHT_TAX = 128.9, 150.1, 168.1, 195.1, 204.1
DESC_WIDTH = ROW_EDGES[2] - ROW_EDGES[1] - 2 * CELL_PAD
CODE_WIDTH = (ROW_EDGES[1] - ROW_EDGES[0] - 2 * CELL_PAD - 1.0) / 0.95
HEAD_ROW_H = 5.04

# Piede (Table4/Table5): posizioni dall'alto del piede, la sua altezza fissa
# senza le note e il punto in cui la cella delle note comincia.
FOOT_FIXED = 61.0
FOOT_SPLIT_TOT = (108.97, 160.02)

# Imposte standard 19 il cui xmlid non e' il codice 6.1 (migration/fo_etl/taxes.py,
# STANDARD, lato acquisti): la stampa mostra il codice 6.1 (`taxes_id[0].description`).
TAX_CODE_61 = {
    "22am": "22a",
    "10am": "10a",
    "4am": "4a",
    "5am": "05-IVA-A",
}


def _font(family, bold):
    key = (family, bold)
    if key not in _FONT_CACHE:
        font = None
        if ImageFont is not None:
            try:
                font = ImageFont.truetype(FONT_FILES[key], 1000)
            except OSError:
                _logger.warning("Purchase order print: font %s not found, line breaks are estimated", FONT_FILES[key])
        _FONT_CACHE[key] = font
    return _FONT_CACHE[key]


def text_width(text, size, family="dejavu", bold=False, scale=1.0):
    """Larghezza in mm di `text` al corpo `size` (pt)."""
    font = _font(family, bold)
    if font is None:
        return len(text) * size * 0.55 * PT * scale
    return font.getlength(text) / 1000 * size * PT * scale


def _split_tokens(paragraph):
    """Le unita' che LibreOffice non spezza: una parola con lo spazio che la
    segue, e dopo un trattino fra due caratteri alfanumerici ("2024-539")."""
    tokens = re.findall(r"[^ ]* *", paragraph)
    result = []
    for token in tokens:
        if not token:
            continue
        result.extend(t for t in re.split(r"(?<=[0-9A-Za-z]-)(?=[0-9A-Za-z])", token) if t)
    return result


def wrap(text, width, size, family="dejavu", bold=False, scale=1.0):
    """Le righe in cui LibreOffice manda a capo `text` in una cella larga
    `width` mm. Gli a capo del testo restano; una parola piu' lunga della
    cella si spezza dove non ci sta piu'."""

    def fits(chunk):
        return text_width(chunk.rstrip(" "), size, family, bold, scale) <= width

    lines = []
    for paragraph in (text or "").split("\n"):
        line = ""
        for token in _split_tokens(paragraph):
            if fits(line + token):
                line += token
                continue
            if line:
                lines.append(line)
            word = token
            while not fits(word):
                cut = len(word.rstrip(" "))
                while cut > 1 and not fits(word[:cut]):
                    cut -= 1
                lines.append(word[:cut])
                word = word[cut:]
            line = word
        lines.append(line)
    return lines


def italian_number(number, precision=2, no_zero=False):
    """`_get_italian_number` del parser 6.1 (l10n_it_account_report/invoice.py)."""
    if not number and no_zero:
        return ""
    if not number:
        return "0,00"
    sign = "-" if number < 0 else ""
    formatted = f"{abs(number):.{precision}f}"
    before, _sep, after = formatted.partition(".")
    groups = []
    while before:
        groups.insert(0, before[-3:])
        before = before[:-3]
    before = ".".join(groups)
    if (no_zero and int(number) == float(number)) or precision == 0:
        return sign + before
    return f"{sign}{before},{after}"


class PoLayout:
    """Una stampa: le pagine con i loro elementi posizionati."""

    def __init__(self):
        self.pages = []

    def new_page(self):
        page = {"items": []}
        self.pages.append(page)
        return page


def _text(page, x, y, text, size=7.5, bold=False, family="dejavu", align="left", scale=1.0):
    """Un testo con la linea di base a `y` mm. `x` e' il bordo sinistro, il
    destro (align right) o il centro (align center)."""
    if text in (None, False, ""):
        return
    top = y - BASELINE_EM[family] * size * PT
    # QtWebKit disegna i corpi a mezzo px CSS (un px del dispositivo a 192
    # dpi): 10 pt (13,33 px) uscirebbero piu' larghi. Corpo arrotondato al
    # mezzo px e riportato alla misura giusta con una scala.
    px = size * 96 / 72
    px_round = max(round(px * 2) / 2, 0.5)
    fix = px / px_round
    style = [
        f"top: {top:.2f}mm",
        f"font-size: {px_round}px",
        f"font-family: {FONT_CSS[family]}",
        f"font-weight: {'bold' if bold else 'normal'}",
    ]
    # Larghezza sempre esplicita: la larghezza "a misura del testo" di un
    # elemento assoluto, a zoom 2, esce un poco piu' stretta del testo e
    # QtWebKit manda a capo l'ultima lettera anche con white-space: pre.
    if align == "right":
        style.append(f"left: 0; width: {x:.2f}mm; text-align: right")
        origin = "100% 0"
    elif align == "center":
        style.append(f"left: {x - 50:.2f}mm; width: 100mm; text-align: center")
        origin = "50% 0"
    else:
        style.append(f"left: {x:.2f}mm; width: {PAGE_W - x:.2f}mm")
        origin = "0 0"
    sx, sy = scale * fix, fix
    if abs(sx - 1) > 1e-4 or abs(sy - 1) > 1e-4:
        style.append(f"-webkit-transform: scale({sx:.4f}, {sy:.4f}); -webkit-transform-origin: {origin}")
    page["items"].append({"kind": "text", "text": str(text), "style": "; ".join(style)})


# Il filetto dell'ODT e' un capello (0,05 pt). wkhtmltopdf non disegna nulla
# sotto il px del dispositivo (0,13 mm a 192 dpi): il filetto e' alto un px.
RULE = 0.14


def _hline(page, y, x0, x1):
    page["items"].append({"kind": "rule", "style": f"left: {x0:.2f}mm; top: {y - RULE / 2:.2f}mm; width: {x1 - x0:.2f}mm; height: {RULE}mm"})


def _vline(page, x, y0, y1):
    page["items"].append({"kind": "rule", "style": f"left: {x - RULE / 2:.2f}mm; top: {y0:.2f}mm; width: {RULE}mm; height: {y1 - y0:.2f}mm"})


def _box(page, x0, y0, x1, y1, color):
    page["items"].append({"kind": "rule", "style": f"left: {x0:.2f}mm; top: {y0:.2f}mm; width: {x1 - x0:.2f}mm; height: {y1 - y0:.2f}mm; background: {color}"})


_IMAGE_CACHE = {}


def _image_src(name):
    """L'immagine incorporata nella pagina (data URI): wkhtmltopdf non deve
    scaricarla dal server, che puo' non essere raggiungibile con l'indirizzo
    di web.base.url (dietro un proxy, in una copia locale)."""
    if name not in _IMAGE_CACHE:
        with file_open(f"fornitureospedaliere_report/static/src/img/purchase_order/{name}", "rb") as image:
            _IMAGE_CACHE[name] = "data:image/jpeg;base64," + base64.b64encode(image.read()).decode()
    return _IMAGE_CACHE[name]


def _img(page, src, box):
    x0, y0, x1, y1 = box
    page["items"].append({"kind": "img", "src": src,
                          "style": f"left: {x0:.2f}mm; top: {y0:.2f}mm; width: {x1 - x0:.2f}mm; height: {y1 - y0:.2f}mm"})


class ReportFoPurchaseOrder(models.AbstractModel):
    _name = "report.fornitureospedaliere_report.report_fo_purchase_order"
    _description = "SC Forniture Ospedaliere - Purchase order print"

    @api.model
    def _get_report_values(self, docids, data=None):
        docs = self.env["purchase.order"].browse(docids)
        layouts = {}
        for order in docs:
            lang = order.partner_id.lang or self.env.lang or "it_IT"
            layouts[order.id] = self.with_context(lang=lang)._layout(order.with_context(lang=lang))
        return {
            "doc_ids": docids,
            "doc_model": "purchase.order",
            "docs": docs,
            "data": data,
            "layouts": layouts,
        }

    # ------------------------------------------------------------------
    # Dati
    # ------------------------------------------------------------------

    def _local_date(self, value):
        """La data come la vede chi stampa (fuso dell'utente, se no Roma)."""
        if not value:
            return ""
        if isinstance(value, datetime):
            tz = pytz.timezone(self.env.context.get("tz") or self.env.user.tz or "Europe/Rome")
            value = pytz.utc.localize(value).astimezone(tz)
        return value.strftime("%d/%m/%Y")

    def _tax_code(self, tax):
        """Il codice 6.1 dell'imposta (`account.tax.description`, es. «22a»)."""
        if not tax:
            return ""
        if tax.amount_type == "group" and tax.children_tax_ids:
            return self._tax_code(tax.children_tax_ids[0])
        xmlid = tax.get_external_id().get(tax.id, "")
        module, _sep, name = xmlid.partition(".")
        if module == "account" and name.startswith(f"{tax.company_id.id}_"):
            code = name[len(str(tax.company_id.id)) + 1:]
            return TAX_CODE_61.get(code, code)
        return re.sub(r"\s*\(6\.1\)$", "", tax.name or "")

    def _line_description(self, line):
        """`line.name` e, dopo due spazi, le note di riga: la migrazione le ha
        messe in coda alla descrizione dopo il primo a capo (la descrizione 6.1
        non ne ha mai)."""
        name = line.name or line.product_id.name or ""
        parts = [name] if line.display_type else name.split("\n", 1)
        # LibreOffice riduce a uno gli spazi consecutivi dentro un campo; fra
        # descrizione e note il modello ne mette due (`<text:s/>` prima e dopo
        # l'`if`).
        return "  ".join(re.sub(r" {2,}", " ", part) for part in parts)

    def _ship_partner(self, order):
        """Indirizzo di spedizione: il cliente della consegna diretta, se c'e',
        altrimenti l'indirizzo del magazzino (nel 6.1 era sempre il magazzino)."""
        if order.dest_address_id:
            return order.dest_address_id
        warehouse = order.picking_type_id.warehouse_id
        return warehouse.partner_id or order.company_id.partner_id

    # ------------------------------------------------------------------
    # Impaginazione
    # ------------------------------------------------------------------

    def _header_values(self, order):
        """Le celle della testata e quante righe occupano."""
        _ = self.env._
        partner = order.partner_id
        commercial = partner.commercial_partner_id
        vat = partner.vat or commercial.vat or ""
        # condizioni di pagamento, porto e unita' di misura nella lingua dei dati (vedi la fattura: il 6.1 a volte
        # stampava i testi en_US, `legacy_data_lang` li fa ristampare cosi')
        data_lang = self.env.context.get("legacy_data_lang") or self.env.lang
        payment = order.with_context(lang=data_lang).payment_term_id
        payment_text = payment.name or ""
        # 6.1: `bank_ids[0].name` del conto aziendale, che valeva «/» su tutti e 9 i conti; in 19 il conto non ha nome
        bank_text = "/" if order.company_id.partner_id.bank_ids else ""
        referente = f"{order.approver_id.name or ''} {COMPANY_PHONE}"
        grid = GRID
        row2 = [
            (partner.customer_code or "", False),  # Cod. Forn.: il 6.1 stampava property_customer_ref
            (vat, False),
            (partner.l10n_it_codice_fiscale or vat, False),
            (partner.fax or "", False),
            (partner.phone or "", False),
            (order.currency_id.name or "", False),
            (order.name or "", True),
            (self._local_date(order.date_order), True),
            (None, False),  # la pagina, scritta pagina per pagina
        ]
        row2_lines = []
        for i, (value, bold) in enumerate(row2):
            width = grid[i + 1] - grid[i] - 2 * CELL_PAD
            row2_lines.append(wrap(value, width, 7.5, bold=bold) if value else [""])
        row4 = [(payment_text, grid[4] - grid[0]), (bank_text, grid[9] - grid[4])]
        row4_lines = [wrap(v, w - 2 * CELL_PAD, 7.5) for v, w in row4]
        row6 = [
            ("", grid[2] - grid[0], 1.0, 0.0),  # Agente: nel 6.1 vuoto per costruzione
            (referente, grid[4] - grid[2], 1.05, 1.0),
            (partner.fax or partner.email or "", grid[6] - grid[4], 1.0, 0.0),  # fax o, se manca, email
            (order.origin or "", grid[9] - grid[6], 1.0, 0.0),
        ]
        row6_lines = [wrap(v, w - 2 * CELL_PAD - dx, 7.5, scale=s) for v, w, s, dx in row6]
        labels = {
            "row1": [_("Supplier code"), _("VAT number"), _("Tax code"), "Fax", _("Phone"), _("Currency"),
                     _("Order number"), _("Order date"), _("Page")],
            "row3": [_("Payment conditions"), _("Bank")],
            "row5": [_("Agent"), _("Our contact"), _("Supplier fax/email"), _("Internal ref.")],
        }
        spett_width = SPETT_BOX[1] - SPETT_BOX[0] - 2 * (SPETT_TEXT_X - SPETT_BOX[0])
        state = partner.state_id.code
        city_line = " ".join(p for p in ((partner.zip or ""), (partner.city or "").upper(), f"({state.upper()})" if state else "") if p)
        spett = [wrap((partner.name or "").upper(), spett_width, 9), wrap((partner.street or "").upper(), spett_width, 9),
                 wrap(city_line, spett_width, 9)]
        return {
            "labels": labels, "row2": row2, "row2_lines": row2_lines, "row4_lines": row4_lines,
            "row6": row6, "row6_lines": row6_lines, "spett": spett,
        }

    def _header_extra(self, head):
        spett_extra = sum(len(lines) - 1 for lines in head["spett"]) * LINE_9
        rows_extra = (max(len(lines) for lines in head["row2_lines"]) - 1
                      + max(len(lines) for lines in head["row4_lines"]) - 1
                      + max(len(lines) for lines in head["row6_lines"]) - 1) * LINE_75
        return spett_extra, spett_extra + rows_extra

    def _draw_header(self, page, order, head, variant, page_no, page_count):
        _ = self.env._
        var = VARIANTS[variant]
        _img(page, _image_src("company_logo.jpg"), var["logo"])
        _img(page, _image_src("quality_marks.jpg"), var["marks"])
        for text, y in LETTERHEAD:
            _text(page, 65.1, y, text, size=8)
        # il 6.1 aveva solo la bozza; in 19 anche «RdP inviata» e' ancora una richiesta
        if order.state in ("draft", "sent"):
            title = _("REQUEST FOR QUOTATION")
        else:
            title = "  " + _("PURCHASE ORDER")
        _text(page, 205.0, 32.7, title, size=12, bold=True, align="right")

        # riquadro "Spett.le", con l'ombra grigia in basso a destra
        spett_extra, _total = self._header_extra(head)
        box_bottom = 54.82 + spett_extra
        x0, x1, y0 = SPETT_BOX
        _box(page, x0 + SPETT_SHADOW, box_bottom, x1 + SPETT_SHADOW, box_bottom + SPETT_SHADOW, "#808080")
        _box(page, x1, y0 + SPETT_SHADOW, x1 + SPETT_SHADOW, box_bottom, "#808080")
        _hline(page, y0, x0, x1)
        _hline(page, box_bottom, x0, x1)
        _vline(page, x0, y0, box_bottom)
        _vline(page, x1, y0, box_bottom)
        _text(page, SPETT_TEXT_X, 42.1, _("Dear Sirs"), size=8)
        y = 45.6
        for lines in head["spett"]:
            for line in lines:
                _text(page, SPETT_TEXT_X, y, line, size=9)
                y += LINE_9

        # griglia dati
        top = GRID_TOP + spett_extra
        grid = GRID
        row_label = 5.01
        y_row2 = top + row_label
        h2 = 5.08 + (max(len(lines) for lines in head["row2_lines"]) - 1) * LINE_75
        y_row3 = y_row2 + h2
        y_row4 = y_row3 + row_label
        h4 = 5.05 + (max(len(lines) for lines in head["row4_lines"]) - 1) * LINE_75
        y_row5 = y_row4 + h4
        y_row6 = y_row5 + row_label
        h6 = 5.08 + (max(len(lines) for lines in head["row6_lines"]) - 1) * LINE_75
        bottom = y_row6 + h6
        for yy in (top, y_row3, y_row5, bottom):
            _hline(page, yy, grid[0], grid[9])
        for x in grid:
            _vline(page, x, top, y_row3)
        for x in (grid[0], grid[4], grid[9]):
            _vline(page, x, y_row3, y_row5)
        for x in (grid[0], grid[2], grid[4], grid[6], grid[9]):
            _vline(page, x, y_row5, bottom)
        labels = head["labels"]
        for i, label in enumerate(labels["row1"]):
            _text(page, grid[i] + 0.99, top + 3.39, label)
        for i, ((_value, bold), lines) in enumerate(zip(head["row2"], head["row2_lines"])):
            if i == 8:
                _text(page, grid[i] + 0.99, y_row2 + 3.38, f"{page_no} / {page_count}")
                continue
            for k, line in enumerate(lines):
                _text(page, grid[i] + 0.99, y_row2 + 3.38 + k * LINE_75, line, bold=bold)
        for x, label in zip((grid[0], grid[4]), labels["row3"]):
            _text(page, x + 0.99, y_row3 + 3.39, label)
        for x, lines in zip((grid[0], grid[4]), head["row4_lines"]):
            for k, line in enumerate(lines):
                _text(page, x + 0.99, y_row4 + 3.38 + k * LINE_75, line)
        cols6 = (grid[0], grid[2], grid[4], grid[6])
        for x, label in zip(cols6, labels["row5"]):
            _text(page, x + 0.99, y_row5 + 3.39, label)
        for x, (_value, _w, scale, dx), lines in zip(cols6, head["row6"], head["row6_lines"]):
            for k, line in enumerate(lines):
                _text(page, x + 0.99 + dx, y_row6 + 3.38 + k * LINE_75, line, scale=scale)
        return bottom

    def _note_lines(self, order):
        """Le note dell'ordine: Aeroo toglieva gli a capo, il testo va a capo
        solo dove non ci sta piu'."""
        if is_html_empty(order.note):
            return [""]
        text = html2plaintext(order.note or "").replace("\n", "")
        return wrap(text, RIGHT - LEFT - 2 * CELL_PAD, 10, family="liberation", bold=True, scale=1.05)

    def _foot_top(self, variant, note_lines):
        return VARIANTS[variant]["foot_bottom"] - FOOT_FIXED - 2.03 - len(note_lines) * NOTE_LINE

    def _draw_footer(self, page, order, variant, note_lines):
        _ = self.env._
        var = VARIANTS[variant]
        top = self._foot_top(variant, note_lines)
        bottom = var["foot_bottom"]
        split1, split2 = FOOT_SPLIT_TOT
        for dy in (0, 10.09, 20.15, 50.94, 55.99):
            _hline(page, top + dy, LEFT, RIGHT)
        _hline(page, bottom, LEFT, RIGHT)
        _vline(page, LEFT, top, bottom)
        _vline(page, RIGHT, top, bottom)
        _vline(page, split1, top, top + 20.15)
        _vline(page, split2, top, top + 10.09)
        _text(page, split1 - 0.97, top + 3.43, _("UNTAXED TOTAL"), bold=True, align="right")
        _text(page, split2 - 0.97, top + 3.43, _("TOTAL TAX"), bold=True, align="right")
        _text(page, RIGHT - 0.97, top + 3.43, _("ORDER TOTAL"), bold=True, align="right")
        _text(page, split1 - 0.97, top + 8.43, italian_number(order.amount_untaxed), bold=True, align="right")
        _text(page, split2 - 0.97, top + 8.43, italian_number(order.amount_tax), bold=True, align="right")
        _text(page, RIGHT - 0.97, top + 8.43, italian_number(order.amount_total), bold=True, align="right")
        _text(page, LEFT + 0.99, top + 13.43, _("Shipping type"))
        _text(page, split1 + 1.03, top + 13.43, _("Carriage"))
        condition = order.transport_condition_id.with_context(lang=self.env.context.get("legacy_data_lang") or self.env.lang)
        _text(page, split1 + 1.03, top + 18.53, condition.name or "", scale=1.05)
        _text(page, LEFT + 0.99, top + 23.53, _("Delivery address"))
        ship = self._ship_partner(order)
        state = ship.state_id.code
        address = (
            (ship.parent_id.name if ship.parent_id and not ship.name else ship.name) or "",
            ship.street or "",
            ship.city or "",
            f"({state})" if state else "",
        )
        for dy, value in zip((29.13, 33.03, 36.23, 39.33), address):
            _text(page, LEFT + 0.99, top + dy, value.upper())
        _text(page, LEFT + 0.99, top + 44.33, _("Carrier"), family="liberation")
        _text(page, LEFT + 0.99, top + 49.33, order.carrier_partner_id.name or "")
        label = _("Delivery: by ")
        _text(page, LEFT + 0.99, top + 54.33, label)
        if order.date_planned:
            _text(page, LEFT + 0.99 + text_width(label, 7.5), top + 54.33, self._local_date(order.date_planned), bold=True)
        else:
            _text(page, LEFT + 0.99 + text_width(label, 7.5), top + 54.33, _("30 days"))
        _text(page, LEFT + 0.99, top + 59.43, _("Notes"))
        for k, line in enumerate(note_lines):
            _text(page, LEFT + 0.99, top + 65.33 + k * NOTE_LINE, line, size=10, bold=True, family="liberation", scale=1.05)
        _text(page, LEFT + 0.99, var["sign_y"], FORM_CODE, size=10.5)
        _text(page, 204.0, var["sign_name_y"], SIGN_NAME, size=10, align="right", scale=1.05)
        _text(page, 204.0, 286.2, "_" * 27, size=10, family="liberation", align="right", scale=1.05)

    def _discount_text(self, line):
        """6.1 `line.string_discount`: lo sconto come digitato («40+20»). Le righe 6.1 senza testo non lo stampavano
        (3.898 righe con sconto); le righe nuove stampano lo sconto effettivo."""
        if line.multiple_discount:
            return line.multiple_discount
        # why: ir.model.data is not readable by buyers; it only tells whether the line came from 6.1
        legacy = self.env["ir.model.data"].sudo().search_count([
            ("module", "=", "fo61"), ("model", "=", "purchase.order.line"), ("res_id", "=", line.id)], limit=1)
        return "" if legacy else f"{line.discount:.2f}"

    def _row_cells(self, line, priced=True):
        """Le righe di testo di ogni cella di una riga d'ordine."""
        desc = wrap(self._line_description(line), DESC_WIDTH, 7.5)
        if line.display_type:
            return {"desc": desc}
        tax = line.tax_ids[:1]
        cells = {
            "code": wrap(line.product_id.default_code or "", CODE_WIDTH, 7.5) if line.product_id.default_code else [],
            "desc": desc,
            "uom": [line.product_uom_id.with_context(lang=self.env.context.get("legacy_data_lang") or self.env.lang).name or ""],
            "qty": [italian_number(line.product_qty, precision=0)],
            "price": [italian_number(line.price_unit, precision=2)],
            "disc": [self._discount_text(line)] if line.discount else [],
            "subtotal": [italian_number(line.price_subtotal, precision=2)],
            "tax": [self._tax_code(tax)],
        }
        return cells

    def _draw_row(self, page, cells, top, first, last, dx):
        """Disegna le righe di testo `first`..`last` (escluso) della riga d'ordine."""
        base = top + CELL_PAD + 2.44
        for k in range(first, last):
            y = base + (k - first) * LINE_75
            if k < len(cells.get("code", [])):
                _text(page, CODE_X + dx, y, cells["code"][k], scale=0.95)
            if k < len(cells["desc"]):
                _text(page, DESC_X + dx, y, cells["desc"][k])
            if k == 0:
                if cells.get("uom"):
                    _text(page, UOM_X + dx, y, cells["uom"][0], scale=1.05)
                for key, right in (("qty", RIGHT_QTY), ("price", RIGHT_PRICE), ("disc", RIGHT_DISC), ("subtotal", RIGHT_SUBTOTAL)):
                    if cells.get(key):
                        _text(page, right + dx, y, cells[key][0], align="right", scale=1.05)
                if cells.get("tax"):
                    _text(page, RIGHT_TAX + dx, y - 0.2, cells["tax"][0], size=7, align="right", scale=1.05)

    def _draw_column_head(self, page, top):
        _ = self.env._
        _hline(page, top, LEFT, RIGHT)
        _hline(page, top + HEAD_ROW_H, LEFT, RIGHT)
        _vline(page, LEFT, top, top + HEAD_ROW_H)
        _vline(page, RIGHT, top, top + HEAD_ROW_H)
        y = top + 3.45
        _text(page, 6.0, y, _("Item"), bold=True)
        _text(page, DESC_X, y, _("Description"), bold=True)
        _text(page, 110.0, y, _("UoM"), bold=True)
        _text(page, RIGHT_QTY, y, _("Qty"), bold=True, align="right")
        _text(page, RIGHT_PRICE, y, _("Price"), bold=True, align="right")
        _text(page, (ROW_EDGES[5] + ROW_EDGES[6]) / 2, y, _("Discounts"), bold=True, align="center")
        _text(page, RIGHT_SUBTOTAL, y, _("Line amount"), bold=True, align="right")
        _text(page, RIGHT_TAX, y, _("VAT"), bold=True, align="right")

    def _layout(self, order):
        head = self._header_values(order)
        _spett, header_extra = self._header_extra(head)
        note_lines = self._note_lines(order)
        rows = [self._row_cells(line) for line in order.order_line]

        # 1. impaginazione: dove cade ogni pezzo di riga
        chunks = []  # (pagina, indice riga, prima riga di testo, ultima, alto)
        page_index = 0
        variant = "first"
        cursor = VARIANTS["first"]["body_top"] + header_extra + HEAD_ROW_H
        limit = self._foot_top("first", note_lines)
        for idx, cells in enumerate(rows):
            n_lines = max(1, max((len(v) for v in cells.values()), default=1))
            done = 0
            fresh = False
            while done < n_lines:
                fit = int((limit - cursor - 2 * CELL_PAD) // LINE_75 + 1e-6)
                fit = min(fit, n_lines - done)
                if fit <= 0 and fresh:
                    # testata e piede piu' alti della pagina (note lunghissime):
                    # una riga di testo per pagina, sovrapposta, ma si stampa
                    fit = 1
                if fit <= 0:
                    page_index += 1
                    variant = "std"
                    cursor = VARIANTS["std"]["body_top"] + header_extra
                    limit = self._foot_top("std", note_lines)
                    fresh = True
                    continue
                fresh = False
                chunks.append((page_index, idx, done, done + fit, cursor))
                cursor += 2 * CELL_PAD + fit * LINE_75
                done += fit
        page_count = page_index + 1

        # 2. disegno
        layout = PoLayout()
        for page_no in range(page_count):
            variant = "first" if page_no == 0 else "std"
            page = layout.new_page()
            self._draw_header(page, order, head, variant, page_no + 1, page_count)
            if page_no == 0:
                self._draw_column_head(page, VARIANTS["first"]["body_top"] + header_extra)
            self._draw_footer(page, order, variant, note_lines)
            for chunk_page, idx, first, last, top in chunks:
                if chunk_page == page_no:
                    self._draw_row(page, rows[idx], top, first, last, VARIANTS[variant]["body_dx"])
        return {"pages": layout.pages}
