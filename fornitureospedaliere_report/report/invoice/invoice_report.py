"""Fattura e nota di credito clienti come la stampava OpenERP 6.1.

Il 6.1 stampava `account.invoice.sc` con Aeroo da un modello ODT
(profile_sc/account_invoice/templates/fattura.odt) impaginato da LibreOffice
5.2. Qui l'impaginazione di LibreOffice e' rifatta in Python e la pagina e'
disegnata da QWeb con elementi a coordinate assolute, in punti tipografici:

- testata e piede si ripetono su ogni pagina, come le pagine maestre del
  modello: "First Page" sulla prima, "Standard" dalla seconda (margini,
  colonne e corpi un poco diversi);
- la testata si allunga con le righe del cliente e del riferimento ordine,
  il piede con le aliquote, le scadenze e la banca; l'area delle righe e' cio'
  che resta fra i due;
- una riga della fattura si spezza fra due pagine a riga di testo intera,
  con il rientro della cella in cima e in fondo; il paragrafo vuoto che
  il modello lascia dopo ogni riga (P40) passa in cima alla pagina dopo se
  non ci sta.

Le misure (in pt) vengono dal modello ODT e sono state verificate parola per
parola sui PDF del 6.1 (2026/0408, 2025/0172, PA/2026/0164, PA/2026/0482,
2026/0499). Le parole vanno a capo con le larghezze dei caratteri lette dai
file TrueType (Pillow): nessuna parola e' lasciata a capo a wkhtmltopdf.
"""

import logging
import math
import re

from lxml import html as lxml_html

from odoo import api, models

try:
    from PIL import ImageFont
except ImportError:  # pragma: no cover - Pillow e' una dipendenza di Odoo
    ImageFont = None

_logger = logging.getLogger(__name__)

PAGE_W = 595.28
FONT_STEP = 0.375

# Metriche verticali dei due caratteri del modello (ascendente, discendente,
# interlinea di LibreOffice), in em.
FONT_METRICS = {
    "dejavu": (0.9282, 0.2358, 1.1641),
    "narrow": (0.9053, 0.2119, 1.1499),
}
FONT_FILES = {
    ("dejavu", False): "DejaVuSans.ttf",
    ("dejavu", True): "DejaVuSans-Bold.ttf",
    ("narrow", False): "LiberationSansNarrow-Regular.ttf",
    ("narrow", True): "LiberationSansNarrow-Bold.ttf",
}
FONT_CSS = {
    "dejavu": "'DejaVu Sans', sans-serif",
    "narrow": "'Liberation Sans Narrow', 'Arial Narrow', sans-serif",
}
_FONT_CACHE = {}
# wkhtmltopdf mette la linea di base un poco piu' in alto di LibreOffice (misurato
# sui PDF, in pt, per corpo): si compensa sulla posizione.
BASELINE_FIX = {
    "dejavu": {7.0: 0.55, 7.5: 0.1, 8.0: 0.25, 8.5: 0.5, 9.0: 0.4, 10.0: 0.4, 13.0: 0.47},
    "narrow": {None: 1.35},
}

CELL_PAD = 2.75  # rientro delle celle dell'ODT, 0,097 cm
ROW_LINE = 7 * 1.1641  # una riga di testo nelle righe della fattura (7 pt)
ROW_GAP = 8 * 1.1641  # il paragrafo vuoto P40 (8 pt) dopo ogni riga
COMMENT_LINE = 8 * 1.1641  # o.comment, 8 pt
HEAD_LINE_10 = 10 * 1.1641
LINE_9 = 9 * 1.1641

# Le due pagine maestre. x/y misurati sul PDF del 6.1.
VARIANTS = {
    "first": {
        "top": 0.0,  # spostamento verticale della testata rispetto alla prima pagina
        "ml": 24.69, "mr": 577.82, "hl": 27.55,
        "logo": (27.1, 14.3, 130.7, 68.6), "marks": (457.1, 16.1, 120.8, 54.7),
        "company_cx": 301.7, "title_right": 573.9,
        "copy": (27.7, 9.0), "copy_h": 9 * 1.1641,
        "c1x": 30.4, "c2x": 214.65, "c3x": 398.9, "c3w": 177.8,
        "grid": (27.6, 80.9, 193.4, 307.4, 385.4, 422.3, 486.2, 546.5, 577.9),
        "after_grid": 21.1,
        "body_dx": 0.0, "center": 301.26,
        "foot": (24.7, 135.3, 246.0, 356.6, 467.2, 577.9), "foot_split": 356.8,
        "foot_bottom": 827.75, "foot_min": 129.25, "foot_gap": 14.15,
        "t1": (16.5, 14.2, 17.2), "t2_extra": 0.06, "block_gap": 0.0, "notice_gap": 0.1,
    },
    "std": {
        "top": -1.45,
        "ml": 28.35, "mr": 581.13, "hl": 28.35,
        "logo": (27.9, 12.8, 130.7, 68.6), "marks": (456.9, 13.9, 120.8, 54.7),
        "company_cx": 302.5, "title_right": 577.2,
        "copy": (28.5, 10.0), "copy_h": 10 * 1.1641,
        "c1x": 31.2, "c2x": 215.45, "c3x": 399.7, "c3w": 178.36,
        "grid": (28.4, 81.9, 195.0, 309.5, 387.9, 433.4, 489.1, 549.7, 581.2),
        "after_grid": 17.4,
        "body_dx": 3.66, "center": 304.74,
        "foot": (28.4, 138.9, 249.5, 360.0, 470.6, 581.2), "foot_split": 360.2,
        "foot_bottom": 813.55, "foot_min": 0.0, "foot_gap": 0.0,
        "t1": (16.4, 14.2, 17.2), "t2_extra": 0.16, "block_gap": 10.5, "notice_gap": 10.6,
    },
}

# Colonne delle righe (Tabella14 dell'ODT) sulla prima pagina: bordi delle celle
# e bordi destri del testo allineato a destra (con i rientri negativi dei
# paragrafi P130-P133).
ROW_EDGES = (26.85, 109.91, 370.70, 390.54, 424.53, 464.24, 498.40, 546.56, 577.77)
RIGHT_UOM, RIGHT_QTY, RIGHT_PRICE, RIGHT_DISC, RIGHT_SUBTOTAL, RIGHT_TAX = 388.4, 423.9, 463.3, 493.47, 545.4, 575.07
DESC_SCALE = 1.05  # i paragrafi della descrizione hanno text-scale 105%
DESC_WIDTH = (ROW_EDGES[2] - ROW_EDGES[1] - 2 * CELL_PAD) / DESC_SCALE
UOM_WIDTH = 16.4
TAX_WIDTH = ROW_EDGES[8] - ROW_EDGES[7] - 2 * CELL_PAD
CODE_WIDTH = ROW_EDGES[1] - ROW_EDGES[0] - 2 * CELL_PAD
# Intestazione delle colonne (solo prima pagina): centri misurati, 6 pt Narrow,
# alcune con text-scale 105%.
COLUMN_HEAD_H = 12.5
# Condizioni di pagamento, nota della posizione fiscale e unita' di misura si stampano nella lingua della stampa
# (italiano). Il 6.1 a volte le stampava con i testi en_US («60 Days - Same day of Month», «PCE», «Hour»): 80 su
# 300 allegati INV*.pdf campionati (208 in italiano, 12 misti), senza una regola (lingua lasciata da Aeroo nel processo). Lo step complete ha
# riportato anche quei testi in en_US: la chiave di contesto `legacy_data_lang` li fa stampare, per ristampare un
# documento come il suo allegato 6.1.
# Imposte standard 19 il cui xmlid non e' il codice 6.1 (migration/fo_etl/taxes.py, STANDARD e
# SPLIT_PAIRS): la stampa mostra il codice 6.1.
TAX_CODE_61 = {
    "5v": "Iva 5% vend",
    "22vsp_storno": "22v17",
    "4vsp_storno": "4v17",
    "5vsp_storno": "Iva al 5% vend SPLIT",
}


def _font(family, bold):
    key = (family, bold)
    if key not in _FONT_CACHE:
        font = None
        if ImageFont is not None:
            try:
                font = ImageFont.truetype(FONT_FILES[key], 1000)
            except OSError:
                _logger.warning("Invoice print: font %s not found, line breaks are estimated", FONT_FILES[key])
        _FONT_CACHE[key] = font
    return _FONT_CACHE[key]


def text_width(text, size, family="dejavu", bold=False):
    font = _font(family, bold)
    if font is None:
        return len(text) * size * (0.48 if family == "narrow" else 0.6)
    return font.getlength(text) * size / 1000.0


def wrap(text, width, size, family="dejavu", bold=False):
    """A capo come LibreOffice: agli spazi, e dentro una parola solo se da sola non ci sta.

    Gli spazi in fondo alla riga non contano nella larghezza.
    """
    if text == "":
        return [""]
    lines = []
    tokens = re.findall(r"\S+|\s+", text)
    current = ""
    for token in tokens:
        candidate = current + token
        if token.isspace() or text_width(candidate.rstrip(), size, family, bold) <= width:
            current = candidate
            continue
        if current.strip():
            lines.append(current)
            current = ""
        # la parola da sola: spezzata a caratteri se non ci sta
        while text_width(token, size, family, bold) > width and len(token) > 1:
            cut = 1
            while cut < len(token) and text_width(token[: cut + 1], size, family, bold) <= width:
                cut += 1
            lines.append(token[:cut])
            token = token[cut:]
        current = token
    if current or not lines:
        lines.append(current)
    return lines


def italian_number(number, precision=2, no_zero=False):
    """Il formato numeri della stampa 6.1 (`_get_italian_number`)."""
    if not number and no_zero:
        return ""
    if not number:
        return "0,00"
    sign = "-" if number < 0 else ""
    text = f"{abs(number):.{precision}f}"
    before, _sep, after = text.partition(".")
    groups = []
    while before:
        groups.insert(0, before[-3:])
        before = before[:-3]
    before = ".".join(groups)
    if (no_zero and int(number) == float(number)) or precision == 0:
        return sign + before
    return sign + before + "," + after


def date_it(value):
    return value.strftime("%d/%m/%Y") if value else ""


def html_text(value):
    """Testo di un campo Html con gli a capo del testo (il 6.1 aveva testo semplice)."""
    if not value:
        return ""
    source = str(value)
    if "<" not in source:
        return source
    source = re.sub(r"(?i)<br\s*/?>", "\n", source)
    source = re.sub(r"(?i)</(p|div|li|h[1-6])>", "\n", source)
    text = lxml_html.fromstring(f"<div>{source}</div>").text_content()
    return text.rstrip("\n")


class Page:
    def __init__(self, variant):
        self.variant = variant
        self.items = []

    # ---------------------------------------------------------------- items
    def text(self, x, y, parts, align="l", family="dejavu", size=7.5, color="#000", scale=None):
        """Una riga di testo: `y` e' il bordo alto della riga (come il bbox di PyMuPDF).

        `parts`: stringa o lista di (testo, grassetto, corpo); il corpo del primo
        pezzo con corpo piu' grande da' la riga.
        """
        if isinstance(parts, str):
            parts = [(parts, False, size)]
        main = max(p[2] for p in parts)
        # QtWebKit rende i corpi a passi di 0,375 pt (un px del motore a zoom 2): il
        # corpo vero si ottiene col passo sotto, ingrandito con una trasformazione.
        drawn = math.floor(main / FONT_STEP + 1e-6) * FONT_STEP
        zoom = main / drawn
        asc, desc, _lh = FONT_METRICS[family]
        y += BASELINE_FIX.get(family, {}).get(main, BASELINE_FIX.get(family, {}).get(None, 0.0))
        style = [
            f"top:{y:.2f}pt",
            f"font-family:{FONT_CSS[family]}",
            f"font-size:{drawn:.3f}pt",
            f"line-height:{(asc + desc) * drawn:.3f}pt",
            f"color:{color}",
        ]
        origin = "0 0"
        if align == "r":
            style.append(f"right:{PAGE_W - x:.2f}pt")
            origin = "100% 0"
        elif align == "c":
            style += [f"left:{x - 300:.2f}pt", "width:600pt", "text-align:center"]
            origin = "50% 0"
        else:
            style.append(f"left:{x:.2f}pt")
        sx = (scale or 1.0) * zoom
        if abs(sx - 1) > 1e-4 or abs(zoom - 1) > 1e-4:
            style += [f"-webkit-transform:scale({sx:.5f},{zoom:.5f})", f"-webkit-transform-origin:{origin}"]
        self.items.append({
            "kind": "text",
            "style": ";".join(style),
            "parts": [
                {"text": text, "style": f"font-weight:{'bold' if bold else 'normal'};font-size:{psize / zoom:.3f}pt"}
                for text, bold, psize in parts
            ],
        })

    def hline(self, x1, x2, y):
        self.items.append({"kind": "rule", "style": f"left:{x1:.2f}pt;top:{y:.2f}pt;width:{x2 - x1:.2f}pt;height:0;border-top:0.5px solid #000"})

    def vline(self, x, y1, y2):
        self.items.append({"kind": "rule", "style": f"left:{x:.2f}pt;top:{y1:.2f}pt;width:0;height:{y2 - y1:.2f}pt;border-left:0.5px solid #000"})

    def image(self, src, box):
        x, y, w, h = box
        self.items.append({"kind": "img", "src": src, "style": f"left:{x:.2f}pt;top:{y:.2f}pt;width:{w:.2f}pt;height:{h:.2f}pt"})


class InvoiceLayout:
    """Impaginazione di una fattura: dati letti dal documento 19, misure del 6.1."""

    def __init__(self, move):
        self.move = move
        self.env = move.env
        self._ = move.env._
        self._orders = {}
        self._pickings = {}
        self.data = self._collect()

    # =============================================================== dati
    def _collect(self):
        move = self.move
        _ = self._
        partner = move.commercial_partner_id
        address = move.partner_id if move.partner_id != partner else partner
        currency = move.currency_id.symbol or ""
        data = {
            "title": "",
            "is_invoice": move.move_type == "out_invoice",
            "currency": currency,
        }
        if move.move_type in ("out_invoice", "in_invoice"):
            data["title"] = [(_("INVOICE"), True, 13.0)]
        elif move.move_type in ("out_refund", "in_refund"):
            data["title"] = [(" ", True, 9.0), (_("CREDIT NOTE"), True, 13.0)]
        data["order_refs"] = self._order_references()
        data["partner_name"] = partner.name or ""
        data["partner_lines"] = self._address_lines(partner, address)
        parent = partner.parent_id
        data["parent_lines"] = self._address_lines(parent, parent) if parent else []
        data_lang = self.env.context.get("legacy_data_lang") or self.env.lang
        legacy = move.with_context(lang=data_lang)
        data["fiscal_note"] = html_text(legacy.fiscal_position_id.note) if move.fiscal_position_id else ""
        data["customer_code"] = partner.customer_code or ""
        data["vat"] = partner.vat or partner.parent_id.vat or ""
        data["fiscalcode"] = partner.l10n_it_codice_fiscale or partner.vat or partner.parent_id.vat or ""
        data["office_code"] = partner.unique_office_code or ""
        data["number"] = move.name if move.name and move.name != "/" else ""
        data["date"] = date_it(move.invoice_date)
        term = legacy.invoice_payment_term_id
        data["payment"] = (html_text(term.note).strip() or term.name or "") if term else ""
        data["cig"] = move.l10n_it_cig or ""
        data["cup"] = move.l10n_it_cup or ""
        data["ipa"] = partner.ipa_code or ""
        data["amount_untaxed"] = italian_number(move.amount_untaxed)
        data["taxes"] = self._tax_summary()
        # total_tax_fiscal / total_fiscal del 6.1: le imposte a aliquota negativa
        # (scissione dei pagamenti, 22v17) non stampabili tolte dall'IVA e dal totale
        # documento; il netto a pagare resta il totale del documento.
        hidden = sum(amount for _label, amount, rate in self._tax_amounts if rate < 0)
        data["amount_tax"] = italian_number(move.amount_tax - hidden)
        data["amount_document"] = italian_number(move.amount_total - hidden)
        data["amount_total"] = italian_number(move.amount_total)
        data["due"] = [
            (date_it(line.date_maturity), italian_number(abs(line.amount_residual)))
            for line in move.line_ids.filtered(lambda ml: ml.display_type == "payment_term" and ml.date_maturity).sorted(lambda ml: (ml.date_maturity, ml.id))
        ]
        data["bank"] = self._bank_text(term, partner)
        data["comment"] = html_text(move.narration)
        data["groups"] = self._line_groups()
        return data

    @staticmethod
    def _address_lines(partner, address):
        state = f"({address.state_id.code})" if address.state_id and address.state_id.code else ""
        city_line = f"{address.zip or ''}  {address.city or ''}  {state} {address.country_id.name or ''}"
        return [partner.name or "", address.street or "", city_line]

    # ----------------------------------------------------- origini delle righe
    @staticmethod
    def _split_origin(origin):
        """(ddt, ordine) dall'origine 6.1 di una riga: «OUT/x:ordine[:riga]», «OUT/x», «IN/x», «ordine»."""
        if not origin:
            return False, False
        if ":" in origin:
            parts = origin.split(":")
            return parts[0], parts[1]
        if origin[:4] == "OUT/":
            return origin, False
        if origin[:3] == "IN/":
            return False, False
        return False, origin

    def _order_by_name(self, name):
        """`sale.order.search([('name', '=', name)])` del 6.1: l'ordine se e' uno solo."""
        if not name:
            return self.env["sale.order"]
        if name not in self._orders:
            # why: the order and repair references are printed for anyone who can print the invoice
            orders = self.env["sale.order"].sudo().search([("name", "=", name)], limit=2)
            self._orders[name] = orders if len(orders) == 1 else self.env["sale.order"]
        return self._orders[name]

    def _picking_by_name(self, name):
        if not name:
            return self.env["stock.picking"]
        if name not in self._pickings:
            # why: the delivery note number is printed for anyone who can print the invoice
            self._pickings[name] = self.env["stock.picking"].sudo().search([("name", "=", name)], limit=1)
        return self._pickings[name]

    def _order_repairs(self, order):
        """Le riparazioni dell'ordine (6.1: temp_sale_id o sale_id = ordine)."""
        if not order:
            return self.env["repair.order"]
        # why: the repaired device is printed for anyone who can print the invoice
        return self.env["repair.order"].sudo().search(["|", ("sale_order_id", "=", order.id), ("quotation_id", "=", order.id)])

    @staticmethod
    def _order_date(order):
        """`order.date_confirm or order.date_order` del 6.1."""
        return date_it(order.confirmation_date or order.date_order)

    def _legacy_id(self, record, prefix):
        return self.env["fornitureospedaliere.repair.print.data"]._legacy_id(record, prefix)

    def _order_references(self):
        """`invoice_origin(o.invoice_line, 'sale_order')`: riferimento del cliente (o della riparazione) e data."""
        refs = set()
        seen = set()
        for line in self.move.invoice_line_ids:
            _ddt, name = self._split_origin(line.origin)
            if not name or name in seen:
                continue
            seen.add(name)
            # why: archived orders are read too, as in 6.1; sudo: printed for anyone who can print the invoice
            orders = self.env["sale.order"].sudo().with_context(active_test=False).search([("name", "=", name)], limit=1)
            if not orders:
                continue
            repairs = self._order_repairs(orders)
            if not repairs:
                repairs = self.env["repair.order"].sudo().search([("name", "=", name.split("_")[0])], limit=1)  # why: as above
            if repairs:
                # 6.1 numero_ordine / data_ordine della riparazione
                repair = repairs[:1]
                if repair.electronic_order_number:
                    if repair.electronic_order_date:
                        refs.add(self._("%(ref)s of %(date)s", ref=repair.electronic_order_number, date=date_it(repair.electronic_order_date)))
                    else:
                        refs.add(repair.electronic_order_number)
            elif orders.client_order_ref:
                refs.add(self._("%(ref)s of %(date)s", ref=orders.client_order_ref, date=self._order_date(orders)))
        return sorted(refs)

    def _tax_code(self, tax):
        """Il codice 6.1 dell'imposta (`account.tax.description`, es. «22v», «00art8cv»)."""
        if tax.amount_type == "group" and tax.children_tax_ids:
            return self._tax_code(tax.children_tax_ids[0])
        xmlid = tax.get_external_id().get(tax.id, "")
        module, _sep, name = xmlid.partition(".")
        if module == "account" and name.startswith(f"{tax.company_id.id}_"):
            code = name[len(str(tax.company_id.id)) + 1:]
            return TAX_CODE_61.get(code, code)
        return re.sub(r"\s*\(6\.1\)$", "", tax.name or "")

    def _tax_summary(self):
        """Le righe `o.tax_line` del 6.1: una per imposta, anche a importo zero."""
        move = self.move
        taxes = move.invoice_line_ids.tax_ids
        flat = self.env["account.tax"]
        for tax in taxes.sorted(lambda t: (t.sequence, t.id)):
            flat |= tax.children_tax_ids if tax.amount_type == "group" else tax
        sign = -1 if move.move_type in ("out_invoice", "in_refund") else 1
        # l'ordine delle righe d'imposta del 6.1, riportato dalla migrazione nella sequenza delle righe d'imposta
        tax_lines = move.line_ids.filtered(lambda ml: ml.display_type == "tax")
        order = {tax.id: min(tax_lines.filtered(lambda ml, t=tax: ml.tax_line_id == t).mapped("sequence") or [10**6]) for tax in flat}
        flat = flat.sorted(lambda t: order[t.id])
        rows = []
        self._tax_amounts = []
        for tax in flat:
            amount = sum(move.line_ids.filtered(lambda ml, t=tax: ml.tax_line_id == t).mapped("balance")) * sign
            label = (tax.invoice_label or tax.name or "").replace("(debito)", "").replace("(credito)", "")
            label = re.sub(r"\s*\(6\.1\)$", "", label)
            rows.append((f"{self._tax_code(tax)} - {label}"[:60], italian_number(amount)))
            self._tax_amounts.append((label, amount, tax.amount))
        return rows

    def _bank_text(self, term, partner):
        """La banca d'appoggio del 6.1: banca Ri.Ba. del cliente, se no il conto della fattura o del partner."""
        move = self.move
        if term and term.riba:
            if partner.riba_bank_id:
                bank = partner.riba_bank_id
                return " ".join(filter(None, [bank.abi, bank.cab, bank.name]))
            return partner.bank_ids[:1].bank_name or ""
        bank = move.partner_bank_id or partner.company_bank_id
        if bank:
            # IBAN senza spazi: cosi' lo stampava il 6.1 per le due banche usate su 9.214 delle 9.324
            # fatture con banca (gli altri 110 IBAN erano scritti con gli spazi).
            return f"{bank.bank_id.name or bank.bank_name or ''} IBAN {bank.sanitized_acc_number or bank.acc_number or ''}"
        return ""

    def _line_groups(self):
        """`invoice_tree`: righe raggruppate per DDT o ordine dell'origine 6.1, con la loro intestazione.

        Le chiavi sono quelle del 6.1 e si ordinano come stringhe: «<data DDT>_<DDT>», «<data ordine>_<ordine>»,
        le righe senza origine (chiave False) per prime.
        """
        groups = {}
        for line in self.move.invoice_line_ids.sorted(lambda ml: (ml.sequence, ml.id)):
            ddt, order_name = self._split_origin(line.origin)
            if ddt:
                picking = self._picking_by_name(ddt)
                key = f"{picking.delivery_note_id.date or False}_{ddt}" if picking else ddt
            elif order_name:
                order = self._order_by_name(order_name)
                if order:
                    legacy = self._legacy_id(order, "sale_order_") or order.id
                    key = f"{order.date_order.date()}_browse_record(sale.order, {legacy})"
                else:
                    key = order_name
            else:
                key = ""
            if key not in groups:
                groups[key] = {"description": self._group_description(ddt, order_name), "lines": []}
            groups[key]["lines"].append(line)
        return [groups[k] for k in sorted(groups)]

    def _group_description(self, ddt, order_name):
        """`get_description(ddt, sale_order)` del 6.1."""
        _ = self._
        lines = []
        if ddt:
            note = self._picking_by_name(ddt).delivery_note_id
            if note:
                lines.append(_("Our delivery note %(name)s of %(date)s", name=note.name, date=date_it(note.date)))
        order = self._order_by_name(order_name)
        if not order:
            return lines
        repairs = self._order_repairs(order)
        ref = order.client_order_ref
        date = self._order_date(order)
        your_order = _(", your order %(ref)s", ref=ref) if ref else ""
        if len(repairs) != 1:
            lines.append(_("Our order confirmation %(name)s of %(date)s", name=order.name, date=date) + your_order)
            return lines
        lines.append(_("Our ref. %(name)s of %(date)s", name=order.name, date=date) + your_order)
        lines += self._repair_description(repairs)
        return lines

    def _repair_description(self, repair):
        """La macchina, il presidio, il reparto e i rapporti tecnici della riparazione, come nel 6.1."""
        _ = self._
        source = self.env["fornitureospedaliere.repair.print.data"]
        lines = []
        equipment = repair.equipment_id
        # 6.1 repair.machine.name_get (profile_sc): «[nome] Matricola: telaio / Inv: inventario»
        machine = f"[{source._machine_name(equipment)}]" if equipment else "[]"
        if equipment.serial_number:
            machine += " " + _("Serial No.:") + " " + equipment.serial_number
        if equipment.serial_number and equipment.inventory_code:
            machine += " / "
        if equipment.inventory_code:
            machine += " " + _("Inv.:") + " " + equipment.inventory_code
        lines.append(_("SERVICE CARRIED OUT ON : %(machine)s", machine=machine))
        site, ward = source._site_and_ward(equipment.location_id)
        if site:
            lines.append(_("Site: %(site)s", site=source._site_label(site)))
        if ward:
            lines.append(_("Ward: %(ward)s", ward=ward.name))
        visits = self.env["fsm.order"].sudo().search([("repair_id", "=", repair.id)])  # why: as above
        if visits:
            lines.append(_("OUR TECHNICAL REPORTS"))
            legacy = {v.id: self._legacy_id(v, "rapporto_tecnico_") or v.id for v in visits}
            visits = visits.sorted(key=lambda v: (0, v.visit_date, legacy[v.id]) if v.visit_date else (1, None, legacy[v.id]), reverse=True)
            for visit in visits:
                lines.append(_("N %(name)s OF : %(date)s", name=visit.name, date=date_it(visit.visit_date)))
        return lines

    # =============================================================== testata
    def header(self, page, variant, number, count):
        v = VARIANTS[variant]
        d = self.data
        _ = self._
        dy = v["top"]
        page.image("/fornitureospedaliere_report/static/src/img/invoice/company_logo.jpg", v["logo"])
        page.image("/fornitureospedaliere_report/static/src/img/invoice/quality_marks.jpg", v["marks"])
        company = [
            ("SC FORNITURE OSPEDALIERE S.R.L.", True),
            ("Via Galileo Galilei, 33 - 63822 Porto San Giorgio (FM)", False),
            ("Tel. 0734 673043 - Fax. 0734 672604", False),
            ("Codice fiscale e Partita Iva 02025770443- REA: FM 191721", False),
            ("www.scfornitureospedaliere.it - info@scfornitureospedaliere.it", False),
        ]
        for i, (text, bold) in enumerate(company):
            page.text(v["company_cx"], 27.8 + dy + i * 9.5 * 1.1499, [(text, bold, 9.5)], align="c", family="narrow")
        if d["title"]:
            # la fattura ha uno spazio da 9 pt dopo il titolo, la nota di credito prima
            right = v["title_right"] - (3.2 if self.data["is_invoice"] or self.move.move_type == "in_invoice" else -0.5)
            page.text(right, 105.6 + dy, d["title"], align="r")
        page.text(v["copy"][0], 123.5 + dy, _("INVOICE COPY - ORIGINAL ISSUED ELECTRONICALLY"), size=v["copy"][1])
        top = 123.5 + dy + v["copy_h"]  # Table10
        page.text(v["c1x"], top + 2.8, [(_("Your order reference"), True, 8.5)])
        if d["parent_lines"]:
            page.text(v["c2x"], top + 2.75, _("Messrs"))
        page.text(v["c3x"], top + 2.75, _("Messrs"))
        row2 = top + 15.47
        c1 = [ref for ref in d["order_refs"]] or [""]
        y = row2 + CELL_PAD
        for ref in c1:
            for part in wrap(ref, 178.4, 10):
                page.text(v["c1x"], y, part, size=10, color="#333333")
                y += HEAD_LINE_10
        n1 = (y - row2 - CELL_PAD) / HEAD_LINE_10
        n2 = 0
        if d["parent_lines"]:
            y = row2 + CELL_PAD
            for text in d["parent_lines"]:
                for part in wrap(text, 178.4, 10, bold=True):
                    page.text(v["c2x"], y, [(part, True, 10)])
                    y += HEAD_LINE_10
            n2 = (y - row2 - CELL_PAD) / HEAD_LINE_10
        y = row2 + CELL_PAD
        for text in [d["partner_name"]] + d["partner_lines"][1:]:
            for part in wrap(text, v["c3w"], 10, bold=True):
                page.text(v["c3x"], y, [(part, True, 10)])
                y += HEAD_LINE_10
        n3 = (y - row2 - CELL_PAD) / HEAD_LINE_10
        y = row2 + 2 * CELL_PAD + max(n1, n2, n3, 1) * HEAD_LINE_10
        y += HEAD_LINE_10  # paragrafo vuoto MP4
        note_lines = [part for text in (d["fiscal_note"] or "").split("\n") for part in wrap(text, v["mr"] - v["hl"], 10, bold=True)]
        for part in note_lines:
            if part:
                page.text(v["hl"] + 0.15, y, [(part, True, 10)])
            y += HEAD_LINE_10
        y += 6 * 1.1641  # MP5, 6 pt
        return self._grid(page, v, y, number, count)

    def _grid(self, page, v, top, number, count):
        """Table11 (prima pagina) / Table9 (le altre): cliente, documento, pagamento."""
        d = self.data
        _ = self._
        g = v["grid"]
        dx = 2.8
        labels = [_("Cust. Code"), _("VAT Number"), _("Fiscal Code"), _("Unique Code"), _("Currency"), _("Doc. Number"), _("Doc. Date"), _("Page")]
        for x, label in zip(g, labels):
            page.text(x + dx, top + 2.7, label)
        y2 = top + 16.9
        page.text(g[0] + dx, y2, d["customer_code"])
        page.text(g[1] + dx, y2, d["vat"])
        page.text(g[2] + dx, y2, d["fiscalcode"])
        page.text(g[3] + dx, y2 - 0.5, d["office_code"], size=9)
        page.text(g[4] + dx + 10.5, y2, d["currency"])
        # Il numero va a capo dove la colonna e' stretta (pagine seguenti: «PA/2026/01» «64»)
        # e la fascia si allunga con lui.
        number_lines = wrap(d["number"], g[6] - g[5] - 2 * CELL_PAD, 7.5, bold=True)
        for i, part in enumerate(number_lines):
            page.text(g[6] - CELL_PAD, y2 + i * 7.5 * 1.1641, [(part, True, 7.5)], align="r")
        page.text(g[6] + dx, y2, [(d["date"], True, 7.5)])
        page.text(g[7] + dx, y2, _("%(page)s Of %(pages)s", page=number, pages=count))
        row2 = max(16.1, 2 * CELL_PAD + len(number_lines) * 7.5 * 1.1641)
        r3 = top + 14.2 + row2
        payment = wrap(d["payment"], g[3] - g[0] - 2 * CELL_PAD, 9) if d["payment"] else [""]
        extra = (len(payment) - 1) * LINE_9
        page.text(g[0] + dx, r3 + 2.7, _("Payment terms"))
        page.text(g[3] + dx, r3 + 2.7, "CIG")
        page.text(g[4] + dx, r3 + 2.7, "CUP")
        page.text(g[6] + dx, r3 + 2.7, "IPA")
        for i, part in enumerate(payment):
            page.text(g[0] + dx, r3 + 16.9 + i * LINE_9, part, size=9)
        page.text(g[3] + dx, r3 + 16.9, d["cig"], size=9)
        page.text(g[4] + dx, r3 + 16.9, d["cup"], size=9)
        page.text(g[6] + dx, r3 + 16.9, d["ipa"], size=9)
        bottom = r3 + 30.3 + extra
        # filetti
        page.hline(g[0], g[8], top)
        for x in g:
            page.vline(x, top, r3)
        page.hline(g[0], g[8], r3)
        for x in (g[0], g[3], g[4], g[6], g[8]):
            page.vline(x, r3, bottom)
        page.hline(g[0], g[8], bottom)
        return bottom + v["after_grid"]

    # =============================================================== piede
    def footer_height(self, variant):
        v = VARIANTS[variant]
        d = self.data
        h = sum(v["t1"]) + self._t2_height(v)
        if d["is_invoice"]:
            h += v["block_gap"] + 14.2 + self._due_height() + v["notice_gap"] + 14.1
        return max(h, v["foot_min"])

    def _t2_height(self, v):
        return 2 * CELL_PAD + max(len(self.data["taxes"]) * COMMENT_LINE, HEAD_LINE_10) + v["t2_extra"]

    def _bank_lines(self):
        return wrap(self.data["bank"], 215.6, 9) if self.data["bank"] else []

    def _due_height(self):
        n = max(len(self.data["due"]), len(self._bank_lines()), 1)
        return 2 * CELL_PAD + n * 10.5

    def footer(self, page, variant):
        v = VARIANTS[variant]
        d = self.data
        _ = self._
        c = v["foot"]
        cur = d["currency"]
        top = v["foot_bottom"] - self.footer_height(variant)
        t1a, t1b, t1c = v["t1"]
        # Tabella1: CONAI, etichette, importi
        page.text(v["center"] + (0.1 if variant == "first" else 0.1), top + 2.7, [(_("CONAI contribution paid where due"), False, 9.5)], align="c", family="narrow")
        r2 = top + t1a
        page.text((c[0] + c[1]) / 2, r2 + 2.7, _("Goods total"), align="c")
        page.text((c[1] + c[2]) / 2, r2 + 2.7, _("VAT amount"), align="c")
        page.text((c[4] + c[5]) / 2, r2 + 2.7, _("DOCUMENT TOTAL"), align="c")
        r3 = r2 + t1b
        page.text(c[1] - 2.7, r3 + 2.75, [(f"{cur} ", False, 8.0), (d["amount_untaxed"], True, 8.0)], align="r")
        page.text(c[2] - 2.6, r3 + 2.75, [(f"{d['amount_tax']} ", True, 8.0), (cur, False, 8.0)], align="r")
        page.text(c[5] - 2.7, r3 + 2.65, [(cur, True, 9.0), (" ", False, 8.0), (d["amount_document"], True, 9.0)], align="r")
        t2 = r3 + t1c
        page.hline(c[0], c[5], top)
        page.vline(c[0], top, t2)
        page.vline(c[5], top, t2)
        page.hline(c[0], c[5], r2)
        for x in c[1:5]:
            page.vline(x, r2, t2)
        page.hline(c[0], c[5], t2)
        # Tabella2: imposte e netto a pagare
        y = t2 + 2.7
        for label, amount in d["taxes"]:
            page.text(c[0] + 2.9, y, [(label + " ", False, 8.0)])
            page.text(c[3] - 11.0, y, [(f"{cur} {amount}", False, 8.0)], align="r")
            y += COMMENT_LINE
        page.text((c[3] + c[4]) / 2, t2 + 2.7, [(_("NET TO PAY"), True, 10.0)], align="c")
        page.text(c[5] - 2.7, t2 + 2.6, [(cur, True, 9.0), (" ", False, 8.0), (d["amount_total"], True, 9.0)], align="r")
        t3 = t2 + self._t2_height(v)
        for x in (c[0], c[3], c[4], c[5]):
            page.vline(x, t2, t3)
        page.hline(c[0], c[5], t3)
        if not d["is_invoice"]:
            return
        # Table12: scadenze e banca
        s = t3 + v["block_gap"]
        split = v["foot_split"]
        page.text(c[0] + 2.9, s + 2.7, _("Due dates"))
        page.text(split + 2.9, s + 2.7, _("Bank"))
        r = s + 14.2
        y = r + 2.7
        for due_date, amount in d["due"]:
            page.text(c[0] + 2.9, y, [(f"{due_date}     ", True, 9.0), (f"{cur}     ", False, 9.0), (amount, True, 9.0)])
            y += 10.5
        y = r + 2.7
        for part in self._bank_lines():
            page.text(split + 2.9, y, part, size=9)
            y += 10.5
        end = r + self._due_height()
        if v["block_gap"]:
            page.hline(c[0], c[5], s)
        page.vline(c[0], s, end)
        page.vline(c[5], s, end)
        page.hline(c[0], c[5], end)
        n = end + v["notice_gap"]
        page.text(c[0] + 2.9, n + 2.7, [(_("In case of late payment, legal interest will be charged from the day after the payment due date."), False, 7.5)], family="narrow")
        page.hline(c[0], c[5], n)
        page.vline(c[0], n, n + 14.1)
        page.vline(c[5], n, n + 14.1)
        page.hline(c[0], c[5], n + 14.1)
        return

    def body_limit(self, variant):
        v = VARIANTS[variant]
        return v["foot_bottom"] - self.footer_height(variant) - v["foot_gap"]

    # =============================================================== corpo
    def _flow(self):
        """Il corpo come sequenza di unita' che l'impaginazione dispone."""
        d = self.data
        flow = []
        for group in d["groups"]:
            for text in group["description"]:
                for part in wrap(text, 553.1, 7, bold=True):
                    flow.append(("desc", part))
            for line in group["lines"]:
                flow.append(("row", self._row_lines(line)))
                flow.append(("gap", None))
        flow.append(("end", None))
        flow.append(("gap8", None))
        # il paragrafo P36 di o.comment c'e' sempre, anche vuoto: una riga almeno
        for text in (d["comment"] or "").split("\n"):
            for part in wrap(text, 553.1, 8):
                flow.append(("comment", part))
        return flow

    def _row_lines(self, line):
        """Le colonne di una riga, gia' divise in righe di testo."""
        if line.display_type in ("line_section", "line_note"):
            desc = []
            for text in (line.name or "").split("\n"):
                desc += wrap(text, DESC_WIDTH, 7)
            return {"desc": desc}
        # 6.1 line_description: nome senza «[codice] » e, sotto, la nota di riga
        name = "\n".join(filter(None, [re.sub(r"\[.*\] ", "", line.name or ""), line.note or ""]))
        desc = []
        for text in name.split("\n"):
            desc += wrap(text, DESC_WIDTH, 7)
        cols = {
            "code": wrap(line.product_id.default_code or "", CODE_WIDTH, 7),
            "desc": desc,
            "uom": wrap(line.product_uom_id.with_context(lang=self.env.context.get("legacy_data_lang") or self.env.lang).name or "", UOM_WIDTH, 7),
        }
        if line.quantity:
            cols["qty"] = [italian_number(line.quantity)]
            cols["price"] = [italian_number(line.price_unit)]
            cols["subtotal"] = [italian_number(line.price_subtotal)]
        if line.discount:
            # 6.1 string_discount: lo sconto come digitato («10+5»)
            cols["disc"] = [line.multiple_discount or italian_number(line.discount, no_zero=True)]
        tax = line.tax_ids[:1]
        if tax:
            cols["tax"] = wrap(self._tax_code(tax), TAX_WIDTH, 7)
        return cols

    def _draw_row_line(self, page, cols, index, y, dx):
        def put(key, x, align="l", scale=None):
            values = cols.get(key) or []
            if index < len(values) and values[index]:
                page.text(x + dx, y, [(values[index], False, 7.0)], align=align, scale=scale)

        put("code", ROW_EDGES[0] + CELL_PAD)
        put("desc", ROW_EDGES[1] + CELL_PAD, scale=DESC_SCALE)
        put("uom", RIGHT_UOM, "r")
        put("qty", RIGHT_QTY, "r")
        put("price", RIGHT_PRICE, "r")
        put("disc", RIGHT_DISC, "r")
        put("subtotal", RIGHT_SUBTOTAL, "r")
        put("tax", RIGHT_TAX, "r")

    def _column_head(self, page, y):
        _ = self._
        heads = [
            (68.45, _("Code"), None), (240.35, _("Description"), None), (379.5, _("UoM"), None),
            (407.7, _("Quantity"), 1.05), (444.65, _("Unit Price"), 1.05), (481.65, _("Disc. %"), 1.05),
            (522.85, _("Net Amount"), 1.05), (562.7, _("VAT"), None),
        ]
        for cx, label, scale in heads:
            page.text(cx, y + 2.7, [(label, False, 6.0)], align="c", family="narrow", scale=scale)
        page.hline(26.9, 577.8, y)
        page.hline(26.9, 577.8, y + COLUMN_HEAD_H)
        page.vline(26.9, y, y + COLUMN_HEAD_H)
        page.vline(577.8, y, y + COLUMN_HEAD_H)

    def pages(self):
        """Impagina e restituisce le pagine con i loro elementi."""
        flow = self._flow()
        # 1) posizioni del corpo, pagina per pagina (la testata non dipende dal numero di pagina
        #    per l'altezza: la si misura una volta per variante)
        probe = Page("first")
        body_top = {"first": self.header(probe, "first", 1, 1), "std": self.header(Page("std"), "std", 1, 1)}
        limits = {"first": self.body_limit("first"), "std": self.body_limit("std")}
        placed = [[]]  # per pagina: (callable, args)
        variant = "first"
        y = body_top[variant]
        placed[-1].append(("colhead", y))
        y += COLUMN_HEAD_H

        def new_page():
            placed.append([])
            return body_top["std"]

        def current_variant():
            return "first" if len(placed) == 1 else "std"

        for kind, payload in flow:
            limit = limits[current_variant()]
            if kind == "desc":
                if y + ROW_LINE > limit:
                    y = new_page()
                placed[-1].append(("desc", y, payload))
                y += ROW_LINE
            elif kind == "row":
                n = max(len(v) for v in payload.values()) if payload else 1
                y += CELL_PAD
                for i in range(n):
                    limit = limits[current_variant()]
                    if y + ROW_LINE + CELL_PAD > limit:
                        y = new_page() + CELL_PAD
                    placed[-1].append(("rowline", y, payload, i))
                    y += ROW_LINE
                y += CELL_PAD
            elif kind in ("gap", "gap8"):
                if y + ROW_GAP > limit:
                    y = new_page()
                y += ROW_GAP
            elif kind == "end":
                h = 2 * CELL_PAD + 8 * 1.1641
                if y + h > limit:
                    y = new_page()
                y += h
            elif kind == "comment":
                if y + COMMENT_LINE > limit:
                    y = new_page()
                placed[-1].append(("comment", y, payload))
                y += COMMENT_LINE
        count = len(placed)
        result = []
        for number, entries in enumerate(placed, start=1):
            variant = "first" if number == 1 else "std"
            v = VARIANTS[variant]
            page = Page(variant)
            self.header(page, variant, number, count)
            self.footer(page, variant)
            for entry in entries:
                if entry[0] == "colhead":
                    self._column_head(page, entry[1])
                elif entry[0] == "desc":
                    page.text(v["center"], entry[1], [(entry[2], True, 7.0)], align="c")
                elif entry[0] == "rowline":
                    self._draw_row_line(page, entry[2], entry[3], entry[1], v["body_dx"])
                elif entry[0] == "comment":
                    page.text(v["ml"] + 0.15, entry[1], [(entry[2], False, 8.0)], color="#333333")
            result.append({"variant": variant, "items": page.items})
        return result


class ReportInvoiceFo(models.AbstractModel):
    _name = "report.fornitureospedaliere_report.report_invoice_fo"
    _description = "Invoice print laid out like the OpenERP 6.1 ODT template"

    @api.model
    def _get_report_values(self, docids, data=None):
        docs = self.env["account.move"].browse(docids)
        layouts = {}
        for move in docs:
            lang = move.partner_id.lang or move.commercial_partner_id.lang or self.env.lang or "it_IT"
            layouts[move.id] = InvoiceLayout(move.with_context(lang=lang)).pages()
        return {
            "doc_ids": docids,
            "doc_model": "account.move",
            "docs": docs,
            "data": data,
            "layouts": layouts,
        }
