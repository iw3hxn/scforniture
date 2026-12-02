from odoo.tests import tagged
from odoo.tests.common import TransactionCase


@tagged("post_install", "-at_install")
class TestRevisionName(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.salesman = cls.env["res.users"].create({
            "name": "Revision Salesman", "login": "fo_revision_salesman", "email": "fo_revision_salesman@example.com",
            "group_ids": [(6, 0, [cls.env.ref("sales_team.group_sale_salesman").id])],
        })
        cls.partner = cls.env["res.partner"].create({"name": "Hospital Revision Test"})

    def test_revision_names_as_in_61(self):
        order = self.env["sale.order"].with_user(self.salesman).create({"partner_id": self.partner.id, "name": "TEST/REV/0001"})
        order.action_cancel()
        order.create_revision()
        current = order.with_context(active_test=False).current_revision_id
        self.assertEqual(current.name, "TEST/REV/0001 V.2")
        self.assertEqual(current.revision_number, 2)
        current.action_cancel()
        current.create_revision()
        latest = current.with_context(active_test=False).current_revision_id
        self.assertEqual(latest.name, "TEST/REV/0001 V.3")
