# odoo shell -d <db_19> < password_provvisorie.py   (variabile FO_PASSWORD_FILE: dove scrivere l'elenco)
# Carlo, 02/12/2026: primo accesso con una password provvisoria per utente, da comunicare a mano e cambiare da
# Preferenze › Sicurezza › Cambia password. Gli hash della 6.1 non valgono in 19.
# Il file si crea con permessi 600, fuori dal repo; non si stampa nessuna password. Ripetibile: rigenera tutte.
import os
import secrets
import string

path = os.environ["FO_PASSWORD_FILE"]
alphabet = string.ascii_letters + string.digits
users = env["res.users"].search([("share", "=", False), ("active", "=", True), ("id", "!=", env.ref("base.user_root").id)])
fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w") as out:
    out.write("login\tnome\tpassword provvisoria\n")
    for user in users:
        password = "".join(secrets.choice(alphabet) for _i in range(12))
        user.password = password
        out.write(f"{user.login}\t{user.name}\t{password}\n")
env.cr.commit()
print(f"{len(users)} password provvisorie scritte in {path} (permessi 600)")
