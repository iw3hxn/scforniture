# Fields and behaviour carried over from OpenERP 6.1 (purchase_order); filled by the migration of that area.
# Misurati sul dump 6.1 del 01/12/2026: vettore su 1.762 ordini, resa su 3.326, validatore su 6.156,
# negozio (canale Vendite / Me.Pa. / Assistenza) su 13.648.

from odoo import fields, models


class PurchaseOrder(models.Model):
    _inherit = "purchase.order"

    carrier_partner_id = fields.Many2one(
        "res.partner",
        string="Carrier",
        help="Carrier that delivers the goods of this order.",
    )
    transport_condition_id = fields.Many2one(
        "stock.picking.transport.condition",
        string="Carriage Condition",
    )
    team_id = fields.Many2one(
        "crm.team",
        string="Sales Channel",
        help="Business line the purchase is made for (sales, public tenders, service).",
    )
    approver_id = fields.Many2one(
        "res.users",
        string="Approved By",
        readonly=True,
        copy=False,
    )


class PurchaseOrderLine(models.Model):
    _inherit = "purchase.order.line"

    # Sconto digitato in 6.1 (19.446 righe, es. «40+20»): la stampa dell'ordine lo riporta com'era.
    multiple_discount = fields.Char(
        string="Multiple Discount",
        help="Discount as typed on the line, e.g. 40+20; the line discount is its result.",
    )
