from odoo import fields, models


class ResCompany(models.Model):
    _inherit = "res.company"

    # 6.1 res_company.repair_shop_id: the shop of the orders made from a repair (Assistenza); the 6.1 shop is an
    # OCA sale order type in 19
    repair_sale_type_id = fields.Many2one(
        "sale.order.type",
        string="Repair Order Type",
        check_company=True,
        help="Type given to the sales orders created from a repair order. The order keeps the number of the repair.",
    )
