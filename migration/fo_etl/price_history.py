"""Step «price_history»: the 6.1 price history (product_price_history) into product.price.history.

6.1 shape (measured on the 01/12/2026 dump): 499.119 rows on 8.374 product templates, from 29/04/2015 to
01/12/2026, 7 users; every row has the previous and the new sale price and cost, the user and the date of the
change (date_to). 6.1 product_id points to product.template.

Bulk insert in SQL by blocks (the model is read only and has no computed stored field). Idempotent: every row keeps
its 6.1 id in legacy_id (one xmlid per row would add half a million ir_model_data rows); a re-run inserts only the
missing ones. create/write date and user are those of the 6.1 row, as Etl.stamp does.
"""

import logging

import psycopg2.extras

_logger = logging.getLogger("fo_etl")

BLOCK = 50_000


class PriceHistoryStep:
    def __init__(self, etl):
        self.etl = etl
        self.env = etl.env

    def run(self):
        templates = self.etl.id_map("product_template")
        users = self.etl.id_map("res_users")
        partners = self.etl.id_map("res_partner")
        admin = users.get(1) or self.env.ref("base.user_admin").id
        self.env.cr.execute("SELECT legacy_id FROM product_price_history WHERE legacy_id IS NOT NULL")
        done = {row[0] for row in self.env.cr.fetchall()}
        last_id, inserted, missing_product = 0, 0, {}
        while True:
            rows = self.etl.rows(
                """SELECT id, product_id, date_to, user_id, supplier_id, list_price, new_list_price, standard_price,
                          new_standard_price, create_date, create_uid, write_date, write_uid
                   FROM product_price_history WHERE id > %s ORDER BY id LIMIT %s""",
                (last_id, BLOCK),
            )
            if not rows:
                break
            last_id = rows[-1]["id"]
            values = []
            for r in rows:
                if r["id"] in done:
                    continue
                template = templates.get(r["product_id"])
                if not template:
                    missing_product[r["product_id"]] = missing_product.get(r["product_id"], 0) + 1
                    continue
                user = users.get(r["user_id"]) or users.get(r["create_uid"]) or admin
                values.append((
                    template, r["date_to"], user, partners.get(r["supplier_id"]),
                    r["list_price"], r["new_list_price"], r["standard_price"], r["new_standard_price"], r["id"],
                    r["create_date"] or r["date_to"], users.get(r["create_uid"], admin),
                    r["write_date"] or r["create_date"] or r["date_to"], users.get(r["write_uid"] or r["create_uid"], admin),
                ))
            psycopg2.extras.execute_values(
                self.env.cr._obj,
                """INSERT INTO product_price_history (product_tmpl_id, date, user_id, supplier_id, list_price, new_list_price,
                       standard_price, new_standard_price, legacy_id, create_date, create_uid, write_date, write_uid)
                   VALUES %s""",
                values,
                page_size=5_000,
            )
            inserted += len(values)
            _logger.info("price_history: up to 6.1 id %s, %s rows inserted", last_id, inserted)
        for product, count in missing_product.items():
            self.etl.issue("product_missing", "product_price_history", product, f"product.template 6.1 {product}",
                           f"{count} righe di storico prezzi di un prodotto non migrato: non importate")
        self.env["product.price.history"].invalidate_model()
        _logger.info("price_history: %s rows inserted, %s already there, %s products missing", inserted, len(done), len(missing_product))
