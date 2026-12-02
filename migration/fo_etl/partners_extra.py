"""Step «partners_extra»: what the 6.1 partner carried besides its data (moduli_61_19.md A3, D8, D10).

A3 - the 6.1 «warning» module: a message per partner on sales, purchases, pickings and invoices, each one either
     «warning» (a popup) or «block» (the document could not be saved). 19 keeps the message on the partner
     (sale_warn_msg, purchase_warn_msg, picking_warn_msg) and shows it on the document; there is no block in 19,
     so a 6.1 «block» becomes a warning whose text starts with BLOCK_PREFIX. 19 has no invoice message of its
     own: customer invoices show sale_warn_msg, vendor bills purchase_warn_msg, so the 6.1 invoice message is
     added to those two (customer → sale, supplier → purchase) when it differs from what is already there.
     The three «A warning can be set on a partner» options are switched on for every internal user, or nobody
     would see the messages.
D10 - the 6.1 «partner_blacklist» flag (5 partners): becomes a sale and picking warning BLACKLIST_TEXT, put in
     front of the 6.1 message if there is one.
D8 - VAT numbers shared by two main partners (not by contacts of the same company, which 19 allows): measured
     with the same rule as the OCA partner_vat_unique check (res.partner.same_vat_partner_id) and written to
     <report-dir>/partner_vat_duplicates.tsv for the manual merge. The check itself is switched on by the «tools»
     step, at the end of the travaso, because it would refuse the import of the 6.1 duplicates.

Re-runnable: a message is written only on a partner whose 19 field is still empty.
"""

import csv
import logging
import os

_logger = logging.getLogger("fo_etl")

BLOCK_PREFIX = "[BLOCCO in OpenERP 6.1] "
BLACKLIST_TEXT = "Cliente bloccato in OpenERP 6.1"
WARNING_GROUPS = ("sale.group_warning_sale", "purchase.group_warning_purchase", "stock.group_warning_stock")


def _text(kind, message):
    message = (message or "").strip()
    if kind == "block":
        return BLOCK_PREFIX + message
    return message


def _join(*parts):
    seen = []
    for part in parts:
        if part and part not in seen:
            seen.append(part)
    return "\n".join(seen)


class PartnersExtraStep:
    def __init__(self, etl):
        self.etl = etl
        self.env = etl.env
        self.report = []

    def run(self):
        self.warning_groups()
        self.warnings()
        self.vat_duplicates()
        for line in self.report:
            _logger.info("partners_extra: %s", line)

    def warning_groups(self):
        user_group = self.env.ref("base.group_user")
        missing = [self.env.ref(xmlid) for xmlid in WARNING_GROUPS if self.env.ref(xmlid) not in user_group.implied_ids]
        for group in missing:
            # same as ticking the option in Settings: implied by «Internal User», so every user gets it
            user_group.implied_ids = [(4, group.id)]
        self.report.append(f"opzioni «avviso sul partner» attivate ora: {len(missing)} di {len(WARNING_GROUPS)}")

    def warnings(self):
        rows = self.etl.rows(
            """SELECT id, name, customer, supplier, blacklist,
                      sale_warn, sale_warn_msg, purchase_warn, purchase_warn_msg,
                      picking_warn, picking_warn_msg, invoice_warn, invoice_warn_msg
               FROM res_partner
               WHERE blacklist OR sale_warn <> 'no-message' OR purchase_warn <> 'no-message'
                  OR picking_warn <> 'no-message' OR invoice_warn <> 'no-message'
               ORDER BY id"""
        )
        Partner = self.env["res.partner"].with_context(active_test=False)
        counts = {"sale": 0, "purchase": 0, "picking": 0, "invoice": 0, "block": 0, "blacklist": 0, "written": 0}
        for p in rows:
            partner = Partner.browse(self.etl.new_id("res_partner", p["id"]))
            if not partner:
                self.etl.issue("warning_partner_missing", "res_partner", p["id"], p["name"], "partner 6.1 con avviso non migrato")
                continue
            sale = _text(p["sale_warn"], p["sale_warn_msg"]) if p["sale_warn"] != "no-message" else ""
            purchase = _text(p["purchase_warn"], p["purchase_warn_msg"]) if p["purchase_warn"] != "no-message" else ""
            picking = _text(p["picking_warn"], p["picking_warn_msg"]) if p["picking_warn"] != "no-message" else ""
            invoice = _text(p["invoice_warn"], p["invoice_warn_msg"]) if p["invoice_warn"] != "no-message" else ""
            for key, value in (("sale", sale), ("purchase", purchase), ("picking", picking), ("invoice", invoice)):
                counts[key] += bool(value)
            counts["block"] += any(p[f"{k}_warn"] == "block" for k in ("sale", "purchase", "picking", "invoice"))
            if invoice:
                # why: 19 shows sale_warn_msg on customer invoices and purchase_warn_msg on vendor bills
                targets = []
                if p["customer"] or not p["supplier"]:
                    if invoice != sale:
                        targets.append("vendite")
                    sale = _join(sale, invoice)
                if p["supplier"]:
                    if invoice != purchase:
                        targets.append("acquisti")
                    purchase = _join(purchase, invoice)
                if targets:
                    self.etl.issue("invoice_warning_moved", "res_partner", p["id"], p["name"],
                                   f"avviso fattura 6.1 portato sull'avviso {' e '.join(targets)} (in 19 è quello che compare sulla fattura)")
            if p["blacklist"]:
                counts["blacklist"] += 1
                sale = _join(BLACKLIST_TEXT, sale)
                picking = _join(BLACKLIST_TEXT, picking)
                self.etl.issue("blacklist_to_warning", "res_partner", p["id"], p["name"],
                               f"partner bloccato in 6.1 (blacklist): avviso «{BLACKLIST_TEXT}» su vendite e consegne, senza blocco")
            vals = {}
            for field, value in (("sale_warn_msg", sale), ("purchase_warn_msg", purchase), ("picking_warn_msg", picking)):
                if value and not partner[field]:
                    vals[field] = value
            if vals:
                partner.write(vals)
                counts["written"] += 1
        self.report.append(
            f"avvisi 6.1: {len(rows)} partner (vendite {counts['sale']}, acquisti {counts['purchase']}, consegne {counts['picking']}, "
            f"fatture {counts['invoice']}, con almeno un «blocco» {counts['block']}, blacklist {counts['blacklist']}); scritti ora {counts['written']}"
        )

    def vat_duplicates(self):
        Partner = self.env["res.partner"].with_context(active_test=False)
        mains = Partner.search([("parent_id", "=", False), ("vat", "not in", [False, ""])])
        groups = {}
        for partner in mains:
            other = partner.same_vat_partner_id
            if other:
                key = min(partner.id, other.id)
                groups.setdefault(key, set()).update({partner.id, other.id})
        # merge groups sharing a partner (three partners with the same VAT)
        merged = []
        for ids in groups.values():
            for group in merged:
                if group & ids:
                    group |= ids
                    break
            else:
                merged.append(set(ids))
        report_dir = self.etl.options.get("report_dir")
        path = os.path.join(report_dir, "partner_vat_duplicates.tsv") if report_dir else None
        all_ids = [i for group in merged for i in group]
        xmlids = {}
        # the 6.1 partner row first, then its default address bound to the same 19 partner
        for data in self.env["ir.model.data"].search_read(
                [("model", "=", "res.partner"), ("res_id", "in", all_ids)], ["res_id", "complete_name"], order="name desc"):
            if not xmlids.get(data["res_id"], "").startswith("fo61.res_partner_") or "address" in xmlids[data["res_id"]]:
                xmlids[data["res_id"]] = data["complete_name"]
        Move = self.env["account.move"]
        lines = []
        for number, ids in enumerate(sorted(merged, key=min), 1):
            for partner in Partner.browse(sorted(ids)):
                documents = Move.search_count([("commercial_partner_id", "=", partner.id)])
                lines.append({
                    "gruppo": number, "partita_iva": partner.vat, "id_19": partner.id, "xmlid": xmlids.get(partner.id, ""),
                    "nome": partner.name, "attivo": partner.active, "cliente": partner.customer_rank, "fornitore": partner.supplier_rank,
                    "documenti_contabili": documents,
                })
        if path:
            os.makedirs(report_dir, exist_ok=True)
            with open(path, "w", newline="") as fh:
                writer = csv.DictWriter(fh, fieldnames=list(lines[0]) if lines else ["gruppo"], delimiter="\t")
                writer.writeheader()
                writer.writerows(lines)
        self.report.append(f"P.IVA doppie tra anagrafiche principali: {len(merged)} gruppi, {len(lines)} partner su {len(mains)} con P.IVA → {path}")
