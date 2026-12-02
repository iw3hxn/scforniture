# Purchase requests from the sale order (OpenERP 6.1 sale_direct_buy): at confirmation, a product «buy, make to order»
# was bought from the supplier chosen on the order line, for the quantity missing in stock. In 19 the products carry
# the routes Buy + Replenish on Order (the warehouse rule takes from stock what is there and orders the rest) and the
# OCA flag «Purchase Request»: the confirmation creates a purchase request (OCA purchase_request) with the supplier
# of the line. Misurato sul dump 6.1 del 01/12/2026: fornitore scelto su 43.832 righe d'ordine.

from odoo import api, fields, models


class StockRule(models.Model):
    _inherit = "stock.rule"

    @api.model
    def _prepare_purchase_request_line(self, request_id, procurement):
        vals = super()._prepare_purchase_request_line(request_id, procurement)
        sale_line = self._fo_sale_line(procurement.product_id, procurement.values)
        if sale_line:
            vals["sale_line_id"] = sale_line.id
        return vals

    @api.model
    def _make_pr_get_domain(self, values):
        # one request per sale order, as the 6.1 requisition was per order: never mixed with a request typed by hand
        domain = super()._make_pr_get_domain(values)
        orders = self._fo_sale_orders(values)
        if domain and len(orders) == 1:
            domain += (("origin", "=", orders.name),)
        return domain

    @api.model
    def _prepare_purchase_request(self, origin, values):
        vals = super()._prepare_purchase_request(origin, values)
        orders = self._fo_sale_orders(values)
        if len(orders) == 1:
            vals["origin"] = orders.name
        return vals

    @api.model
    def _fo_sale_orders(self, values):
        """Sale orders a procurement comes from.

        why: with «take from stock, if unavailable trigger another rule» the delivery move is not chained to the
        purchase (no move_dest_ids); the stock reference of the order is what the procurement still carries.
        """
        orders = self.env["sale.order"]
        if values.get("sale_line_id"):
            orders = self.env["sale.order.line"].browse(values["sale_line_id"]).order_id
        if not orders and values.get("move_dest_ids"):
            orders = values["move_dest_ids"].sale_line_id.order_id
        if not orders and values.get("reference_ids"):
            orders = values["reference_ids"].sale_ids
        return orders

    @api.model
    def _fo_sale_line(self, product, values):
        if values.get("sale_line_id"):
            return self.env["sale.order.line"].browse(values["sale_line_id"])
        if values.get("move_dest_ids") and values["move_dest_ids"].sale_line_id:
            return values["move_dest_ids"].sale_line_id[:1]
        return self._fo_sale_orders(values).order_line.filtered(lambda line: line.product_id == product)[:1]


class PurchaseRequestLine(models.Model):
    _inherit = "purchase.request.line"

    sale_line_id = fields.Many2one(
        "sale.order.line",
        string="Sale Order Line",
        readonly=True,
        index="btree_not_null",
        copy=False,
        help="Line of the confirmed sale order that needs this purchase.",
    )
    sale_partner_id = fields.Many2one(related="sale_line_id.order_id.partner_id", string="Customer")

    @api.depends("sale_line_id.preferred_supplier_id")
    def _compute_supplier_id(self):
        super()._compute_supplier_id()
        for line in self:
            supplier = line.sale_line_id.preferred_supplier_id
            if supplier:
                line.supplier_id = supplier.commercial_partner_id
