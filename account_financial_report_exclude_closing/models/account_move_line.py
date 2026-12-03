from odoo import api, models
from odoo.fields import Domain

# Context key set by the financial reports when «Exclude closing entries» is on.
EXCLUDE_CLOSING_KEY = "afr_exclude_closing_moves"


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    def _exclude_closing_domain(self, domain):
        if self.env.context.get(EXCLUDE_CLOSING_KEY):
            return Domain.AND([domain or [], [("move_id.fyc_id", "=", False)]])
        return domain

    # why: the reports read journal items through many domain builders, searches and read_groups; filtering
    # search_fetch (search, search_read) and _read_group (formatted_read_group) covers all of them. Not _search:
    # the ORM also uses it for the access check when reading records, and a closing line read by id (an open item
    # reconciled with it) would then be refused as an access error.
    @api.model
    def search_fetch(self, domain, field_names=None, *args, **kwargs):
        return super().search_fetch(self._exclude_closing_domain(domain), field_names, *args, **kwargs)

    @api.model
    def _read_group(self, domain, *args, **kwargs):
        return super()._read_group(self._exclude_closing_domain(domain), *args, **kwargs)
