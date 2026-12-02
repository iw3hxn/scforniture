"""Step «contracts»: 6.1 repair contracts → OCA agreement (fieldservice_agreement).

6.1 shape (measured on the 01/12/2026 dump):
- repair_type_contract 4 (Full Risk Totale, Full Risk Ricambi Esclusi, Manutenzione preventiva, Prestazione servizi
  vari): the «contract type» chosen on 123 repairs (repair_order.tipo_contratto_id);
- repair_contract 18 (ids 1-19, 9 missing), on 190 repairs (repair_order.contract_id), so on their visits too.
  Its own type field points at repair_type_category (9, 12, 19: the intervention types under «CONTRATTO»),
  not at repair_type_contract.

19 shape:
- repair_type_contract → agreement.type (binding repair_type_contract_<id>);
- repair_contract → agreement (binding repair_contract_<id>): code = contract number, name = customer reference,
  start = «Del», end = «Validità fino al». The type is deduced from the category by name (CATEGORY_TO_TYPE);
- repair.order.agreement_id / agreement_type_id and fsm.order.agreement_id are written in SQL for the repairs
  and visits already migrated; the repairs step writes them on create when the agreement exists.

Idempotent: run it before «repairs» and again after it to link what the repairs step created.
"""

import logging

from .common import QUIET

_logger = logging.getLogger("fo_etl")

# why: repair_contract.tipo_contratto_id points at an intervention category, the repair at a contract type;
# the names match one to one (category «CONTRATTO FULL RISK TOTALE» = type «Full Risk Totale», …)
CATEGORY_TO_TYPE = {9: 1, 19: 2, 12: 3}


class ContractStep:
    def __init__(self, etl):
        self.etl = etl
        self.env = etl.env

    def run(self):
        self.types()
        self.contracts()
        self.link()

    def types(self):
        rows = self.etl.rows("SELECT id, name FROM repair_type_contract ORDER BY id")
        items = [(r["id"], {"name": r["name"].strip(), "domain": "sale"}) for r in rows]
        self.etl.create_batch("repair_type_contract", "agreement.type", items, context=QUIET)

    def contracts(self):
        types = self.etl.id_map("repair_type_contract")
        rows = self.etl.rows(
            """SELECT c.*, cat.name AS category FROM repair_contract c LEFT JOIN repair_type_category cat ON cat.id = c.tipo_contratto_id
               ORDER BY c.id"""
        )
        items, codes = [], set()
        for r in rows:
            partner = self.etl.new_id("res_partner", r["partner_id"])
            if not partner:
                self.etl.issue("contract_partner_unmapped", "repair_contract", r["id"], r["name"], f"cliente 6.1 {r['partner_id']} non migrato")
            code = r["name"].strip()
            if (code, partner) in codes:
                # 26-008 twice for the same customer (ids 18 and 19, two periods): 19 wants the code unique per customer
                self.etl.issue("contract_code_duplicate", "repair_contract", r["id"], code, f"numero ripetuto per lo stesso cliente: diventa «{code} ({r['id']})»")
                code = f"{code} ({r['id']})"
            codes.add((code, partner))
            type_id = False
            if r["tipo_contratto_id"]:
                type_id = types.get(CATEGORY_TO_TYPE.get(r["tipo_contratto_id"]))
                if type_id:
                    self.etl.issue("contract_type_deduced", "repair_contract", r["id"], r["name"],
                                   f"tipo dalla categoria «{r['category']}» → agreement.type {type_id}")
                else:
                    self.etl.issue("contract_type_unmapped", "repair_contract", r["id"], r["name"], f"categoria «{r['category']}» senza tipo contratto")
            items.append((r["id"], {
                "code": code,
                "name": (r["client_order_ref"] or "").strip() or r["name"].strip(),
                "partner_id": partner,
                "agreement_type_id": type_id,
                "start_date": r["date_order"],
                "signature_date": r["date_order"],
                "end_date": r["end_date"],
            }))
        self.etl.create_batch("repair_contract", "agreement", items, context=QUIET)

    def link(self):
        """SQL on purpose: the repairs and visits are history, a write would track and recompute for nothing."""
        cr = self.env.cr
        self.env.flush_all()
        agreements = self.etl.id_map("repair_contract")
        types = self.etl.id_map("repair_type_contract")
        repairs = self.etl.id_map("repair_order")
        if not repairs:
            _logger.info("contracts: no repair migrated yet, nothing to link")
            return
        rows = self.etl.rows("SELECT id, contract_id, tipo_contratto_id FROM repair_order WHERE contract_id IS NOT NULL OR tipo_contratto_id IS NOT NULL")
        n_repair = n_visit = 0
        for r in rows:
            repair = repairs.get(r["id"])
            if not repair:
                continue
            agreement = agreements.get(r["contract_id"]) if r["contract_id"] else None
            type_id = types.get(r["tipo_contratto_id"]) if r["tipo_contratto_id"] else None
            cr.execute(
                "UPDATE repair_order SET agreement_id = %s, agreement_type_id = %s WHERE id = %s AND "
                "(agreement_id IS DISTINCT FROM %s OR agreement_type_id IS DISTINCT FROM %s)",
                (agreement, type_id, repair, agreement, type_id),
            )
            n_repair += cr.rowcount
            if agreement:
                cr.execute("UPDATE fsm_order SET agreement_id = %s WHERE repair_id = %s AND agreement_id IS DISTINCT FROM %s",
                           (agreement, repair, agreement))
                n_visit += cr.rowcount
        self.env.invalidate_all()
        _logger.info("contracts: linked %s repairs and %s visits", n_repair, n_visit)
