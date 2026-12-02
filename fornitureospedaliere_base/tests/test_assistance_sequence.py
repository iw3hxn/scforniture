from datetime import date

from odoo import Command, fields
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestAssistanceSequence(TransactionCase):
    """6.1 rule: a new order of the Assistenza shop is numbered «26/0185/A», the others keep the sales sequence.

    The 6.1 shop is an OCA sale order type in 19: the type gives the team and the number.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.today = fields.Date.context_today(cls.env["res.users"])
        cls.sequence = cls.env.ref("fornitureospedaliere_base.seq_sale_order_assistance")
        cls._set_next(cls.sequence, cls.today, 185)
        cls.assistance_team = cls.env["crm.team"].create({"name": "Assistance Test"})
        cls.sales_team = cls.env["crm.team"].create({"name": "Sales Test"})
        cls.sales_sequence = cls.env.ref("sale.seq_sale_order")
        cls.assistance_type = cls.env["sale.order.type"].create(
            {"name": "Assistance Test", "team_id": cls.assistance_team.id, "sequence_id": cls.sequence.id}
        )
        cls.sales_type = cls.env["sale.order.type"].create(
            {"name": "Sales Test", "team_id": cls.sales_team.id, "sequence_id": cls.sales_sequence.id}
        )
        cls.env.company.repair_sale_type_id = cls.assistance_type
        cls.salesman = cls.env["res.users"].create({
            "name": "Salesman Test",
            "login": "fo_salesman_test",
            "email": "fo_salesman_test@example.com",
            "company_id": cls.env.company.id,
            "company_ids": [Command.set(cls.env.company.ids)],
            "group_ids": [Command.set([cls.env.ref("sales_team.group_sale_salesman").id, cls.env.ref("stock.group_stock_user").id])],
        })
        cls.partner = cls.env["res.partner"].create({"name": "Hospital Test", "is_company": True})
        cls.yy = f"{cls.today.year % 100:02d}"

    @classmethod
    def _set_next(cls, sequence, day, number):
        Range = cls.env["ir.sequence.date_range"]
        current = Range.search([("sequence_id", "=", sequence.id), ("date_from", "<=", day), ("date_to", ">=", day)], limit=1)
        if current:
            current.number_next_actual = number
        else:
            Range.create({
                "sequence_id": sequence.id, "date_from": date(day.year, 1, 1), "date_to": date(day.year, 12, 31), "number_next_actual": number,
            })

    def test_sequence_format(self):
        self.assertEqual((self.sequence.prefix, self.sequence.suffix, self.sequence.padding), ("%(range_y)s/", "/A", 4))
        self.assertTrue(self.sequence.use_date_range)

    def test_assistance_order_by_salesman(self):
        order = self.env["sale.order"].with_user(self.salesman).create({"partner_id": self.partner.id, "type_id": self.assistance_type.id})
        self.assertEqual(order.name, f"{self.yy}/0185/A")
        self.assertEqual(order.team_id, self.assistance_team)
        # the form always sends type_id; OCA sale_order_type numbers on the type given in the values
        second = self.env["sale.order"].with_user(self.salesman).create({"partner_id": self.partner.id, "type_id": self.assistance_type.id})
        self.assertEqual(second.name, f"{self.yy}/0186/A")

    def test_type_changed_on_quotation(self):
        # the user picks the type after the partner, as in the form: the draft takes the «/A» number
        order = self.env["sale.order"].with_user(self.salesman).create({"partner_id": self.partner.id, "type_id": self.sales_type.id})
        self.assertFalse(order.name.endswith("/A"), order.name)
        order.with_user(self.salesman).type_id = self.assistance_type
        self.assertEqual(order.name, f"{self.yy}/0185/A")
        self.assertEqual(order.team_id, self.assistance_team)

    def test_normal_order_keeps_sales_sequence(self):
        order = self.env["sale.order"].with_user(self.salesman).create({"partner_id": self.partner.id, "type_id": self.sales_type.id})
        self.assertFalse(order.name.endswith("/A"), order.name)
        self.assertEqual(order.team_id, self.sales_team)
        self.assertEqual(self.sequence.date_range_ids.filtered(lambda r: r.date_from.year == self.today.year).number_next_actual, 185)

    def test_order_from_repair_by_salesman(self):
        repair = self.env["repair.order"].with_user(self.salesman).create({"partner_id": self.partner.id})
        repair.with_user(self.salesman).action_create_sale_order()
        order = repair.sale_order_id
        self.assertEqual(order.type_id, self.assistance_type)
        self.assertEqual(order.team_id, self.assistance_team)
        # as in 6.1: the repair's number, and the «/A» counter does not move
        self.assertEqual(order.name, repair.name)
        self.assertEqual(self.sequence.date_range_ids.filtered(lambda r: r.date_from.year == self.today.year).number_next_actual, 185)

    def test_yearly_reset(self):
        next_year = date(self.today.year + 1, 1, 15)
        order = self.env["sale.order"].with_user(self.salesman).create(
            {"partner_id": self.partner.id, "type_id": self.assistance_type.id, "date_order": fields.Datetime.to_datetime(next_year)}
        )
        self.assertEqual(order.name, f"{(self.today.year + 1) % 100:02d}/0001/A")

    def test_given_name_is_kept(self):
        order = self.env["sale.order"].create({"partner_id": self.partner.id, "type_id": self.assistance_type.id, "name": "TEST/GIVEN/0001"})  # a name not used by the migrated orders
        self.assertEqual(order.name, "TEST/GIVEN/0001")

    def test_assistance_order_in_italian(self):
        # the web client sends the default name of sale, translated («Nuovo» for the 6.1 users, all it_IT)
        if not self.env["res.lang"]._lang_get("it_IT"):
            self.skipTest("it_IT not active")
        self.salesman.lang = "it_IT"
        Order = self.env["sale.order"].with_user(self.salesman).with_context(lang="it_IT")
        new_name = Order.default_get(["name"])["name"]
        self.assertEqual(new_name, "Nuovo")
        order = Order.create({"partner_id": self.partner.id, "type_id": self.assistance_type.id, "name": new_name})
        self.assertEqual(order.name, f"{self.yy}/0185/A")
