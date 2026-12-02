"""DDT, verbale di collaudo e cartellini verdi come li stampava OpenERP 6.1.

Nel 6.1 erano modelli Aeroo (profile_sc/stock_picking/templates/*.odt)
impaginati da LibreOffice, con il parser repair_center/ddt.py. Qui il parser
e' rifatto sui dati della 19, una funzione per ogni funzione del parser che
le stampe usano; l'impaginazione la fa il template QWeb
(delivery_note_report.xml).

Dati che la 19 non ha e che il parser leggeva:
- `stock.move.balance` (colonna S/P): flag scritto dal wizard di consegna
  parziale del 6.1, non ricavabile dai movimenti. Qui vive in
  `stock.move.delivery_balance`: lo scrive la convalida della 19 (S se il
  movimento esce intero o senza ordine residuo), i movimenti migrati lo
  aspettano dall'ETL;
- `sale.order.line.with_bom` (titolo del kit sopra i componenti): dedotto,
  il titolo esce quando il prodotto del movimento non e' quello della riga
  d'ordine;
- `stock.move.note` (nota accanto al nome del prodotto): portata dallo step complete (2.628 movimenti).
"""

import base64
import json
import re

from odoo import fields, models
from odoo.tools import float_compare, html2plaintext, is_html_empty


def italian_number(number, precision=2, no_zero=False):
    """Il formato `italian_number` del parser 6.1: 1.234,50."""
    if not number and no_zero:
        return ""
    if not number:
        return "0,00"
    sign = "-" if number < 0 else ""
    text = f"{abs(number):,.{precision}f}"
    before, _sep, after = text.partition(".")
    before = before.replace(",", ".")
    if precision == 0 or (no_zero and int(number) == float(number)):
        return sign + before
    return sign + before + "," + after


# LibreOffice non va a capo dopo un trattino seguito da una cifra ("AED-2150"),
# QtWebKit si': le parole cosi' si stampano in un blocco che non si spezza.
_NO_BREAK = re.compile(r"\S*-\d\S*")


def keep_together(text):
    """`text` a pezzi: (testo, True) per le parole da non spezzare."""
    parts = []
    last = 0
    for match in _NO_BREAK.finditer(text or ""):
        if match.start() > last:
            parts.append((text[last : match.start()], False))
        parts.append((match.group(), True))
        last = match.end()
    if last < len(text or ""):
        parts.append((text[last:], False))
    return parts


def _date(value):
    return value.strftime("%d/%m/%Y") if value else ""


def _upper(value):
    return (value or "").upper()


class StockMove(models.Model):
    _inherit = "stock.move"

    delivery_balance = fields.Boolean(
        string="Balance (S/P)",
        copy=False,
        help="Printed as S (balance) on the delivery note when the move was delivered in full or its remainder was "
        "dropped, as P (partial) when a backorder keeps the rest. Set when the transfer is validated.",
    )

    def _action_done(self, cancel_backorder=False):
        # Il 6.1 segnava `balance` nel wizard di consegna: la riga esce intera,
        # oppure chi consegna chiude il residuo. Si misura prima della convalida,
        # che spezza il movimento parziale e ne porta il resto in un ordine residuo.
        complete = self.browse(
            move.id
            for move in self
            if cancel_backorder or float_compare(move.quantity, move.product_uom_qty, precision_rounding=move.product_uom.rounding) >= 0
        )
        done = super()._action_done(cancel_backorder=cancel_backorder)
        (done & complete).write({"delivery_balance": True})
        return done


class StockPicking(models.Model):
    _inherit = "stock.picking"

    def _fo_print_moves(self):
        """Le righe del picking nell'ordine in cui il 6.1 le stampava: per riga
        d'ordine (quelle senza in fondo), poi per prodotto, poi per movimento.
        Misurato sui PDF del 6.1 (DDT 0265/2026, 0739/2026, 0470/2025); gli id
        della 19 seguono l'ordine del 6.1 perche' l'ETL crea i record in
        quell'ordine."""
        return self.move_ids.sorted(lambda m: (not m.sale_line_id, m.sale_line_id.id, m.product_id.id, m.id))

    def _fo_sale_order(self, origin):
        if not origin:
            return self.env["sale.order"]
        orders = self.env["sale.order"].search([("name", "=", origin)])
        return orders if len(orders) == 1 else self.env["sale.order"]

    def _fo_reference(self, origin):
        """`get_reference`: "<rif. cliente> del <data ordine>"."""
        order = self._fo_sale_order(origin)
        if order and order.client_order_ref:
            # 6.1: date_confirm, se no date_order
            return self.env._("%(ref)s of %(date)s", ref=order.client_order_ref, date=_date(order.confirmation_date or order.date_order))
        return ""

    def _fo_description(self, origin):
        """`get_description`: il raccordo con l'ordine sopra le righe."""
        order = self._fo_sale_order(origin)
        if not order:
            return ""
        text = self.env._("Our order confirmation %(name)s of %(date)s", name=order.name, date=_date(order.confirmation_date or order.date_order))
        if order.client_order_ref:
            text += self.env._(", your order %(ref)s", ref=order.client_order_ref)
        return text

    def _fo_full_delivery(self):
        """`get_full_delivery`: "Saldo Ordine" se e' l'unica (o la prima)
        consegna non annullata con la stessa origine."""
        self.ensure_one()
        pickings = self.search([("origin", "=", self.origin), ("state", "!=", "cancel")], order="id")
        if len(pickings) <= 1 or pickings[0] == self:
            return "Saldo Ordine"
        return "Evasione Parziale"

    def _fo_lot_names(self, move):
        return ", ".join(move.move_line_ids.lot_id.mapped("name"))

    def _fo_move_qty(self, move):
        return move.quantity if move.state == "done" or move.quantity else move.product_uom_qty

    def _fo_print_groups(self, with_lots=True):
        """Le righe raggruppate come i tre cicli del modello: per origine
        (raccordo con l'ordine), poi per riga d'ordine (titolo del kit), poi i
        movimenti. Il 6.1 ripeteva tutte le righe sotto ogni origine; qui ogni
        origine ha le sue."""
        self.ensure_one()
        groups = []
        by_origin = {}
        for move in self._fo_print_moves():
            origin = move.origin or ""
            if origin not in by_origin:
                description = self._fo_description(origin)
                group = {"heading": description and f"{description} - " or "", "suffix": "", "lines": [], "by_line": {}}
                if description:
                    group["suffix"] = self._fo_full_delivery()
                by_origin[origin] = group
                groups.append(group)
            group = by_origin[origin]
            sale_line = move.sale_line_id
            key = sale_line.id or ("move", move.id)
            if key not in group["by_line"]:
                kit = sale_line and sale_line.product_id != move.product_id
                line = {"kit_heading": kit and (sale_line.name or "") or "", "rows": []}
                group["by_line"][key] = line
                group["lines"].append(line)
            group["by_line"][key]["rows"].append(
                {
                    "code": move.product_id.default_code or "",
                    # 6.1: il nome del prodotto e, di seguito, la nota del movimento
                    "name": keep_together(" ".join(filter(None, [move.product_id.name or "", move.note or ""]))),
                    "lot": self._fo_lot_names(move) if with_lots else "",
                    "uom": move.product_uom.name or "",
                    "qty": italian_number(self._fo_move_qty(move)),
                    "balance": "S" if move.delivery_balance else "P",
                }
            )
        return groups

    def _fo_print_customer(self):
        """Il cliente del 6.1 (`o.partner_id`): quello del DDT, altrimenti
        l'ente a cui appartiene l'indirizzo di consegna."""
        partner = self.partner_id
        if self.delivery_note_id.partner_id:
            return self.delivery_note_id.partner_id
        if partner.parent_id and partner.type != "contact":
            return partner.parent_id
        return partner

    def _fo_acceptance_data(self):
        """Verbale di collaudo: cliente, luogo di installazione, riferimenti e
        materiale fornito con matricola."""
        self.ensure_one()
        customer = self._fo_print_customer()
        ship = self.delivery_note_id.partner_shipping_id or self.partner_id
        ship_company = ship.parent_id or ship
        moves = self._fo_print_moves()
        origins = list(dict.fromkeys(m.origin or "" for m in moves))
        groups = []
        for origin in origins:
            groups.append(
                {
                    "heading": self._fo_description(origin),
                    "rows": [
                        {
                            "description": keep_together(
                                f"N. {italian_number(self._fo_move_qty(move), no_zero=True) or '0'} {move.product_id.name or ''}"
                            ),
                            "code": move.product_id.default_code or "",
                            "lot": self._fo_lot_names(move),
                        }
                        for move in moves
                        if (move.origin or "") == origin
                    ],
                }
            )
        street = (ship.street or "") + (f" {ship.street2}" if ship.street2 else "")
        return {
            "customer_lines": [
                customer.name or "",
                _upper(customer.street),
                f"{customer.zip or ''}  {_upper(customer.city)}  " + (f"({customer.state_id.code})" if customer.state_id else "") + f" {_upper(customer.country_id.name)}",
            ],
            "site_name": ship_company.name or "",
            "site_lines": [
                ship.name if ship.parent_id else "",
                street,
                f"{ship.zip or ''}  {ship.city or ''} ({ship.state_id.code or ''}) {ship.country_id.name or ''}",
            ],
            "references": [f"ORDINE {self._fo_reference(origin)}" for origin in origins] or ["ORDINE "],
            "number": self.delivery_note_id.name or "",
            "date": _date(self.delivery_note_id.date),
            "groups": groups,
        }

    def _fo_tag_data(self):
        """Cartellino ed etichetta verde (merce in arrivo): una scheda per riga,
        con fornitore, ordine d'acquisto e DDT del fornitore. Firma chi stampa,
        con la data di stampa, come i campi data dell'ODT."""
        self.ensure_one()
        supplier = self.partner_id.commercial_partner_id
        order = self.purchase_id
        # la data di chi stampa: senza fuso sull'utente vale Roma, non UTC (dopo mezzanotte e' gia' il giorno dopo)
        today = fields.Date.context_today(self.with_context(tz=self.env.context.get("tz") or self.env.user.tz or "Europe/Rome"))
        reason = self.operation_reason_id.name or self.delivery_note_id.transport_reason_id.name or ""
        rows = []
        for move in self._fo_print_moves():
            lot = self._fo_lot_names(move)
            qr_value = json.dumps(
                {
                    "prodotto": move.product_id.name or "",
                    "matricola": lot,
                    "id_riga": move.id,
                    "fornitore": _upper(supplier.name),
                }
            )
            rows.append(
                {
                    "move": move,
                    "code": move.product_id.default_code or "",
                    "name": move.product_id.name or "",
                    "lot": lot,
                    "uom_qty": f" {_upper(move.product_uom.name)} {italian_number(self._fo_move_qty(move))}",
                    "labels": int(self._fo_move_qty(move)),
                    "qr_value": qr_value,
                }
            )
        return {
            "reason": reason,
            "reason_label": reason or dict(self._fields["picking_type_code"]._description_selection(self.env)).get(self.picking_type_code, ""),
            "supplier": _upper(supplier.name) or "SC Forniture",
            "supplier_short": _upper(supplier.name)[0:11] or "SC Forniture",
            "user": self.env.user.name or "",
            "today": today.strftime("%d/%m/%y"),
            "order": order.name or self.origin or "",
            "order_date": _date(order.date_order if order else self.scheduled_date),
            "ddt": self.dn_supplier_number or self.delivery_note_id.name or "",
            "ddt_date": _date(self.dn_supplier_date or self.delivery_note_id.date),
            "rows": rows,
        }

    def _fo_note_lines(self):
        if is_html_empty(self.note):
            return []
        return html2plaintext(self.note).splitlines()


class StockDeliveryNote(models.Model):
    _inherit = "stock.delivery.note"

    def _fo_print_data(self, with_lots=True):
        """Tutto quello che la testata, le righe e il piede del DDT stampano."""
        self.ensure_one()
        partner = self.partner_id
        ship = self.partner_shipping_id or partner
        pickings = self.picking_ids.sorted("id")
        references = []
        groups = []
        notes = []
        for picking in pickings:
            for origin in dict.fromkeys(m.origin or "" for m in picking._fo_print_moves()):
                reference = picking._fo_reference(origin)
                if reference not in references:
                    references.append(reference)
            groups += picking._fo_print_groups(with_lots=with_lots)
            notes += picking._fo_note_lines()
        if not is_html_empty(self.note):
            notes = html2plaintext(self.note).splitlines()
        parent = partner.parent_id
        parent_lines = []
        if parent:
            invoice = parent.browse(parent.address_get(["invoice"])["invoice"])
            parent_lines = [
                _upper(parent.name),
                _upper(invoice.street),
                " ".join(
                    x
                    for x in (invoice.zip or "", _upper(invoice.city), f"({invoice.state_id.code})" if invoice.state_id else "", invoice.country_id.name or "")
                ),
            ]
        # 6.1: nome del cliente e `o.address_id`, l'indirizzo scelto sul DDT (portato in customer_address_id)
        address = pickings[:1].customer_address_id or partner
        partner_lines = [
            partner.name or "",
            _upper(address.street),
            f"{address.zip or ''}  {_upper(address.city)}  " + (f"({address.state_id.code})" if address.state_id else "") + f" {address.country_id.name or ''}",
        ]
        ship_company = ship.parent_id or ship
        destination = [
            "",
            ship_company.name or "",
            ship.name if ship.parent_id else "",
            " ".join(x for x in (ship.street or "", ship.street2 or "") if x) if ship.street2 else (ship.street or ""),
            f"{ship.zip or ''}  {ship.city or ''} ({ship.state_id.code or ''}) {ship.country_id.name or ''}",
        ]
        transport = self.transport_datetime
        if transport:
            transport = fields.Datetime.context_timestamp(self, transport)
        return {
            "with_lots": with_lots,
            "references": references,
            "parent_lines": parent_lines,
            "partner_lines": partner_lines,
            "customer_code": partner.customer_code or partner.supplier_code or "",
            "vat": partner.vat or parent.vat or "",
            "fiscal_code": partner.l10n_it_codice_fiscale or partner.vat or parent.l10n_it_codice_fiscale or parent.vat or "",
            "phone": ship.phone or "",
            "number": self.name or "",
            "date": _date(self.date),
            "groups": groups,
            "notes": notes,
            "packages": self.packages or "",
            "weight": italian_number(self.gross_weight, no_zero=True) if self.gross_weight else "",
            "reason": self.transport_reason_id.name or "",
            "appearance": self.goods_appearance_id.name or "",
            "transport_date": _date(transport.date() if transport else self.date),
            "transport_time": transport.strftime("%H:%M") if transport else "",
            "transport_method": self.transport_method_id.name or "",
            "carrier": self.carrier_id.name or "",
            "transport_condition": self.transport_condition_id.name or "",
            "destination": destination,
        }


class ReportDeliveryNote(models.AbstractModel):
    _name = "report.fornitureospedaliere_report.report_fo_delivery_note"
    _description = "Delivery note print (OpenERP 6.1 layout)"

    _with_lots = True

    def _get_report_values(self, docids, data=None):
        docs = self.env["stock.delivery.note"].browse(docids)
        return {
            "doc_ids": docids,
            "doc_model": "stock.delivery.note",
            "docs": docs,
            "prints": {doc.id: doc._fo_print_data(with_lots=self._with_lots) for doc in docs},
        }


class ReportAcceptanceTest(models.AbstractModel):
    _name = "report.fornitureospedaliere_report.report_fo_acceptance_test"
    _description = "Acceptance test report print (OpenERP 6.1 layout)"

    def _get_report_values(self, docids, data=None):
        docs = self.env["stock.picking"].browse(docids)
        return {
            "doc_ids": docids,
            "doc_model": "stock.picking",
            "docs": docs,
            "prints": {doc.id: doc._fo_acceptance_data() for doc in docs},
        }


class ReportGreenTag(models.AbstractModel):
    _name = "report.fornitureospedaliere_report.report_fo_green_tag"
    _description = "Green tag print (OpenERP 6.1 layout)"

    def _get_report_values(self, docids, data=None):
        docs = self.env["stock.picking"].browse(docids)
        return {
            "doc_ids": docids,
            "doc_model": "stock.picking",
            "docs": docs,
            "prints": {doc.id: doc._fo_tag_data() for doc in docs},
        }


class ReportGreenLabel(models.AbstractModel):
    _name = "report.fornitureospedaliere_report.report_fo_green_label"
    _description = "Green label print (OpenERP 6.1 layout)"
    _inherit = "report.fornitureospedaliere_report.report_fo_green_tag"

    def _get_report_values(self, docids, data=None):
        values = super()._get_report_values(docids, data=data)
        report = self.env["ir.actions.report"]
        for print_data in values["prints"].values():
            for row in print_data["rows"]:
                # Il QR del 6.1: pyqrcode, correzione H, bordo di 4 moduli.
                png = report.barcode("QR", row["qr_value"], width=600, height=600, barLevel="H", barBorder=4)
                row["qr_src"] = "data:image/png;base64," + base64.b64encode(png).decode()
        return values


class ReportDeliveryNoteNoSerial(models.AbstractModel):
    _name = "report.fornitureospedaliere_report.report_fo_dn_noserial"
    _description = "Delivery note print without serial numbers (OpenERP 6.1 layout)"
    _inherit = "report.fornitureospedaliere_report.report_fo_delivery_note"

    _with_lots = False
