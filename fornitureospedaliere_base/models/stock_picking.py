# Fields and behaviour carried over from OpenERP 6.1 (stock_picking); filled by the migration of that area.
# Misurati sul dump 6.1 del 01/12/2026: CIG su 12.366 picking, CUP su 12.356, causale (stock_journal) su 32.927.
# I dati del DDT (numero, porto, aspetto dei beni, vettore, colli, pesi) vanno sul DDT di l10n_it_delivery_note.

from odoo import fields, models


class StockPicking(models.Model):
    _inherit = "stock.picking"

    cig = fields.Char(
        string="CIG",
        copy=False,
        help="Tender identification code (Codice Identificativo Gara) of the public customer.",
    )
    cup = fields.Char(
        string="CUP",
        copy=False,
        help="Public project code (Codice Unico di Progetto) of the public customer.",
    )
    operation_reason_id = fields.Many2one(
        "stock.picking.transport.reason",
        string="Operation Reason",
        help="Why the goods move: sale, repair, loan for evaluation, return...",
    )
    # address_id del 6.1: l'indirizzo del cliente stampato sul DDT sotto il suo nome (20.658 DDT); non e' una regola
    # deducibile (indirizzo di fatturazione dell'ordine nel 53%, di ordine nell'80% dei casi), quindi si porta.
    customer_address_id = fields.Many2one(
        "res.partner",
        string="Customer Address",
        copy=False,
        help="Address of the customer printed under its name on the delivery note. Empty: the address of the customer.",
    )


class StockMove(models.Model):
    _inherit = "stock.move"

    # Nota del movimento 6.1 (2.639 movimenti, es. «ODL 2026/02510»): il DDT la stampa dopo il nome del prodotto.
    note = fields.Text(
        string="Line Note",
        help="Printed after the product name on the delivery note.",
    )
