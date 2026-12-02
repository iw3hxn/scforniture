from odoo import fields, models


class ResCompany(models.Model):
    _inherit = "res.company"

    # 6.1 res_company.repair_shop_id: the shop of the orders made from a repair (Assistenza)
    repair_team_id = fields.Many2one(
        "crm.team",
        string="Repair Sales Team",
        help="Sales team given to the sales orders created from a repair order; its quotation sequence numbers them.",
    )
