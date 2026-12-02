"""Step «flows»: order approvals, purchase requests from the sale order and product routes (6.1 → 19).

Measured on the 6.1 dump of 01/12/2026.

D1 — sale_order_confirm → OCA sale_tier_validation
- 6.1 had three internal reviews (technical, manager, supervisor) switched on per company, and the customer
  validation («Confirm by Customer»). The company switches are off and no order went through the internal reviews
  (0 tech, 0 manager, 0 supervisor); the customer validation was required on every confirmed order of Vendite
  (6.785 of 6.928) and Me.Pa. (239 of 239), 2026: 632 of 632; Assistenza confirms directly (172 of 16.901).
- 19: three tier definitions on sale.order. «Customer order validation» is active on the order types Vendite and
  Me.Pa.; «Technical validation» and «Manager validation» are created inactive, as the 6.1 switches. Reviewers are
  the groups of fornitureospedaliere_base, filled from the 6.1 groups sale.verify_* plus the sales administrators.
- The orders waiting for the customer in 6.1 (wait_customer_validation, in 19 state «sent») of Vendite and Me.Pa.
  get their review request opened, requested by their salesperson.

D2 / A9 — sale_direct_buy and product routes
- 6.1 products «buy, make to order» (19.944 goods): routes Buy + Replenish on Order and the OCA flag «Purchase
  Request». The warehouse MTO rule becomes «take from stock, if unavailable trigger another rule»: 6.1 bought only
  the quantity missing in stock. The confirmation of the order then creates a purchase request with the supplier of
  the line (fornitureospedaliere_base, stock_rule.py).
- 6.1 products «produce» with a bill of materials in 19 (kits): route Manufacture. 6.1 made no production order
  ever (mrp_production empty): the kits are exploded on delivery and their components follow their own route.
  Goods «produce» without bill of materials and services get no route: reported.
- Users: purchase users become Purchase Request Managers (they process every request), sales users Purchase
  Request Users (they see the requests of their orders).
- The 17.530 6.1 purchase requisitions are not migrated: all draft, none ever turned into a purchase order; of the
  2.628 of 2025-26, 2.294 belong to orders already closed. Counted in the report only.

Idempotent: tier definitions carry the fo61 xmlids sale_order_confirm_tier_<kind>; routes and memberships are sets.
"""

import logging

from .common import QUIET, XMLID_MODULE

_logger = logging.getLogger("fo_etl")

TIERS = [
    # kind, name (data of the client, in Italian), sequence, 6.1 groups (sale.<xmlid>), active
    ("technical", "Validazione tecnica", 10, ["verify_technical"], False),
    ("manager", "Validazione del responsabile", 20, ["verify_manager"], False),
    ("customer", "Validazione ordine cliente", 30, ["verify_supervisor_validation", "verify_manager"], True),
]
GROUPS = {
    "technical": "fornitureospedaliere_base.group_sale_technical_validation",
    "manager": "fornitureospedaliere_base.group_sale_manager_validation",
    # Carlo, 02/12/2026: as in 6.1, every salesman records the customer's acceptance (632 orders in 2026)
    "customer": "sales_team.group_sale_salesman",
}
# 6.1 shops whose orders need the customer validation (sale_shop id → 19 order type sale_shop_type_<id>)
CUSTOMER_VALIDATION_SHOPS = (1, 2)


class FlowStep:
    def __init__(self, etl):
        self.etl = etl
        self.env = etl.env(context=dict(etl.env.context, **QUIET))
        self.report = []

    def run(self):
        self.tier_definitions()
        self.open_reviews()
        self.routes()
        self.purchase_request_users()
        self.requisitions_report()
        for line in self.report:
            _logger.info("flows: %s", line)

    # ------------------------------------------------------------------ D1
    def _users_of_61_groups(self, names):
        rows = self.etl.rows(
            """SELECT DISTINCT r.uid FROM res_groups_users_rel r
               JOIN ir_model_data d ON d.model = 'res.groups' AND d.res_id = r.gid AND d.module = 'sale' AND d.name = ANY(%s)
               JOIN res_users u ON u.id = r.uid AND u.active""",
            (names,),
        )
        users = self.etl.id_map("res_users")
        return self.env["res.users"].browse([users[r["uid"]] for r in rows if r["uid"] in users]).filtered("active")

    def tier_definitions(self):
        model = self.env["ir.model"]._get("sale.order")
        types = [self.etl.new_id("sale_shop_type", shop) for shop in CUSTOMER_VALIDATION_SHOPS]
        types = [t for t in types if t]
        domains = {
            # 6.1 rule tech_validation_if_no_product: a line without product needs the technical check
            "technical": "[('order_line', 'any', [('product_id', '=', False), ('display_type', '=', False)])]",
            # 6.1 need_manager_validation: every order (the discount and margin thresholds were never set)
            "manager": "[]",
            "customer": repr([("type_id", "in", types)]),
        }
        sale_managers = self.env.ref("sales_team.group_sale_manager").user_ids.filtered(lambda u: u.active and not u.share and u.id != 1)
        for kind, name, sequence, groups61, active in TIERS:
            group = self.env.ref(GROUPS[kind])
            members = self._users_of_61_groups(groups61)
            if kind != "customer":  # the salesman group is the reviewer: its members are the salesmen already
                group.user_ids = [(4, user.id) for user in members]
            xmlid = f"{XMLID_MODULE}.sale_order_confirm_tier_{kind}"
            definition = self.env.ref(xmlid, raise_if_not_found=False)
            vals = {
                "name": name,
                "model_id": model.id,
                "review_type": "group",
                "reviewer_group_id": group.id,
                "definition_type": "domain",
                "definition_domain": domains[kind],
                "sequence": sequence,
                "approve_sequence": True,
                "notify_on_create": True,
                "notify_on_accepted": True,
                "notify_on_rejected": True,
            }
            if definition:
                definition.write(vals)
            else:
                definition = self.env["tier.definition"].create(dict(vals, active=active))
                self.env["ir.model.data"].create({
                    "module": XMLID_MODULE, "name": f"sale_order_confirm_tier_{kind}", "model": "tier.definition",
                    "res_id": definition.id, "noupdate": True,
                })
            self.report.append(f"tier «{name}» {'attiva' if definition.active else 'spenta'}, revisori {', '.join(group.user_ids.mapped('login')) or '-'}")

    def open_reviews(self):
        orders = self.env["sale.order"].search([
            ("legacy_state", "=", "wait_customer_validation"), ("state", "in", ("draft", "sent")), ("review_ids", "=", False),
        ])
        definitions = self.env["tier.definition"].search([("model", "=", "sale.order")])
        # why: the migrated requests must not mail the reviewers once per order; the definitions notify again afterwards
        notify = {d: d.notify_on_create for d in definitions}
        definitions.write({"notify_on_create": False})
        admin = self.env.ref("base.user_admin")
        opened = skipped = 0
        for order in orders:
            requester = order.user_id if order.user_id.active and not order.user_id.share else admin
            reviews = order.with_user(requester).sudo(False).request_validation()
            if reviews:
                opened += 1
            else:
                skipped += 1
        for definition, value in notify.items():
            definition.notify_on_create = value
        self.report.append(f"ordini in attesa del cliente 6.1: {len(orders)}, richiesta di approvazione aperta {opened}, senza approvazione (Assistenza) {skipped}")

    # ------------------------------------------------------------------ A9 / D2
    def routes(self):
        warehouse = self.env["stock.warehouse"].search([("company_id", "=", self.env.company.id)], limit=1)
        mto = self.env.ref("stock.route_warehouse0_mto")
        if not mto.active:
            mto.action_unarchive()
        mto_rule = warehouse.mto_pull_id
        if not mto_rule.active:
            mto_rule.action_unarchive()
        # 6.1 sale_direct_buy bought only what was missing in stock (qty ordered - qty available)
        mto_rule.procure_method = "mts_else_mto"
        buy = warehouse.buy_pull_id.route_id
        manufacture = warehouse.manufacture_pull_id.route_id
        products = self.etl.rows(
            """SELECT p.id, t.type, t.supply_method, t.procure_method, p.default_code
               FROM product_product p JOIN product_template t ON t.id = p.product_tmpl_id ORDER BY p.id"""
        )
        variants = self.etl.id_map("product_variant")
        Product = self.env["product.product"].with_context(active_test=False)
        bom_templates = set(self.env["mrp.bom"].with_context(active_test=False).search([]).mapped("product_tmpl_id").ids)
        buy_mto, produce, counts = set(), set(), {}
        for p in products:
            new = variants.get(p["id"])
            key = (p["supply_method"], p["procure_method"], "service" if p["type"] == "service" else "goods")
            counts[key] = counts.get(key, 0) + 1
            if not new:
                self.etl.issue("product_missing", "product_product", p["id"], p["default_code"] or "", "prodotto non migrato: rotta non assegnata")
                continue
            if p["type"] == "service":
                continue
            template = Product.browse(new).product_tmpl_id.id
            if p["supply_method"] == "buy":
                buy_mto.add((template, p["procure_method"] == "make_to_order"))
            elif template in bom_templates:
                produce.add(template)
            else:
                self.etl.issue("produce_without_bom", "product_product", p["id"], p["default_code"] or "",
                               "6.1 «produrre» senza distinta base in 19: nessuna rotta (Produzione fallirebbe alla conferma)")
        pairs = [(t, buy.id) for t, _mto in buy_mto] + [(t, mto.id) for t, is_mto in buy_mto if is_mto]
        pairs += [(t, manufacture.id) for t in produce]
        self.env.flush_all()
        self.env.cr.execute(
            """INSERT INTO stock_route_product (product_id, route_id)
               SELECT * FROM unnest(%s::int[], %s::int[]) ON CONFLICT DO NOTHING""",
            ([p[0] for p in pairs], [p[1] for p in pairs]),
        )
        self.env["product.template"].invalidate_model(["route_ids"])
        templates = self.env["product.template"].with_context(active_test=False).browse(sorted({t for t, is_mto in buy_mto if is_mto}))
        templates.with_company(self.env.company).write({"purchase_request": True})
        self.report.append(
            f"rotte: Acquista {len(buy_mto)} (+ su ordine {len(templates)}, richiesta d'acquisto), Produzione {len(produce)}; "
            f"6.1 per metodo {dict(sorted(counts.items()))}; regola MTO del magazzino: prima da stock"
        )

    def purchase_request_users(self):
        pr_manager = self.env.ref("purchase_request.group_purchase_request_manager")
        pr_user = self.env.ref("purchase_request.group_purchase_request_user")
        buyers = self.env.ref("purchase.group_purchase_user").user_ids.filtered(lambda u: u.active and not u.share)
        sellers = self.env.ref("sales_team.group_sale_salesman").user_ids.filtered(lambda u: u.active and not u.share)
        pr_manager.user_ids = [(4, u.id) for u in buyers]
        pr_user.user_ids = [(4, u.id) for u in sellers - buyers]
        self.report.append(f"richieste d'acquisto: responsabili {len(buyers)} (utenti Acquisti), utenti {len(sellers - buyers)} (venditori)")

    def requisitions_report(self):
        rows = self.etl.rows(
            """SELECT count(*) AS total,
                      count(*) FILTER (WHERE r.date_start >= '2025-01-01') AS recent,
                      count(*) FILTER (WHERE r.date_start >= '2025-01-01' AND so.state IN ('done', 'cancel')) AS recent_closed,
                      count(*) FILTER (WHERE EXISTS (SELECT 1 FROM purchase_order po WHERE po.requisition_id = r.id)) AS with_po
               FROM purchase_requisition r LEFT JOIN sale_order so ON so.name = r.origin"""
        )[0]
        self.report.append(
            f"richieste d'acquisto 6.1 non migrate: {rows['total']}, di cui 2025-26 {rows['recent']} "
            f"({rows['recent_closed']} con ordine già chiuso), trasformate in ordine fornitore {rows['with_po']}"
        )
