#!/bin/bash
# Travaso da zero OpenERP 6.1 → Odoo 19 (SC Forniture Ospedaliere).
#
#   travaso.sh <dump_6.1> <db_19_destinazione> <cartella_report> [db_sorgente_6.1]
#
# Passi (ognuno con log e durata in <cartella_report>/logs e <cartella_report>/durate.tsv):
#   restore   dump 6.1 → db sorgente (saltato se il db sorgente esiste già: si riusa, è sola lettura)
#   install   crea il db 19 con i moduli dell'installato di riferimento (MODULES), lingua it_IT, senza demo
#   settings  configurazione ripetibile (fo_etl/settings.py), prima e dopo i documenti
#   ETL       partners … access (+ gli step A1-A9/D1-D13 di moduli_61_19.md, tools per ultimo), con --commit, per anno dove lo step lo supporta, poi il giro senza anno
#   verify    step verify + controlli finali (controlli_finali.sql)
#
# Si ferma al primo errore. Ripartibile: un passo finito lascia <cartella_report>/state/<passo>.done e non si
# rifà; uno step ETL interrotto riparte da dove era (gli step saltano i record con xmlid fo61 già presente).
# Variabili: W (workspace, default la macchina di sviluppo), YEARS (default 2014..anno corrente), MIN_FREE_GB (default 30), CONF, FORCE_RESTORE=1,
# STOP_AFTER=<passo> (si ferma dopo quel passo).
set -u
set -o pipefail

if [ $# -lt 3 ]; then
  sed -n '2,17p' "$0"
  exit 2
fi
DUMP=$1
DB=$2
REPORT=$(realpath -m "$3")
SRC=${4:-fornitureospedaliere61_travaso}

W=${W:-/home/carlo/PycharmProjects/odoo19}  # workspace: odoo/, .venv/, fornitureospedaliere/
PY=$W/.venv/bin/python
CONF=${CONF:-$W/etc/odoo_fornitureospedaliere.conf}
RUN=$W/fornitureospedaliere/migration/run.py
HERE=$(dirname "$(realpath "$0")")
YEARS=${YEARS:-$(seq 2014 "$(date +%Y)")}
MIN_FREE_GB=${MIN_FREE_GB:-30}
FILESTORE_ROOT=${FILESTORE_ROOT:-$HOME/.local/share/Odoo/filestore}

# moduli installati su fornitureospedaliere19_travaso6 (ir_module_module state='installed', 189, misurato il 03/12/2026: 0 differenze)
MODULES=account,account_add_gln,account_invoice_overdue_reminder,account_debit_note,account_due_list,account_edi_proxy_client,account_edi_ubl_cii,account_financial_report,account_financial_report_exclude_closing,account_fiscal_year,account_fiscal_year_closing,account_payment,account_payment_term_extension,account_qr_code_sepa,account_reconcile_oca,account_statement_base,account_statement_import_base,account_statement_import_camt,account_statement_import_file,account_statement_import_file_reconcile_oca,account_statement_import_sheet_file,account_tax_balance,account_usability,agreement,analytic,api_doc,auditlog,auth_passkey,auth_passkey_portal,auth_signup,auth_totp,auth_totp_mail,auth_totp_portal,barcodes,barcodes_gs1_nomenclature,base,base_geolocalize,base_iban,base_import,base_import_module,base_install_request,base_revision,base_setup,base_territory,base_tier_validation,base_vat,bus,certificate,contacts,date_range,date_range_account,delivery,delivery_carrier_partner,digest,fieldservice,fieldservice_account,fieldservice_agreement,fieldservice_equipment_stock,fieldservice_project,fieldservice_repair,fieldservice_sale,fieldservice_sale_stock,fieldservice_sign,fieldservice_stock,fieldservice_timesheet,fornitureospedaliere_base,fornitureospedaliere_report,google_gmail,hr,hr_expense,hr_homeworking,hr_hourly_cost,hr_org_chart,hr_skills,hr_timesheet,html_editor,http_routing,iap,iap_mail,l10n_it,l10n_it_abicab,l10n_it_account,l10n_it_account_vat_period_end_settlement,l10n_it_appointment_code,l10n_it_central_journal_reportlab,l10n_it_delivery_note,l10n_it_edi,l10n_it_edi_related_document,l10n_it_edi_sale,l10n_it_financial_statements_report,l10n_it_fiscalcode_sale,l10n_it_riba_oca,l10n_it_stock_ddt,l10n_it_vat_registries,mail,mail_bot,mail_bot_hr,microsoft_outlook,mrp,mrp_account,mrp_repair,onboarding,partner_autocomplete,partner_vat_unique,payment,payment_custom,phone_validation,portal,portal_rating,privacy_lookup,product,product_brand,product_manufacturer,project,project_account,project_hr_expense,project_hr_skills,project_mrp,project_mrp_account,project_mrp_sale,project_purchase,project_purchase_stock,project_sale_expense,project_sms,project_stock,project_stock_account,project_todo,purchase,purchase_edi_ubl_bis3,purchase_mrp,purchase_product_template_tags,purchase_repair,purchase_request,purchase_stock,rating,repair,report_xlsx,report_xlsx_helper,resource,resource_mail,rpc,sale,sale_edi_ubl,sale_expense,sale_expense_margin,sale_management,sale_margin,sale_mrp,sale_mrp_bom,sale_order_revision,sale_order_type,sale_pdf_quote_builder,sale_project,sale_project_stock,sale_project_stock_account,sale_purchase,sale_purchase_project,sale_purchase_stock,sale_service,sale_sms,sale_stock,sale_stock_margin,sale_tier_validation,sale_timesheet,sale_timesheet_margin,sales_team,server_action_mass_edit,sign_oca,sms,snailmail,snailmail_account,spreadsheet,spreadsheet_account,spreadsheet_dashboard,spreadsheet_dashboard_account,spreadsheet_dashboard_hr_expense,spreadsheet_dashboard_hr_timesheet,spreadsheet_dashboard_sale,spreadsheet_dashboard_sale_timesheet,spreadsheet_dashboard_stock_account,stock,stock_account,stock_delivery,stock_sms,uom,utm,web,web_hierarchy,web_responsive,web_tour,web_unsplash

mkdir -p "$REPORT/logs" "$REPORT/state"
DURATE=$REPORT/durate.tsv
[ -f "$DURATE" ] || printf "passo\tinizio\tfine\tsecondi\tesito\n" > "$DURATE"

say() { echo "[$(date +%H:%M:%S)] $*"; }

check_disk() {
  local free
  free=$(df -BG --output=avail "$FILESTORE_ROOT" 2>/dev/null | tail -1 | tr -dc '0-9')
  if [ -n "$free" ] && [ "$free" -lt "$MIN_FREE_GB" ]; then
    say "STOP: spazio libero ${free} GB < ${MIN_FREE_GB} GB"
    exit 3
  fi
}

# step <nome> <comando...>: salta se già fatto, altrimenti esegue con log e durata; al primo errore esce
step() {
  local name=$1
  shift
  if [ -f "$REPORT/state/$name.done" ]; then
    say "$name: già fatto, salto"
    return 0
  fi
  check_disk
  local log=$REPORT/logs/$name.log start end status
  start=$(date +%s)
  say "$name: avvio (log $log)"
  "$@" >> "$log" 2>&1
  status=$?
  end=$(date +%s)
  printf "%s\t%s\t%s\t%s\t%s\n" "$name" "$(date -d @"$start" '+%F %T')" "$(date -d @"$end" '+%F %T')" $((end - start)) \
    "$([ $status -eq 0 ] && echo ok || echo "ERRORE $status")" >> "$DURATE"
  if [ $status -ne 0 ]; then
    say "$name: ERRORE (exit $status) dopo $((end - start)) s. Ultime righe:"
    tail -15 "$log"
    exit $status
  fi
  grep -hE "step .* (COMMITTED|rolled back)" "$log" | tail -1
  touch "$REPORT/state/$name.done"
  say "$name: ok in $((end - start)) s"
  if [ "$name" = "${STOP_AFTER:-}" ]; then say "fermo dopo $name (STOP_AFTER)"; exit 0; fi
}

etl() {  # etl <step> [anno]
  local args=(-c "$CONF" -d "$DB" --source "$SRC" --step "$1" --commit --report-dir "$REPORT")
  [ -n "${2:-}" ] && args+=(--year "$2")
  "$PY" "$RUN" "${args[@]}"
}

db_exists() { [ "$(psql -d postgres -Atc "SELECT 1 FROM pg_database WHERE datname = '$1'")" = 1 ]; }

do_restore() {
  if db_exists "$SRC" && [ "${FORCE_RESTORE:-0}" != 1 ]; then
    echo "db sorgente $SRC già presente: riusato (sola lettura). FORCE_RESTORE=1 per rifarlo da $DUMP"
    return 0
  fi
  [ -f "$DUMP" ] || { echo "dump $DUMP non trovato"; return 1; }
  db_exists "$SRC" && { echo "FORCE_RESTORE con $SRC presente: cancellalo prima (dropdb $SRC)"; return 1; }
  createdb "$SRC" && pg_restore --no-owner --no-privileges -j 4 -d "$SRC" "$DUMP"
  local rc=$?
  # pg_restore esce 1 anche per i soli avvisi (ruoli 6.1 assenti): conta che le tabelle chiave ci siano
  [ "$(psql -d "$SRC" -Atc "SELECT count(*) FROM account_invoice")" -gt 0 ] || return 1
  echo "pg_restore exit $rc (avvisi ammessi), account_invoice presenti"
}

do_install() {
  if db_exists "$DB"; then
    echo "il db $DB esiste già e l'install non risulta finito: cancellalo (dropdb $DB) e riparti"
    return 1
  fi
  "$PY" "$W/odoo/odoo-bin" -c "$CONF" -d "$DB" --db-filter="^$DB\$" -i "$MODULES" \
    --load-language=it_IT --without-demo=True --stop-after-init --no-http
  local missing
  missing=$(psql -d "$DB" -Atc "SELECT string_agg(m, ',') FROM unnest(string_to_array('$MODULES', ',')) m
                                 WHERE m NOT IN (SELECT name FROM ir_module_module WHERE state = 'installed')")
  [ -z "$missing" ] || { echo "moduli non installati: $missing"; return 1; }
  echo "installati: $(psql -d "$DB" -Atc "SELECT count(*) FROM ir_module_module WHERE state = 'installed'")"
}

T0=$(date +%s)
say "travaso: dump $DUMP → sorgente $SRC → db $DB, report $REPORT"
step 01_restore do_restore
step 02_install do_install
step 03_settings etl settings
step 04_partners etl partners
step 05_products etl products
step 05b_price_history etl price_history
step 06_equipment etl equipment
step 07_accounts etl accounts
step 08_taxes etl taxes
step 09_stamp etl stamp
for y in $YEARS; do step "10_invoices_$y" etl invoices "$y"; done
for y in $YEARS; do step "11_moves_$y" etl moves "$y"; done
step 12_reconcile etl reconcile
step 12a_closings etl closings
step 12b_fiscal_years etl fiscal_years
step 12c_statements etl statements
step 12d_credit_calls etl credit_calls
for y in $YEARS; do step "13_purchases_$y" etl purchases "$y"; done
step 13_purchases_all etl purchases
for y in $YEARS; do step "14_sales_$y" etl sales "$y"; done
step 14_sales_all etl sales
for y in $YEARS; do step "15_pickings_$y" etl pickings "$y"; done
step 15_pickings_all etl pickings
step 16_contracts_before etl contracts
for y in $YEARS; do step "17_repairs_$y" etl repairs "$y"; done
step 17_repairs_all etl repairs
step 18_contracts_after etl contracts
step 18b_sales_extra etl sales_extra
for y in $YEARS; do step "19_attachments_$y" etl attachments "$y"; done
step 19_attachments_all etl attachments
step 20_complete etl complete
step 20b_riba_history etl riba_history
step 20c_vat_settlements etl vat_settlements
step 21_access etl access
step 21b_partners_extra etl partners_extra
step 21c_expenses etl expenses
step 21d_flows etl flows
step 21e_sales_status etl sales_status
step 22_settings_after etl settings
step 22b_tools etl tools
step 23_verify etl verify
step 24_controlli psql -d "$DB" -v ON_ERROR_STOP=1 -f "$HERE/controlli_finali.sql"
say "travaso finito in $(( ($(date +%s) - T0) / 60 )) min di questo giro; durate in $DURATE"
