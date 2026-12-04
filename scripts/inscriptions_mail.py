"""
Crée (ou recrédite) des comptes utilisateurs à partir des mails d'adhésion Yapla reçus
sur la boîte contact@larmoirecommune.fr.

Format du mail (sujet InfosAdhesionApp), une valeur par ligne :
  Nouvelle adhésion validée :
  Prénom / Nom / email / téléphone / date de fin / type d'adhésion ("2 - Standard") / date d'adhésion

Pour chaque mail trouvé dans le dossier source :
  1. extrait prénom, nom (obligatoires), email, téléphone, type d'adhésion et dates,
  2. appelle POST /integrations/adhesion avec un mot de passe temporaire "prénomJJMM" (minuscules, sans accent ni tiret)
     (ex. clement0412 pour une adhésion le 4 décembre). Côté API :
       - compte inexistant  -> création, avec les droits et crédits du type d'adhésion,
       - compte existant    -> réadhésion : crédits remis à 60 (0 pour "4 - Ateliers / Soutien"),
                               mot de passe inchangé,
  3. déplace le mail dans le dossier "mail inscription traités"
     (un mail sans nom/prénom ou sans adresse reste en place et est signalé).

Types d'adhésion : 1 - Solidaire, 2 - Standard, 3 - Bienfaiteur·ice / Structure (60 crédits),
4 - Ateliers / Soutien (0 crédit, application accessible).

Variables d'environnement :
  MAIL_USER        adresse de la boîte (ex: contact@larmoirecommune.fr)
  MAIL_PASS        mot de passe d'APPLICATION Google (pas le mot de passe normal)
  ADHESION_API_KEY clé partagée avec le backend (même valeur que dans son .env)
  MAIL_IMAP_HOST   défaut: imap.gmail.com
  API_URL          défaut: http://localhost:8000
  SOURCE_FOLDER    défaut: "Numérique/Adhésion" (libellé Gmail où Yapla range les adhésions)
  SUBJECT_PATTERN  regex du sujet des mails d'adhésion, défaut: InfosAdhesionApp
  SENDER_PATTERN   regex optionnelle sur l'expéditeur (ex: "yapla")
  PROCESSED_FOLDER défaut: "mail inscription traités"

Usage :
  python scripts/inscriptions_mail.py --dry-run     # n'écrit rien, affiche ce qui serait fait
  python scripts/inscriptions_mail.py               # exécute vraiment
"""
import argparse
import base64
import email
import html
import imaplib
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime
from email.header import decode_header, make_header

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from membership import generate_temp_password  # noqa: E402  (module sans dépendance, partagé avec l'API)

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
# Adresses qui ne sont jamais celle de la personne inscrite.
IGNORED_EMAIL_RE = re.compile(r"(larmoirecommune\.fr|yapla\.|no-?reply|noreply)", re.I)
PHONE_RE = re.compile(r"^\+?[\d .()\-]{8,}$")
TYPE_RE = re.compile(r"^[1-4]\s*-\s*\S")
DATE_RE = re.compile(r"^(\d{2})-(\d{2})-(\d{4})$")


def imap_utf7(name):
    """Encode un nom de dossier en UTF-7 modifié (RFC 3501) pour les accents."""
    out, buf = [], []

    def flush():
        if buf:
            raw = "".join(buf).encode("utf-16-be")
            out.append("&" + base64.b64encode(raw).decode().rstrip("=").replace("/", ",") + "-")
            buf.clear()

    for ch in name:
        if 0x20 <= ord(ch) <= 0x7E:
            flush()
            out.append("&-" if ch == "&" else ch)
        else:
            buf.append(ch)
    flush()
    return "".join(out)


def decode(value):
    return str(make_header(decode_header(value or "")))


def body_text(msg):
    parts = []
    for part in msg.walk():
        if part.get_content_maintype() != "text":
            continue
        payload = part.get_payload(decode=True)
        if payload is None:
            continue
        text = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
        if part.get_content_subtype() == "html":
            text = re.sub(r"<[^>]+>", "\n", text)
            text = html.unescape(text).replace("\xa0", " ")
        elif "link.yapla.com" in text:
            continue  # partie texte de repli ("cliquez sur le lien"), sans information
        parts.append(text)
    return "\n".join(parts)


def _clean(line):
    return line.strip().strip('"“”').strip()


def _date(line):
    m = DATE_RE.match(line)
    if not m:
        return None
    try:
        return datetime(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    except ValueError:
        return None


def _is_name(value):
    return bool(value) and "@" not in value and not value.endswith(":") and not DATE_RE.match(value) \
        and not PHONE_RE.match(value)


def parse_lines(lines):
    """Retourne (info, None) ou (None, raison) si le mail n'est pas exploitable.
    Nom et prénom sont obligatoires."""
    lines = [l for l in (_clean(l) for l in lines) if l]
    for idx, line in enumerate(lines):
        if not (EMAIL_RE.fullmatch(line) and not IGNORED_EMAIL_RE.search(line)):
            continue
        if idx < 2:
            return None, "nom/prénom introuvables avant l'adresse"
        prenom, nom = lines[idx - 2], lines[idx - 1]
        if not (_is_name(prenom) and _is_name(nom)):
            return None, f"nom/prénom invalides ({prenom!r}, {nom!r})"
        info = {"email": line.lower(), "prenom": prenom, "nom": nom,
                "telephone": None, "type_adhesion": None, "dates": []}
        for extra in lines[idx + 1:]:
            if extra.lower().startswith("mot de passe"):
                break  # le mot de passe du mail n'est pas utilisé : il est généré ici
            if _date(extra):
                info["dates"].append(_date(extra))
            elif info["type_adhesion"] is None and TYPE_RE.match(extra):
                info["type_adhesion"] = extra
            elif info["telephone"] is None and PHONE_RE.match(extra) and len(re.sub(r"\D", "", extra)) >= 8:
                info["telephone"] = re.sub(r"[ .()\-]", "", extra)
        dates = sorted(info.pop("dates"))
        info["date_debut"] = dates[0] if dates else None
        info["date_fin"] = dates[-1] if len(dates) > 1 else None
        return info, None
    return None, "adresse introuvable"


def parse_signup(msg):
    return parse_lines(body_text(msg).splitlines())


def register(api_url, api_key, info):
    """Appelle l'API : crée le compte ou, s'il existe, remet ses crédits à jour. Retourne 'created' ou 'recredited'."""
    when = info["date_debut"] or datetime.now()
    payload = {
        "email": info["email"], "prenom": info["prenom"], "nom": info["nom"],
        "telephone": info["telephone"], "type_adhesion": info["type_adhesion"],
        "adhesion_fin": info["date_fin"].isoformat() if info["date_fin"] else None,
        "password": generate_temp_password(info["prenom"], when),
    }
    req = urllib.request.Request(
        f"{api_url.rstrip('/')}/integrations/adhesion", data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "X-Adhesion-Key": api_key}, method="POST",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read())["status"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    user, password = os.environ.get("MAIL_USER"), os.environ.get("MAIL_PASS")
    if not user or not password:
        sys.exit("MAIL_USER et MAIL_PASS sont requis")
    api_key = os.environ.get("ADHESION_API_KEY")
    if not api_key and not args.dry_run:
        sys.exit("ADHESION_API_KEY est requis")
    host = os.environ.get("MAIL_IMAP_HOST", "imap.gmail.com")
    api_url = os.environ.get("API_URL", "http://localhost:8000")
    subject_re = re.compile(os.environ.get("SUBJECT_PATTERN", r"InfosAdhesionApp"), re.I)
    source = '"' + imap_utf7(os.environ.get("SOURCE_FOLDER", "Numérique/Adhésion")) + '"'
    sender_pattern = os.environ.get("SENDER_PATTERN")
    sender_re = re.compile(sender_pattern, re.I) if sender_pattern else None
    folder = '"' + imap_utf7(os.environ.get("PROCESSED_FOLDER", "mail inscription traités")) + '"'

    imap = imaplib.IMAP4_SSL(host, 993)
    imap.login(user, password)
    if not args.dry_run:
        imap.create(folder)  # sans effet si le dossier existe déjà
    status, _ = imap.select(source)
    if status != "OK":
        sys.exit("Dossier source introuvable (SOURCE_FOLDER)")
    _, data = imap.uid("search", None, "ALL")
    uids = data[0].split()
    print(f"{len(uids)} mail(s) dans le dossier source")

    for uid in uids:
        _, d = imap.uid("fetch", uid, "(BODY.PEEK[])")
        msg = email.message_from_bytes(d[0][1])
        subject, sender = decode(msg["Subject"]), decode(msg["From"])
        if not subject_re.search(subject) or (sender_re and not sender_re.search(sender)):
            continue
        info, reason = parse_signup(msg)
        if not info:
            print(f"[ignoré] {reason} : {subject!r}")
            continue
        label = (f"{info['email']} ({info['prenom']} {info['nom']}, {info['telephone'] or 'sans tél.'}, "
                 f"{info['type_adhesion'] or 'type ?'})")
        if args.dry_run:
            print(f"[dry-run] inscrirait ou recréditerait {label} puis déplacerait le mail")
            continue
        try:
            result = register(api_url, api_key, info)
        except Exception as e:  # le mail reste dans le dossier source pour un nouvel essai
            print(f"[erreur] {info['email']} : {e}")
            continue
        print(f"[{result}] {label}")
        imap.uid("copy", uid, folder)
        imap.uid("store", uid, "+FLAGS", r"(\Deleted)")
    if not args.dry_run:
        imap.expunge()
    imap.logout()


if __name__ == "__main__":
    main()
