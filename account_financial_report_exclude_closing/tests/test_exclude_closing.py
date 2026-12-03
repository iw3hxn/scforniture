from odoo import Command
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestExcludeClosing(TransactionCase):
    """A closed year read as an accounting user who is not an administrator: with the option the reports show the
    balances of the year, without it they read zero, as the closing entries bring every account to zero."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True))
        company = cls.env.company
        cls.user = cls.env["res.users"].create({
            "name": "Closing Report Accountant", "login": "afr_exclude_closing_user", "email": "afr@example.com",
            "company_id": company.id, "company_ids": [Command.set(company.ids)],
            "group_ids": [Command.set([cls.env.ref("account.group_account_user").id])],
        })
        cls.partner = cls.env["res.partner"].create({"name": "Closing Report Customer"})

        def account(code, account_type, reconcile=False):
            return cls.env["account.account"].create({
                "code": code, "name": f"Closing test {code}", "account_type": account_type, "reconcile": reconcile,
                "company_ids": [Command.set(company.ids)],
            })

        cls.receivable = account("XC1001", "asset_receivable", reconcile=True)
        cls.bank = account("XC1002", "asset_current")
        cls.journal = cls.env["account.journal"].create({"name": "Closing test", "code": "XCT", "type": "general"})
        cls.closing = cls.env["account.fiscalyear.closing"].create({
            "name": "2090", "year": 2090, "date_start": "2090-01-01", "date_end": "2090-12-31", "date_opening": "2091-01-01",
        })

        def entry(date, receivable, fyc=False):
            move = cls.env["account.move"].create({
                "date": date, "journal_id": cls.journal.id, "fyc_id": fyc and cls.closing.id,
                "closing_type": "closing" if fyc else "none",
                "line_ids": [
                    Command.create({"account_id": cls.receivable.id, "partner_id": cls.partner.id, "balance": receivable}),
                    Command.create({"account_id": cls.bank.id, "balance": -receivable}),
                ],
            })
            move.action_post()
            return move

        entry("2090-06-30", 100.0)
        entry("2090-12-31", -100.0, fyc=True)  # the closing entry: the receivable goes to zero

    def _wizard(self, model, **values):
        return self.env[model].with_user(self.user).create(dict(values, company_id=self.env.company.id))

    def _trial_balance(self, exclude):
        wizard = self._wizard(
            "trial.balance.report.wizard", date_from="2090-01-01", date_to="2090-12-31",
            account_ids=[Command.set((self.receivable | self.bank).ids)], exclude_closing_moves=exclude,
        )
        data = wizard._prepare_report_data()
        values = self.env["report.account_financial_report.trial_balance"].with_user(self.user)._get_report_values(wizard.ids, data)
        return {line["code"]: line["ending_balance"] for line in values["trial_balance"]}

    def test_default_is_on(self):
        self.assertTrue(self._wizard("trial.balance.report.wizard", date_from="2090-01-01", date_to="2090-12-31").exclude_closing_moves)
        self.assertTrue(self._wizard("open.items.report.wizard", date_at="2090-12-31").exclude_closing_moves)

    def test_trial_balance(self):
        self.assertEqual(self._trial_balance(True), {"XC1001": 100.0, "XC1002": -100.0})
        self.assertEqual(self._trial_balance(False).get("XC1001", 0.0), 0.0)

    def test_open_items(self):
        def residual(exclude):
            wizard = self._wizard("open.items.report.wizard", date_at="2090-12-31", account_ids=[Command.set(self.receivable.ids)],
                                  exclude_closing_moves=exclude)
            data = wizard._prepare_report_data()
            values = self.env["report.account_financial_report.open_items"].with_user(self.user)._get_report_values(wizard.ids, data)
            return round(values["total_amount"].get(self.receivable.id, {}).get("residual", 0.0), 2)

        self.assertEqual(residual(True), 100.0)
        self.assertEqual(residual(False), 0.0)

    def test_closing_line_still_readable(self):
        """The filter hides the closing lines from searches, not from reading: a report that reaches one through a
        reconciliation must not get an access error."""
        closing_line = self.env["account.move.line"].search([("move_id.fyc_id", "=", self.closing.id)], limit=1)
        lines = self.env["account.move.line"].with_user(self.user).with_context(afr_exclude_closing_moves=True)
        self.assertFalse(lines.search([("id", "=", closing_line.id)]))
        self.assertEqual(lines.browse(closing_line.id).read(["balance"])[0]["balance"], closing_line.balance)
