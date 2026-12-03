from odoo import api, models

from ..models.account_move_line import EXCLUDE_CLOSING_KEY


def _report_env(report, data):
    """The report itself, with the closing entries filtered out when the wizard asks for it."""
    if data and data.get("exclude_closing_moves"):
        return report.with_context(**{EXCLUDE_CLOSING_KEY: True})
    return report


class TrialBalanceReport(models.AbstractModel):
    _inherit = "report.account_financial_report.trial_balance"

    @api.model
    def _get_report_values(self, docids, data):
        return super(TrialBalanceReport, _report_env(self, data))._get_report_values(docids, data)


class GeneralLedgerReport(models.AbstractModel):
    _inherit = "report.account_financial_report.general_ledger"

    @api.model
    def _get_report_values(self, docids, data):
        return super(GeneralLedgerReport, _report_env(self, data))._get_report_values(docids, data)


class OpenItemsReport(models.AbstractModel):
    _inherit = "report.account_financial_report.open_items"

    @api.model
    def _get_report_values(self, docids, data):
        return super(OpenItemsReport, _report_env(self, data))._get_report_values(docids, data)


class AgedPartnerBalanceReport(models.AbstractModel):
    _inherit = "report.account_financial_report.aged_partner_balance"

    @api.model
    def _get_report_values(self, docids, data):
        return super(AgedPartnerBalanceReport, _report_env(self, data))._get_report_values(docids, data)
