# Fields carried over from OpenERP 6.1 (account_invoice_line); filled by the migration (step «complete»).
# Misurati sul dump 6.1 del 01/12/2026, su 103.675 righe fattura: origine (DDT:ordine) su 78.918, nota di riga su
# 5.580, sconto digitato («10+5», «30») su 67.341; 42.068 righe di 5.139 fatture vengono da una riparazione.

from odoo import fields, models


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    origin = fields.Char(
        string="Source Document",
        copy=False,
        help="Delivery note and order the line comes from (e.g. OUT/02318:16/0334/V); the printed invoice groups "
        "the lines by it.",
    )
    note = fields.Text(
        string="Line Note",
        help="Printed under the description of the line.",
    )
    multiple_discount = fields.Char(
        string="Multiple Discount",
        help="Discount as typed on the line, e.g. 10+5; the line discount is its result.",
    )
    repair_order_id = fields.Many2one(
        "repair.order",
        string="Repair Order",
        copy=False,
        index="btree_not_null",
        help="Repair the line invoices: the printed invoice shows its machine, site, department and technical reports.",
    )


class AccountJournal(models.Model):
    _inherit = "account.journal"

    sequence_shared_journal_ids = fields.Many2many(
        "account.journal",
        "account_journal_sequence_shared_rel",
        "journal_id",
        "shared_journal_id",
        string="Shares Numbering With",
        context={"active_test": False},
        help="Journals whose entries use the same numbering as this one: the next number follows the last one given "
        "in any of them.",
    )


class AccountMove(models.Model):
    _inherit = "account.move"

    def _get_last_sequence_domain(self, relaxed=False):
        # why: in 6.1 fatture e note di credito (SAJ+SCNJ, PA+SCNJP, EAXJ+ECNJ, SSP+SSPNC) e TAIN+TAIN1 avevano un
        # solo contatore; i registri delle note di credito sono archiviati ma le loro scritture restano. Se l'ultimo
        # numero dato dalla 6.1 è di una nota di credito (successo nel 2017 e nel 2021), senza questo la prima
        # fattura 19 riprenderebbe quel numero: numero doppio nel registro IVA e scarto SdI.
        where_string, param = super()._get_last_sequence_domain(relaxed=relaxed)
        # active_test: i registri delle note di credito 6.1 sono archiviati, e un x2many li nasconderebbe
        shared = self.journal_id.with_context(active_test=False).sequence_shared_journal_ids
        if shared and "journal_id = %(journal_id)s" in where_string:
            where_string = where_string.replace("journal_id = %(journal_id)s", "journal_id = ANY(%(shared_journal_ids)s)")
            param["shared_journal_ids"] = (self.journal_id | shared).ids
        return where_string, param
