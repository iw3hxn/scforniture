from odoo import api, models


class SaleOrderLine(models.Model):
    _inherit = "sale.order.line"

    @api.depends("delivery_note_line_ids.invoice_status")
    def _compute_invoice_status(self):
        super()._compute_invoice_status()
        # why: the orders closed («done») in OpenERP 6.1 are never proposed again (sale_order.py), but a «Vendite»
        # order was closed as soon as it was shipped and invoiced from its DDT: the DDT still «to invoice» in 6.1
        # (picking «2binvoiced») must be invoiceable from «Create invoice» on the DDT
        for line in self.filtered(
            lambda sol: sol.invoice_status != "to invoice"
            and sol.order_id.legacy_state == "done"
            and sol.qty_to_invoice
            and "to invoice" in sol.delivery_note_line_ids.mapped("invoice_status")
        ):
            line.invoice_status = "to invoice"
