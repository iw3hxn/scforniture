"""Step «stamp»: re-apply the 6.1 create/write dates and users to every record already migrated.

Needed once for the steps run before the stamp existed (01/12/2026); harmless to repeat.
The default 6.1 addresses are bound to their company partner: res_partner runs last so the partner keeps the
partner's own dates.
"""

from .common import XMLID_MODULE

LAST = ["res_partner"]


class StampStep:
    def __init__(self, etl):
        self.etl = etl
        self.env = etl.env

    def run(self):
        self.env.cr.execute(
            "SELECT name, model, res_id FROM ir_model_data WHERE module = %s ORDER BY id", (XMLID_MODULE,)
        )
        groups = {}
        for name, model, res_id in self.env.cr.fetchall():
            table, _sep, old = name.rpartition("_")
            if old.isdigit():
                groups.setdefault((table, model), []).append((int(old), res_id))
        order = sorted(groups, key=lambda key: (key[0] in LAST, key[0]))
        for table, model in order:
            self.etl.stamp(table, model, groups[(table, model)])
