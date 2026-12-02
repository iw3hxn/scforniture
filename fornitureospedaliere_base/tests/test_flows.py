from odoo import Command
from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestFlows(TransactionCase):
    """6.1 flows in 19, acted by the users who do them: customer validation of the order (sale_order_confirm →
    sale_tier_validation), purchase request with the supplier of the line at confirmation (sale_direct_buy →
    purchase_request), price history (product_price_history)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True))
        company = cls.env.company

        def user(login, groups):
            return cls.env["res.users"].create({
                "name": login, "login": login, "email": f"{login}@example.com",
                "company_id": company.id, "company_ids": [Command.set(company.ids)],
                "group_ids": [Command.set([cls.env.ref(g).id for g in groups])],
            })

        cls.salesman = user("fo_flow_salesman", ["sales_team.group_sale_salesman", "stock.group_stock_user",
                                                 "purchase_request.group_purchase_request_user"])
        cls.reviewer = user("fo_flow_reviewer", ["fornitureospedaliere_base.group_sale_customer_validation"])
        cls.buyer = user("fo_flow_buyer", ["purchase.group_purchase_user", "stock.group_stock_user",
                                           "purchase_request.group_purchase_request_manager"])
        cls.manager = user("fo_flow_manager", ["sales_team.group_sale_manager", "product.group_product_manager"])
        cls.customer = cls.env["res.partner"].create({"name": "Hospital Flow Test", "is_company": True})
        cls.main_supplier = cls.env["res.partner"].create({"name": "Main Supplier Flow Test", "is_company": True})
        cls.line_supplier = cls.env["res.partner"].create({"name": "Line Supplier Flow Test", "is_company": True})
        warehouse = cls.env["stock.warehouse"].search([("company_id", "=", company.id)], limit=1)
        mto = cls.env.ref("stock.route_warehouse0_mto")
        mto.active = True
        warehouse.mto_pull_id.write({"active": True, "procure_method": "mts_else_mto"})
        cls.product = cls.env["product.product"].create({
            "name": "Hospital Bed Flow Test",
            "is_storable": True,
            "list_price": 100.0,
            "standard_price": 60.0,
            "route_ids": [Command.set([warehouse.buy_pull_id.route_id.id, mto.id])],
            "seller_ids": [Command.create({"partner_id": cls.main_supplier.id, "price": 60.0})],
        })
        cls.product.product_tmpl_id.purchase_request = True
        cls.team = cls.env["crm.team"].create({"name": "Flow Test Team"})
        cls.order_type = cls.env["sale.order.type"].create({"name": "Flow Test Type", "team_id": cls.team.id})
        cls.env["tier.definition"].search([("model", "=", "sale.order")]).active = False
        cls.env["tier.definition"].create({
            "name": "Customer order validation",
            "model_id": cls.env["ir.model"]._get("sale.order").id,
            "review_type": "group",
            "reviewer_group_id": cls.env.ref("fornitureospedaliere_base.group_sale_customer_validation").id,
            "definition_domain": repr([("type_id", "=", cls.order_type.id)]),
        })

    def _order(self):
        return self.env["sale.order"].with_user(self.salesman).create({
            "partner_id": self.customer.id,
            "type_id": self.order_type.id,
            "user_id": self.salesman.id,
            "order_line": [Command.create({
                "product_id": self.product.id, "product_uom_qty": 3, "preferred_supplier_id": self.line_supplier.id,
            })],
        })

    def test_customer_validation_then_purchase_request(self):
        order = self._order()
        with self.assertRaises(ValidationError):
            order.action_confirm()
        # why: the refused confirmation opened reviews that the savepoint rolled back; forget them
        self.env.invalidate_all()
        order.request_validation()
        self.assertEqual(order.review_ids.status, "pending")
        order.with_user(self.reviewer).validate_tier()
        self.assertEqual(order.validation_status, "validated")
        # why: need_validation is computed without dependencies; in the browser every click is a new request
        self.env.invalidate_all()
        order.action_confirm()
        self.assertEqual(order.state, "sale")

        request = self.env["purchase.request"].search([("origin", "=", order.name)])
        self.assertEqual(len(request), 1, "one purchase request per confirmed order")
        self.assertEqual(request.state, "approved", "the confirmed order is the approval of its needs")
        self.assertEqual(request.requested_by, self.salesman)
        self.assertEqual(request.line_ids.supplier_id, self.line_supplier, "the supplier chosen on the order line")
        self.assertEqual(request.line_ids.product_qty, 3)
        self.assertEqual(order.with_user(self.salesman).purchase_request_count, 1)

        wizard = (
            self.env["purchase.request.line.make.purchase.order"]
            .with_user(self.buyer)
            .with_context(active_model="purchase.request.line", active_ids=request.line_ids.ids)
            .create({})
        )
        self.assertEqual(wizard.supplier_id, self.line_supplier)
        wizard.make_purchase_order()
        purchase = request.line_ids.purchase_lines.order_id
        self.assertEqual(purchase.partner_id, self.line_supplier)
        self.assertEqual(purchase.order_line.product_qty, 3)

    def test_price_history(self):
        template = self.product.product_tmpl_id
        template.with_user(self.manager).write({"list_price": 120.0})
        history = self.env["product.price.history"].with_user(self.manager).search([("product_tmpl_id", "=", template.id)])
        self.assertEqual(len(history), 1)
        self.assertEqual((history.list_price, history.new_list_price), (100.0, 120.0))
        self.assertEqual(history.user_id, self.manager)
        self.assertEqual(template.with_user(self.manager).price_history_count, 1)
        self.product.with_user(self.buyer).sudo().write({"standard_price": 65.0})
        self.assertEqual(self.env["product.price.history"].search_count([("product_tmpl_id", "=", template.id)]), 2)
        # as in 6.1 (no group on the model): a salesman reads the history, the smart button counts it
        self.assertEqual(self.env["product.price.history"].with_user(self.salesman).search_count([("product_tmpl_id", "=", template.id)]), 2)
        template.invalidate_recordset(["price_history_count"])
        self.assertEqual(template.with_user(self.salesman).price_history_count, 2)
