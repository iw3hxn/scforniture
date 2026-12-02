"""Shared helpers for the OpenERP 6.1 → Odoo 19 ETL of SC Forniture Ospedaliere.

Source: a local copy of the 6.1 database, read with plain SQL.
Target: the Odoo 19 database, written through the ORM.

Every migrated record gets an ir.model.data row in module ``fo61`` named ``<61 table>_<61 id>``:
re-running a step skips what is already there, and any 19 record can be traced back to its 6.1 row.
"""

import logging

import psycopg2
import psycopg2.extras

_logger = logging.getLogger("fo_etl")

XMLID_MODULE = "fo61"


class Etl:
    def __init__(self, env, source_db, options=None):
        self.env = env
        self.options = options or {}
        self.src = psycopg2.connect(dbname=source_db)
        self.src.set_session(readonly=True)
        self._maps = {}
        self._uom_category = None
        self._product_uom = {}
        self.issues = []

    # ---------------------------------------------------------------- source
    def rows(self, sql, params=None):
        with self.src.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(sql, params or ())
            return cur.fetchall()

    # ------------------------------------------------------------ id mapping
    def id_map(self, table):
        """Return {6.1 id: 19 id} for a 6.1 table, cached."""
        if table not in self._maps:
            prefix = f"{table}_"
            self.env.cr.execute(
                "SELECT name, res_id FROM ir_model_data WHERE module = %s AND name LIKE %s",
                (XMLID_MODULE, prefix.replace("_", r"\_") + "%"),
            )
            mapping = {}
            for name, res_id in self.env.cr.fetchall():
                old = name[len(prefix):]
                if old.isdigit():
                    mapping[int(old)] = res_id
            self._maps[table] = mapping
        return self._maps[table]

    def new_id(self, table, old_id):
        if not old_id:
            return False
        return self.id_map(table).get(old_id, False)

    def line_uom(self, old_uom, old_product, new_product):
        """19 UoM of a 6.1 order line.

        why: 6.1 never converted between categories (PCE on a product in ML: the quantity is in the product unit);
        19 converts every unit through its reference, so a cross-category 6.1 line takes the product unit, as
        pickings._fix_cross_category does for the moves.
        """
        if self._uom_category is None:
            self._uom_category = {r["id"]: r["category_id"] for r in self.rows("SELECT id, category_id FROM product_uom")}
            self._product_uom = {r["id"]: r["uom_id"] for r in self.rows(
                "SELECT p.id, t.uom_id FROM product_product p JOIN product_template t ON t.id = p.product_tmpl_id")}
        product_uom = self._product_uom.get(old_product)
        if old_uom and product_uom and self._uom_category.get(old_uom) != self._uom_category.get(product_uom):
            return self.env["product.product"].browse(new_product).uom_id.id
        return self.new_id("product_uom", old_uom) or self.env["product.product"].browse(new_product).uom_id.id

    def bind(self, table, model, pairs):
        """Record (6.1 id, 19 record id) pairs as fo61 xmlids."""
        if not pairs:
            return
        self.env["ir.model.data"].create([
            {
                "module": XMLID_MODULE,
                "name": f"{table}_{old_id}",
                "model": model,
                "res_id": new_id,
                "noupdate": True,
            }
            for old_id, new_id in pairs
        ])
        self.id_map(table).update(dict(pairs))

    def create_batch(self, table, model, items, context=None, one_by_one=False):
        """items: list of (6.1 id, vals). Creates only the ones not migrated yet.

        one_by_one: invoices created in one multi-create can miss their receivable/payable line in 19
        (seen on FA-2015-0256 inside a batch of 200, never alone): create them one at a time.
        """
        done = self.id_map(table)
        todo = [(old, vals) for old, vals in items if old not in done]
        if not todo:
            return self.env[model]
        Model = self.env[model].with_context(**(context or {}))
        if one_by_one:
            records = Model.browse()
            for _old, vals in todo:
                records |= Model.create(vals)
        else:
            records = Model.create([vals for _old, vals in todo])
        pairs = [(old, rec.id) for (old, _vals), rec in zip(todo, records)]
        self.bind(table, model, pairs)
        self.stamp(table, model, pairs)
        _logger.info("%s → %s: %s created", table, model, len(records))
        return records

    # ------------------------------------------------------------ audit dates
    def stamp(self, table, model, pairs):
        """Copy create/write date and user of the 6.1 row onto the 19 record, like a database migration would.

        Skipped for 19 records shared by several 6.1 rows (partner sub-accounts → one receivable account) and for
        records that 19 itself created (standard data bound to a 6.1 row). Delegated parents (_inherits: the
        partner of a user or of a site, the template of a product) get the same stamp.
        """
        if table in NO_STAMP or not pairs:
            return
        self.env.flush_all()
        targets = {}
        for old, new in pairs:
            targets.setdefault(new, []).append(old)
        self.env.cr.execute(
            "SELECT DISTINCT res_id FROM ir_model_data WHERE model = %s AND module <> %s AND res_id = ANY(%s)",
            (model, XMLID_MODULE, list(targets)),
        )
        standard = {row[0] for row in self.env.cr.fetchall()}
        by_source = {}
        for new, olds in targets.items():
            if new in standard or (len(olds) > 1 and table not in MERGED):
                continue
            # merged duplicates (same lot twice in 6.1) take the dates of the oldest 6.1 row
            src_table, src_id = source_of(table, min(olds))
            by_source.setdefault(src_table, {})[src_id] = new
        users = self.id_map("res_users")
        admin = users.get(1) or self.env.ref("base.user_admin").id
        Model = self.env[model]
        for src_table, ids in by_source.items():
            audit = self.rows(
                f"SELECT id, create_date, create_uid, write_date, write_uid FROM {src_table} WHERE id = ANY(%s)",  # table names are constants
                (list(ids),),
            )
            values = [
                (ids[a["id"]], a["create_date"], users.get(a["create_uid"], admin),
                 a["write_date"] or a["create_date"], users.get(a["write_uid"] or a["create_uid"], admin))
                for a in audit if a["create_date"]
            ]
            if not values:
                continue
            statements = [f"UPDATE {Model._table} AS t SET create_date = v.cd, create_uid = v.cu, write_date = v.wd, write_uid = v.wu "
                          "FROM (VALUES %s) AS v(rid, cd, cu, wd, wu) WHERE t.id = v.rid"]
            for parent, link in Model._inherits.items():
                statements.append(
                    f"UPDATE {self.env[parent]._table} AS t SET create_date = v.cd, create_uid = v.cu, write_date = v.wd, write_uid = v.wu "
                    f"FROM (VALUES %s) AS v(rid, cd, cu, wd, wu), {Model._table} AS c WHERE c.id = v.rid AND t.id = c.{link}"
                )
            for sql in statements:
                psycopg2.extras.execute_values(self.env.cr._obj, sql, values, template="(%s, %s::timestamp, %s, %s::timestamp, %s)")
        self.env.invalidate_all()

    # ---------------------------------------------------------------- issues
    def issue(self, category, table, old_id, label, detail):
        """A source row that could not be migrated as is: kept, counted and reported, never silently dropped."""
        self.issues.append({"category": category, "table": table, "id": old_id, "label": label, "detail": detail})


# Context for bulk loads: no tracking, no mail, no followers.
QUIET = {
    "tracking_disable": True,
    "mail_create_nolog": True,
    "mail_create_nosubscribe": True,
    "mail_notrack": True,
    "no_reset_password": True,
}


# ETL binding keys whose 19 records are not stamped
NO_STAMP = {"product_uom"}
# binding keys where several 6.1 rows were merged into one 19 record on purpose
MERGED = {"stock_production_lot"}


def source_of(table, key):
    """(6.1 table, 6.1 id) that a binding key comes from."""
    if table == "product_variant":
        return "product_product", key
    if table == "fsm_site":
        return "res_partner_address", key
    if table == "account_tax_replica":
        return "account_tax", key // 10
    if table == "product_supplierinfo" and key >= 10_000_000:
        return "pricelist_partnerinfo", key - 10_000_000
    return table, key
