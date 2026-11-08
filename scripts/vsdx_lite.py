"""Маленький генератор файлов Visio (.vsdx) без Visio: прямоугольники, линии, стрелки, размеры, текст.

Используется для схем робота (scripts/robot_schemes.py). Координаты — в миллиметрах от левого нижнего угла
листа, как в Visio. Файл открывается в Visio 2013+ и в LibreOffice Draw; всё остаётся редактируемым.
"""
from __future__ import annotations

import zipfile
from xml.sax.saxutils import escape

MM = 1 / 25.4
NS = "xmlns='http://schemas.microsoft.com/office/visio/2012/main' " \
     "xmlns:r='http://schemas.openxmlformats.org/officeDocument/2006/relationships' xml:space='preserve'"


def _c(n, v, u=None, f=None):
    a = " U='%s'" % u if u else ""
    b = " F='%s'" % escape(f, {"'": "&apos;"}) if f else ""
    return "<Cell N='%s' V='%s'%s%s/>" % (n, escape(str(v), {"'": "&apos;"}), a, b)


class Page:
    def __init__(self, name: str, w_mm: float = 420, h_mm: float = 297):
        self.name, self.w, self.h = name, w_mm, h_mm
        self.shapes = []
        self._id = 0

    def _nid(self):
        self._id += 1
        return self._id

    def _text_cells(self, size, bold, color, align, valign, font="Arial"):
        style = 1 if bold else 0
        return ("<Section N='Character'><Row IX='0'>%s%s%s%s</Row></Section>"
                "<Section N='Paragraph'><Row IX='0'>%s</Row></Section>"
                % (_c("Font", font), _c("Color", color), _c("Style", style), _c("Size", size / 72.0, "PT"),
                   _c("HorzAlign", {"left": 0, "center": 1, "right": 2}[align])))

    def box(self, x, y, w, h, text="", fill="#FFFFFF", line="#1D3A2A", lw=0.35, size=9, bold=False,
            color="#1B2A20", align="center", valign="middle", round_mm=1.5, dash=False, no_fill=False,
            no_line=False, margin=1.2):
        """Прямоугольник: x, y — левый нижний угол, мм."""
        W, H = w * MM, h * MM
        cells = [_c("PinX", (x + w / 2) * MM, "MM"), _c("PinY", (y + h / 2) * MM, "MM"), _c("Width", W, "MM"),
                 _c("Height", H, "MM"), _c("LocPinX", W / 2, "MM", "Width*0.5"),
                 _c("LocPinY", H / 2, "MM", "Height*0.5"), _c("Angle", 0),
                 _c("FillForegnd", fill), _c("FillBkgnd", fill), _c("FillPattern", 0 if no_fill else 1),
                 _c("LineColor", line), _c("LineWeight", lw * MM, "MM"),
                 _c("LinePattern", 0 if no_line else (2 if dash else 1)), _c("Rounding", round_mm * MM, "MM"),
                 _c("LeftMargin", margin * MM, "MM"), _c("RightMargin", margin * MM, "MM"),
                 _c("TopMargin", margin * MM, "MM"), _c("BottomMargin", margin * MM, "MM"),
                 _c("ShdwPattern", 0)]
        geo = ("<Section N='Geometry' IX='0'>%s%s%s"
               "<Row T='MoveTo' IX='1'>%s%s</Row><Row T='LineTo' IX='2'>%s%s</Row>"
               "<Row T='LineTo' IX='3'>%s%s</Row><Row T='LineTo' IX='4'>%s%s</Row>"
               "<Row T='LineTo' IX='5'>%s%s</Row></Section>"
               % (_c("NoFill", 1 if no_fill else 0), _c("NoLine", 1 if no_line else 0), _c("NoShow", 0),
                  _c("X", 0, f="Width*0"), _c("Y", 0, f="Height*0"), _c("X", W, f="Width*1"), _c("Y", 0, f="Height*0"),
                  _c("X", W, f="Width*1"), _c("Y", H, f="Height*1"), _c("X", 0, f="Width*0"), _c("Y", H, f="Height*1"),
                  _c("X", 0, f="Width*0"), _c("Y", 0, f="Height*0")))
        cells.append(_c("VerticalAlign", {"top": 0, "middle": 1, "bottom": 2}[valign]))
        self.shapes.append((cells, self._text_cells(size, bold, color, align, valign), geo, text))
        return (x, y, w, h)

    def text(self, x, y, w, h, text, size=9, bold=False, color="#1B2A20", align="left", valign="middle"):
        return self.box(x, y, w, h, text, no_fill=True, no_line=True, size=size, bold=bold, color=color,
                        align=align, valign=valign, margin=0.3)

    def poly(self, pts, color="#1D3A2A", lw=0.35, dash=False, begin_arrow=0, end_arrow=0, closed=False,
             fill=None, text="", size=8, tcolor=None):
        """Ломаная по точкам (мм). Стрелки: 0 — нет, 4 — закрашенная, 13 — точка."""
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        x0, y0 = min(xs), min(ys)
        w, h = max(max(xs) - x0, 0.01), max(max(ys) - y0, 0.01)
        W, H = w * MM, h * MM
        cells = [_c("PinX", x0 * MM, "MM"), _c("PinY", y0 * MM, "MM"), _c("Width", W, "MM"), _c("Height", H, "MM"),
                 _c("LocPinX", 0, "MM"), _c("LocPinY", 0, "MM"), _c("Angle", 0),
                 _c("LineColor", color), _c("LineWeight", lw * MM, "MM"), _c("LinePattern", 2 if dash else 1),
                 _c("BeginArrow", begin_arrow), _c("EndArrow", end_arrow), _c("BeginArrowSize", 1),
                 _c("EndArrowSize", 1), _c("FillForegnd", fill or "#FFFFFF"), _c("FillPattern", 1 if fill else 0),
                 _c("ShdwPattern", 0), _c("Rounding", 0)]
        rows = []
        P = list(pts) + ([pts[0]] if closed else [])
        for i, (px, py) in enumerate(P):
            rows.append("<Row T='%s' IX='%d'>%s%s</Row>" % ("MoveTo" if i == 0 else "LineTo", i + 1,
                                                          _c("X", (px - x0) * MM), _c("Y", (py - y0) * MM)))
        geo = "<Section N='Geometry' IX='0'>%s%s%s%s</Section>" % (
            _c("NoFill", 0 if (closed and fill) else 1), _c("NoLine", 0), _c("NoShow", 0), "".join(rows))
        cells.append(_c("VerticalAlign", 1))
        self.shapes.append((cells, self._text_cells(size, False, tcolor or color, "center", "middle"), geo, text))

    def line(self, x1, y1, x2, y2, **kw):
        self.poly([(x1, y1), (x2, y2)], **kw)

    def wire(self, pts, color="#B3261E", lw=0.5, label=None, lpos=None, lsize=7, **kw):
        """Провод: ломаная + подпись у середины (или в lpos)."""
        self.poly(pts, color=color, lw=lw, **kw)
        if label:
            if lpos is None:
                (ax, ay), (bx, by) = pts[len(pts) // 2 - 1], pts[len(pts) // 2]
                lpos = ((ax + bx) / 2, (ay + by) / 2 + 2)
            self.text(lpos[0] - 25, lpos[1] - 2.5, 50, 5, label, size=lsize, color=color, align="center")

    def dot(self, x, y, r=0.9, color="#B3261E"):
        self.box(x - r, y - r, 2 * r, 2 * r, fill=color, line=color, lw=0.1, round_mm=r)

    def dim(self, x1, y1, x2, y2, label, off=0, size=8, color="#5A4A2A"):
        """Размерная линия со стрелками с обеих сторон и подписью."""
        horiz = abs(y2 - y1) < abs(x2 - x1)
        if horiz:
            yy = y1 + off
            self.line(x1, y1, x1, yy + (1.5 if off > 0 else -1.5), color=color, lw=0.18)
            self.line(x2, y2, x2, yy + (1.5 if off > 0 else -1.5), color=color, lw=0.18)
            self.line(x1, yy, x2, yy, color=color, lw=0.25, begin_arrow=4, end_arrow=4)
            self.text((x1 + x2) / 2 - 30, yy + 0.6, 60, 4.5, label, size=size, color=color, align="center")
        else:
            xx = x1 + off
            self.line(x1, y1, xx + (1.5 if off > 0 else -1.5), y1, color=color, lw=0.18)
            self.line(x2, y2, xx + (1.5 if off > 0 else -1.5), y2, color=color, lw=0.18)
            self.line(xx, y1, xx, y2, color=color, lw=0.25, begin_arrow=4, end_arrow=4)
            self.text(xx + 1, (y1 + y2) / 2 - 2.5, 40, 5, label, size=size, color=color, align="left")

    def frame(self, title, subtitle, sheet, sheets, date):
        """Рамка листа и штамп внизу справа."""
        self.box(5, 5, self.w - 10, self.h - 10, no_fill=True, lw=0.5, round_mm=0, line="#1D3A2A")
        x, y = self.w - 5 - 185, 5
        self.box(x, y, 185, 22, fill="#F6F2E9", lw=0.4, round_mm=0)
        self.text(x + 3, y + 12, 130, 9, title, size=11, bold=True)
        self.text(x + 3, y + 4, 130, 7, subtitle, size=7.5, color="#4E5E52")
        self.text(x + 135, y + 12, 47, 9, "L.E.N.A.", size=12, bold=True, color="#1F5C3A", align="right")
        self.text(x + 135, y + 4, 47, 7, "Лист %d из %d · %s" % (sheet, sheets, date), size=7, color="#4E5E52",
                  align="right")

    def xml(self) -> str:
        out = []
        for i, (cells, txt, geo, text) in enumerate(self.shapes, 1):
            t = "<Text>%s</Text>" % escape(text) if text else ""
            out.append("<Shape ID='%d' Type='Shape' LineStyle='3' FillStyle='3' TextStyle='3'>%s%s%s%s</Shape>"
                       % (i, "".join(cells), txt, geo, t))
        return "<?xml version='1.0' encoding='utf-8' ?><PageContents %s><Shapes>%s</Shapes></PageContents>" % (
            NS, "".join(out))


def save(path: str, pages, template: str, title: str = "") -> None:
    """Собрать .vsdx: стили, тема и шрифты — из шаблона (любого файла Visio), листы — свои."""
    with zipfile.ZipFile(template) as z:
        doc = z.read("visio/document.xml")
        theme = z.read("visio/theme/theme1.xml")
    ct = ("<?xml version='1.0' encoding='UTF-8' standalone='yes'?>"
          "<Types xmlns='http://schemas.openxmlformats.org/package/2006/content-types'>"
          "<Default Extension='rels' ContentType='application/vnd.openxmlformats-package.relationships+xml'/>"
          "<Default Extension='xml' ContentType='application/xml'/>"
          "<Override PartName='/visio/document.xml' ContentType='application/vnd.ms-visio.drawing.main+xml'/>"
          "<Override PartName='/visio/pages/pages.xml' ContentType='application/vnd.ms-visio.pages+xml'/>"
          + "".join("<Override PartName='/visio/pages/page%d.xml' ContentType='application/vnd.ms-visio.page+xml'/>"
                    % (i + 1) for i in range(len(pages)))
          + "<Override PartName='/visio/theme/theme1.xml' "
            "ContentType='application/vnd.openxmlformats-officedocument.theme+xml'/>"
            "<Override PartName='/docProps/core.xml' "
            "ContentType='application/vnd.openxmlformats-package.core-properties+xml'/></Types>")
    rels = ("<?xml version='1.0' encoding='UTF-8' standalone='yes'?>"
            "<Relationships xmlns='http://schemas.openxmlformats.org/package/2006/relationships'>"
            "<Relationship Id='rId1' Type='http://schemas.microsoft.com/visio/2010/relationships/document' "
            "Target='visio/document.xml'/>"
            "<Relationship Id='rId2' Type='http://schemas.openxmlformats.org/package/2006/relationships/metadata/"
            "core-properties' Target='docProps/core.xml'/></Relationships>")
    core = ("<?xml version='1.0' encoding='UTF-8' standalone='yes'?><cp:coreProperties "
            "xmlns:cp='http://schemas.openxmlformats.org/package/2006/metadata/core-properties' "
            "xmlns:dc='http://purl.org/dc/elements/1.1/'><dc:title>%s</dc:title><dc:creator>L.E.N.A.</dc:creator>"
            "</cp:coreProperties>" % escape(title))
    drels = ("<?xml version='1.0' encoding='UTF-8' standalone='yes'?>"
             "<Relationships xmlns='http://schemas.openxmlformats.org/package/2006/relationships'>"
             "<Relationship Id='rId1' Type='http://schemas.microsoft.com/visio/2010/relationships/pages' "
             "Target='pages/pages.xml'/>"
             "<Relationship Id='rId2' Type='http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme' "
             "Target='theme/theme1.xml'/></Relationships>")
    pg = []
    for i, p in enumerate(pages):
        pg.append("<Page ID='%d' NameU='%s' Name='%s' ViewScale='-1'><PageSheet LineStyle='0' FillStyle='0' "
                  "TextStyle='0'>%s%s%s%s%s%s%s</PageSheet><Rel r:id='rId%d'/></Page>"
                  % (i, escape(p.name, {"'": "&apos;"}), escape(p.name, {"'": "&apos;"}),
                     _c("PageWidth", p.w * MM, "MM"), _c("PageHeight", p.h * MM, "MM"),
                     _c("PageScale", MM, "MM"), _c("DrawingScale", MM, "MM"), _c("DrawingSizeType", 0),
                     _c("PrintPageOrientation", 2), _c("PaperKind", 8), i + 1))
    pages_xml = "<?xml version='1.0' encoding='utf-8' ?><Pages %s>%s</Pages>" % (NS, "".join(pg))
    prels = ("<?xml version='1.0' encoding='UTF-8' standalone='yes'?>"
             "<Relationships xmlns='http://schemas.openxmlformats.org/package/2006/relationships'>%s</Relationships>"
             % "".join("<Relationship Id='rId%d' Type='http://schemas.microsoft.com/visio/2010/relationships/page' "
                       "Target='page%d.xml'/>" % (i + 1, i + 1) for i in range(len(pages))))
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", ct)
        z.writestr("_rels/.rels", rels)
        z.writestr("docProps/core.xml", core)
        z.writestr("visio/document.xml", doc)
        z.writestr("visio/_rels/document.xml.rels", drels)
        z.writestr("visio/theme/theme1.xml", theme)
        z.writestr("visio/pages/pages.xml", pages_xml)
        z.writestr("visio/pages/_rels/pages.xml.rels", prels)
        for i, p in enumerate(pages):
            z.writestr("visio/pages/page%d.xml" % (i + 1), p.xml())
