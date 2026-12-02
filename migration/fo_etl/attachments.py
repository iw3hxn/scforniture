"""Step «attachments»: 6.1 files (ir_attachment) and chatter (mail_message) on the migrated documents.

6.1 shape (measured on the 01/12/2026 dump):
- ir_attachment 63.937, all «binary», 2015 → 2026, 63.926 with a file in the downloaded filestore
  (~/fornitureospedaliere_filestore/<store_fname>; 2 files missing on the 6.1 server, 11 rows without a file):
  - account.invoice 41.542 (14.535 of them are the files carried inside a FatturaPA XML), repair.order 2.769,
    mail.message 1.195 (1.148 on the 1.148 invoice e-mails sent from 6.1, 47 whose message is gone),
    mail.compose.message 175 (wizard leftovers), repair.machine 47, crm.lead 11, res.partner 8, sale.order 6,
    rapporto.tecnico 4, product.product 1, fatturapa.attachment.out 1, account.vat.period.end.statement 1,
    document.storage 1;
  - 18.176 without a model: the FatturaPA XML files, linked to the invoice by account_invoice.fatturapa_attachment_
    out_id (11.327 out, one invoice each) and fatturapa_attachment_in_id (6.142 in, 6.115 on 6.232 invoices, 117
    files on 2 invoices each, 27 on none). 703 more are XML/p7m files that no 6.1 record points at any more.
- mail_message 559.713, all plain text: stock.picking 172.036, repair.order 170.567, sale.order 113.380,
  account.invoice 81.661 (1.148 of them e-mails sent), purchase.order 21.935, crm.lead 126, filedata.import 8.
  ~92% are the 6.1 state log («<doc> è cambiato in <state>»), the rest are notes, revisions, DDT numbering, e-mails.
  6.467 are exact duplicates (same document, second, author and text).

19 shape:
- every file becomes an ir.attachment on the migrated record, same name, mimetype, dates and users as 6.1; the
  FatturaPA XML are plain attachments of the invoice (not re-read by l10n_it_edi);
- an XML no 6.1 record points at is attached only when its own <Numero> (and supplier VAT for vendor bills) points
  at exactly one 6.1 invoice: deduced from the data, reported as «fatturapa_orphan_matched»; the others are reported;
- messages are inserted in SQL as internal notes (subtype Note): no notification, no follower, no mail; author =
  partner of the 6.1 user, date = 6.1 date; state logs are «notification», e-mails sent «email», the rest «comment».
  Messages on an old sale order version go to the version that replaced it.

Bindings (module fo61): ir_attachment_<id>, fatturapa_out_invoice_<6.1 invoice id>, fatturapa_in_invoice_<6.1
invoice id> (one XML on two invoices gives two attachments, same stored file), mail_message_<id>.

Run per year (``--year 2019``: attachments by creation year, messages by date); without --year: what is left, then
the verification → attachments_verify.tsv.
"""

import csv
import hashlib
import logging
import os
import re
from collections import Counter, defaultdict

import psycopg2.extras
from markupsafe import Markup, escape

from .common import QUIET, XMLID_MODULE

_logger = logging.getLogger("fo_etl")

FILESTORE = os.path.expanduser("~/fornitureospedaliere_filestore")
BATCH = 200
BATCH_BYTES = 300 * 1024 * 1024
MSG_BATCH = 5000
OWN_VAT = "02025770443"

# 6.1 model → (binding table, 19 model)
MODELS = {
    "account.invoice": ("account_invoice", "account.move"),
    "sale.order": ("sale_order", "sale.order"),
    "purchase.order": ("purchase_order", "purchase.order"),
    "stock.picking": ("stock_picking", "stock.picking"),
    "repair.order": ("repair_order", "repair.order"),
    "rapporto.tecnico": ("rapporto_tecnico", "fsm.order"),
    "repair.machine": ("repair_machine", "fsm.equipment"),
    "res.partner": ("res_partner", "res.partner"),
    "product.product": ("product_variant", "product.product"),
}
# why: the 6.1 state log reads «<doc> è cambiato in <state>» (or the English «has been change to»): 19 shows it as a
# log line, like its own tracking
STATE_LOG = re.compile(r" è cambiato in | has been change to |has been changed to")


def _clean(value):
    value = (value or "").strip()
    return value or False


def _year_of(row, field):
    value = row[field] or row["create_date"]
    return value.year if value else None


class AttachmentStep:
    def __init__(self, etl):
        self.etl = etl
        self.env = etl.env
        self.year = etl.options.get("year")
        self.commit = etl.options.get("commit")
        self.stats = Counter()

    def run(self):
        self._attachments()
        self._messages()
        if not self.year:
            self._verify()
        _logger.info("attachments %s: %s", self.year or "all", dict(self.stats))

    # ============================================================ attachments
    def _attachments(self):
        rows = self.etl.rows(
            """SELECT id, res_model, res_id, name, datas_fname, description, file_type, file_size, store_fname,
                      create_date, create_uid, write_date, write_uid
               FROM ir_attachment ORDER BY id"""
        )
        if self.year:
            rows = [r for r in rows if _year_of(r, "create_date") == self.year]
        by_id = {r["id"]: r for r in rows}
        jobs = []  # (binding table, binding id, 6.1 attachment row, 19 model, 19 res_id, extra description)

        # FatturaPA XML linked to the invoice by the 6.1 header
        fp_in = {r["ir_attachment_id"]: r["id"] for r in self.etl.rows("SELECT id, ir_attachment_id FROM fatturapa_attachment_in")}
        fp_out = {r["ir_attachment_id"]: r["id"] for r in self.etl.rows("SELECT id, ir_attachment_id FROM fatturapa_attachment_out")}
        # files carried inside an XML: 14.535 already have res_model account.invoice, 4 only the invoice_id here
        fp_inner = {r["ir_attachment_id"]: r["invoice_id"] for r in self.etl.rows("SELECT ir_attachment_id, invoice_id FROM fatturapa_attachments")}
        fp_any = set(fp_in) | set(fp_out) | set(fp_inner)
        invoices = self.etl.id_map("account_invoice")
        linked = set()
        for kind, mapping, column in (("out", fp_out, "fatturapa_attachment_out_id"), ("in", fp_in, "fatturapa_attachment_in_id")):
            rev = {v: k for k, v in mapping.items()}
            for inv in self.etl.rows(f"SELECT id, number, {column} AS fp FROM account_invoice WHERE {column} IS NOT NULL ORDER BY id"):  # column is a constant
                att = by_id.get(rev.get(inv["fp"]))
                if not att:
                    continue
                linked.add(att["id"])
                if inv["id"] not in invoices:
                    self.etl.issue("fatturapa_invoice_unmapped", "account_invoice", inv["id"], inv["number"] or "",
                                   f"XML {att['name']} della fattura 6.1 non migrata: non importato")
                    continue
                jobs.append((f"fatturapa_{kind}_invoice", inv["id"], att, "account.move", invoices[inv["id"]], False))

        orphans = [r for r in rows if not r["res_model"] and r["id"] not in linked and (r["id"] not in fp_any or r["id"] in fp_in)]
        jobs += self._orphan_jobs(orphans, invoices)

        messages_with_files = defaultdict(list)
        for rel in self.etl.rows(
            "SELECT r.attachment_id, m.id AS message_id, m.model, m.res_id FROM message_attachment_rel r JOIN mail_message m ON m.id = r.message_id"
        ):
            messages_with_files[rel["attachment_id"]].append(rel)
        self.message_files = messages_with_files

        for att in rows:
            model61 = att["res_model"]
            if not model61 and att["id"] in fp_inner and att["id"] not in fp_in and att["id"] not in fp_out:
                model61 = "account.invoice"
                att = dict(att, res_id=fp_inner[att["id"]])
            if not model61:
                continue
            if model61 == "mail.message":
                rels = messages_with_files.get(att["id"])
                if not rels:
                    self.etl.issue("attachment_message_gone", "ir_attachment", att["id"], att["name"] or "",
                                   f"allegato del messaggio 6.1 {att['res_id']}, che non esiste più: non importato")
                    continue
                model61, res_id61 = rels[0]["model"], rels[0]["res_id"]
            else:
                res_id61 = att["res_id"]
            if model61 not in MODELS:
                self.etl.issue("attachment_model_not_migrated", "ir_attachment", att["id"], att["name"] or "",
                               f"{model61} {res_id61}: modello non migrato, non importato")
                continue
            table, model19 = MODELS[model61]
            res_id = self._target(table, res_id61)
            if not res_id:
                self.etl.issue("attachment_record_not_migrated", "ir_attachment", att["id"], att["name"] or "",
                               f"{model61} {res_id61} {self._why_missing(model61, res_id61)}: non importato")
                continue
            jobs.append(("ir_attachment", att["id"], att, model19, res_id, False))

        self._create_attachments(jobs)

    def _orphan_jobs(self, orphans, invoices):
        """FatturaPA XML that no 6.1 record points at: attached only when its <Numero> names exactly one invoice."""
        if not orphans:
            return []
        outs, ins = defaultdict(list), defaultdict(list)
        for inv in self.etl.rows(
            """SELECT i.id, i.type, i.number, i.supplier_invoice_number, p.vat
               FROM account_invoice i JOIN res_partner p ON p.id = i.partner_id"""
        ):
            if inv["type"].startswith("out"):
                outs[(inv["number"] or "").strip()].append(inv["id"])
            else:
                vat = (inv["vat"] or "").upper().replace("IT", "", 1) if (inv["vat"] or "").upper().startswith("IT") else (inv["vat"] or "").upper()
                ins[((inv["supplier_invoice_number"] or "").strip(), vat)].append(inv["id"])
        jobs = []
        for att in orphans:
            data = self._read(att)
            number = re.search(rb"<Numero>([^<]+)</Numero>", data or b"")
            seller = re.search(rb"<CedentePrestatore>.*?<IdCodice>([^<]+)</IdCodice>", data or b"", re.S)
            if not number:
                self.etl.issue("attachment_without_model", "ir_attachment", att["id"], att["name"] or "",
                               f"file senza documento in 6.1 ({att['file_type']}, {att['file_size']} byte), non è una FatturaPA leggibile: non importato")
                continue
            num = number.group(1).decode(errors="ignore").strip()
            vat = seller.group(1).decode(errors="ignore").strip().upper() if seller else ""
            candidates = outs.get(num, []) if vat == OWN_VAT else ins.get((num, vat), [])
            if len(candidates) != 1 or candidates[0] not in invoices:
                self.etl.issue("fatturapa_orphan_unmatched", "ir_attachment", att["id"], att["name"] or "",
                               f"XML FatturaPA senza fattura in 6.1, numero {num} cedente {vat}: {len(candidates)} fatture 6.1 con quel numero"
                               + (" (non migrata)" if len(candidates) == 1 else "") + ", non importato")
                continue
            self.etl.issue("fatturapa_orphan_matched", "ir_attachment", att["id"], att["name"] or "",
                           f"XML FatturaPA senza collegamento in 6.1, numero {num} cedente {vat}: allegato alla fattura 6.1 {candidates[0]}")
            jobs.append(("ir_attachment", att["id"], att, "account.move", invoices[candidates[0]],
                          "FatturaPA XML not linked in OpenERP 6.1: attached by its invoice number"))
        return jobs

    def _target(self, table, res_id61):
        res_id = self.etl.new_id(table, res_id61)
        if res_id or table != "sale_order":
            return res_id
        # an old version of a sale order is not an order in 19: its files and notes go to the version that replaced it
        if not hasattr(self, "_next_version"):
            self._next_version = {r["sale_version_id"]: r["id"] for r in self.etl.rows(
                "SELECT id, sale_version_id FROM sale_order WHERE sale_version_id IS NOT NULL ORDER BY id DESC")}
        seen = set()
        current = res_id61
        while current and current not in seen:
            seen.add(current)
            current = self._next_version.get(current)
            if current and self.etl.new_id("sale_order", current):
                self.stats["redirected_to_newer_version"] += 1
                return self.etl.new_id("sale_order", current)
        return False

    def _why_missing(self, model61, res_id61):
        """Most documents without a 19 record were deleted in 6.1: their files and messages stayed behind."""
        if not hasattr(self, "_existing"):
            self._existing = {}
        if model61 not in self._existing:
            table = model61.replace(".", "_")  # 6.1 table of a model in MODELS: a constant
            self._existing[model61] = {r["id"] for r in self.etl.rows(f"SELECT id FROM {table}")}
        return "non esiste più in 6.1 (cancellato)" if res_id61 not in self._existing[model61] else "esiste in 6.1 ma non è migrato"

    def _read(self, att):
        if not att["store_fname"]:
            return None
        path = os.path.join(FILESTORE, att["store_fname"])
        if not os.path.isfile(path):
            return None
        with open(path, "rb") as fh:
            return fh.read()

    def _create_attachments(self, jobs):
        done = {}
        todo = []
        for job in jobs:
            table = job[0]
            if table not in done:
                done[table] = self.etl.id_map(table)
            if job[1] not in done[table]:
                todo.append(job)
        self.stats["attachments_todo"] += len(todo)
        # why: 19 shrinks and re-encodes images over 1920 px on upload; the 6.1 file must stay byte for byte
        Attachment = self.env["ir.attachment"].with_context(**QUIET, image_no_postprocess=True)
        batch, size = [], 0
        for job in todo:
            att = job[2]
            data = self._read(att)
            if data is None:
                self.etl.issue("attachment_file_missing", "ir_attachment", att["id"], att["name"] or "",
                               f"file {att['store_fname'] or '(nessuno)'} non presente nel filestore 6.1 scaricato "
                               f"(dimensione 6.1: {att['file_size']}): non importato")
                continue
            batch.append((job, data))
            size += len(data)
            if len(batch) >= BATCH or size >= BATCH_BYTES:
                self._flush_attachments(Attachment, batch)
                batch, size = [], 0
        if batch:
            self._flush_attachments(Attachment, batch)

    def _flush_attachments(self, Attachment, batch):
        vals = []
        for (_table, _key, att, model, res_id, extra), data in batch:
            name = _clean(att["datas_fname"]) or _clean(att["name"]) or f"attachment_{att['id']}"
            notes = [x for x in (
                _clean(att["name"]) if _clean(att["name"]) and _clean(att["name"]) != name else False,
                _clean(att["description"]),
                extra,
            ) if x]
            mimetype = _clean(att["file_type"])
            vals.append({
                "name": name,
                "res_model": model,
                "res_id": res_id,
                "raw": data,
                "description": "\n".join(notes) or False,
                # an empty or generic 6.1 type is guessed again by 19 from the content
                **({"mimetype": mimetype} if mimetype and mimetype != "application/octet-stream" else {}),
            })
        records = Attachment.create(vals)
        by_table = defaultdict(list)
        audit = []
        users = self.etl.id_map("res_users")
        admin = users.get(1) or self.env.ref("base.user_admin").id
        for ((table, key, att, *_rest), _data), rec in zip(batch, records):
            by_table[table].append((key, rec.id))
            audit.append((rec.id, att["create_date"], users.get(att["create_uid"], admin),
                          att["write_date"] or att["create_date"], users.get(att["write_uid"] or att["create_uid"], admin)))
        for table, pairs in by_table.items():
            self._bind_sql(table, "ir.attachment", pairs)
        self.env.flush_all()
        psycopg2.extras.execute_values(
            self.env.cr._obj,
            "UPDATE ir_attachment AS t SET create_date = v.cd, create_uid = v.cu, write_date = v.wd, write_uid = v.wu "
            "FROM (VALUES %s) AS v(rid, cd, cu, wd, wu) WHERE t.id = v.rid",
            audit, template="(%s, %s::timestamp, %s, %s::timestamp, %s)",
        )
        self.env.invalidate_all()
        self.stats["attachments_created"] += len(records)
        if self.commit:
            self.env.cr.commit()  # one batch at a time: a re-run resumes after the last committed batch
        _logger.info("attachments %s: %s created", self.year or "all", self.stats["attachments_created"])

    def _bind_sql(self, table, model, pairs):
        """Like Etl.bind, in SQL: 560.000 message bindings through the ORM would take hours."""
        if not pairs:
            return
        psycopg2.extras.execute_values(
            self.env.cr._obj,
            "INSERT INTO ir_model_data (module, name, model, res_id, noupdate) VALUES %s",
            [(XMLID_MODULE, f"{table}_{old}", model, new, True) for old, new in pairs],
        )
        self.etl.id_map(table).update(dict(pairs))

    # =============================================================== messages
    def _messages(self):
        where = "WHERE extract(year FROM coalesce(date, create_date)) = %s" if self.year else ""
        messages = self.etl.rows(
            f"""SELECT id, model, res_id, subject, body_text, body_html, subtype, state, email_from, email_to, email_cc,
                       coalesce(date, create_date) AS date, user_id, create_date, create_uid, write_date, write_uid
                FROM mail_message {where} ORDER BY coalesce(date, create_date), id""",
            (self.year,) if self.year else None,
        )
        done = self.etl.id_map("mail_message")
        users = self.etl.id_map("res_users")
        self.env.cr.execute("SELECT id, partner_id FROM res_users WHERE id = ANY(%s)", (list(users.values()),))
        user_partner = dict(self.env.cr.fetchall())
        admin = users.get(1) or self.env.ref("base.user_admin").id
        note = self.env.ref("mail.mt_note").id
        seen = set()
        unmapped = defaultdict(list)
        rows = []
        for msg in messages:
            text = (msg["body_text"] or "").strip()
            html = (msg["body_html"] or "").strip() if msg["subtype"] == "html" else ""
            key = (msg["model"], msg["res_id"], msg["date"], msg["user_id"], text or html)
            if msg["id"] in done:
                seen.add(key)  # a re-run must still recognise the copies of what is already there
                continue
            if not text and not html:
                self.stats["message_empty"] += 1
                self.etl.issue("message_empty", "mail_message", msg["id"], msg["model"] or "", "messaggio 6.1 senza testo: non importato")
                continue
            if msg["model"] not in MODELS:
                self.stats[f"message_model_not_migrated:{msg['model']}"] += 1
                unmapped[(msg["model"], "model")].append(msg["id"])
                continue
            table, model19 = MODELS[msg["model"]]
            res_id = self._target(table, msg["res_id"])
            if not res_id:
                self.stats[f"message_record_not_migrated:{msg['model']}"] += 1
                unmapped[(msg["model"], msg["res_id"])].append(msg["id"])
                continue
            if key in seen:
                # why: 6.1 wrote some state logs twice in the same second (two workflow writes): one is enough
                self.stats["message_duplicate"] += 1
                continue
            seen.add(key)
            sent = msg["state"] == "sent"
            if html:
                body = Markup(html)
            else:
                body = Markup("<p>%s</p>") % Markup("<br/>").join(escape(line) for line in text.splitlines())
            if sent and _clean(msg["email_cc"]):
                body = Markup("<p>Cc: %s</p>") % msg["email_cc"] + body
            kind = "email" if sent else ("notification" if STATE_LOG.search(text) else "comment")
            uid = users.get(msg["user_id"]) or users.get(msg["create_uid"])
            rows.append((
                model19, res_id, _clean(msg["subject"]), str(body), msg["date"], user_partner.get(uid) if uid else None,
                _clean(msg["email_from"]), _clean(msg["email_to"]) if sent else None, kind, note, True,
                f"<fo61-mail-message-{msg['id']}@openerp61>",
                msg["create_date"] or msg["date"], users.get(msg["create_uid"], admin),
                msg["write_date"] or msg["create_date"] or msg["date"], users.get(msg["write_uid"] or msg["create_uid"], admin),
                msg["id"],
            ))
        for (model61, res_id61), ids in unmapped.items():
            if res_id61 == "model":
                self.etl.issue("message_model_not_migrated", "mail_message", min(ids), model61 or "",
                               f"{len(ids)} messaggi su {model61}: modello non migrato, non importati")
            else:
                self.etl.issue("message_record_not_migrated", "mail_message", min(ids), f"{model61} {res_id61}",
                               f"{len(ids)} messaggi sul documento 6.1 {model61} {res_id61}, {self._why_missing(model61, res_id61)}: non importati")
        for start in range(0, len(rows), MSG_BATCH):
            self._insert_messages(rows[start:start + MSG_BATCH])
            if self.commit:
                self.env.cr.commit()
            _logger.info("messages %s: %s/%s", self.year or "all", start + MSG_BATCH, len(rows))
        self._link_message_files()

    def _insert_messages(self, rows):
        cr = self.env.cr._obj
        inserted = psycopg2.extras.execute_values(
            cr,
            """INSERT INTO mail_message (model, res_id, subject, body, date, author_id, email_from, outgoing_email_to,
                                         message_type, subtype_id, is_internal, message_id, create_date, create_uid,
                                         write_date, write_uid)
               VALUES %s RETURNING id, message_id""",
            [r[:-1] for r in rows],
            template="(%s, %s, %s, %s, %s::timestamp, %s, %s, %s, %s, %s, %s, %s, %s::timestamp, %s, %s::timestamp, %s)",
            page_size=len(rows), fetch=True,
        )
        by_message_id = {mid: new for new, mid in inserted}
        pairs = [(r[-1], by_message_id[r[11]]) for r in rows]
        self._bind_sql("mail_message", "mail.message", pairs)
        self.stats["messages_created"] += len(pairs)

    def _link_message_files(self):
        """The 1.148 invoice e-mails of 6.1 keep their attached PDF, like 19 shows a sent e-mail."""
        messages = self.etl.id_map("mail_message")
        files = self.etl.id_map("ir_attachment")
        pairs = {(messages[r["message_id"]], files[att_id])
                 for att_id, rels in self.message_files.items() for r in rels
                 if att_id in files and r["message_id"] in messages}
        if not pairs:
            return
        self.env.cr.execute("SELECT message_id, attachment_id FROM message_attachment_rel WHERE message_id = ANY(%s)",
                            ([p[0] for p in pairs],))
        pairs -= set(self.env.cr.fetchall())
        if pairs:
            psycopg2.extras.execute_values(self.env.cr._obj, "INSERT INTO message_attachment_rel (message_id, attachment_id) VALUES %s", list(pairs))
        self.stats["message_files_linked"] += len(pairs)

    # ================================================================= verify
    def _verify(self):
        """Counts and bytes per 6.1 model vs 19, messages per model, 5 sample files by checksum."""
        out = []
        cr = self.env.cr
        cr.execute(
            """SELECT d.name, a.res_model, a.file_size, a.checksum FROM ir_model_data d JOIN ir_attachment a ON a.id = d.res_id
               WHERE d.module = %s AND d.model = 'ir.attachment'""", (XMLID_MODULE,))
        imported = {}
        for name, model, size, checksum in cr.fetchall():
            imported[name] = (model, size or 0, checksum)
        src = self.etl.rows("SELECT id, coalesce(res_model, '(none)') AS res_model, file_size, store_fname FROM ir_attachment")
        fp_inv = defaultdict(list)
        for kind, column in (("out", "fatturapa_attachment_out_id"), ("in", "fatturapa_attachment_in_id")):
            for r in self.etl.rows(
                f"""SELECT i.id AS inv, f.ir_attachment_id AS att FROM account_invoice i
                    JOIN fatturapa_attachment_{kind} f ON f.id = i.{column}"""):  # kind/column are constants
                fp_inv[r["att"]].append(f"fatturapa_{kind}_invoice_{r['inv']}")
        per = defaultdict(lambda: [0, 0, 0, 0, 0])  # 6.1 count, 6.1 bytes, 19 count, 19 bytes, 19 bytes as stored
        samples = []
        for r in src:
            row = per[r["res_model"]]
            row[0] += 1
            row[1] += r["file_size"] or 0
            keys = fp_inv.get(r["id"]) or [f"ir_attachment_{r['id']}"]
            for key in keys:
                if key in imported:
                    row[2] += 1
                    row[3] += r["file_size"] or 0
                    row[4] += imported[key][1]
                    samples.append((r, key))
        out.append(["# attachments per 6.1 model", "61_count", "61_bytes", "19_count", "61_bytes_of_imported", "19_bytes"])
        for model, (c61, b61, c19, b61i, b19) in sorted(per.items(), key=lambda x: -x[1][0]):
            out.append([model, c61, b61, c19, b61i, b19])
        tot = [sum(v[i] for v in per.values()) for i in range(5)]
        out.append(["TOTAL", *tot])
        # 5 sample files: sha1 of the 6.1 file = checksum of the 19 attachment
        out.append(["# sample files", "6.1 id", "binding", "sha1 6.1", "checksum 19", "equal"])
        step = max(1, len(samples) // 5)
        for r, key in samples[::step][:5]:
            with open(os.path.join(FILESTORE, r["store_fname"]), "rb") as fh:
                sha = hashlib.sha1(fh.read()).hexdigest()
            out.append(["sample", r["id"], key, sha, imported[key][2], sha == imported[key][2]])
        # messages
        cr.execute(
            """SELECT m.model, m.message_type, count(*) FROM ir_model_data d JOIN mail_message m ON m.id = d.res_id
               WHERE d.module = %s AND d.model = 'mail.message' GROUP BY 1, 2""", (XMLID_MODULE,))
        msg19 = defaultdict(dict)
        for model, kind, count in cr.fetchall():
            msg19[model][kind] = count
        out.append(["# messages per 6.1 model", "61_count", "19_model", "19_comment", "19_notification", "19_email"])
        for r in self.etl.rows("SELECT model, count(*) AS n FROM mail_message GROUP BY 1 ORDER BY 2 DESC"):
            model19 = MODELS.get(r["model"], (None, "-"))[1]
            counts = msg19.get(model19, {})
            out.append([r["model"], r["n"], model19, counts.get("comment", 0), counts.get("notification", 0), counts.get("email", 0)])
        cr.execute("SELECT count(*) FROM message_attachment_rel r JOIN ir_model_data d ON d.res_id = r.message_id AND d.model = 'mail.message' AND d.module = %s",
                   (XMLID_MODULE,))
        out.append(["message_files_linked", cr.fetchone()[0]])
        path = os.path.join(self.etl.options.get("report_dir") or ".", "attachments_verify.tsv")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", newline="") as fh:
            csv.writer(fh, delimiter="\t").writerows(out)
        _logger.info("attachments verification → %s", path)
