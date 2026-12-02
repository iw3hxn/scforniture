"""Step «taxes»: from the 6.1 taxes to Odoo 19 taxes, for the historical documents and for tomorrow.

Measured on the 01/12/2026 dump: 58 tax combinations on 103.675 invoice lines.

Rules
1. The 19 Italian taxes keep their tax report tags, but post on the client's accounts (decision A):
   l10n_it account → client account (ACCOUNT_REMAP). The split payment counter-tax posts on 4800050045 like in 6.1,
   so the VAT accounts keep the same balance per year as in 6.1.
2. A 6.1 tax maps to a 19 standard tax only when it is the same tax (same rate, direction, deductibility):
   STANDARD. Withholdings never do: 6.1 posts them on the invoice, 19 on the payment.
3. Split payment in 6.1 is two taxes on the line (22v + 22v17 = 22% and -22%): the pair maps to the 19 group
   «22% SP» (SPLIT_PAIRS).
4. Every other 6.1 tax becomes a 19 copy («replica») of the closest standard tax, with the 6.1 rate, name,
   nature (N…) and accounts. Replicas are per direction, because 6.1 lets a sale tax sit on a vendor bill
   («Iva 5% vend» on 703 purchase lines).

``TaxStep.line_taxes(kind, old_tax_ids)`` is what the document steps call.
"""

from .common import QUIET

ACCOUNT_REMAP = {
    "160100": "1800200005",  # Credito IVA → IVA SU ACQUISTI
    "260100": "4800050045",  # Debito IVA → IVA SU VENDITE
    "260800": "4800050045",  # IVA c/Split Payment → IVA SU VENDITE (6.1 posts the -22% there)
    "160900": "1800200050",  # Crediti per ritenute subite → ERARIO C/RITENUTE SUBITE
    "260200": "4800050085",  # Debiti per ritenute da versare → ERARIO C/RIT. LAVORO AUTONOMO
    "263000": "5000050030",  # Debiti previdenziali → ENASARCO C/CONTRIBUTI
}

# (kind, 6.1 tax description) → 19 standard tax xmlid (module account, prefix «<company id>_» added at runtime)
STANDARD = {
    ("sale", "22v"): "22v",
    ("sale", "10v"): "10v",
    ("sale", "4v"): "4v",
    ("sale", "Iva 5% vend"): "5v",
    ("sale", "00art15v"): "00art15v",
    ("purchase", "22a"): "22am",
    ("purchase", "22v"): "22am",
    ("purchase", "10a"): "10am",
    ("purchase", "4a"): "4am",
    ("purchase", "05-IVA-A"): "5am",
    ("purchase", "Iva 5% vend"): "5am",
    ("purchase", "00art15a"): "00art15a",
}

# natures abolished on 01/01/2021 → the sub-code that matches the article of the 6.1 tax
OLD_NATURES = {"N2": "N2.2", "N3": "N3.1", "N6": "N6.9"}

# 6.1 split payment pairs on a sale line → 19 group
SPLIT_PAIRS = {
    frozenset({"22v", "22v17"}): "22vsp_group",
    frozenset({"4v", "4v17"}): "4vsp_group",
    frozenset({"Iva 5% vend", "Iva al 5% vend SPLIT"}): "5vsp_group",
}


class TaxStep:
    def __init__(self, etl):
        self.etl = etl
        self.env = etl.env
        self.company = self.env.company
        self.prefix = f"account.{self.company.id}_"
        self.src = {t["id"]: t for t in etl.rows("SELECT t.*, w.code AS withholding_code FROM account_tax t LEFT JOIN italy_ade_withholding_type w ON w.id = t.withholding_type_id")}
        self.by_desc = {}
        for tax in self.src.values():
            self.by_desc.setdefault(tax["description"], tax)

    def std(self, name):
        return self.env.ref(self.prefix + name)

    def run(self):
        self.remap_accounts()
        self.activate_standard()
        self.replicas()

    def remap_accounts(self):
        accounts = self.env["account.account"]
        for old_code, new_code in ACCOUNT_REMAP.items():
            old = accounts.search([("code", "=", old_code)], limit=1)
            new = accounts.search([("code", "=", new_code)], limit=1)
            lines = self.env["account.tax.repartition.line"].search([("account_id", "=", old.id)])
            lines.write({"account_id": new.id})

    def activate_standard(self):
        names = set(STANDARD.values()) | set(SPLIT_PAIRS.values())
        taxes = self.env["account.tax"].with_context(active_test=False).browse([self.std(n).id for n in names])
        group_children = taxes.children_tax_ids
        (taxes | group_children).filtered(lambda t: not t.active).action_unarchive()

    # ----------------------------------------------------------- replicas
    def _template(self, kind, tax):
        amount = float(tax["amount"]) * 100
        if amount < 0:
            if (tax["description"] or "").upper().startswith("EN"):
                return self.std("enasarcov" if kind == "sale" else "enasarcoa")
            return self.std("20vwc" if kind == "sale" else "20awc")
        if amount == 0:
            return self.std("00v" if kind == "sale" else "00am")
        rate = {22: "22", 21: "22", 10: "10", 5: "5", 4: "4"}.get(round(amount), "22")
        return self.std(f"{rate}v" if kind == "sale" else f"{rate}am")

    def _replica_key(self, kind, old_id):
        return int(old_id) * 10 + (1 if kind == "sale" else 2)

    def replica(self, kind, old_id):
        key = self._replica_key(kind, old_id)
        found = self.etl.new_id("account_tax_replica", key)
        if found:
            return self.env["account.tax"].browse(found)
        tax = self.src[old_id]
        template = self._template(kind, tax)
        # children of a «child_depend» 6.1 tax carry the deductible share (22I5a = 50%, 2210a = 90% non deductible)
        children = [t for t in self.src.values() if t["parent_id"] == old_id]
        amount = float(tax["amount"]) * 100
        account = self.etl.new_id("account_account", tax["account_collected_id"])
        name = f"{tax['description']} (6.1)"
        vals = {
            "name": name,
            "description": tax["name"],
            "amount": amount,
            "active": False,  # history only: tomorrow's documents use the standard taxes
            # why: copy() keeps the template's parent groups (22% is a child of «22% SP»): the replica must not be
            "parent_tax_ids": [(5, 0, 0)],
            # why: 6.1 posts withholdings (RA, ENASARCO) on the invoice, the 19 standard ones on payment through a
            # transit account; history keeps the 6.1 behaviour, or reconciling old payments would add entries
            "tax_exigibility": "on_invoice",
            "cash_basis_transition_account_id": False,
            "invoice_label": tax["name"][:64],
        }
        if tax["non_taxable_nature"]:
            nature = tax["non_taxable_nature"]
            allowed = dict(self.env["account.tax"]._fields["l10n_it_exempt_reason"]._description_selection(self.env))
            if nature not in allowed:
                # natures before 2021 (N2, N3, N6) were split into sub-codes
                nature = OLD_NATURES.get(nature, nature)
                self.etl.issue("tax_nature_updated", "account_tax", old_id, tax["description"], f"natura {tax['non_taxable_nature']} → {nature}")
            vals["l10n_it_exempt_reason"] = nature
        new = template.copy(vals)
        deductible = 100.0
        if children:
            # why: with child_depend the 6.1 posting uses the CHILDREN's accounts; on this database both children
            # (I = not deductible, D = deductible) have no account, so the whole VAT went to the cost of the line.
            # Kept as in 6.1 for the history (verified on 2210: 0,97 € «D» posted on 6800050320).
            child_account = next((c["account_collected_id"] for c in children if c["account_collected_id"]), False)
            account = self.etl.new_id("account_account", child_account)
            if not account:
                deductible = 0.0
                self.etl.issue("tax_deductible_to_cost", "account_tax", old_id, tax["description"], "in 6.1 anche la quota detraibile andava a costo (figli senza conto IVA): storico tenuto così, da segnalare")
        for line in new.repartition_line_ids.filtered(lambda r: r.repartition_type == "tax"):
            if deductible == 100.0 and account:
                line.account_id = account
            elif deductible == 100.0:
                # why: no VAT account on the 6.1 tax (22AO, 10AO, ENA711, ENA712): 6.1 put the VAT on the cost of the
                # line; keeping the template's 1800200005 would change 214 supplier invoices of 2015-2021
                line.write({"account_id": False, "use_in_tax_closing": False})
            elif deductible == 0.0:
                line.write({"account_id": False, "use_in_tax_closing": False})  # cost of the purchase line
            else:
                line.write({"factor_percent": deductible, "account_id": account or line.account_id.id})
                line.copy({"factor_percent": 100.0 - deductible, "account_id": False, "tag_ids": [(5, 0, 0)]})
        self.etl.bind("account_tax_replica", "account.tax", [(key, new.id)])
        if not tax["non_taxable_nature"] and amount == 0 and kind == "sale":
            self.etl.issue("tax_no_nature", "account_tax", old_id, tax["description"], "imposta 0% senza natura in 6.1: tenuta quella della 19")
        return new

    def replicas(self):
        """Create the replica of every (direction, 6.1 tax) used on an invoice line and not standard."""
        rows = self.etl.rows(
            """SELECT DISTINCT CASE WHEN i.type LIKE 'out%%' THEN 'sale' ELSE 'purchase' END AS kind, r.tax_id
               FROM account_invoice_line_tax r JOIN account_invoice_line l ON l.id = r.invoice_line_id
               JOIN account_invoice i ON i.id = l.invoice_id"""
        )
        split_members = {d for pair in SPLIT_PAIRS for d in pair}
        for row in rows:
            desc = self.src[row["tax_id"]]["description"]
            if (row["kind"], desc) in STANDARD:
                continue
            if row["kind"] == "sale" and desc in split_members:
                continue
            self.replica(row["kind"], row["tax_id"])

    # ------------------------------------------------------- for documents
    def line_taxes(self, kind, old_tax_ids):
        descs = {self.src[i]["description"]: i for i in old_tax_ids}
        result = self.env["account.tax"]
        if kind == "sale":
            for pair, group in SPLIT_PAIRS.items():
                if pair <= descs.keys():
                    result |= self.std(group)
                    for d in pair:
                        descs.pop(d)
        for desc, old_id in descs.items():
            std = STANDARD.get((kind, desc))
            result |= self.std(std) if std else self.replica(kind, old_id)
        return result
