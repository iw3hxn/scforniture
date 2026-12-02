"""Preventivo / ordine di vendita come lo stampava OpenERP 6.1.

Il 6.1 stampava `sale.order.sc` con Aeroo dal modello ODT
profile_sc/sale_order/templates/sale_order.odt, impaginato da LibreOffice.
Qui l'impaginazione di LibreOffice e' rifatta in Python e QWeb disegna ogni
pagina con elementi a coordinate assolute, in punti tipografici (stessa
tecnica della fattura, report/invoice):

- testata e piede sono quelli dell'unica pagina maestra del modello e si
  ripetono identici su ogni pagina, totali compresi;
- la testata si allunga con l'indirizzo del cliente (riquadro con ombra) e
  con i valori che vanno a capo (telefono, condizioni di pagamento);
- il piede e' ancorato al fondo e cresce verso l'alto: nota della posizione
  fiscale, condizioni di vendita o di assistenza;
- il corpo: blocco della riparazione, gruppi per opzione del preventivo con
  il loro totale, righe che si spezzano fra due pagine a riga di testo intera,
  note di riparazione e rapporti tecnici.

Le misure (in pt) vengono dal modello ODT e dai PDF che il 6.1 ha prodotto in
italiano per 2026/0809/V, 2025/0801/V, 2026/0334/V V.3, 26/0814 e
25/0670 Consuntivo. Le parole vanno a capo con le larghezze dei caratteri
lette dai file TrueType (Pillow): nessuna parola e' lasciata a capo a
wkhtmltopdf.
"""

import logging
import math
import re

import pytz
from lxml import html as lxml_html

from odoo import api, models

try:
    from PIL import ImageFont
except ImportError:  # pragma: no cover - Pillow e' una dipendenza di Odoo
    ImageFont = None

_logger = logging.getLogger(__name__)

PAGE_W = 595.28
FONT_STEP = 0.375
IMG = "/fornitureospedaliere_report/static/src/img/sale_order/"

# Liberation Sans Narrow (l'Arial Narrow del modello): ascendente, discendente in em.
ASC, DESC = 0.9053, 0.2119
FONT_FILES = {
    (False, False): "LiberationSansNarrow-Regular.ttf",
    (True, False): "LiberationSansNarrow-Bold.ttf",
    (False, True): "LiberationSansNarrow-Italic.ttf",
    (True, True): "LiberationSansNarrow-BoldItalic.ttf",
}
FONT_CSS = "'Liberation Sans Narrow', 'Arial Narrow', sans-serif"
_FONT_CACHE = {}
# wkhtmltopdf mette la linea di base un poco piu' in alto di LibreOffice (pt).
BASELINE_FIX = 1.35
# Interlinea di LibreOffice per corpo (misurata sui PDF del 6.1).
PITCH = {6.5: 7.45, 7.5: 8.6, 8.2: 9.2, 8.5: 9.75, 9.0: 10.35, 10.0: 11.5, 10.5: 12.05, 16.0: 18.4}
X105 = 1.05  # text-scale 105% dei paragrafi delle colonne numeriche e del riferimento cliente
# I testi da 8,2 pt del corpo (titoli dei gruppi, totali, riparazione, note) escono il 2,1% piu' larghi della
# metrica del carattere: misurato su 6 parole di 3 PDF del 6.1.
X82 = 1.021

CELL_PAD = 2.75  # rientro delle celle dell'ODT, 0,097 cm
TEXT_DY = 2.69  # dal bordo della cella al bordo alto del testo
GRID = (28.4, 89.7, 151.1, 212.5, 275.1, 335.4, 396.8, 458.2, 519.6, 581.2)  # Table1
PAY = (28.4, 275.1, 580.9)  # Table2
AGENT = (28.4, 166.5, 304.7, 442.9, 581.2)  # Table3
COLS = (28.4, 113.4, 368.1, 390.8, 425.1, 475.9, 504.1, 561.1, 581.2)  # Table14 / Table15
FOOT = (28.4, 113.5, 202.3, 476.0, 581.2)  # Table8
CODE_X, DESC_X = 31.2, 116.1
CODE_W = COLS[1] - COLS[0] - 2 * CELL_PAD
DESC_W = COLS[2] - COLS[1] - 2 * CELL_PAD
KIT_X, KIT_ITEM_X = 130.3, 144.5
KIT_W = COLS[2] - CELL_PAD - KIT_ITEM_X
UOM_CX, QTY_R, PRICE_R, DISC_CX, SUBTOTAL_R, TAX_R = 379.85, 422.4, 473.5, 490.57, 555.86, 578.53
BODY_X = 28.5
BODY_W = 552.7
ROW_LINE = PITCH[7.5]
HEAD_LINE = PITCH[8.2]
TOTAL_ROW_H = 14.7
BODY_GAP = 19.42  # dal fondo dell'intestazione colonne al primo testo del corpo
FOOTER_SPACING = 5.64  # fo:margin-top del piede, 0,199 cm
FOOT_ANCHOR = 724.35  # prima riga del testo sul D.Lgs. 81/2008: fissa, il piede cresce verso l'alto
QUOTATION_STATES = ("draft", "sent")
# Imposte standard 19 il cui xmlid non e' il codice 6.1 (migration/fo_etl/taxes.py): la stampa
# mostra il codice 6.1 (`account.tax.description`).
TAX_CODE_61 = {
    "5v": "Iva 5% vend",
    "22vsp_storno": "22v17",
    "4vsp_storno": "4v17",
    "5vsp_storno": "Iva al 5% vend SPLIT",
    # split payment: 6.1 had two taxes on the line and printed the split one first (2026/0809/V, 26/0814)
    "22vsp_group": "22v17",
    "4vsp_group": "4v17",
    "5vsp_group": "Iva al 5% vend SPLIT",
}
SHOP_SALES, SHOP_SERVICE = "Vendite", "Assistenza"
COMPANY_LINES = (
    ("SC FORNITURE OSPEDALIERE S.R.L.", True),
    ("Via Galileo Galilei, 33 - 63822 Porto San Giorgio (FM)", False),
    ("Tel. 0734 673043 - Fax. 0734 672604", False),
    ("Codice fiscale e Partita Iva 02025770443- REA: FM 191721", False),
    ("www.scfornitureospedaliere.it - info@scfornitureospedaliere.it", False),
)


def _font(bold, italic=False):
    key = (bold, italic)
    if key not in _FONT_CACHE:
        font = None
        if ImageFont is not None:
            try:
                font = ImageFont.truetype(FONT_FILES[key], 1000)
            except OSError:
                _logger.warning("Sale order print: font %s not found, line breaks are estimated", FONT_FILES[key])
        _FONT_CACHE[key] = font
    return _FONT_CACHE[key]


def text_width(text, size, bold=False, italic=False, scale=1.0):
    font = _font(bold, italic)
    if font is None:
        return len(text) * size * 0.45 * scale
    return font.getlength(text) * size / 1000.0 * scale


def wrap(text, width, size, bold=False, italic=False, scale=1.0):
    """A capo come LibreOffice: agli spazi, e dentro una parola solo se da sola non ci sta.

    Gli spazi in fondo alla riga non contano nella larghezza.
    """
    if not text:
        return [""]
    lines = []
    current = ""
    for token in re.findall(r"\S+|\s+", text):
        candidate = current + token
        if token.isspace() or text_width(candidate.rstrip(), size, bold, italic, scale) <= width:
            current = candidate
            continue
        # LibreOffice va a capo anche dopo un trattino («AED-» / «2150»): la parte fino al trattino resta sulla riga
        cut = token.rfind("-", 0, len(token) - 1)
        while cut > 0 and text_width((current + token[: cut + 1]).rstrip(), size, bold, italic, scale) > width:
            cut = token.rfind("-", 0, cut)
        if cut > 0 and current.strip():
            lines.append(current + token[: cut + 1])
            current = ""
            token = token[cut + 1:]
            if text_width(token, size, bold, italic, scale) <= width:
                current = token
                continue
        if current.strip():
            lines.append(current)
            current = ""
        while text_width(token, size, bold, italic, scale) > width and len(token) > 1:
            cut = 1
            while cut < len(token) and text_width(token[: cut + 1], size, bold, italic, scale) <= width:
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
    before, _sep, after = f"{abs(number):.{precision}f}".partition(".")
    groups = []
    while before:
        groups.insert(0, before[-3:])
        before = before[:-3]
    before = ".".join(groups)
    if (no_zero and int(number) == float(number)) or precision == 0:
        return sign + before
    return sign + before + "," + after


def html_text(value):
    """Testo di un campo Html con gli a capo del testo (il 6.1 aveva testo semplice)."""
    if not value:
        return ""
    source = str(value)
    if "<" not in source:
        return source
    source = re.sub(r"(?i)<br\s*/?>", "\n", source)
    source = re.sub(r"(?i)</(p|div|li|h[1-6])>", "\n", source)
    return lxml_html.fromstring(f"<div>{source}</div>").text_content().rstrip("\n")


class Page:
    def __init__(self):
        self.items = []

    def text(self, x, y, parts, align="l", size=7.5, color="#000", scale=None):
        """Una riga di testo: `y` e' il bordo alto della riga (come il bbox di PyMuPDF).

        `parts`: stringa o lista di (testo, grassetto, corpo[, corsivo]).
        """
        if isinstance(parts, str):
            parts = [(parts, False, size)]
        parts = [p for p in parts if p[0]]
        if not parts:
            return
        main = max(p[2] for p in parts)
        if scale is None and main == 8.2:
            scale = X82
        # QtWebKit rende i corpi a passi di 0,375 pt (un px del motore a zoom 2): il corpo vero
        # si ottiene col passo sotto, ingrandito con una trasformazione.
        drawn = math.floor(main / FONT_STEP + 1e-6) * FONT_STEP
        zoom = main / drawn
        y += BASELINE_FIX
        style = [
            f"top:{y:.2f}pt",
            f"font-family:{FONT_CSS}",
            f"font-size:{drawn:.3f}pt",
            f"line-height:{(ASC + DESC) * drawn:.3f}pt",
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
                {
                    "text": p[0],
                    "style": "font-weight:%s;font-style:%s;font-size:%.3fpt" % (
                        "bold" if p[1] else "normal", "italic" if len(p) > 3 and p[3] else "normal", p[2] / zoom),
                }
                for p in parts
            ],
        })

    def hline(self, x1, x2, y, color="#000"):
        self.items.append({"kind": "rule", "style": f"left:{x1:.2f}pt;top:{y:.2f}pt;width:{x2 - x1:.2f}pt;height:0;border-top:0.5px solid {color}"})

    def vline(self, x, y1, y2, color="#000"):
        self.items.append({"kind": "rule", "style": f"left:{x:.2f}pt;top:{y1:.2f}pt;width:0;height:{y2 - y1:.2f}pt;border-left:0.5px solid {color}"})

    def box(self, x1, y1, x2, y2, fill):
        self.items.append({"kind": "rule", "style": f"left:{x1:.2f}pt;top:{y1:.2f}pt;width:{x2 - x1:.2f}pt;height:{y2 - y1:.2f}pt;background:{fill}"})

    def image(self, src, box):
        x, y, w, h = box
        self.items.append({"kind": "img", "src": src, "style": f"left:{x:.2f}pt;top:{y:.2f}pt;width:{w:.2f}pt;height:{h:.2f}pt"})


class SaleOrderLayout:
    """Impaginazione di un ordine: dati letti dal documento 19, misure del 6.1."""

    def __init__(self, order):
        self.order = order
        self.env = order.env
        self._ = order.env._
        self.data = self._collect()

    # =============================================================== dati
    def _shop(self):
        """Il negozio 6.1 (Vendite / Assistenza / Me.Pa.), diventato il team di vendita."""
        team = self.order.team_id
        if not team:
            return ""
        names = {team.with_context(lang=lang).name for lang in ("it_IT", "en_US")}
        for shop in (SHOP_SALES, SHOP_SERVICE):
            if shop in names:
                return shop
        return team.with_context(lang="it_IT").name or ""

    def _is_final_repair_order(self):
        """Il «Consuntivo» di una riparazione (temp.sale.order nel 6.1)."""
        order = self.order
        # why: ir.model.data is not readable by salespeople; the binding only tells which 6.1 document this was
        bound = self.env["ir.model.data"].sudo().search_count([
            ("module", "=", "fo61"), ("model", "=", "sale.order"), ("res_id", "=", order.id),
            ("name", "=like", "temp\\_sale\\_order\\_%"),
        ])
        if bound:
            return True
        # why: salespeople may have no access to repairs; only the existence of the link is read
        return bool(self.env["repair.order"].sudo().search_count([("sale_order_id", "=", order.id)]))

    def _repair(self):
        # why: the print shows the repaired device to anyone who can print the order
        origin = (self.order.origin or "").strip()
        if not origin:
            return self.env["repair.order"]
        return self.env["repair.order"].sudo().search([("name", "=", origin)], limit=1)

    @staticmethod
    def _field(record, *names):
        """Il primo campo valorizzato fra quelli che il modello ha (dati della riparazione)."""
        for name in names:
            if record and name in record._fields and record[name]:
                return record[name]
        return False

    @staticmethod
    def _note_text(value):
        """Il testo delle note di riparazione: le righe vuote in fondo contano (il 6.1 le stampava)."""
        if not value:
            return ""
        if "<" in str(value):
            return html_text(value)
        return str(value)

    def _repair_block(self, repair):
        """INTERVENTO SU / PRESSO / PER e rapporti tecnici, come i `search('repair.order', ...)` dell'ODT."""
        if not repair:
            return None
        _ = self._
        source = self.env["fornitureospedaliere.repair.print.data"]
        equipment = repair.equipment_id
        # 6.1: machine.name S/N (telaio or inventario); PRESSO: il reparto della macchina (presidio_id.name)
        machine = source._machine_name(equipment) if equipment else ""
        serial = equipment.serial_number or equipment.inventory_code or ""
        _site, ward = source._site_and_ward(equipment.location_id)
        # 6.1 rapporto_tecnico _order "date desc"; a parita' di data l'id 6.1 piu' alto (vedi ordine di lavoro)
        visits = self.env["fsm.order"].sudo().search([("repair_id", "=", repair.id)])  # why: as above
        legacy = {v.id: source._legacy_id(v, "rapporto_tecnico_") or v.id for v in visits}
        visits = visits.sorted(key=lambda v: (0, v.visit_date, legacy[v.id]) if v.visit_date else (1, None, legacy[v.id]), reverse=True)
        return {
            "machine": f"{machine} {_('S/N')} {serial}" if equipment else "",
            "location": ward.name or "",
            "description": repair.fault_description or "",
            "note": self._note_text(repair.repair_note or ""),
            "reports": [(visit.name or "", visit.visit_date.strftime("%d/%m/%Y") if visit.visit_date else "") for visit in visits],
        }

    def _collect(self):
        order = self.order
        _ = self._
        quotation = order.state in QUOTATION_STATES
        shop = self._shop()
        final = self._is_final_repair_order()
        repair = self._repair()
        # Il 6.1 chiama «preventivo di riparazione» l'ordine legato a una riparazione che non ne e' il
        # consuntivo. Finche' le riparazioni non sono migrate si deduce da negozio e origine: sui dati
        # 6.1 la regola vale per 17.073 dei 17.077 ordini di assistenza con origine.
        repair_quotation = not final and (bool(repair) or (shop == SHOP_SERVICE and bool((order.origin or "").strip())))
        title = ""
        if quotation:
            title = _("QUOTATION") + (" " + _("SERVICE") if shop == SHOP_SERVICE else "")
        elif shop == SHOP_SALES:
            title = _("CUSTOMER ORDER CONFIRMATION")
        elif shop == SHOP_SERVICE:
            title = _("REPAIR FINAL STATEMENT")
        if quotation:
            number_label = _("Quotation No.")
        elif shop == SHOP_SALES:
            number_label = _("Order Confirmation No.")
        else:
            number_label = _("No.")
        partner = order.partner_id
        invoice = order.partner_invoice_id or partner
        parent = partner.parent_id
        tz = pytz.timezone(self.env.user.tz or "Europe/Rome")
        date_order = pytz.utc.localize(order.date_order).astimezone(tz) if order.date_order else False
        term = order.payment_term_id
        return {
            "title": title,
            "quotation": quotation,
            "shop": shop,
            "final": final,
            "repair_quotation": repair_quotation,
            "repair": self._repair_block(repair) if shop == SHOP_SERVICE or repair else None,
            "number_label": number_label,
            "contact": order.contact_partner_id.name or "" if "contact_partner_id" in order._fields else "",
            "client_ref": order.client_order_ref or "",
            "parent_lines": self._parent_lines(partner) if parent else [],
            "partner_name": (partner.name or "").upper(),
            "street": (invoice.street or "").upper(),
            "city_parts": self._city_parts(invoice),
            "customer_code": partner.customer_code or "",
            "vat": partner.vat or parent.vat or "",
            "fiscalcode": partner.l10n_it_codice_fiscale or partner.vat or parent.vat or "",
            "fax": invoice.fax or "",
            "phone": invoice.phone or "",
            "currency": order.currency_id.name or "",
            "number": (order.name or "").replace("Consuntivo", ""),
            "date": date_order.strftime("%d/%m/%Y") if date_order else "",
            "payment": term.name or "" if term else "",
            "riba": bool(term and term.riba),
            "bank": self._bank_text(term, partner),
            "reference_person": order.referent_team_id.name or "",
            "origin": order.origin or "",
            "fiscal_note": html_text(order.fiscal_position_id.note) if order.fiscal_position_id else "",
            "amount_untaxed": italian_number(order.amount_untaxed),
            "amount_tax": italian_number(order.amount_tax),
            "amount_total": italian_number(order.amount_total),
            "validity": order.company_id.quotation_validity_days or 0,
            "delivery_days": (order.delivery_days if "delivery_days" in order._fields else 0) or 45,
            "groups": self._groups(repair_quotation, final),
        }

    @staticmethod
    def _parent_lines(partner):
        """`indirizzo(o.partner_id)`: nome del cliente e il suo indirizzo di fatturazione (`address_get`), stampati
        quando il cliente ha un'azienda madre."""
        # why: the invoicing address of the customer is printed for anyone who can print the order
        address = partner.browse(partner.sudo().address_get(["invoice"])["invoice"]) or partner
        state = f"({address.state_id.code.upper()})" if address.state_id.code else ""
        city = " ".join(filter(None, [address.zip or "", (address.city or "").upper(), state]))
        return [
            ((partner.name or "").upper(), True, 10.0),
            ((address.street or "").upper(), False, 9.0),
            (f"{city} {address.country_id.name or ''}".strip(), False, 9.0),
        ]

    @staticmethod
    def _city_parts(address):
        state = f"({address.state_id.code.upper()})" if address.state_id.code else ""
        head = f"{address.zip or ''} - {(address.city or '').upper()} {state} - "
        return [(head, "#000"), ((address.country_id.name or "").upper(), "#333333")]

    def _bank_text(self, term, partner):
        """La banca d'appoggio del 6.1: banca Ri.Ba. del cliente, se no il nostro conto scelto sul cliente."""
        if term and term.riba:
            bank = partner.riba_bank_id
            if bank:
                return " ".join(filter(None, [bank.abi, bank.cab, bank.name]))
            return partner.bank_ids[:1].bank_id.name or ""
        account = partner.company_bank_id
        if account:
            name = account.print_bank_name or account.bank_id.name or ""
            return f"{name} IBAN {account.sanitized_acc_number or account.acc_number or ''}".strip()
        return ""

    def _tax_code(self, tax):
        """Il codice 6.1 dell'imposta (`account.tax.description`, es. «22v», «22v17»)."""
        xmlid = tax.get_external_id().get(tax.id, "")
        module, _sep, name = xmlid.partition(".")
        code = name[len(str(tax.company_id.id)) + 1:] if module == "account" and name.startswith(f"{tax.company_id.id}_") else ""
        if code in TAX_CODE_61:
            return TAX_CODE_61[code]
        if tax.amount_type == "group" and tax.children_tax_ids:
            return self._tax_code(tax.children_tax_ids[0])
        if code:
            return code
        return re.sub(r"\s*\(6\.1\)$", "", tax.description or tax.name or "")

    def _groups(self, repair_quotation, final):
        """`sale_tree`: righe per opzione del preventivo, con il titolo del gruppo."""
        _ = self._
        groups = {}
        lines = self.order.order_line.sorted(lambda sol: (sol.sequence, sol.id))
        options = [(line.quote_option if "quote_option" in line._fields else False) for line in lines]
        # why: the migration left the option empty on the 6.1 descriptive lines (now notes); 6.1 sorted the lines by
        # option and then sequence, so a note belongs to the option of the line before it (or after it, at the top)
        known = [o for o in options if o]
        current = known[0] if known else False
        for i, option in enumerate(options):
            if option:
                current = option
            elif lines[i].display_type:
                options[i] = current
        for line, option in zip(lines, options):
            key = option or ""
            if key not in groups:
                label = ""
                if option:
                    if repair_quotation:
                        label = _("Work Done") if option == "0" else _("Work To Do")
                    elif option == "0":
                        label = _("Repair") if final else _("Base Solution")
                    else:
                        label = _("Option: %(option)s", option=option)
                groups[key] = {"label": label, "lines": [], "total": 0.0}
            groups[key]["lines"].append(line)
            groups[key]["total"] += line.price_subtotal
        return [groups[k] for k in sorted(groups)]

    # =============================================================== righe
    def _kit_lines(self, line):
        """«Composto da»: i componenti del kit della riga (la distinta kit del prodotto)."""
        product = line.product_id
        if not product:
            return None
        # why: the kit composition is printed for salespeople without Manufacturing rights
        bom = self.env["mrp.bom"].sudo().with_context(active_test=False).search([
            ("product_tmpl_id", "=", product.product_tmpl_id.id),
            "|", ("product_id", "=", product.id), ("product_id", "=", False),
        ], order="active desc, sequence, id", limit=1)
        if not bom:
            return None
        lines = []
        for comp in bom.bom_line_ids:
            text = f"{italian_number(comp.product_qty)} {comp.product_uom_id.name or ''} {comp.product_id.name or ''}"
            lines += wrap(text, KIT_W, 7.5)
        return lines

    def _row(self, line):
        """Le colonne di una riga, gia' divise in righe di testo."""
        _ = self._
        if line.display_type in ("line_section", "line_note"):
            # 6.1 descriptive lines without product: the migration kept the quantity in the text
            text = line.name or ""
            match = re.match(r"(?s)^(.*) — ([0-9.]+)$", text)
            qty = float(match.group(2)) if match else 0.0
            text = match.group(1) if match else text
            desc = []
            for part in text.split("\n"):
                desc += wrap(part, DESC_W, 7.5)
            cols = {"desc": desc}
            if line.display_type == "line_note" and line.id in self._legacy_line_ids():
                cols.update({"qty": [italian_number(qty)], "price": ["0,00"], "subtotal": ["0,00"]})
            return cols
        first, _sep, notes = (line.name or "").partition("\n")
        name = re.sub(r"\[.*\] ", "", first) or line.product_id.name or ""
        desc = wrap(name, DESC_W, 7.5)
        # la nota 6.1 com'era scritta: anche le sue righe vuote andavano in stampa
        for part in notes.upper().split("\n") if notes else []:
            desc += wrap(part, DESC_W, 7.5)
        cols = {
            "code": wrap(line.product_id.default_code or "", CODE_W, 7.5),
            "desc": desc,
            "uom": [line.product_uom_id.name or ""],
            "qty": [italian_number(line.product_uom_qty)],
            "price": [italian_number(line.price_unit)],
            "subtotal": [italian_number(line.price_subtotal)],
        }
        kit = self._kit_lines(line)
        if kit is not None:
            cols["kit_head"] = len(desc)
            cols["desc"] = desc + [_("Consisting of:")] + kit
        if line.discount:
            multiple = line.multiple_discount if "multiple_discount" in line._fields else ""
            cols["disc"] = [multiple or italian_number(line.discount, no_zero=True)]
        tax = line.tax_ids[:1]
        if tax:
            cols["tax"] = [self._tax_code(tax)]
        return cols

    def _legacy_line_ids(self):
        """Le righe venute dal 6.1: solo le loro note erano righe con quantita' e importo zero."""
        if not hasattr(self, "_legacy_lines"):
            # why: ir.model.data is not readable by salespeople; the ids only select how a note line is drawn
            self._legacy_lines = set(self.env["ir.model.data"].sudo().search([
                ("module", "=", "fo61"), ("model", "=", "sale.order.line"), ("res_id", "in", self.order.order_line.ids),
            ]).mapped("res_id"))
        return self._legacy_lines

    @staticmethod
    def _row_height(cols):
        return max(len(cols.get("desc") or [""]), len(cols.get("code") or [""]), 1)

    def _draw_row_line(self, page, cols, index, y):
        desc = cols.get("desc") or []
        if index < len(desc) and desc[index]:
            head = cols.get("kit_head")
            x = DESC_X
            if head is not None and index >= head:
                x = KIT_X if index == head else KIT_ITEM_X
            page.text(x, y, desc[index])
        code = cols.get("code") or []
        if index < len(code) and code[index]:
            page.text(CODE_X, y, code[index])
        if index:
            return
        if cols.get("uom") and cols["uom"][0]:
            # «Pz» a 105% e il punto del modello (T60) a 100%, centrati insieme nella colonna
            uom_w = text_width(cols["uom"][0], 7.5, scale=X105)
            left = UOM_CX - (uom_w + text_width(".", 7.5)) / 2
            page.text(left, y, cols["uom"][0], scale=X105)
            page.text(left + uom_w, y, ".")
        for key, x in (("qty", QTY_R), ("price", PRICE_R), ("subtotal", SUBTOTAL_R)):
            if cols.get(key):
                page.text(x, y, cols[key][0], align="r", scale=X105)
        if cols.get("disc"):
            page.text(DISC_CX, y, cols["disc"][0], align="c", scale=X105)
        if cols.get("tax"):
            page.text(TAX_R, y, cols["tax"][0], align="r")

    # =============================================================== testata
    def header(self, page, number, count):
        """La testata della pagina maestra; restituisce dove comincia il corpo."""
        d = self.data
        _ = self._
        page.image(IMG + "company_logo.png", (31.2, 30.7, 123.7, 66.4))
        page.image(IMG + "quality_marks.jpg", (459.3, 29.4, 120.6, 54.6))
        for i, (text, bold) in enumerate(COMPANY_LINES):
            page.text(302.42, 41.99 + i * PITCH[9.0], [(text, bold, 9.0)], align="c")
        if d["title"]:
            page.text(327.0, 105.04, [(d["title"], True, 16.0)])
        # Table6, colonna 1: referente e riferimento del cliente
        page.text(34.0, 145.45, [(_("Attn:"), True, 8.5)])
        if d["contact"]:
            page.text(34.0, 155.4, [(d["contact"], True, 9.0)])
        page.text(34.0, 165.55, [(_("Your reference"), True, 8.5)])
        y = 175.29
        for part in wrap(d["client_ref"], 172.7, 9.0, bold=True, scale=X105):
            page.text(34.2, y, [(part, True, 9.0)], scale=X105)
            y += PITCH[9.0]
        bottom = 215.4
        # colonna 2: l'indirizzo del cliente quando ha un'azienda madre
        if d["parent_lines"]:
            page.text(217.6, 145.39, _("Messrs"))
            y = 154.05
            for text, bold, size in d["parent_lines"]:
                for part in wrap(text, 172.7, size, bold=bold):
                    page.text(217.6, y, [(part, bold, size)])
                    y += PITCH[size]
            bottom = max(bottom, y + 2.87 - PITCH[9.0] + PITCH[9.0] + 21.8)
        # colonna 3: cliente e indirizzo di fatturazione, nel riquadro con l'ombra
        page.text(401.4, 145.49, _("Messrs"))
        y = 154.05
        for part in wrap(d["partner_name"], 170.3, 10.0, bold=True):
            page.text(401.4, y, [(part, True, 10.0)])
            y += PITCH[10.0]
        if d["street"]:
            for part in wrap(d["street"], 170.3, 9.0):
                page.text(401.4, y + 0.04, [(part, False, 9.0)])
                y += PITCH[9.0]
        y = self._city_line(page, y)
        box_bottom = y + 2.87
        # Table13.A1: filetto 0,05 pt #cccccc
        page.hline(398.5, 574.3, 142.8, "#ccc")
        page.hline(398.5, 574.3, box_bottom, "#ccc")
        page.vline(398.5, 142.8, box_bottom, "#ccc")
        page.vline(574.3, 142.8, box_bottom, "#ccc")
        page.box(574.3, 147.7, 579.4, box_bottom + 0.1, "#808080")
        page.box(403.5, box_bottom, 579.4, box_bottom + 5.1, "#808080")
        top = max(bottom, box_bottom + 21.8)
        return self._grid(page, top, number, count)

    def _city_line(self, page, y):
        """«cap - CITTA' (PR) - NAZIONE»: la nazione in grigio, a capo per parole come il resto."""
        words = []
        for text, color in self.data["city_parts"]:
            for token in re.findall(r"\S+\s*", text):
                words.append((token, color))
        line, width = [], 0.0
        lines = []
        for token, color in words:
            w = text_width(token.rstrip(), 9.0)
            if line and width + w > 170.3:
                lines.append(line)
                line, width = [], 0.0
            line.append((token, color))
            width += text_width(token, 9.0)
        if line:
            lines.append(line)
        for parts in lines:
            x = 401.4
            for token, color in parts:
                page.text(x, y, [(token, False, 9.0)], color=color)
                x += text_width(token, 9.0)
            y += PITCH[9.0]
        return y

    def _grid(self, page, top, number, count):
        """Table1 (cliente e documento), Table2 (pagamento), Table3 (referenti), intestazione colonne."""
        d = self.data
        _ = self._
        g = GRID
        dx = 2.8
        labels = [_("Cust. Code"), _("VAT Number"), _("Fiscal Code"), _("Fax"), _("Phone"), _("Currency"),
                  d["number_label"], _("Date"), _("Page")]
        wrapped = [wrap(label, g[i + 1] - g[i] - 2 * dx, 7.5) for i, label in enumerate(labels)]
        n = max(len(w) for w in wrapped)
        for i, lines in enumerate(wrapped):
            for j, part in enumerate(lines):
                page.text(g[i] + dx, top + TEXT_DY + j * ROW_LINE, part)
        r2 = top + 5.5 + n * ROW_LINE
        values = [d["customer_code"], d["vat"], d["fiscalcode"], d["fax"], d["phone"], d["currency"], d["number"], d["date"],
                  _("%(page)s Of %(pages)s", page=number, pages=count)]
        wrapped = [wrap(value, g[i + 1] - g[i] - 2 * dx, 7.5) for i, value in enumerate(values)]
        n = max(len(w) for w in wrapped)
        for i, lines in enumerate(wrapped):
            for j, part in enumerate(lines):
                page.text(g[i] + dx, r2 + TEXT_DY + j * ROW_LINE, part)
        t2 = r2 + 5.6 + n * ROW_LINE
        page.hline(g[0], g[-1], top)
        page.hline(g[0], g[-1], r2)
        page.hline(g[0], g[-1], t2)
        for x in g:
            page.vline(x, top, t2)
        # Table2
        page.text(PAY[0] + dx, t2 + TEXT_DY, _("Payment conditions"))
        page.text(PAY[1] + 2.9, t2 + TEXT_DY, _("Bank"))
        v2 = t2 + 14.2
        payment = wrap(d["payment"], PAY[1] - PAY[0] - 2 * dx, 7.5)
        for j, part in enumerate(payment):
            page.text(PAY[0] + dx, v2 + TEXT_DY + j * ROW_LINE, part)
        if d["riba"]:
            page.text(PAY[1] + 2.9, v2 + 2.68, [(":", False, 9.0)])
            if d["bank"]:
                page.text(PAY[1] + 4.9, v2 + 4.09, d["bank"])
            h = 15.9
        else:
            if d["bank"]:
                page.text(PAY[1] + 2.9, v2 + 4.99, d["bank"])
            h = 16.5
        h = max(h, 5.5 + len(payment) * ROW_LINE)
        t3 = v2 + h
        for y in (t2, v2, t3):
            page.hline(PAY[0], PAY[2], y)
        for x in PAY:
            page.vline(x, t2, t3)
        # Table3
        a = AGENT
        for x, label in zip(a, [_("Agent"), _("Our contact:"), _("Customer fax/e-mail:"), _("Internal reference")]):
            page.text(x + dx, t3 + TEXT_DY, label)
        v3 = t3 + 14.1
        page.text(a[1] + dx, v3 + TEXT_DY, f"{d['reference_person']}  Tel 0734 673043".strip())
        page.text(a[3] + dx, v3 + TEXT_DY, d["origin"])
        b3 = v3 + 25.9
        for y in (t3, v3, b3):
            page.hline(a[0], a[-1], y)
        for x in a:
            page.vline(x, t3, b3)
        # Table14: intestazione delle colonne
        ch = b3 + 11.6
        heads = [
            (_("Code"), 1.0), (_("Description"), 1.0), (_("UoM"), 1.0), (_("Quantity"), X105),
            (_("Unit Price"), X105), (_("Disc. %"), X105), (_("Net Amount"), X105), (_("VAT"), 1.0),
        ]
        for i, (label, scale) in enumerate(heads):
            page.text((COLS[i] + COLS[i + 1]) / 2, ch + TEXT_DY, [(label, True, 7.5)], align="c", scale=scale)
        page.hline(COLS[0], COLS[-1], ch)
        page.hline(COLS[0], COLS[-1], ch + 14.1)
        page.vline(COLS[0], ch, ch + 14.1)
        page.vline(COLS[-1], ch, ch + 14.1)
        return ch + 14.1 + BODY_GAP

    # =============================================================== piede
    def _footer_blocks(self):
        """Il piede dall'alto in basso, fino al testo sul D.Lgs. 81/2008 escluso."""
        d = self.data
        _ = self._
        blocks = []
        note = [part for text in (d["fiscal_note"] or "").split("\n") for part in wrap(text, FOOT[-1] - FOOT[0] - 5.6, 9.0)]
        blocks.append(("fiscal", note or [""]))
        if d["shop"] == SHOP_SERVICE:
            conditions = [
                ("conditions_title", None), ("validity", None),
                ("text", [(_("Minimum quotation: if further hours of work, travel, transfer and/or spare parts are needed, "
                              "either more or less, we will issue a detailed final statement of costs."), False, 7.5)], "#222222"),
            ]
            blocks.append(("conditions", conditions))
            service = [(_("Warranty: 3 months, except for improper use of the item, excluding consumables."), False)]
            if d["quotation"]:
                service.append((_("If this quotation is not accepted and/or the instrument is not repaired, the technical report "
                                  "for preparing the quotation will be charged as reimbursement for troubleshooting."), True))
                service.append((_("The repair will be carried out only after this quotation is accepted."), False))
            service.append((_("We remain at your disposal for any further clarification and take this opportunity to send our "
                              "best regards."), False))
            blocks.append(("service", service))
        else:
            conditions = [
                ("conditions_title", None), ("validity", None), ("delivery", None), ("minimum", None),
                ("text", [(_("If the customer chooses to group several orders in a single invoice with a taxable amount above "
                             "200,00 Euro, the administrative charges will not be applied"), False, 7.5, True)], "#000"),
            ]
            blocks.append(("conditions", conditions))
            blocks.append(("shipping", None))
        return blocks

    def _conditions_parts(self, kind):
        d = self.data
        _ = self._
        if kind == "conditions_title":
            return [(_("GENERAL SUPPLY CONDITIONS"), False, 7.5)]
        if kind == "validity":
            return [(_("Validity: %(days)s days", days=d["validity"]), False, 7.5)]
        if kind == "delivery":
            return [(_("Delivery: ready subject to prior sale and in any case within %(days)s days of the order date, "
                       "we do not guarantee the stated times for orders received in August and December.", days=d["delivery_days"]), False, 7.5)]
        return [(_("Minimum invoiceable amount: € 200+VAT For amounts below € 200€ + VAT, € 25 + VAT will be charged "
                   "as administrative costs. "), False, 7.5)]

    def _service_lines(self, service):
        lines = []
        for text, bold in service:
            for part in wrap(text, 551.0, 8.5, bold=bold):
                lines.append((part, bold))
        return lines

    def footer_top(self):
        """Dove comincia il piede: si risale dalla riga fissa del D.Lgs. 81/2008."""
        y = FOOT_ANCHOR
        for kind, payload in reversed(self._footer_blocks()):
            if kind == "fiscal":
                y -= 16.07 + (len(payload) - 1) * PITCH[9.0] + 14.1 + 17.1
            elif kind == "conditions":
                y -= TEXT_DY + len(payload) * ROW_LINE + CELL_PAD
            elif kind == "service":
                y -= 8.51 + len(self._service_lines(payload)) * PITCH[8.5] + 11.45
            elif kind == "shipping":
                y -= 0.05 + ROW_LINE + 11.46
        return y

    def footer(self, page):
        d = self.data
        _ = self._
        y = self.footer_top()
        f = FOOT
        for kind, payload in self._footer_blocks():
            if kind == "fiscal":
                for i, part in enumerate(payload):
                    page.text(f[0] + 2.8, y + 2.86 + i * PITCH[9.0], [(part, False, 9.0)])
                r2 = y + 16.07 + (len(payload) - 1) * PITCH[9.0]
                labels = [(f[0], f[1], _("Goods total")), (f[1], f[2], _("VAT amount")), (f[3], f[4], _("QUOTATION TOTAL"))]
                for x1, x2, label in labels:
                    page.text((x1 + x2) / 2, r2 + TEXT_DY, label, align="c")
                r3 = r2 + 14.1
                for x2, value in ((f[1], d["amount_untaxed"]), (f[2], d["amount_tax"]), (f[4], d["amount_total"])):
                    page.text(x2 - 2.69, r3 + 2.75, [(value, True, 10.0)], align="r")
                bottom = r3 + 17.1
                page.hline(f[0], f[-1], r2)
                page.hline(f[0], f[-1], bottom)
                for x in f:
                    page.vline(x, r2, bottom)
                y = bottom
            elif kind == "conditions":
                ty = y + TEXT_DY
                for item in payload:
                    if item[0] == "text":
                        page.text(31.2, ty, item[1], color=item[2])
                    else:
                        page.text(31.2, ty, self._conditions_parts(item[0]))
                    ty += ROW_LINE
                y = ty + CELL_PAD
            elif kind == "service":
                ty = y + 8.51
                for part, bold in self._service_lines(payload):
                    page.text(28.5, ty, [(part, bold, 8.5)])
                    ty += PITCH[8.5]
                y = ty + 11.45
            elif kind == "shipping":
                page.text(28.5, y + 0.05, [(_("Shipping costs: EUR 20,00 VAT excluded; at our expense for amounts above EUR 400,00 VAT excluded"), False, 7.5)])
                y += 0.05 + ROW_LINE + 11.46
        # parte fissa
        text = _("SC Forniture Ospedaliere applies all the measures required by Legislative Decree no. 81/2008 and subsequent "
                 "amendments to all the employees of the company, therefore the customer, to safeguard the health and safety of "
                 "our operators, must take all the precautions required by law.")
        ly = FOOT_ANCHOR
        for part in wrap(text, 551.0, 8.5):
            page.text(28.5, ly, [(part, False, 8.5)])
            ly += 9.8
        page.text(31.2, 756.42, [(_("Date, stamp and signature of the customer for acceptance"), False, 6.5)])
        page.text(440.3, 756.48, [("SC Forniture Ospedaliere", False, 10.5)])
        page.text(399.7, 781.42, [(_("SIGNATURE") + " ________________________________________________", False, 6.5)])
        page.hline(28.4, 212.6, 753.7)
        page.hline(28.4, 212.6, 799.8)
        page.vline(28.4, 753.7, 799.8)
        page.vline(212.6, 753.7, 799.8)

    def body_limit(self):
        return self.footer_top() - FOOTER_SPACING

    # =============================================================== corpo
    def _flow(self):
        d = self.data
        _ = self._
        flow = []
        repair = d["repair"]
        if repair and (repair["machine"] or repair["location"] or repair["description"]):
            flow.append(("head", [(_("WORK ON:"), False, 8.2)]))
            flow.append(("head", [(repair["machine"], False, 8.2)]))
            flow.append(("head", [(_("AT:") + " " + repair["location"], False, 8.2)]))
            for part in wrap(_("FOR:") + " " + repair["description"], BODY_W, 8.2, scale=X82):
                flow.append(("head", [(part, False, 8.2)]))
        for group in d["groups"]:
            flow.append(("group", group["label"]))
            for line in group["lines"]:
                flow.append(("row", self._row(line)))
            flow.append(("total", group))
        if repair and d["shop"] == SHOP_SERVICE:
            if repair["note"]:
                # «NOTE:», poi un paragrafo per riga del testo, anche vuota (il 6.1 stampava le righe vuote)
                flow.append(("head", [(_("NOTE") + ": ", False, 8.2)]))
                for text in repair["note"].split("\n"):
                    for part in wrap(text, BODY_W, 8.2, scale=X82):
                        flow.append(("head", [(part, False, 8.2)]))
            for name, date in repair["reports"]:
                flow.append(("rt", "RT " + f"{name} " + _("of") + f" {date}"))
        return flow

    def pages(self):
        """Impagina e restituisce le pagine con i loro elementi."""
        flow = self._flow()
        body_top = self.header(Page(), 1, 1)
        limit = self.body_limit()
        placed = [[]]
        y = body_top

        def new_page():
            placed.append([])
            return body_top

        for kind, payload in flow:
            if kind in ("head", "group", "rt"):
                if y + HEAD_LINE > limit:
                    y = new_page()
                placed[-1].append((kind, y, payload))
                y += HEAD_LINE
            elif kind == "blank":
                y += payload
            elif kind == "row":
                n = self._row_height(payload)
                y += CELL_PAD
                for i in range(n):
                    if y + ROW_LINE + CELL_PAD > limit:
                        y = new_page() + CELL_PAD
                    placed[-1].append(("rowline", y, payload, i))
                    y += ROW_LINE
                y += CELL_PAD
            elif kind == "total":
                if y + TOTAL_ROW_H > limit:
                    y = new_page()
                placed[-1].append(("total", y, payload))
                y += TOTAL_ROW_H
        count = len(placed)
        result = []
        for number, entries in enumerate(placed, start=1):
            page = Page()
            self.header(page, number, count)
            self.footer(page)
            for entry in entries:
                kind, y = entry[0], entry[1]
                if kind == "head":
                    page.text(BODY_X, y, entry[2])
                elif kind == "rt":
                    page.text(BODY_X, y, entry[2], scale=X105)
                elif kind == "group":
                    if entry[2]:
                        page.text(BODY_X, y, [(entry[2], True, 8.2)], color="#333333")
                elif kind == "rowline":
                    self._draw_row_line(page, entry[2], entry[3], y - 0.06)
                elif kind == "total":
                    self._draw_total(page, y, entry[2])
            result.append({"items": page.items})
        return result

    def _draw_total(self, page, y, group):
        _ = self._
        page.box(COLS[0], y, COLS[-1], y + TOTAL_ROW_H, "#b2b2b2")
        page.box(COLS[0] + 0.25, y + 0.25, 425.1 - 0.25, y + TOTAL_ROW_H - 0.25, "#fff")
        page.box(425.1 + 0.25, y + 0.25, COLS[-1] - 0.25, y + TOTAL_ROW_H - 0.25, "#fff")
        parts = [(_("TOTAL") + " ", True, 8.2)]
        if group["label"]:
            parts.append((group["label"], True, 8.2))
        parts.append((":", False, 8.2))
        page.text(229.7, y + 2.82, parts)
        page.text(578.32, y + 2.82, [(italian_number(group["total"]), True, 8.2), (" €", False, 8.2)], align="r")


class ReportSaleOrderFo(models.AbstractModel):
    _name = "report.fornitureospedaliere_report.report_sale_order_fo"
    _description = "Quotation / order print laid out like the OpenERP 6.1 ODT template"

    @api.model
    def _get_report_values(self, docids, data=None):
        docs = self.env["sale.order"].browse(docids)
        layouts = {}
        for order in docs:
            lang = order.partner_id.lang or self.env.lang or "it_IT"
            layouts[order.id] = SaleOrderLayout(order.with_context(lang=lang)).pages()
        return {
            "doc_ids": docids,
            "doc_model": "sale.order",
            "docs": docs,
            "data": data,
            "layouts": layouts,
        }
