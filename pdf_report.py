"""Rapport PDF des statistiques (fpdf2, polices de base : texte en latin-1)."""
import io
import os
from typing import Dict, List

from fpdf import FPDF
from PIL import Image

MINT = (16, 185, 129)
DARK = (6, 95, 70)
GREY = (107, 114, 128)
ORANGE = (245, 158, 11)


def _t(text) -> str:
    """Les polices de base ne gèrent que le latin-1 : on remplace le reste."""
    return str(text).encode("latin-1", "replace").decode("latin-1")


class _Report(FPDF):
    def footer(self):
        self.set_y(-12)
        self.set_font("Helvetica", "I", 8)
        self.set_text_color(*GREY)
        self.cell(0, 8, _t(f"L'Armoire Commune - page {self.page_no()}"), align="C")


def _title(pdf: FPDF, text: str):
    pdf.ln(4)
    pdf.set_font("Helvetica", "B", 13)
    pdf.set_text_color(*DARK)
    pdf.cell(0, 8, _t(text), new_x="LMARGIN", new_y="NEXT")
    pdf.set_draw_color(*MINT)
    pdf.line(pdf.l_margin, pdf.get_y(), pdf.w - pdf.r_margin, pdf.get_y())
    pdf.ln(2)


def _rows(pdf: FPDF, rows: List[tuple]):
    pdf.set_text_color(40, 40, 40)
    for label, value in rows:
        pdf.set_font("Helvetica", "", 11)
        pdf.cell(125, 7, _t(label))
        pdf.set_font("Helvetica", "B", 11)
        pdf.cell(0, 7, _t(value), align="R", new_x="LMARGIN", new_y="NEXT")


def _bar_chart(pdf: FPDF, title: str, labels: List[str], series: List[tuple], height: float = 42):
    """Histogramme groupé : une barre par série et par abscisse (temps)."""
    if pdf.get_y() + height + 24 > pdf.h - 20:
        pdf.add_page()
    pdf.set_font("Helvetica", "B", 11)
    pdf.set_text_color(40, 40, 40)
    pdf.cell(0, 7, _t(title), new_x="LMARGIN", new_y="NEXT")

    x0, width = pdf.l_margin + 8, pdf.w - pdf.l_margin - pdf.r_margin - 8
    y_base = pdf.get_y() + height
    peak = max([1] + [v for _, _, values in series for v in values])

    pdf.set_draw_color(220, 220, 220)
    pdf.line(x0, y_base, x0 + width, y_base)
    pdf.set_font("Helvetica", "", 7)
    pdf.set_text_color(*GREY)
    pdf.text(pdf.l_margin, pdf.get_y() + 3, _t(str(peak)))
    pdf.text(pdf.l_margin, y_base, "0")

    n = len(labels)
    slot = width / n
    bar_w = slot * 0.8 / len(series)
    step = max(1, n // 12)  # étiquettes en abscisse espacées
    for i, label in enumerate(labels):
        for j, (_, color, values) in enumerate(series):
            h = height * values[i] / peak
            if h > 0:
                pdf.set_fill_color(*color)
                pdf.rect(x0 + i * slot + slot * 0.1 + j * bar_w, y_base - h, bar_w, h, style="F")
        if i % step == 0:
            pdf.set_text_color(*GREY)
            pdf.text(x0 + i * slot, y_base + 4, _t(label))

    # légende
    pdf.set_y(y_base + 6)
    pdf.set_font("Helvetica", "", 8)
    for name, color, _ in series:
        pdf.set_fill_color(*color)
        pdf.rect(pdf.get_x() + 1, pdf.get_y() + 1.5, 3, 3, style="F")
        pdf.set_x(pdf.get_x() + 6)
        pdf.set_text_color(40, 40, 40)
        pdf.cell(34, 6, _t(name))
    pdf.ln(8)


def build_pdf(stats: Dict) -> bytes:
    snap, act, series = stats["snapshot"], stats["activite"], stats["series"]
    pdf = _Report()
    pdf.set_auto_page_break(auto=True, margin=18)
    pdf.add_page()

    pdf.set_font("Helvetica", "B", 20)
    pdf.set_text_color(*DARK)
    pdf.cell(0, 12, _t("L'Armoire Commune - Statistiques"), new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 11)
    pdf.set_text_color(*GREY)
    pdf.cell(
        0, 7,
        _t(f"Période : {stats['periode_label']} (du {stats['debut']} au {stats['fin']})"),
        new_x="LMARGIN", new_y="NEXT",
    )
    pdf.cell(0, 7, _t(f"Généré le {stats['genere_le']}"), new_x="LMARGIN", new_y="NEXT")

    _title(pdf, "Activité sur la période")
    _rows(pdf, [
        ("Objets réservés (réservations)", act["reservations"]),
        ("Semaines réservées", act["semaines_reservees"]),
        ("Crédits consommés", act["credits_consommes"]),
        ("Objets rendus", act["objets_rendus"]),
        ("Annulations", f"{act['annulations']} ({act['taux_annulation']} %)"),
        ("Objets différents réservés", act["objets_distincts_reserves"]),
        ("Emprunteurs actifs", act["emprunteurs_actifs"]),
        ("Nouveaux inscrits", act["nouveaux_inscrits"]),
    ])

    _title(pdf, "Économies réalisées par les emprunts")
    _rows(pdf, [
        ("Prix d'achat neuf économisé", f"{act['prix_economise_eur']:.2f} EUR"),
        ("CO2 de fabrication évité", f"{act['co2_economise_kg']:.2f} kg CO2e"),
        ("Emprunts sans estimation (comptés 0)", act["objets_sans_estimation"]),
    ])
    pdf.set_font("Helvetica", "I", 8)
    pdf.set_text_color(*GREY)
    pdf.cell(
        0, 5, _t("Un objet compte une fois par emprunteur sur la période ; adhésions non déduites."),
        new_x="LMARGIN", new_y="NEXT",
    )

    _title(pdf, "État actuel")
    _rows(pdf, [
        ("Utilisateurs inscrits", snap["utilisateurs_inscrits"]),
        ("Points relais", snap["points_relais"]),
        ("Objets au catalogue", snap["objets_total"]),
        ("Objets actuellement empruntés", snap["objets_empruntes"]),
        ("Objets en vérification (révision)", snap["objets_en_verification"]),
        ("Objets en maintenance", snap["objets_en_maintenance"]),
        ("Objets en retard", snap["objets_en_retard"]),
        ("Lieux de retrait", snap["lieux"]),
        ("Réservations en cours", snap["reservations_en_cours"]),
    ])
    for s in snap["reservations_par_statut"]:
        pdf.set_font("Helvetica", "", 9)
        pdf.set_text_color(*GREY)
        pdf.cell(10)
        pdf.cell(115, 5, _t(s["label"]))
        pdf.cell(0, 5, _t(s["nombre"]), align="R", new_x="LMARGIN", new_y="NEXT")

    _title(pdf, "Évolution dans le temps")
    _bar_chart(pdf, "Réservations et retours", series["labels"], [
        ("Réservations", MINT, series["reservations"]),
        ("Retours", ORANGE, series["retours"]),
    ])

    if act["top_objets"]:
        _title(pdf, "Objets les plus réservés")
        _rows(pdf, [(o["nom"], o["reservations"]) for o in act["top_objets"]])
    if act["par_categorie"]:
        _title(pdf, "Réservations par catégorie")
        _rows(pdf, [(c["nom"], c["reservations"]) for c in act["par_categorie"]])
    if act["par_lieu"]:
        _title(pdf, "Réservations par lieu de retrait")
        _rows(pdf, [(l["nom"], l["reservations"]) for l in act["par_lieu"]])

    return bytes(pdf.output())


def build_retraits_pdf(groups: List[Dict], generated_at) -> bytes:
    """Récap des retraits à préparer : une page (au moins) par lieu, tableau avec colonne d'émargement."""
    pdf = _Report(orientation="L", format="A4")
    pdf.set_auto_page_break(auto=True, margin=18)
    if not groups:
        pdf.add_page()
        pdf.set_font("Helvetica", "B", 16)
        pdf.set_text_color(*DARK)
        pdf.cell(0, 10, _t("Aucune réservation en préparation"), new_x="LMARGIN", new_y="NEXT")
    widths = (60, 50, 62, 32, 28, 45)  # total 277 mm (A4 paysage, marges 10)
    heads = ("Objet", "Emprunteur", "Email", "Téléphone", "Retour avant", "Émargement")
    for g in groups:
        pdf.add_page()
        pdf.set_font("Helvetica", "B", 18)
        pdf.set_text_color(*DARK)
        pdf.cell(0, 10, _t(f"Retraits - {g['lieu']}"), new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", "", 10)
        pdf.set_text_color(*GREY)
        sub = f"{g['adresse']} - " if g["adresse"] else ""
        pdf.cell(0, 6, _t(f"{sub}{len(g['lignes'])} objet(s) - généré le {generated_at:%d/%m/%Y %H:%M}"),
                 new_x="LMARGIN", new_y="NEXT")
        pdf.ln(3)

        def header():
            pdf.set_font("Helvetica", "B", 10)
            pdf.set_fill_color(*MINT)
            pdf.set_text_color(255, 255, 255)
            for w, h in zip(widths, heads):
                pdf.cell(w, 8, _t(h), border=1, fill=True)
            pdf.ln()

        header()
        pdf.set_text_color(40, 40, 40)
        for l in g["lignes"]:
            if pdf.get_y() + 12 > pdf.h - 18:
                pdf.add_page()
                header()
                pdf.set_text_color(40, 40, 40)
            pdf.set_font("Helvetica", "", 10)
            cells = (
                l["objet"], f"{l['prenom']} {l['nom']}".strip(), l["email"], l["telephone"],
                l["date_fin"].strftime("%d/%m/%Y"), "",
            )
            for w, c in zip(widths, cells):
                text = _t(c)
                while text and pdf.get_string_width(text) > w - 2:  # tronque plutôt que déborder
                    text = text[:-1]
                pdf.cell(w, 12, text, border=1)
            pdf.ln()
    return bytes(pdf.output())


CONTACT_MAIL = "contact@larmoirecommune.fr"
CONTACT_TEL = "06 49 50 39 25"
LOGO_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "logo_armoire.png")
TEAL = (13, 107, 120)


class _Catalogue(FPDF):
    """Page portrait A4 : numéro en haut à droite, coordonnées de l'association en pied de page."""

    def header(self):
        self.set_font("Helvetica", "", 8)
        self.set_text_color(40, 40, 40)
        self.set_xy(self.w - self.r_margin - 20, 6)
        self.cell(20, 4, str(self.page_no()), align="R")

    def footer(self):
        self.set_y(-22)
        self.set_text_color(40, 40, 40)
        self.set_font("Helvetica", "U", 9)
        self.set_text_color(30, 90, 200)
        self.cell(0, 5, CONTACT_MAIL, align="C", new_x="LMARGIN", new_y="NEXT", link=f"mailto:{CONTACT_MAIL}")
        self.set_text_color(40, 40, 40)
        self.set_font("Helvetica", "", 9)
        self.cell(0, 5, CONTACT_TEL, align="C", new_x="LMARGIN", new_y="NEXT")
        self.cell(0, 5, "Photos non contractuelles", align="C")


def _photo(path, max_px: int = 450):
    """Photo réduite (JPEG en mémoire) et sa taille d'origine ; None si absente ou illisible."""
    if not path or not os.path.isfile(path):
        return None
    try:
        with Image.open(path) as im:
            im = im.convert("RGB")
            im.thumbnail((max_px, max_px))
            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=78)
            buf.seek(0)
            return buf, im.size
    except Exception:
        return None


def _qr_png(objet_id: int) -> io.BytesIO:
    """QR code de l'objet (format lu par le scanner de l'app : armoirecommune://objet/{id})."""
    import segno
    buf = io.BytesIO()
    segno.make(f"armoirecommune://objet/{objet_id}", error="m").save(buf, kind="png", scale=8, border=1)
    buf.seek(0)
    return buf


def build_catalogue_pdf(categories: List[Dict], generated_at=None) -> bytes:
    """Catalogue visuel : une section par catégorie, grille 3 x 3 (photo + nom) par page, logo en en-tête.

    `categories` : [{"nom": str, "objets": [{"nom": str, "image_path": Optional[str], ...}]}]
    Chaque objet n'apparaît qu'une fois (la répartition par catégorie est faite par l'appelant).
    """
    pdf = _Catalogue(orientation="P", format="A4")
    pdf.set_auto_page_break(auto=False)
    pdf.set_margins(10, 10, 10)
    cols, rows = 3, 3
    cell_w, cell_h = (pdf.w - 20) / cols, 72.0
    top = 48.0
    img_h, pad = 50.0, 3.0

    def page_header(titre: str):
        pdf.add_page()
        pdf.set_font("Helvetica", "B", 26)
        pdf.set_text_color(*TEAL)
        pdf.set_xy(10, 20)
        pdf.cell(pdf.w - 20, 14, _t(titre), align="C")
        if os.path.isfile(LOGO_PATH):
            pdf.image(LOGO_PATH, x=pdf.w - 10 - 42, y=12, w=42)

    total = sum(len(c["objets"]) for c in categories)
    if not total:
        page_header("Catalogue")
        pdf.set_xy(10, 60)
        pdf.set_font("Helvetica", "", 12)
        pdf.set_text_color(40, 40, 40)
        pdf.cell(0, 10, _t("Aucun objet au catalogue"), align="C")
        return bytes(pdf.output())

    per_page = cols * rows
    for c in categories:
        objets = c["objets"]
        for start in range(0, len(objets), per_page):
            page_header(c["nom"])
            chunk = objets[start:start + per_page]
            n_rows = -(-len(chunk) // cols)
            for r in range(n_rows):
                for k in range(cols):
                    idx = r * cols + k
                    x, y = 10 + k * cell_w, top + r * cell_h
                    pdf.set_draw_color(0, 0, 0)
                    pdf.set_line_width(0.2)
                    pdf.rect(x, y, cell_w, cell_h)
                    if idx >= len(chunk):
                        continue
                    o = chunk[idx]
                    photo = _photo(o.get("image_path"))
                    qr_size = 18.0
                    has_qr = o.get("id") is not None
                    box_w, box_h = cell_w - 2 * pad - (qr_size + 2 if has_qr else 0), img_h
                    if photo:
                        buf, (iw, ih) = photo
                        ratio = min(box_w / iw, box_h / ih)
                        w, h = iw * ratio, ih * ratio
                        pdf.image(buf, x=x + pad + (box_w - w) / 2, y=y + pad + (box_h - h) / 2, w=w, h=h)
                    else:
                        pdf.set_font("Helvetica", "I", 8)
                        pdf.set_text_color(*GREY)
                        pdf.set_xy(x + pad, y + pad + box_h / 2 - 2)
                        pdf.cell(box_w, 4, _t("Pas de photo"), align="C")
                    if has_qr:
                        pdf.image(_qr_png(o["id"]), x=x + cell_w - pad - qr_size, y=y + pad, w=qr_size, h=qr_size)
                    pdf.set_font("Helvetica", "", 9)
                    pdf.set_text_color(40, 40, 40)
                    nom = _t(o["nom"])
                    while len(nom) > 1 and pdf.get_string_width(nom) > 3 * (cell_w - 2 * pad) - 6:
                        nom = nom[:-2] + "."
                    pdf.set_xy(x + pad, y + pad + box_h + 3)
                    pdf.multi_cell(cell_w - 2 * pad, 4.2, nom, align="C", max_line_height=4.2)
    return bytes(pdf.output())
