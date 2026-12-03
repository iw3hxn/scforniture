from odoo import Command
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestFiscalyearClosing(TransactionCase):
    """A year closed from 19 by an accounting manager who is not an administrator: the closing entry and its
    reopening are reconciled per account and partner, so nothing stays open and each customer has its own match."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True))
        company = cls.env.company
        cls.manager = cls.env["res.users"].create({
            "name": "Closing Manager", "login": "fo_closing_manager", "email": "fo_closing@example.com",
            "company_id": company.id, "company_ids": [Command.set(company.ids)],
            "group_ids": [Command.set([cls.env.ref("account.group_account_manager").id])],
        })
        cls.customers = cls.env["res.partner"].create([{"name": "Closing Customer A"}, {"name": "Closing Customer B"}])

        def account(code, account_type, reconcile=False):
            return cls.env["account.account"].create({
                "code": code, "name": f"Closing test {code}", "account_type": account_type, "reconcile": reconcile,
                "company_ids": [Command.set(company.ids)],
            })

        cls.receivable = account("XF1001", "asset_receivable", reconcile=True)
        cls.bank = account("XF1002", "asset_current")
        cls.journal = cls.env["account.journal"].create({"name": "Closing test", "code": "XFC", "type": "general"})
        for customer, amount in zip(cls.customers, (100.0, 50.0), strict=True):
            move = cls.env["account.move"].create({
                "date": "2090-06-30", "journal_id": cls.journal.id,
                "line_ids": [
                    Command.create({"account_id": cls.receivable.id, "partner_id": customer.id, "balance": amount}),
                    Command.create({"account_id": cls.bank.id, "balance": -amount}),
                ],
            })
            move.action_post()

    def _closing(self):
        config = {"journal_id": self.journal.id, "enabled": True, "closing_type_default": "balance"}
        return self.env["account.fiscalyear.closing"].with_user(self.manager).create({
            "name": "2090", "year": 2090, "date_start": "2090-01-01", "date_end": "2090-12-31", "date_opening": "2091-01-01",
            "move_config_ids": [
                Command.create(dict(config, sequence=1, code="CHIU", name="Closing", move_type="closing", date="2090-12-31",
                                    mapping_ids=[Command.create({"name": "All", "src_accounts": "XF1%"})],
                                    closing_type_ids=[Command.create({"account_type": "asset_receivable", "closing_type": "unreconciled"})])),
                Command.create(dict(config, sequence=2, code="OPEJ", name="Opening", move_type="opening", date="2091-01-01",
                                    inverse="CHIU")),
            ],
        })

    def test_post_reconciles_per_partner(self):
        closing = self._closing()
        self.assertIs(closing.button_calculate(), True)
        closing.button_post()
        self.assertEqual(closing.state, "posted")
        lines = closing.move_ids.line_ids.filtered(lambda line: line.account_id == self.receivable)
        self.assertEqual(len(lines), 4, "one closing and one reopening line per customer")
        self.assertTrue(all(lines.mapped("reconciled")), "closing and reopening must not stay as open items")
        for full in lines.full_reconcile_id:
            self.assertEqual(len(full.reconciled_line_ids.partner_id), 1, "each customer has its own match")
        self.assertEqual(len(lines.full_reconcile_id), 2)

    def test_reconcile_is_idempotent(self):
        closing = self._closing()
        closing.button_calculate()
        closing.button_post()
        self.assertEqual(closing.with_user(self.manager)._reconcile_closing_opening(), [])
        lines = closing.move_ids.line_ids.filtered(lambda line: line.account_id == self.receivable)
        self.assertTrue(all(lines.mapped("reconciled")))
        self.assertEqual(len(lines.full_reconcile_id), 2)
