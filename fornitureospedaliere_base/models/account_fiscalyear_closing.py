import logging
from collections import defaultdict

from odoo import models

_logger = logging.getLogger(__name__)


class AccountFiscalyearClosing(models.Model):
    _inherit = "account.fiscalyear.closing"

    def button_post(self):
        res = super().button_post()
        for closing in self:
            closing._reconcile_closing_opening()
        return res

    def _reconcile_closing_opening(self):
        """Reconcile the closing entry with its reopening, per account and partner, on reconcilable accounts.

        The closing and the reopening net to zero and must not stay as open items. Odoo reconciles a posted reversal
        with its origin per account only (account.move._reconcile_reversed_moves): one matching number for all the
        customers of the account, which a single «unreconcile» on one customer would undo for all of them. The
        matchings confined to the two entries are redone per partner, as in the closings imported from 6.1.

        :return: list of (account, partner, balance) left open because closing and reopening do not net to zero
        """
        self.ensure_one()
        Line = self.env["account.move.line"]
        configs = self.move_config_ids
        moves = configs.filtered(lambda c: c.move_type == "closing").move_id | configs.filtered(lambda c: c.move_type == "opening").move_id
        if len(moves) < 2 or any(move.state != "posted" for move in moves):
            return []
        lines = moves.line_ids.filtered(lambda line: line.account_id.reconcile)

        def counterparts(line):
            return line.matched_debit_ids.debit_move_id | line.matched_credit_ids.credit_move_id

        own = lines.filtered(lambda line: (line.matched_debit_ids or line.matched_credit_ids) and not counterparts(line) - lines)
        if own:
            own.remove_move_reconcile()
        groups = defaultdict(Line.browse)
        for line in lines.filtered(lambda line: not line.reconciled):
            groups[(line.account_id, line.partner_id)] |= line
        plan, unbalanced = [], []
        for (account, partner), group in groups.items():
            if len(group.move_id) < 2:
                continue
            balance = round(sum(group.mapped("balance")), 2)
            if abs(balance) >= 0.01:
                unbalanced.append((account, partner, balance))
                continue
            plan.append(group)
        if plan:
            # why: one plan for the whole entry; reconcile() per pair re-syncs the 300-line entries every time
            Line._reconcile_plan(plan)
        for account, partner, balance in unbalanced:
            _logger.warning("Closing %s: %s %s left open, closing and reopening differ by %+.2f",
                            self.name, account.code, partner.name or "-", balance)
        return unbalanced
