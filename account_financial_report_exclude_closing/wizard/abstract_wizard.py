from odoo import fields, models


class AbstractWizard(models.AbstractModel):
    _inherit = "account_financial_report_abstract_wizard"

    exclude_closing_moves = fields.Boolean(
        string="Exclude closing entries",
        default=True,
        help="Leave out the entries of the fiscal year closings (closing, profit and loss, reopening), "
        "so that a closed year still shows its balances.",
    )

    def _prepare_report_data(self):
        res = super()._prepare_report_data()
        res["exclude_closing_moves"] = self.exclude_closing_moves
        return res
