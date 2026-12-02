# Price history of OpenERP 6.1 (product_price_history): every change of the sale price or of the cost of a product,
# with the previous and the new value, the date and the user. Misurato sul dump 6.1 del 01/12/2026: 499.119 righe su
# 8.374 prodotti, dal 29/04/2015 al 01/12/2026, 7 utenti. Le righe 6.1 entrano con l'ETL (fo_etl/price_history.py);
# le modifiche fatte in 19 continuano a scrivere la storia, come faceva il 6.1.

from odoo import SUPERUSER_ID, api, fields, models

TRACKED_TEMPLATE_FIELDS = ("list_price", "standard_price")


class ProductPriceHistory(models.Model):
    _name = "product.price.history"
    _description = "Product Price History"
    _order = "date desc, id desc"
    _rec_name = "product_tmpl_id"

    product_tmpl_id = fields.Many2one(
        "product.template",
        string="Product",
        required=True,
        readonly=True,
        index=True,
        ondelete="cascade",
    )
    date = fields.Datetime(required=True, readonly=True, index=True)
    user_id = fields.Many2one("res.users", string="User", readonly=True, ondelete="set null")
    supplier_id = fields.Many2one("res.partner", string="Supplier", readonly=True, ondelete="set null")
    currency_id = fields.Many2one(related="product_tmpl_id.currency_id")
    list_price = fields.Monetary(string="Previous Sales Price", readonly=True)
    new_list_price = fields.Monetary(string="New Sales Price", readonly=True)
    standard_price = fields.Float(string="Previous Cost", digits="Product Price", readonly=True)
    new_standard_price = fields.Float(string="New Cost", digits="Product Price", readonly=True)
    legacy_id = fields.Integer(
        string="OpenERP 6.1 ID",
        readonly=True,
        index="btree_not_null",
        help="Row of the OpenERP 6.1 price history this line comes from.",
    )

    @api.model
    def _record_changes(self, templates, vals):
        """Write one history line per template whose sale price or cost changes with ``vals``.

        Called before the write, while the template still holds the previous values.
        """
        if self.env.uid == SUPERUSER_ID:
            # why: the migration and the system jobs run as the superuser; the history is of the changes of people
            return
        lines = []
        for template in templates:
            old_list, old_cost = template.list_price, template.standard_price
            new_list = vals.get("list_price", old_list)
            new_cost = vals.get("standard_price", old_cost)
            if template.currency_id.compare_amounts(old_list, new_list) == 0 and old_cost == new_cost:
                continue
            lines.append({
                "product_tmpl_id": template.id,
                "date": fields.Datetime.now(),
                "user_id": self.env.uid,
                "list_price": old_list,
                "new_list_price": new_list,
                "standard_price": old_cost,
                "new_standard_price": new_cost,
            })
        if lines:
            # why: the history is read only for everybody; whoever may change a price writes its history line
            self.sudo().create(lines)


class ProductTemplate(models.Model):
    _inherit = "product.template"

    price_history_ids = fields.One2many("product.price.history", "product_tmpl_id", string="Price History")
    price_history_count = fields.Integer(compute="_compute_price_history_count", compute_sudo=True)

    def _compute_price_history_count(self):
        counts = dict(
            self.env["product.price.history"]._read_group(
                [("product_tmpl_id", "in", self.ids)], ["product_tmpl_id"], ["__count"]
            )
        )
        for template in self:
            template.price_history_count = counts.get(template, 0)

    def write(self, vals):
        if not any(name in vals for name in TRACKED_TEMPLATE_FIELDS) or self.env.context.get("fo_price_history_done"):
            return super().write(vals)
        self.env["product.price.history"]._record_changes(self, vals)
        # why: the cost written on the template goes on to the variants; their write must not log it twice
        return super(ProductTemplate, self.with_context(fo_price_history_done=True)).write(vals)

    def action_open_price_history(self):
        self.ensure_one()
        action = self.env["ir.actions.act_window"]._for_xml_id("fornitureospedaliere_base.action_product_price_history")
        action["domain"] = [("product_tmpl_id", "=", self.id)]
        action["context"] = {"create": False}
        return action


class ProductProduct(models.Model):
    _inherit = "product.product"

    def write(self, vals):
        # the cost is per variant in 19 (stock valuation writes it here): the history stays on the template, as in 6.1
        if "standard_price" in vals and not self.env.context.get("fo_price_history_done") and self.env.uid != SUPERUSER_ID:
            lines = [
                {
                    "product_tmpl_id": product.product_tmpl_id.id,
                    "date": fields.Datetime.now(),
                    "user_id": self.env.uid,
                    "list_price": product.lst_price,
                    "new_list_price": product.lst_price,
                    "standard_price": product.standard_price,
                    "new_standard_price": vals["standard_price"],
                }
                for product in self
                if product.standard_price != vals["standard_price"]
            ]
            if lines:
                # why: the history is read only for everybody; whoever may change a cost writes its history line
                self.env["product.price.history"].sudo().create(lines)
        return super().write(vals)
