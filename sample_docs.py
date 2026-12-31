"""Realistic but clearly marked SAMPLE documents for the demonstration. Every person, garage and FIR here is fictional."""
import math
import random
from datetime import timedelta
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ASSETS = Path(__file__).resolve().parent / "data" / "assets"
NOTICE = "SAMPLE - FICTIONAL - FOR ACADEMIC DEMONSTRATION ONLY"
OWNERS = {"KA03AB1234": ("Rahul Sharma", "Maruti Suzuki Swift, 2022"), "KA05MN4521": ("Priya Kumar", "Hyundai i20, 2021"),
          "KA01HK7788": ("Arjun Rao", "Tata Nexon, 2023"), "KA51ZX0912": ("Meera Nair", "Honda City, 2020")}
INK, GREY, RED, BLUE = (28, 30, 38), (190, 190, 186), (176, 28, 36), (38, 62, 140)


def font(size):
    return ImageFont.load_default(size=size)


def damage_photo(path):
    """A real, freely licensed photograph with its credit below it."""
    with Image.open(ASSETS / "rear_damage.jpg") as photo:
        out = Image.new("RGB", (photo.width, photo.height + 44), "#111827")
        out.paste(photo, (0, 0))
    ImageDraw.Draw(out).text((16, photo.height + 11), 'SAMPLE EVIDENCE    Photo: "Car rear ended" by tsakshaug, CC BY 2.0',
                             fill="white", font=font(20))
    out.save(path, quality=90)


# ---------------------------------------------------------------- police report (a scanned page, so OCR has to read it)
def signature(draw, x, y, seed):
    rnd = random.Random(seed)
    a, b = rnd.uniform(.16, .24), rnd.uniform(.05, .09)
    points = [(x + t * 1.9 + 9 * math.sin(t * a), y - 20 * math.sin(t * a) * math.cos(t * b) - t * .08) for t in range(100)]
    draw.line(points, fill=BLUE, width=3, joint="curve")
    draw.line([(x - 6, y + 16), (x + 205, y + 4)], fill=BLUE, width=2)


def stamp(page, centre):
    layer = Image.new("RGBA", (250, 250), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    colour = (*BLUE, 150)
    d.ellipse((8, 8, 242, 242), outline=colour, width=5)
    d.ellipse((24, 24, 226, 226), outline=colour, width=2)
    d.text((125, 125), "SAMPLE", fill=colour, font=font(42), anchor="mm", stroke_width=1, stroke_fill=colour)
    d.text((125, 80), "TRAFFIC", fill=colour, font=font(22), anchor="mm")
    d.text((125, 170), "NOT VALID", fill=colour, font=font(22), anchor="mm")
    layer = layer.rotate(14, resample=Image.BICUBIC)
    page.paste(layer, (centre[0] - 125, centre[1] - 125), layer)


def police_report(path, fir, reg, day, place, statement=None):
    owner, vehicle = OWNERS[reg]
    page = Image.new("RGB", (1240, 1754), (252, 251, 246))
    d = ImageDraw.Draw(page)
    bold = lambda xy, text, size, fill=INK, anchor="la": d.text(xy, text, fill=fill, font=font(size), anchor=anchor,
                                                                stroke_width=1, stroke_fill=fill)
    d.rectangle((44, 44, 1196, 1710), outline=INK, width=4)
    d.rectangle((54, 54, 1186, 1700), outline=INK, width=1)
    # a generic shield, deliberately not the emblem of any real force
    d.polygon([(100, 96), (200, 96), (200, 160), (150, 212), (100, 160)], outline=INK, width=4)
    star = [(150 + (30 if k % 2 == 0 else 12) * math.sin(k * math.pi / 5), 146 - (30 if k % 2 == 0 else 12) * math.cos(k * math.pi / 5))
            for k in range(10)]
    d.polygon(star, fill=INK)
    bold((650, 108), "CITY TRAFFIC POLICE", 46, anchor="mm")
    d.text((650, 156), "Motor Accident Cell, Bengaluru", fill=INK, font=font(27), anchor="mm")
    bold((650, 208), "FIRST INFORMATION REPORT", 34, anchor="mm")
    d.rectangle((54, 246, 1186, 292), fill=RED)
    bold((620, 269), NOTICE, 25, fill="white", anchor="mm")

    y = 330

    def heading(text):
        nonlocal y
        d.rectangle((84, y, 1156, y + 44), fill=(228, 230, 234))
        bold((100, y + 22), text, 25, anchor="lm")
        y += 66

    def row(label, value):
        nonlocal y
        d.text((100, y), f"{label}: {value}", fill=INK, font=font(29))
        d.line((100, y + 42, 1140, y + 42), fill=GREY, width=1)
        y += 58

    heading("1. REPORT DETAILS")
    row("FIR No", fir)
    row("Date of report", f"{day + timedelta(days=1):%d-%m-%Y}")
    row("Type of case", "Motor vehicle accident, property damage only")
    y += 12
    heading("2. OCCURRENCE")
    row("Date of incident", f"{day:%d-%m-%Y}")
    row("Place", place)
    row("Injuries", "None reported")
    y += 12
    heading("3. VEHICLE AND COMPLAINANT")
    row("Vehicle registration", reg)
    row("Make and model", vehicle)
    row("Complainant", f"{owner} (registered owner)")
    y += 12
    heading("4. STATEMENT OF THE COMPLAINANT")
    statement = statement or "The complainant reports that the above vehicle was damaged in an accident at the stated place."
    line = ""
    for word in (statement + " The vehicle was inspected and photographs were taken. This report is issued for the insurance claim.").split():
        if d.textlength(f"{line} {word}", font=font(28)) > 1030:
            d.text((100, y), line, fill=INK, font=font(28))
            y, line = y + 44, word
        else:
            line = f"{line} {word}".strip()
    d.text((100, y), line, fill=INK, font=font(28))

    signature(d, 130, 1580, reg)
    signature(d, 860, 1580, "officer")
    stamp(page, (620, 1560))
    d.line((100, 1622, 420, 1622), fill=INK, width=2)
    d.line((820, 1622, 1140, 1622), fill=INK, width=2)
    d.text((100, 1634), "Signature of complainant", fill=INK, font=font(24))
    d.text((820, 1634), "Station House Officer", fill=INK, font=font(24))

    # look of a scan: very slightly crooked. No random grain: it made OCR misread the plate on some days.
    page.rotate(0.2, resample=Image.BICUBIC, fillcolor=(236, 235, 230)).save(path, optimize=True)


# ---------------------------------------------------------------- repair estimate (a PDF with a real text layer)
def repair_estimate(path, reg, items, day, garage=("Deccan Auto Care", "80 Feet Road, Koramangala, Bengaluru 560034")):
    owner, vehicle = OWNERS[reg]
    ops = []
    rgb = lambda c: " ".join(f"{v / 255:.3f}" for v in c)

    def text(x, y, value, size=10.5, bold=False, colour=INK, right=False):
        value = str(value)
        if right:           # Helvetica digits are 0.556 em wide, commas and dots 0.278
            x -= sum(.278 if ch in ",. " else .556 for ch in value) * size
        value = value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        ops.append(f"BT {rgb(colour)} rg /F{2 if bold else 1} {size} Tf {x:.1f} {y} Td ({value}) Tj ET")

    box = lambda x, y, w, h, c: ops.append(f"{rgb(c)} rg {x} {y} {w} {h} re f")
    rule = lambda x1, y1, x2, y2, c=GREY: ops.append(f"{rgb(c)} RG 0.7 w {x1} {y1} m {x2} {y2} l S")
    navy = (24, 52, 98)

    ops.append(f"BT {rgb((236, 238, 243))} rg /F2 120 Tf 0.777 0.629 -0.629 0.777 110 215 Tm (SAMPLE) Tj ET")   # watermark
    box(0, 752, 595, 90, navy)
    text(40, 802, garage[0], 22, True, (255, 255, 255))
    text(40, 782, garage[1], 10, colour=(215, 225, 242))
    text(40, 766, "Cashless body and paint workshop", 10, colour=(215, 225, 242))
    text(408, 796, "REPAIR ESTIMATE", 15, True, (255, 255, 255))
    box(0, 730, 595, 22, RED)
    text(128, 737, NOTICE, 10.5, True, (255, 255, 255))

    text(40, 700, "CUSTOMER", 9, True, navy)
    text(40, 684, owner, 11.5, True)
    text(40, 668, vehicle)
    text(40, 652, f"Vehicle registration: {reg}")
    text(360, 700, "ESTIMATE", 9, True, navy)
    text(360, 684, f"Estimate No: EST/{day:%m%d}/{reg[-4:]}")
    text(360, 668, f"Estimate date: {day + timedelta(days=1):%d-%m-%Y}")
    text(360, 652, "Valid for 30 days")

    y = 612
    box(40, y - 7, 515, 24, navy)
    for x, label in [(50, "No."), (84, "Description of work")]:
        text(x, y, label, 10, True, (255, 255, 255))
    for x, label in [(352, "Material"), (424, "Labour"), (486, "Amount Rs.")]:
        text(x, y, label, 10, True, (255, 255, 255))
    for n, (name, amount) in enumerate(items, 1):
        y -= 28
        labour = amount // 5
        text(50, y, n)
        text(84, y, name)
        text(393, y, f"{amount - labour:,}", right=True)
        text(460, y, f"{labour:,}", right=True)
        text(545, y, f"{amount:,}", right=True)
        rule(40, y - 10, 555, y - 10)
    y -= 46
    box(330, y - 10, 225, 30, (228, 233, 243))
    text(342, y, "Grand Total: Rs.", 12, True, navy)
    text(545, y, f"{sum(a for _, a in items):,}", 12, True, navy, right=True)
    text(330, y - 28, "Prices include all taxes.", 9)

    y -= 74
    text(40, y, "NOTES", 9, True, navy)
    for k, note in enumerate(["Original manufacturer parts will be used.",
                              "Hidden damage found after dismantling will be quoted separately.",
                              "Work begins after approval by the insurer."], 1):
        text(40, y - 16 * k, f"{k}) {note}", 10)
    # signature
    curve = " ".join(f"{420 + t * .95 + 5 * math.sin(t * .22):.1f} {132 + 11 * math.sin(t * .22) * math.cos(t * .07):.1f} {'m' if t == 0 else 'l'}"
                     for t in range(100))
    ops.append(f"{rgb(BLUE)} RG 1.4 w {curve} S")
    rule(400, 112, 555, 112, INK)
    text(400, 98, "Authorised signatory", 10)
    rule(40, 60, 555, 60)
    text(40, 46, "Computer generated sample for the InsureClaim project. No such garage or repair exists.", 8.5)

    body = "\n".join(ops)
    face = lambda name: f"<< /Type /Font /Subtype /Type1 /BaseFont /{name} /Encoding /WinAnsiEncoding >>"
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R /F2 5 0 R >> >> /Contents 6 0 R >>",
               face("Helvetica"), face("Helvetica-Bold"), f"<< /Length {len(body)} >>\nstream\n{body}\nendstream"]
    out, offsets = "%PDF-1.4\n", []
    for n, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{n} 0 obj\n{obj}\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n" + "".join(f"{o:010d} 00000 n \n" for o in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
    Path(path).write_bytes(out.encode("latin-1"))
