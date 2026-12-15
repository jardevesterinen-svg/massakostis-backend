print("### MAIN.PY V8 (MASSAKOSTIS) ACTIVE ###")
###############################################################################
# MAIN.PY v8 — MÄRKÄTILOJEN KOSTEUSKARTOITUS
# FastAPI + Cloudflare R2 + ReportLab
#
# v8: rakenne siistitty samaan malliin kuin kylpyhuone-/parvekekaide-backend.
#     Raportin ulkoasu ja sisältö pidetty ennallaan (v7). Korjattu:
#       - huoneistosivun taulukko jatkuu seuraavalle sivulle (ei valu yli)
#       - pystykuvat eivät enää peitä materiaalitietoja (korkeusraja)
#       - "Muu"-materiaalin kohdalle tulostuu kirjoitettu materiaali
#       - sivunumero ja alatunniste myös sivunvaihtojen jälkeen
#       - väliotsikko ei jää yksin sivun alalaitaan
#       - päivämäärät muodossa pp.kk.vvvv myös huoneistosivuilla
#       - puuttuvat perustiedot eivät kaada raportin luontia
#       - ääkköset huoneistotunnuksissa (slugify sama kuin frontendissä)
#       - välittömästi huomiota vaativat kohteet merkitään KL-sarakkeeseen (!)
#       - kuntoluokka on oletuksena 4, jos kohteessa ei ole havaintoja
#       - valinnainen kuvien pienennys raportissa (?ppi=150)
#       - huoneistosivun ylätunnisteessa yhtiön nimi; kohdelistassa kohteiden nimet
###############################################################################

from fastapi import FastAPI, UploadFile, File, Form, Body, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

import boto3
import os
import io
import re
import json
import traceback
import unicodedata
from datetime import datetime, timezone

from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.lib.colors import HexColor

# ==========================================================
#  ENVIRONMENT VARIABLES (Railway)
# ==========================================================

R2_BUCKET = os.getenv("R2_BUCKET_NAME")
R2_ACCESS_KEY_ID = os.getenv("R2_ACCESS_KEY_ID")
R2_SECRET_ACCESS_KEY = os.getenv("R2_SECRET_ACCESS_KEY")
R2_ENDPOINT = os.getenv("R2_ENDPOINT")
PUBLIC_URL = os.getenv("PUBLIC_URL")

session = boto3.session.Session()
s3 = session.client(
    service_name="s3",
    endpoint_url=R2_ENDPOINT,
    aws_access_key_id=R2_ACCESS_KEY_ID,
    aws_secret_access_key=R2_SECRET_ACCESS_KEY
)

# ==========================================================
#  FASTAPI + CORS
# ==========================================================

app = FastAPI()


@app.on_event("startup")
def startup():
    print("PUBLIC_URL =", os.getenv("PUBLIC_URL"))
    print("BUCKET =", os.getenv("R2_BUCKET_NAME"))


@app.get("/debug")
def debug():
    out = {"PUBLIC_URL": os.getenv("PUBLIC_URL"), "BUCKET": os.getenv("R2_BUCKET_NAME"),
           "R2_ENDPOINT": os.getenv("R2_ENDPOINT"), "version": "v8"}
    try:
        s3.list_objects_v2(Bucket=R2_BUCKET, MaxKeys=1)
        out["r2"] = "ok"
    except Exception as e:
        out["r2"] = f"VIRHE: {e}"
    return out


app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
    allow_credentials=False
)

# ==========================================================
#  R2 HELPERS
# ==========================================================

def slugify(text: str):
    """Sama muunnos kuin frontendissä (ääkköset → a/o)."""
    text = unicodedata.normalize("NFD", str(text).lower())
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"[^a-z0-9]+", "-", text)
    return text.strip("-")


def r2_put_json(key: str, data):
    body = json.dumps(data, ensure_ascii=False, indent=4).encode("utf-8")
    s3.put_object(Bucket=R2_BUCKET, Key=key, Body=body, ContentType="application/json")


def r2_get_json(key: str):
    try:
        obj = s3.get_object(Bucket=R2_BUCKET, Key=key)
        return json.loads(obj["Body"].read())
    except Exception:
        return None


def r2_get_bytes(key: str):
    try:
        return s3.get_object(Bucket=R2_BUCKET, Key=key)["Body"].read()
    except Exception:
        return None

# ==========================================================
#  1) METADATA
# ==========================================================

@app.post("/save-metadata")
async def save_metadata(body: dict = Body(...)):
    kohde_id = body.get("kohde_id")
    if not kohde_id:
        return {"error": "kohde_id missing"}
    key = f"kohteet/{kohde_id}/metadata.json"
    r2_put_json(key, body.get("metadata"))
    return {"status": "ok", "saved": key}


@app.get("/get-metadata/{kohde_id}")
async def get_metadata(kohde_id: str):
    return r2_get_json(f"kohteet/{kohde_id}/metadata.json") or {"error": "metadata not found"}

# ==========================================================
#  2) KANSIKUVA
# ==========================================================

@app.post("/upload-kansikuva")
async def upload_kansikuva(kohde_id: str = Form(...), file: UploadFile = File(...)):
    key = f"kohteet/{kohde_id}/kansikuva.jpg"
    s3.put_object(Bucket=R2_BUCKET, Key=key, Body=await file.read(), ContentType=file.content_type)
    return {"status": "ok", "saved": key}

# ==========================================================
#  3) HUONEISTODATA
# ==========================================================

@app.post("/upload-data")
async def upload_data(body: dict = Body(...)):
    kohde_id = body.get("kohde_id")
    slug = body.get("huoneisto_slug")
    if not kohde_id or not slug:
        return {"error": "missing fields"}
    key = f"kohteet/{kohde_id}/huoneistot/{slug}/data.json"
    r2_put_json(key, body.get("data"))
    return {"status": "ok", "saved": key}


@app.get("/get-apartment/{kohde_id}/{huoneisto_slug}")
async def get_apartment(kohde_id: str, huoneisto_slug: str):
    return r2_get_json(f"kohteet/{kohde_id}/huoneistot/{huoneisto_slug}/data.json") or {}

# ==========================================================
#  4) HUONEISTON KUVAT (kuva1.jpg / kuva2.jpg)
# ==========================================================

@app.post("/upload-image")
async def upload_image(
    kohde_id: str = Form(...),
    huoneisto_slug: str = Form(...),
    index: str = Form(...),
    file: UploadFile = File(...)
):
    key = f"kohteet/{kohde_id}/huoneistot/{slugify(huoneisto_slug)}/kuva{index}.jpg"
    s3.put_object(Bucket=R2_BUCKET, Key=key, Body=await file.read(), ContentType=file.content_type)
    return {"status": "ok", "saved": key}


IMAGE_NAME_RE = re.compile(r"^kuva\d(_orig)?\.jpg$")


@app.get("/get-image/{kohde_id}/{huoneisto_slug}/{filename}")
async def get_image(kohde_id: str, huoneisto_slug: str, filename: str):
    """Kuva piirtotyökalulle backendin kautta (CORS kunnossa, canvas ei 'saastu')."""
    if not IMAGE_NAME_RE.match(filename):
        return Response(status_code=400)
    b = r2_get_bytes(f"kohteet/{kohde_id}/huoneistot/{slugify(huoneisto_slug)}/{filename}")
    if not b:
        return Response(status_code=404)
    return Response(b, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


class DeleteImageRequest(BaseModel):
    kohdeId: str
    huoneisto: str
    filename: str


@app.post("/delete-image")
async def delete_image(req: DeleteImageRequest):
    try:
        key = f"kohteet/{req.kohdeId}/huoneistot/{slugify(req.huoneisto)}/{req.filename}"
        s3.delete_object(Bucket=R2_BUCKET, Key=key)
        return {"success": True}
    except Exception as e:
        print("DELETE ERROR:", e)
        return {"error": str(e)}

# ==========================================================
#  5) KOHDELISTA
# ==========================================================

@app.get("/list-kohteet")
async def list_kohteet():
    """kohteet = tunnukset uusimmasta muutoksesta vanhimpaan,
    muutettu = {tunnus: viimeisimmän muutoksen aika (ISO, UTC)},
    nimet = {tunnus: {"nimi", "paiva"}} metadatasta (korjattu nimi näkyy listassa)."""
    try:
        muutettu = _list_kohteet()
        kohteet = sorted(muutettu, key=lambda k: (muutettu[k], k), reverse=True)
        return {"kohteet": kohteet, "muutettu": muutettu, "nimet": _kohteiden_nimet(kohteet)}
    except Exception as e:
        print("LIST ERROR:", e)
        return {"kohteet": [], "error": str(e)}


# Välimuisti: {kohde: (metadata.json:n LastModified, {"nimi", "paiva"})}.
# Nimi haetaan uudelleen vain, kun kohteen metadata on muuttunut.
_NIMI_CACHE = {}
_META_LM = {}


def _kohteiden_nimet(kohteet):
    from concurrent.futures import ThreadPoolExecutor

    def hae(kid):
        lm = _META_LM.get(kid, "")
        cached = _NIMI_CACHE.get(kid)
        if cached and cached[0] == lm and lm:
            return kid, cached[1]
        meta = r2_get_json(f"kohteet/{kid}/metadata.json") or {}
        k = meta.get("kohde") or {}
        tieto = {"nimi": (k.get("nimi") or "").strip(), "paiva": k.get("paiva") or ""}
        _NIMI_CACHE[kid] = (lm, tieto)
        return kid, tieto

    with ThreadPoolExecutor(max_workers=16) as ex:
        return dict(ex.map(hae, kohteet))


def _list_kohteet():
    """Kohteen muutosaika = sen tiedostojen uusin LastModified.
    Raportin luonti (raportti.pdf) ei lasketa muutokseksi."""
    muutettu = {}
    continuation = None
    while True:
        params = {"Bucket": R2_BUCKET, "Prefix": "kohteet/"}
        if continuation:
            params["ContinuationToken"] = continuation
        resp = s3.list_objects_v2(**params)
        for obj in resp.get("Contents", []):
            parts = obj.get("Key", "").split("/")
            if len(parts) < 3 or not parts[1].strip():
                continue
            kid = parts[1]
            muutettu.setdefault(kid, "")
            if len(parts) == 3 and parts[2] == "metadata.json" and obj.get("LastModified"):
                _META_LM[kid] = obj["LastModified"].isoformat()
            if parts[-1] == "raportti.pdf":
                continue
            lm = obj.get("LastModified")
            iso = lm.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if lm else ""
            if iso > muutettu[kid]:
                muutettu[kid] = iso
        if resp.get("IsTruncated"):
            continuation = resp.get("NextContinuationToken")
        else:
            break
    return muutettu

# ==========================================================
#  6) HUONEISTOPOHJAT (säilytetty yhteensopivuuden vuoksi)
# ==========================================================

@app.post("/save-template")
async def save_template(body: dict = Body(...)):
    key = f"kohteet/{body.get('kohde_id')}/pohjat/{body.get('nimi')}.json"
    r2_put_json(key, body.get("pohja"))
    return {"status": "ok", "saved": key}


@app.get("/list-templates/{kohde_id}")
async def list_templates(kohde_id: str):
    resp = s3.list_objects_v2(Bucket=R2_BUCKET, Prefix=f"kohteet/{kohde_id}/pohjat/")
    items = [o["Key"].split("/")[-1].replace(".json", "") for o in resp.get("Contents", [])]
    return {"pohjat": items}


@app.get("/get-template/{kohde_id}/{nimi}")
async def get_template(kohde_id: str, nimi: str):
    return r2_get_json(f"kohteet/{kohde_id}/pohjat/{nimi}.json") or {}


###############################################################################
#
#  PDF-RAPORTTI
#
###############################################################################

COLOR_TEXT = HexColor("#3B404C")           # Cool Charcoal
COLOR_BORDER = HexColor("#C3D9E8")         # 6 pt border
COLOR_HEADER = HexColor("#ECECE7")         # Stone Lighter
COLOR_TABLE_HEADER = HexColor("#C3D9E8")   # PTS header fill
COLOR_ROW_ALT = HexColor("#F2F7FA")        # Alternating row fill
COLOR_ROW_WHITE = HexColor("#FFFFFF")      # Even rows
COLOR_GRID = HexColor("#D0D0D0")           # Light grey gridlines
COLOR_ALERT = HexColor("#B00000")

KUNTO_COLORS = {
    "4": HexColor("#2ecc71"),  # vihreä
    "3": HexColor("#f1c40f"),  # keltainen
    "2": HexColor("#e67e22"),  # oranssi
    "1": HexColor("#e74c3c"),  # punainen
}

w, h = A4
HEADER_HEIGHT = 48
IMAGES_MAX_HEIGHT = 220
CONTENT_X = 40
CONTENT_GAP = 20
CONTENT_WIDTH = w - CONTENT_X * 2
TABLE_X = CONTENT_X
TABLE_WIDTH = CONTENT_WIDTH
MIN_BOTTOM_MARGIN = 80
CONTINUE_Y = h - HEADER_HEIGHT - 35        # sisällön alku sivunvaihdon jälkeen

HEADER_BOTTOM_Y = h - HEADER_HEIGHT
IMAGES_TOP_Y = HEADER_BOTTOM_Y - 15
MATERIALS_TOP_Y = IMAGES_TOP_Y - IMAGES_MAX_HEIGHT + 5
IMAGE_MAX_DRAW_H = 200   # kuva ei peitä materiaaliotsikkoa (vaakakuvat 4:3 mahtuvat kuten ennenkin)

TARKASTUSKOHTEET = [
    ("lattian_kosteus", "Lattian kosteus"),
    ("seinien_kosteus", "Seinien kosteus"),
    ("läpiviennit", "Läpiviennit"),
    ("pinnat", "Pinnat ja saumat"),
    ("vesikalusteet", "Vesikalusteet"),
    ("ilmanvaihto", "Ilmanvaihto"),
    ("ovikynnys", "Ovikynnys"),
    ("lattiakaivo", "Lattiakaivo"),
    ("lattiakallistukset", "Lattiakallistukset"),
    ("erillis-wc", "Erillis-WC"),
    ("sauna", "Sauna"),
    ("keittiö", "Keittiö"),
]
# Kuntoluokka, joka tulostuu tarkastuskohteelle, jolla ei ole havaintoja eikä valittua kuntoluokkaa
KL_OLETUS = "4"

# Nämä tulostuvat vain, jos niille on valittu kuntoluokka
VALINNAISET = {"sauna", "erillis-wc", "keittiö"}

KAYTTOIKA_ORDER = {
    "saneerattava välittömästi": 0,
    "saneerattava": 1,
    "< 2 vuotta": 2,
    "2–5 vuotta": 3,
    "5–10 vuotta": 4,
    "> 10 vuotta": 5,
}

KOSTEUSKARTOITUS_TEKSTI = """
Tämä raportti on laadittu ensisijaisesti kohteen märkätilojen kunnon arvioimiseksi sekä mahdollisten korjaustarpeiden ja toimenpiteiden kiireellisyyden määrittämiseksi. Tarkastuksessa kosteutta mitattiin erityisesti tyypillisistä riskialueista, kuten suihkutiloista, lattiakaivon läheisyydestä ja wc-istuimen ympäriltä. Lisäksi mittauksia tehtiin pistokoeluonteisesti myös muista kohdista.

Pintakosteusmittausten avulla voidaan arvioida, esiintyykö rakenteissa tavanomaista korkeampaa kosteutta ja ovatko mitatut arvot rakenteiden toimivuuden kannalta merkittäviä. Samalla voidaan tunnistaa mahdollinen tarve tarkemmille jatkotutkimuksille. Mittaustulosten tulkinnassa on huomioitava useita epävarmuustekijöitä, kuten rakenteissa olevat metalliosat, putkistot sekä tilojen käyttöön liittyvät tekijät, kuten veden käyttö juuri ennen mittausta.

Pintakosteusmittaus ei yksilöi kosteuden tarkkaa sijaintia rakenteen sisällä. Erityisesti laatoitetuissa märkätiloissa on varmistuttava vedeneristyksen olemassaolosta ja kunnosta. Toimiva vedeneristys laatoituksen alla voi aiheuttaa mittauksissa kohonneita arvoja ilman, että rakenteessa on varsinaista vauriota, sillä kosteus voi sijaita laatoituksen ja vedeneristyksen välissä.
"""

KUNTOLUOKAT = [
    ["4", "Rakenteet ovat hyvässä kunnossa eikä merkittäviä puutteita havaittu. Vain normaalia kulumista voi esiintyä."],
    ["3", "Rakenteissa on havaittavissa vähäisiä puutteita tai kulumaa. Korjaustarpeet eivät ole välittömiä."],
    ["2", "Rakenteissa on selkeitä puutteita tai vaurioita. Korjaustoimenpiteet suositellaan tehtäväksi lähivuosina."],
    ["1", "Rakenteissa on merkittäviä vaurioita tai kosteusriski. Korjaustoimenpiteet ovat kiireellisiä."],
]

FONTS_REGISTERED = False


def register_fonts():
    global FONTS_REGISTERED
    if FONTS_REGISTERED:
        return
    pdfmetrics.registerFont(TTFont("Arial", "Arial.ttf"))
    pdfmetrics.registerFont(TTFont("Arial-Bold", "ArialBold.ttf"))
    FONTS_REGISTERED = True

# ==========================================================
#  TEKSTIAPURIT
# ==========================================================

def clean(value):
    """Rivinvaihdot ja ylimääräiset välilyönnit → yksi välilyönti."""
    if value is None:
        return ""
    if isinstance(value, list):
        value = ", ".join(str(v) for v in value if v)
    return " ".join(str(value).split())


def wrap_text(text, font_name, font_size, max_width):
    lines, current = [], ""
    for word in clean(text).split(" "):
        if not word:
            continue
        test = current + (" " if current else "") + word
        if stringWidth(test, font_name, font_size) <= max_width:
            current = test
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def format_date(date_str):
    if not date_str:
        return ""
    try:
        return datetime.strptime(date_str, "%Y-%m-%d").strftime("%d.%m.%Y")
    except Exception:
        return date_str


def is_true(value):
    return value is True or str(value).lower() == "true"


def materiaali(data, nimi):
    """Valittu materiaali; 'Muu' korvataan kirjoitetulla tekstillä."""
    valinta = clean(data.get(f"materiaalit_{nimi}_valinta"))
    muu = clean(data.get(f"materiaalit_{nimi}_muu"))
    if valinta == "Muu" and muu:
        return muu
    return valinta or "–"


def as_list(value):
    if not value:
        return []
    if isinstance(value, list):
        return [clean(v) for v in value if clean(v)]
    return [s.strip() for s in str(value).split(",") if s.strip()]


def osio_tekstit(data, key):
    hav = clean(data.get(f"{key}_havainnot_textarea") or data.get(f"{key}_havainnot_select"))
    toim = clean(data.get(f"{key}_toimenpiteet_textarea") or data.get(f"{key}_toimenpiteet_select"))
    return hav, toim

# ==========================================================
#  KUVAT (valinnainen pienennys tiettyyn ppi-tarkkuuteen)
# ==========================================================

def image_size(raw):
    from PIL import Image
    with Image.open(io.BytesIO(raw)) as im:
        return im.size


def image_for(raw, draw_w, draw_h, ppi=None):
    """ImageReader kuvasta. Jos ppi on annettu, kuva pienennetään niin, että sen
    tarkkuus raportissa (piirtokoko pisteinä, 72 pt = 1 tuuma) on ppi.
    Pienempää kuvaa ei suurenneta. Tallennettuun kuvaan ei kosketa."""
    if ppi:
        from PIL import Image
        tw = max(1, round(draw_w / 72 * ppi))
        th = max(1, round(draw_h / 72 * ppi))
        with Image.open(io.BytesIO(raw)) as im:
            if im.width > tw * 1.05:
                out = io.BytesIO()
                im.convert("RGB").resize((tw, th), Image.LANCZOS).save(out, "JPEG", quality=82, optimize=True)
                out.seek(0)
                return ImageReader(out)
    return ImageReader(io.BytesIO(raw))


# ==========================================================
#  SIVUN OSAT
# ==========================================================

def draw_logo(pdf):
    try:
        pdf.drawImage(ImageReader("rakmentor-logo.png"), 14, h - HEADER_HEIGHT + 12,
                      width=140, height=HEADER_HEIGHT - 30, preserveAspectRatio=True, mask="auto")
    except Exception:
        pass


def draw_border(pdf):
    pdf.setLineWidth(6)
    pdf.setStrokeColor(COLOR_BORDER)
    pdf.rect(3, 3, w - 6, h - 6, stroke=1, fill=0)


def draw_stone_header(pdf):
    pdf.setFillColor(COLOR_HEADER)
    pdf.rect(0, h - HEADER_HEIGHT, w, HEADER_HEIGHT, fill=1, stroke=0)
    draw_logo(pdf)
    draw_border(pdf)


def make_apartment_header(apt, kohde):
    def header(pdf):
        draw_stone_header(pdf)
        pdf.setFillColor(COLOR_TEXT)
        info_x = w - 80
        y = h - 18
        pdf.setFont("Arial", 11)
        pdf.drawRightString(info_x - 200, y - 11, f"Huoneisto {apt}")
        y -= 5
        pdf.setFont("Arial", 9)
        pdf.drawRightString(info_x, y, f"Tarkastuspäivä: {format_date(kohde.get('paiva'))}")
        y -= 11
        pdf.drawRightString(info_x, y, kohde.get("nimi", ""))
    return header


class Doc:
    """Sivunumerot, alatunnisteet ja sivunvaihdot yhdessä paikassa."""

    def __init__(self, pdf, ppi=None):
        self.pdf = pdf
        self.ppi = ppi          # None = kuvat alkuperäisessä tarkkuudessa
        self.page = 1
        self.header_fn = draw_stone_header

    def start_page(self, header_fn=None):
        self.header_fn = header_fn or draw_stone_header
        self.header_fn(self.pdf)

    def end_page(self):
        pdf = self.pdf
        if self.page > 1:
            pdf.setFont("Arial", 10)
            pdf.setFillColor(COLOR_TEXT)
            pdf.drawString(40, 30, "Rakmentor Oy")
            pdf.drawRightString(555, 30, str(self.page))
        pdf.showPage()
        self.page += 1

    def new_page(self):
        self.end_page()
        self.header_fn(self.pdf)
        return CONTINUE_Y

    def ensure(self, y, needed):
        if y - needed < MIN_BOTTOM_MARGIN:
            return self.new_page()
        return y

    def heading(self, text, y, size=14, space_after=20, needed=90):
        """Väliotsikko; jos sen alle ei mahdu taulukon alkua, siirrytään uudelle sivulle."""
        y = self.ensure(y, needed)
        self.pdf.setFont("Arial-Bold", size)
        self.pdf.setFillColor(COLOR_TEXT)
        self.pdf.drawString(TABLE_X, y, text)
        return y - space_after

    # ----------------------------------------------------------
    #  PTS-taulukko (perustiedot / yhteenveto), v7:n ulkoasu
    # ----------------------------------------------------------
    def pts_table(self, y, rows, col_widths):
        pdf = self.pdf
        LINE_HEIGHT = 14
        BASE_ROW_HEIGHT = 22

        def draw_row(cur_y, row, idx, is_header):
            font_name = "Arial-Bold" if is_header else "Arial"
            font_size = 11 if is_header else 10
            cells = [wrap_text(c, font_name, font_size, col_widths[i] - 12) for i, c in enumerate(row)]
            max_lines = max([len(c) or 1 for c in cells] or [1])
            row_h = max(BASE_ROW_HEIGHT, max_lines * LINE_HEIGHT + 8)
            if cur_y - row_h < MIN_BOTTOM_MARGIN:
                return None, row_h
            if is_header:
                pdf.setFillColor(COLOR_TABLE_HEADER)
            else:
                pdf.setFillColor(COLOR_ROW_ALT if idx % 2 else COLOR_ROW_WHITE)
            pdf.rect(TABLE_X, cur_y - row_h, sum(col_widths), row_h, fill=1, stroke=0)
            pdf.setFillColor(COLOR_TEXT)
            pdf.setFont(font_name, font_size)
            x = TABLE_X
            for i, lines in enumerate(cells):
                ty = cur_y - 15
                for line in lines:
                    pdf.drawString(x + 6, ty, line)
                    ty -= LINE_HEIGHT
                x += col_widths[i]
            pdf.setStrokeColor(COLOR_GRID)
            pdf.setLineWidth(0.5)
            pdf.line(TABLE_X, cur_y - row_h, TABLE_X + sum(col_widths), cur_y - row_h)
            return cur_y - row_h, row_h

        cur_y = y
        for idx, row in enumerate(rows):
            new_y, _ = draw_row(cur_y, row, idx, idx == 0)
            if new_y is None:
                cur_y = self.new_page()
                if idx > 0:
                    cur_y, _ = draw_row(cur_y, rows[0], 0, True)
                new_y, _ = draw_row(cur_y, row, idx, idx == 0)
            cur_y = new_y
        return cur_y

    # ----------------------------------------------------------
    #  Huoneistosivun 3-sarakkeinen taulukko, v7:n ulkoasu
    # ----------------------------------------------------------
    def apt_table(self, y, rows, col_widths, alerts=None):
        """alerts = rivi-indeksit, joiden KL-sarakkeeseen tulostetaan punainen huutomerkki."""
        pdf = self.pdf
        alerts = alerts or set()
        FONT_SIZE = 9
        LEADING = 12
        CELL_PADDING = 4

        def measure(row, is_header):
            cells = []
            row_h = 22
            for i, cell in enumerate(row):
                if i == len(row) - 1 and not is_header:
                    lines = wrap_text(cell, "Arial", FONT_SIZE, col_widths[i] - 12) or [""]
                    row_h = max(row_h, LEADING * len(lines) + CELL_PADDING * 2)
                else:
                    lines = [clean(cell)]
                cells.append(lines)
            if is_header:
                row_h = max(row_h, 26)
            return cells, row_h

        def draw_row(cur_y, row, idx, is_header):
            cells, row_h = measure(row, is_header)
            if is_header:
                pdf.setFillColor(COLOR_TABLE_HEADER)
            else:
                pdf.setFillColor(COLOR_ROW_ALT if idx % 2 == 1 else COLOR_ROW_WHITE)
            pdf.rect(TABLE_X, cur_y - row_h, sum(col_widths), row_h, fill=1, stroke=0)
            x = TABLE_X
            for i, lines in enumerate(cells):
                pdf.setFillColor(COLOR_TEXT)
                pdf.setFont("Arial-Bold" if is_header else "Arial", FONT_SIZE)
                ty = cur_y - CELL_PADDING - FONT_SIZE
                for line in lines:
                    pdf.drawString(x + 6, ty, line)
                    ty -= LEADING
                if i == 1 and idx in alerts and not is_header:
                    kl_w = stringWidth(lines[0], "Arial", FONT_SIZE) if lines and lines[0] else 0
                    pdf.setFillColor(COLOR_ALERT)
                    pdf.setFont("Arial-Bold", FONT_SIZE + 2)
                    pdf.drawString(x + 6 + kl_w + (4 if kl_w else 0), cur_y - CELL_PADDING - FONT_SIZE, "!")
                x += col_widths[i]
            pdf.setStrokeColor(COLOR_GRID)
            pdf.setLineWidth(0.5)
            pdf.line(TABLE_X, cur_y - row_h, TABLE_X + sum(col_widths), cur_y - row_h)
            return cur_y - row_h

        cur_y = y
        for idx, row in enumerate(rows):
            is_header = idx == 0
            _, row_h = measure(row, is_header)
            if not is_header and cur_y - row_h < MIN_BOTTOM_MARGIN - 30:
                cur_y = self.new_page()
                cur_y = draw_row(cur_y, rows[0], 0, True)
            cur_y = draw_row(cur_y, row, idx, is_header)
        return cur_y

    def lines(self, y, lines, font="Arial", size=10, leading=12, x=TABLE_X):
        for line in lines:
            if y < MIN_BOTTOM_MARGIN - 30:
                y = self.new_page()
            self.pdf.setFont(font, size)
            self.pdf.setFillColor(COLOR_TEXT)
            self.pdf.drawString(x, y, line)
            y -= leading
        return y

# ==========================================================
#  SIVU 1: KANSI
# ==========================================================

def draw_cover(doc, kohde, kansikuva):
    pdf = doc.pdf
    pdf.setFillColor(COLOR_HEADER)
    pdf.rect(0, h - HEADER_HEIGHT, w, HEADER_HEIGHT, fill=1, stroke=0)
    try:
        pdf.drawImage(ImageReader("corner-small-left-glacier.png"), 6, h - HEADER_HEIGHT - 15,
                      width=160, height=59, mask="auto")
    except Exception:
        pass
    draw_logo(pdf)
    draw_border(pdf)

    pdf.setFillColor(COLOR_TEXT)
    pdf.setFont("Arial-Bold", 26)
    pdf.drawString(40, h - 140, "Märkätilojen kosteuskartoitus")

    pdf.setFont("Arial-Bold", 20)
    pdf.drawString(40, h - 180, kohde.get("nimi", ""))

    pdf.setFont("Arial", 14)
    pdf.drawString(40, h - 205, kohde.get("osoite", ""))
    pdf.drawString(40, h - 225, f"{kohde.get('postinumero', '')} {kohde.get('postitoimipaikka', '')}".strip())

    pdf.drawString(40, h - 255, f"Tarkastuspäivä: {format_date(kohde.get('paiva'))}")
    pdf.drawString(40, h - 275, f"Raportointipäivä: {datetime.now().strftime('%d.%m.%Y')}")

    if kansikuva:
        try:
            orig_w, orig_h = image_size(kansikuva)
            target_w = 500
            target_h = target_w * orig_h / orig_w
            # pystykuva ei saa valua alatunnisteen päälle
            max_h = h - 300 - 60
            if target_h > max_h:
                target_h = max_h
                target_w = target_h * orig_w / orig_h
            img = image_for(kansikuva, target_w, target_h, doc.ppi)
            pdf.drawImage(img, 40, h - 300 - target_h, width=target_w, height=target_h, mask="auto")
        except Exception as e:
            print("KANSIKUVA ERROR:", e)

    pdf.setFont("Arial", 10)
    pdf.setFillColor(COLOR_TEXT)
    pdf.drawString(40, 40, "Rakmentor Oy | 010 739 8770")
    pdf.drawString(40, 25, "asiakaspalvelu@rakmentor.fi | rakmentor.fi")
    doc.end_page()   # kannessa ei sivunumeroa

# ==========================================================
#  SIVU 2: PERUSTIEDOT
# ==========================================================

def draw_perustiedot(doc, tilaaja, kohde):
    pdf = doc.pdf
    doc.start_page()
    pdf.setFillColor(COLOR_TEXT)
    pdf.setFont("Arial-Bold", 22)
    pdf.drawString(40, h - HEADER_HEIGHT - 40, "Perustiedot")

    nimi = f"{tilaaja.get('etunimi', '')} {tilaaja.get('sukunimi', '')}".strip()
    rows = [
        ["Tilaajan tiedot", ""],
        ["Nimi", nimi],
        ["Yritys", tilaaja.get("yritys", "")],
        ["Osoite", tilaaja.get("osoite", "")],
        ["Postitoimipaikka", f"{tilaaja.get('postinumero', '')} {tilaaja.get('postitoimipaikka', '')}".strip()],
        ["Sähköposti", tilaaja.get("sahkoposti", "")],
        ["Puhelin", tilaaja.get("puhelin", "")],
        ["Kohteen nimi", kohde.get("nimi", "")],
        ["Kohteen osoite", kohde.get("osoite", "")],
        ["Tarkastaja", kohde.get("tarkastaja", "")],
    ]
    y = doc.pts_table(h - HEADER_HEIGHT - 60, rows, [TABLE_WIDTH * 0.40, TABLE_WIDTH * 0.60])

    text_start = y - 30
    pdf.setFont("Arial-Bold", 12)
    pdf.setFillColor(COLOR_TEXT)
    pdf.drawString(TABLE_X, text_start, "Märkätilojen kosteuskartoituksen sisältö ja rajaukset")

    y_text = text_start - 18
    for para in KOSTEUSKARTOITUS_TEKSTI.strip().split("\n\n"):
        y_text = doc.lines(y_text, wrap_text(para, "Arial", 10, TABLE_WIDTH), size=10, leading=14)
        y_text -= 10

    y = doc.ensure(y_text - 12, 150)
    doc.pts_table(y, [["Kuntoluokka", "Kuntoluokan selitys"]] + KUNTOLUOKAT,
                  [TABLE_WIDTH * 0.20, TABLE_WIDTH * 0.80])
    doc.end_page()

# ==========================================================
#  SIVU 3: YHTEENVETO
# ==========================================================

def draw_yhteenveto(doc, huoneistot, apt_data):
    pdf = doc.pdf
    kunto_counts = {"1": 0, "2": 0, "3": 0, "4": 0}
    kunto_lists = {"1": [], "2": [], "3": [], "4": []}
    ei_tark_lista = []
    kayttoika_map, havainnot_map, toimenpiteet_map = {}, {}, {}

    for apt in huoneistot:
        data = apt_data.get(apt, {})
        k = str(data.get("kokonaiskunto") or "")
        if k in kunto_counts:
            kunto_counts[k] += 1
            kunto_lists[k].append(apt)
        if is_true(data.get("ei_tarkastettu")):
            ei_tark_lista.append((apt, clean(data.get("ei_tarkastettu_syy")) or "–"))
        ki = data.get("kayttoika_jaljella")
        if ki:
            kayttoika_map.setdefault(ki, []).append(apt)
        for key, _label in TARKASTUSKOHTEET:
            hav, toim = osio_tekstit(data, key)
            if hav:
                havainnot_map.setdefault(hav, []).append(apt)
            if toim:
                toimenpiteet_map.setdefault(toim, []).append(apt)

    doc.start_page()
    pdf.setFillColor(COLOR_TEXT)
    pdf.setFont("Arial-Bold", 20)
    pdf.drawString(40, h - HEADER_HEIGHT - 40, "Yhteenveto")

    pdf.setFont("Arial-Bold", 14)
    pdf.drawString(40, h - HEADER_HEIGHT - 80, "Kuntoluokkajakauma")

    y = h - HEADER_HEIGHT - 110
    max_count = max(kunto_counts.values())
    for k in ["4", "3", "2", "1"]:
        count = kunto_counts[k]
        bar_width = (count / max_count) * 200 if max_count > 0 else 0
        pdf.setFillColor(KUNTO_COLORS[k])
        pdf.rect(40, y - 5, bar_width, 10, fill=1, stroke=0)
        pdf.setFillColor(COLOR_TEXT)
        pdf.setFont("Arial", 11)
        pdf.drawString(40 + 210, y - 2, f"{k}: {count} kpl")
        y -= 20

    y -= 20
    cols_30_70 = [TABLE_WIDTH * 0.30, TABLE_WIDTH * 0.70]

    rows = [["Kuntoluokka", "Huoneistot"]]
    for k in ["4", "3", "2", "1"]:
        if kunto_lists[k]:
            rows.append([k, ", ".join(kunto_lists[k])])
    y = doc.pts_table(y, rows, cols_30_70)

    if ei_tark_lista:
        y = doc.heading("Tarkastamatta jääneet huoneistot", y - 30, space_after=15)
        y = doc.pts_table(y, [["Huoneisto", "Syy"]] + [list(r) for r in ei_tark_lista], cols_30_70)

    kayttoika_sorted = sorted(kayttoika_map.items(), key=lambda x: KAYTTOIKA_ORDER.get(x[0], 999))
    y = doc.heading("Huoneistojen arvioidut jäljellä olevat käyttöiät", y - 30)
    y = doc.pts_table(y, [["Käyttöikä", "Huoneistot"]] + [[k, ", ".join(a)] for k, a in kayttoika_sorted],
                      cols_30_70)

    y = doc.heading("Havainnot huoneistoittain", y - 30)
    y = doc.pts_table(y, [["Huoneistot", "Havainto"]] + [[", ".join(a), t] for t, a in havainnot_map.items()],
                      cols_30_70)

    y = doc.heading("Toimenpide-ehdotukset", y - 30)
    doc.pts_table(y, [["Huoneistot", "Toimenpide"]] + [[", ".join(a), t] for t, a in toimenpiteet_map.items()],
                  cols_30_70)
    doc.end_page()

# ==========================================================
#  HUONEISTOSIVUT
# ==========================================================

def load_image(kohde_id, slug, n):
    """Kuvan tavut ja koko pikseleinä, tai None."""
    b = r2_get_bytes(f"kohteet/{kohde_id}/huoneistot/{slug}/kuva{n}.jpg")
    if not b:
        return None
    try:
        return b, image_size(b)
    except Exception:
        return None


def fit_size(size, max_w, max_h):
    ow, oh = size
    scale = min(max_w / ow, max_h / oh)
    return ow * scale, oh * scale


def draw_apartment_images(doc, img1, img2):
    pdf = doc.pdf
    max_w = (CONTENT_WIDTH - CONTENT_GAP) / 2
    top = IMAGES_TOP_Y
    imgs = [i for i in (img1, img2) if i]
    if not imgs:
        return
    sizes = [fit_size(size, max_w, IMAGE_MAX_DRAW_H) for _, size in imgs]
    if len(imgs) == 2:
        # kumpikin kuva oman sarakkeensa keskelle (vaakakuvilla sama kuin v7)
        for col, ((raw, _), (iw, ih)) in enumerate(zip(imgs, sizes)):
            col_x = CONTENT_X + col * (max_w + CONTENT_GAP)
            pdf.drawImage(image_for(raw, iw, ih, doc.ppi), col_x + (max_w - iw) / 2, top - ih,
                          width=iw, height=ih, mask="auto")
    else:
        iw, ih = sizes[0]
        pdf.drawImage(image_for(imgs[0][0], iw, ih, doc.ppi), CONTENT_X + (CONTENT_WIDTH - iw) / 2, top - ih,
                      width=iw, height=ih, mask="auto")


def draw_material_block(pdf, title, items, x, y):
    pdf.setFillColor(COLOR_TEXT)
    pdf.setFont("Arial-Bold", 11)
    pdf.drawString(x, y, title)
    y -= 14
    pdf.setFont("Arial", 11)
    col_w = (w - 40 * 2 - 20 * 2) / 3
    for item in items:
        for i, line in enumerate(wrap_text(item, "Arial", 11, col_w - 18) or ["–"]):
            pdf.drawString(x + 10, y, f"• {line}" if i == 0 else f"   {line}")
            y -= 13
    return y


def draw_huoneisto(doc, kohde_id, apt, data, kohde):
    pdf = doc.pdf
    doc.start_page(make_apartment_header(apt, kohde))
    slug = slugify(apt)

    draw_apartment_images(doc, load_image(kohde_id, slug, 1), load_image(kohde_id, slug, 2))

    # ---- Ei tarkastettu ----
    if is_true(data.get("ei_tarkastettu")):
        y_text = IMAGES_TOP_Y - IMAGES_MAX_HEIGHT - 30
        pdf.setFont("Arial-Bold", 16)
        pdf.setFillColor(COLOR_ALERT)
        pdf.drawString(CONTENT_X, y_text, "EI TARKASTETTU")
        syy = clean(data.get("ei_tarkastettu_syy"))
        if syy:
            doc.lines(y_text - 20, wrap_text(f"Syy: {syy}", "Arial", 12, CONTENT_WIDTH),
                      size=12, leading=14, x=CONTENT_X)
        doc.end_page()
        return

    # ---- Pintarakenteiden materiaalit ----
    mat_title_y = MATERIALS_TOP_Y
    row1_y = mat_title_y - 24
    row2_y = row1_y - 34
    pdf.setFont("Arial-Bold", 14)
    pdf.setFillColor(COLOR_TEXT)
    pdf.drawString(40, mat_title_y, "Pintarakenteiden materiaalit")

    col_gap = 20
    col_w = (w - 40 * 2 - col_gap * 2) / 3
    xs = [40, 40 + col_w + col_gap, 40 + (col_w + col_gap) * 2]

    r1 = [
        draw_material_block(pdf, "Seinien pintamateriaali", [materiaali(data, "seinat")], xs[0], row1_y),
        draw_material_block(pdf, "Lattian pintamateriaali", [materiaali(data, "lattia")], xs[1], row1_y),
        draw_material_block(pdf, "Vesiputket", as_list(data.get("materiaalit_vesiputket")) or ["–"], xs[2], row1_y),
    ]
    # Jos ensimmäisellä rivillä on monta putkiriviä, toinen rivi siirtyy alemmas
    row2_y = min(row2_y, min(r1) - 8)
    r2 = [
        draw_material_block(pdf, "Katon pintamateriaali", [materiaali(data, "katto")], xs[0], row2_y),
        draw_material_block(pdf, "Lämpöputket", as_list(data.get("materiaalit_lampoputket")) or ["–"], xs[1], row2_y),
        draw_material_block(pdf, "Arvioitu pintarakenteiden ikä", [clean(data.get("pintarakenteiden_ika")) or "–"],
                            xs[2], row2_y),
    ]
    table_start_y = min(row2_y - 30, min(r2) - 4)

    # ---- Tarkastuskohteet ----
    rows = [["Tarkastuskohde", "KL", "Havainnot ja toimenpiteet"]]
    alerts = set()
    for key, label in TARKASTUSKOHTEET:
        kl = clean(data.get(f"kuntoluokka__{key}"))
        huomio = clean(data.get(f"{key}_huomio")) == "Kyllä"
        if key in VALINNAISET and not kl and not huomio:
            continue
        if huomio:
            alerts.add(len(rows))
        hav, toim = osio_tekstit(data, key)
        # Oletus: kuntoluokka 4, jos kohteelle ei ole valittu kuntoluokkaa eikä kirjattu
        # havaintoja, toimenpiteitä tai huomiota (valinnaisille kohteille ei oletusta).
        if not kl and not hav and not toim and not huomio and key not in VALINNAISET:
            kl = KL_OLETUS
        if not hav and not toim:
            teksti = "Havainnot: Ei havaittu puutteita"
        else:
            osat = []
            if hav:
                osat.append(f"Havainnot: {hav}")
            if toim:
                osat.append(f"Toimenpiteet: {toim}")
            teksti = " ".join(osat)
        rows.append([label, kl, teksti])

    col_widths = [TABLE_WIDTH * 0.15, TABLE_WIDTH * 0.10, TABLE_WIDTH * 0.75]
    y = doc.apt_table(table_start_y, rows, col_widths, alerts)

    # ---- Käyttöikä + kokonaiskunto ----
    kayttoika = clean(data.get("kayttoika_jaljella")) or "–"
    kokonaiskunto = clean(data.get("kokonaiskunto")) or "–"
    text_y = y - 15
    if text_y < MIN_BOTTOM_MARGIN - 30:
        text_y = doc.new_page()
    pdf.setFont("Arial", 10)
    pdf.setFillColor(COLOR_TEXT)
    if kayttoika in ("saneerattava", "saneerattava välittömästi"):
        teksti = kayttoika
    else:
        teksti = f"Arvioitu jäljellä oleva käyttöikä on {kayttoika}"
    pdf.drawString(TABLE_X, text_y, teksti)
    pdf.drawRightString(TABLE_X + TABLE_WIDTH, text_y, f"Kokonaiskuntoluokka: {kokonaiskunto}")

    if alerts:
        text_y -= 15
        if text_y < MIN_BOTTOM_MARGIN - 30:
            text_y = doc.new_page()
        pdf.setFont("Arial-Bold", 11)
        pdf.setFillColor(COLOR_ALERT)
        pdf.drawString(TABLE_X, text_y - 1, "!")
        pdf.setFont("Arial", 9)
        pdf.setFillColor(COLOR_TEXT)
        pdf.drawString(TABLE_X + 9, text_y, "= välittömästi huomiota vaativa")

    # ---- Muut havainnot ----
    muu = clean(data.get("muukommentti"))
    if muu:
        text_y -= 25
        if text_y < MIN_BOTTOM_MARGIN - 15:
            text_y = doc.new_page()
        pdf.setFont("Arial-Bold", 10)
        pdf.setFillColor(COLOR_TEXT)
        pdf.drawString(TABLE_X, text_y, "Muut havainnot:")
        doc.lines(text_y - 15, wrap_text(muu, "Arial", 10, TABLE_WIDTH), size=10, leading=12)

    doc.end_page()

# ==========================================================
#  RAPORTIN KOKOAMINEN
# ==========================================================

@app.options("/generate-report/{kohde_id}")
async def pdf_options(kohde_id: str):
    return Response(status_code=200, headers={
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "POST, OPTIONS",
        "Access-Control-Allow-Headers": "*"
    })


def build_report(kohde_id: str, metadata: dict, ppi=None) -> bytes:
    register_fonts()
    tilaaja = metadata.get("tilaaja") or {}
    kohde = metadata.get("kohde") or {}
    huoneistot = metadata.get("huoneistot") or []

    apt_data = {apt: (r2_get_json(f"kohteet/{kohde_id}/huoneistot/{slugify(apt)}/data.json") or {})
                for apt in huoneistot}

    buff = io.BytesIO()
    pdf = canvas.Canvas(buff, pagesize=A4)
    pdf.setTitle(f"Märkätilojen kosteuskartoitus – {kohde.get('nimi', '')}")
    pdf.setAuthor("Rakmentor Oy")
    doc = Doc(pdf, ppi)

    draw_cover(doc, kohde, r2_get_bytes(f"kohteet/{kohde_id}/kansikuva.jpg"))
    draw_perustiedot(doc, tilaaja, kohde)
    draw_yhteenveto(doc, huoneistot, apt_data)
    for apt in huoneistot:
        draw_huoneisto(doc, kohde_id, apt, apt_data.get(apt, {}), kohde)

    pdf.save()
    return buff.getvalue()


@app.post("/generate-report/{kohde_id}")
async def generate_report(kohde_id: str, ppi: int = 0):
    """ppi > 0: raportin kuvat pienennetään tähän tarkkuuteen (esim. 150)."""
    try:
        metadata = r2_get_json(f"kohteet/{kohde_id}/metadata.json")
        if not metadata:
            return {"error": "metadata missing"}
        ppi = min(max(ppi, 72), 600) if ppi else None
        pdf_bytes = build_report(kohde_id, metadata, ppi)
        r2_key = f"kohteet/{kohde_id}/raportti.pdf"
        s3.put_object(Bucket=R2_BUCKET, Key=r2_key, Body=pdf_bytes, ContentType="application/pdf")
        return {"status": "ok", "url": f"{PUBLIC_URL}/{r2_key}", "koko_kt": round(len(pdf_bytes) / 1024),
                "ppi": ppi}
    except Exception as e:
        error_text = traceback.format_exc()
        print("PDF ERROR:")
        print(error_text)
        return {"error": str(e), "traceback": error_text}

###############################################################################
# END OF FILE — main.py v8
###############################################################################
